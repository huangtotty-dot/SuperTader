# -*- coding: utf-8 -*-
"""「个股联动」精度优化研究（2026-12-06）。

owner：联动股要更精准。上一轮口径（2026-11-13）：**过去 120 日收益相关 top10** ⇒
未来 20 日相关 0.533（随机 0.26、同概念 0.46、同行业 0.40）。

本轮候选（都用同一验证口径，避免"换指标就变好"的自欺）：
  A corr120        现生产口径（Pearson，120 日）
  B corr60         只用近 60 日（追近期节奏，但更抖）
  C blend          0.5×corr120 + 0.5×corr60
  D rank120        Spearman（秩相关，抗涨停/异常收益）
  E resid120       扣掉「全市场等权收益」后的**残差**相关（剥离 beta，看个股自己的节奏）
  F residRank120   残差 + 秩相关
  G stabMin        min(前半 60 日相关, 后半 60 日相关)（两段都联动才算稳）
  H residStabMin   残差版的 stabMin
  I sameSign       过去 120 日同涨同跌天数占比

验证指标（每条都报两个，**不能只看对自家人有利的那个**）：
  1) 未来 20 日**原始**相关（上一轮的口径，衡量"整体节奏"）
  2) 未来 20 日**残差**相关（剥离市场后，衡量"这一对的专属联动"）
  3) 命中"共同概念/同行业"的比例（解释力）

用法：python scripts/experiment/linkage_refine_20261206.py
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
TOPK = 10
SEED = 7


def zs(X):
    """按列 z 化（NaN → 0，等价"该日缺测"）。"""
    with np.errstate(invalid="ignore"):
        mu = np.nanmean(X, axis=0)
        sd = np.nanstd(X, axis=0)
    Z = (X - mu) / (sd + 1e-12)
    return np.nan_to_num(Z, nan=0.0, posinf=0.0, neginf=0.0)


def ranks(X):
    """按列秩变换（NaN 排最前，随后 z 化）。"""
    out = np.empty_like(X)
    n = X.shape[0]
    for j in range(X.shape[1]):
        col = X[:, j]
        ok = np.isfinite(col)
        r = np.full(n, np.nan, dtype=np.float32)
        r[ok] = np.argsort(np.argsort(col[ok])).astype(np.float32)
        out[:, j] = r
    return zs(out)


def corr_to(Z, k, n):
    return (Z.T @ Z[:, k]) / float(n)


def resid(X):
    """扣掉当日全市场等权收益（横截面均值）。"""
    return X - np.nanmean(X, axis=1, keepdims=True)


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

    print(f"矩阵 {R.shape}  {dates[0]} → {dates[-1]}；股票 {len(codes)}；"
          f"有概念 {sum(1 for c in codes if concept[c])}/有行业 {sum(1 for c in codes if sector1[c])}")

    rng = np.random.default_rng(SEED)
    keys = ["A_corr120", "B_corr60", "C_blend", "D_rank120", "E_resid120",
            "F_residRank", "G_stabMin", "H_residStab", "I_sameSign", "RND"]
    acc = {k: {"raw": [], "res": [], "theme": []} for k in keys}
    n_pts = 0

    for t in range(FORM, len(dates) - FUT + 1, STEP):
        F = R[t - FORM:t]
        Fu = R[t:t + FUT]
        ok = np.isfinite(F).all(axis=0) & np.isfinite(Fu).all(axis=0)
        idx = np.where(ok)[0]
        if len(idx) < 500:
            continue
        Fs = F[:, idx]
        Fus = Fu[:, idx]
        n = Fs.shape[1]

        # 市场剥离
        Fm = resid(Fs)
        Fum = resid(Fus)

        Fz, Fmz = zs(Fs), zs(Fm)
        Uz, Umz = zs(Fus), zs(Fum)
        Frz = ranks(Fs)
        Fmrz = ranks(Fm)
        # 前半/后半
        half = FORM // 2
        Fa, Fb = zs(Fs[:half]), zs(Fs[half:])
        Fma, Fmb = zs(Fm[:half]), zs(Fm[half:])

        tgt = rng.choice(n, size=min(N_TARGET, n), replace=False)
        for ti in tgt:
            # ---- 候选打分（高分 = 更像联动）----
            c120 = corr_to(Fz, ti, FORM)
            c60 = corr_to(Fz[-60:], ti, 60)
            r120 = corr_to(Frz, ti, FORM)
            e120 = corr_to(Fmz, ti, FORM)
            er120 = corr_to(Fmrz, ti, FORM)
            gmin = np.minimum(corr_to(Fa, ti, half), corr_to(Fb, ti, half))
            hmin = np.minimum(corr_to(Fma, ti, half), corr_to(Fmb, ti, half))
            xs = Fs[:, ti] > 0
            ys = Fs > 0
            same_sign = np.where(np.isfinite(Fs).all(axis=0),
                                 (xs[:, None] == ys).mean(axis=0), np.nan)
            scores = {
                "A_corr120": c120, "B_corr60": c60,
                "C_blend": 0.5 * c120 + 0.5 * c60,
                "D_rank120": r120, "E_resid120": e120, "F_residRank": er120,
                "G_stabMin": gmin, "H_residStab": hmin,
                "I_sameSign": np.nan_to_num(same_sign, nan=-1.0),
            }
            # ---- 验证窗 ----
            Cu = corr_to(Uz, ti, FUT)
            Cue = corr_to(Umz, ti, FUT)
            cc = codes[idx[ti]]
            theme_hit = np.array([
                bool(concept.get(codes[idx[k]]) & concept[cc]) or
                bool(sector1.get(codes[idx[k]]) and sector1.get(codes[idx[k]]) == sector1[cc])
                for k in range(n)])

            for name, s in scores.items():
                order = np.argsort(-s)
                pick = [k for k in order if k != ti][:TOPK]
                acc[name]["raw"].append(float(Cu[pick].mean()))
                acc[name]["res"].append(float(Cue[pick].mean()))
                acc[name]["theme"].append(float(theme_hit[pick].mean()))
            rnd = [k for k in rng.choice(n, size=TOPK * 3, replace=False) if k != ti][:TOPK]
            acc["RND"]["raw"].append(float(Cu[rnd].mean()))
            acc["RND"]["res"].append(float(Cue[rnd].mean()))
            acc["RND"]["theme"].append(float(theme_hit[rnd].mean()))
        n_pts += 1

    total = len(acc["A_corr120"]["raw"])
    print(f"\n时点 {n_pts} 个 ｜ 样本 {total} 个（目标×时点）｜ topK={TOPK}\n")
    print(f"{'口径':<14}{'未来20日原始相关':>16}{'未来20日残差相关':>16}{'共同概念/行业命中':>16}")
    base = np.mean(acc["A_corr120"]["raw"]), np.mean(acc["A_corr120"]["res"])
    for name in keys:
        a = acc[name]
        raw = float(np.mean(a["raw"]))
        res = float(np.mean(a["res"]))
        th = float(np.mean(a["theme"]))
        print(f"{name:<14}{raw:>16.3f}{res:>16.3f}{th:>15.1%}"
              + ("  ← 现生产" if name == "A_corr120" else ""))
    print(f"\n（随机基准：原始 {np.mean(acc['RND']['raw']):.3f} / "
          f"残差 {np.mean(acc['RND']['res']):.3f} / 命中 {np.mean(acc['RND']['theme']):.1%}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
