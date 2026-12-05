# -*- coding: utf-8 -*-
"""「个股联动」第三轮：排序分必须与面板展示同口径（2026-12-06）。

第二轮选了 J = 0.5·z(秩相关) + 0.5·z(残差**秩**相关)，但实查发现：残差秩相关高的票，
残差**皮尔逊**相关可能是负的（秩抗异常值，但也把"少数极端日同向"当成联动）——
面板展示的是皮尔逊残差，排序却按秩，用户会直接看到"负残差排第 3"。

本轮把合成分换成**与展示同口径的皮尔逊**，并测前置门槛：
  P  = 0.5·z(corr120) + 0.5·z(resid_corr120)          （无门槛）
  Q  = 候选先卡 corr120 > 0.25，再按 P 排序              （先过滤明显不联动的）
  R  = 候选先卡 corr120 > 0.35，再按 P 排序
  A  = 现生产（纯 corr120）
  J  = 第二轮的秩版（对照）
额外报「入选票里 corr120 ≥ 0.3 的占比」——这是面板观感（精准度）的代理指标。

判据同第二轮（预注册）：
  · 残差相关的配对差 CI 下界 > 0；
  · 原始相关配对差 CI 下界 > -0.01；
  · 命中率不下降。
且**观感指标（≥0.3 占比）不得下降**。

用法：python scripts/experiment/linkage_refine3_20261206.py
"""
import json
import pathlib
import sys

import numpy as np

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE = next(p for p in pathlib.Path(__file__).resolve().parents if (p / "t_io").is_dir())
MAT = BASE / "t_io" / "cache" / "linkage_matrix.npz"
WL = BASE / "stock_hunter" / "watchlist_concept.json"

FORM, FUT, STEP = 120, 20, 10
N_TARGET = 120
SEED = 7
KS = (25,)


def zs(X):
    with np.errstate(invalid="ignore"):
        mu = np.nanmean(X, axis=0)
        sd = np.nanstd(X, axis=0)
    return np.nan_to_num((X - mu) / (sd + 1e-12), nan=0.0, posinf=0.0, neginf=0.0)


def ranks(X):
    ok = np.isfinite(X)
    R = np.argsort(np.argsort(np.where(ok, X, np.inf), axis=0), axis=0).astype(np.float32)
    R[~ok] = np.nan
    return zs(R)


def corr_to(Z, k, n):
    return (Z.T @ Z[:, k]) / float(n)


def resid(X):
    return X - np.nanmean(X, axis=1, keepdims=True)


def zb(v):
    return zs(v.reshape(-1, 1)).ravel()


def block_ci(diffs, blocks, lo=5, hi=95):
    rng = np.random.default_rng(11)
    uniq = sorted(set(blocks.tolist()))
    by = {b: diffs[blocks == b] for b in uniq}
    out = []
    for _ in range(3000):
        pick = rng.choice(uniq, size=len(uniq), replace=True)
        out.append(np.concatenate([by[b] for b in pick]).mean())
    return float(np.percentile(out, lo)), float(np.percentile(out, hi))


def main():
    z = np.load(MAT)
    R = z["R"].astype(np.float32)
    codes = [str(c) for c in z["codes"]]
    dates = [str(d) for d in z["dates"]]
    wl = json.loads(WL.read_text(encoding="utf-8"))
    concept, sector1 = {}, {}
    for c in codes:
        v = wl.get(c) or {}
        concept[c] = {str(v.get(k)).strip() for k in ("concept1", "concept2")
                      if isinstance(v.get(k), str) and str(v.get(k)).strip()}
        s = str(v.get("sector") or "")
        sector1[c] = s.split("/")[0].strip() if s else ""

    cands = ["A_corr120", "J_rankblend", "S_gated", "T_resid0", "U_gate20"]
    res = {k: {"raw": [], "res": [], "th": [], "q30": [], "p05": []} for k in cands}
    blocks = []
    rng = np.random.default_rng(SEED)

    for t in range(FORM, len(dates) - FUT + 1, STEP):
        F, Fu = R[t - FORM:t], R[t:t + FUT]
        ok = np.isfinite(F).all(axis=0) & np.isfinite(Fu).all(axis=0)
        idx = np.where(ok)[0]
        if len(idx) < 500:
            continue
        Fs, Fus = F[:, idx], Fu[:, idx]
        Fz = zs(Fs)
        Uz = zs(Fus)
        Umz = zs(resid(Fus))
        Fmz = zs(resid(Fs))
        Frz = ranks(Fs)
        Fmrz = ranks(resid(Fs))
        n = Fs.shape[1]
        for ti in rng.choice(n, size=min(N_TARGET, n), replace=False):
            c120 = corr_to(Fz, ti, FORM)
            e120 = corr_to(Fmz, ti, FORM)
            r120 = corr_to(Frz, ti, FORM)
            er120 = corr_to(Fmrz, ti, FORM)
            p = 0.5 * zb(c120) + 0.5 * zb(e120)
            jb = 0.5 * zb(r120) + 0.5 * zb(er120)
            scores = {
                "A_corr120": c120,
                "J_rankblend": jb,
                # S：秩版 + 双门控（原始>0.15 且 皮尔逊残差>0.05）——去掉"展示负残差排前"的行
                "S_gated": np.where((c120 > 0.15) & (e120 > 0.05), jb, -9.0),
                "T_resid0": np.where(e120 > 0, jb, -9.0),
                "U_gate20": np.where(c120 > 0.2, jb, -9.0),
            }
            Cu = corr_to(Uz, ti, FUT)
            Cue = corr_to(Umz, ti, FUT)
            cc = codes[idx[ti]]
            th = np.array([bool(concept.get(codes[idx[k]]) & concept[cc]) or
                           bool(sector1.get(codes[idx[k]]) and sector1.get(codes[idx[k]]) == sector1[cc])
                           for k in range(n)])
            blocks.append(t)
            for name, s in scores.items():
                order = [k for k in np.argsort(-s) if k != ti]
                for K in KS:
                    pick = order[:K]
                    res[name]["raw"].append(float(Cu[pick].mean()))
                    res[name]["res"].append(float(Cue[pick].mean()))
                    res[name]["th"].append(float(th[pick].mean()))
                    res[name]["q30"].append(float((c120[pick] >= 0.3).mean()))
                    res[name]["p05"].append(float(np.percentile(c120[pick], 5)))
    blocks = np.array(blocks)
    for K in KS:
        print(f"===== K={K}（样本 {len(blocks)}）=====")
        print(f"{'口径':<14}{'原始相关':>10}{'残差相关':>10}{'命中':>8}{'>0.3占比':>10}{'原始P05':>9}")
        for name in cands:
            a = res[name]
            print(f"{name:<14}{np.mean(a['raw']):>10.3f}{np.mean(a['res']):>10.3f}"
                  f"{np.mean(a['th']):>8.1%}{np.mean(a['q30']):>10.1%}{np.mean(a['p05']):>9.3f}")
        print("  配对差（vs A，90% 分块 CI）：")
        for name in cands[1:]:
            for key, lab in (("res", "残差"), ("raw", "原始")):
                a = np.array(res[name][key])
                b = np.array(res["A_corr120"][key])
                lo_, hi_ = block_ci(a - b, blocks)
                print(f"    {name:<12}{lab} {np.mean(a - b):+.3f} [{lo_:+.3f},{hi_:+.3f}]", end="")
            print()
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
