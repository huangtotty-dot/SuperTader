# -*- coding: utf-8 -*-
"""「个股联动」第二轮：配对检验 + 前沿候选（2026-12-06）。

第一轮（linkage_refine_20261206.py）方向：剥离大盘后的**残差秩相关**（F）在
「未来 20 日残差相关」上 0.442 vs 现生产 0.416，原始相关持平。但差距小、
11 个时点窗口重叠 ⇒ 必须做**按时点做块的配对 bootstrap**，看差值置信区间是否跨 0。

本轮额外测：
  J  = 0.5·z(rank120) + 0.5·z(residRank)     两个单项前列的合成
  M40 = 半衰期 40 日的指数加权秩相关            （近期更重要，但衰减平滑）
  N  = 残差秩相关 + 「原始相关>0.15」门槛        （防残差里挑出"整体不联动但噪声同向"）
并且按 **K=10 / K=25** 两档评估（面板实际展示 25 只，K=10 只是研究口径）。

判据（预注册）：
  · F/J 相比 A 的**未来残差相关**配对差值，按 11 个时点 bootstrap 的 90% CI 下界 > 0；
  · 且**未来原始相关**配对差值 CI 下界 > -0.01（不允许拿"专属联动"换掉整体节奏）；
  · 命中率不下降。
  三条全过才替换生产口径；只过部分则只作面板解释项，不改排序。

用法：python scripts/experiment/linkage_refine2_20261206.py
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
KS = (10, 25)


def zs(X):
    with np.errstate(invalid="ignore"):
        mu = np.nanmean(X, axis=0)
        sd = np.nanstd(X, axis=0)
    Z = (X - mu) / (sd + 1e-12)
    return np.nan_to_num(Z, nan=0.0, posinf=0.0, neginf=0.0)


def ranks(X):
    out = np.empty_like(X)
    for j in range(X.shape[1]):
        col = X[:, j]
        ok = np.isfinite(col)
        r = np.full(X.shape[0], np.nan, dtype=np.float32)
        r[ok] = np.argsort(np.argsort(col[ok])).astype(np.float32)
        out[:, j] = r
    return zs(out)


def corr_to(Z, k, n):
    return (Z.T @ Z[:, k]) / float(n)


def wz(X, halflife):
    """指数加权秩相关（对秩序列做加权 Pearson）：返回 (标准化矩阵, 归一化权重)。
    加权相关 = Σ w_i·Qx_i·Qy_i。"""
    n = X.shape[0]
    w = 0.5 ** ((n - 1 - np.arange(n)) / float(halflife))
    w = w / w.sum()
    mu = (X * w[:, None]).sum(0)
    sd = np.sqrt(((X - mu) ** 2 * w[:, None]).sum(0)) + 1e-12
    return (X - mu) / sd, w


def resid(X):
    return X - np.nanmean(X, axis=1, keepdims=True)


def block_ci(diffs, blocks, lo=5, hi=95):
    """按时点做块 bootstrap：diffs/blocks 是等长数组。"""
    rng = np.random.default_rng(11)
    uniq = sorted(set(blocks))
    by = {b: diffs[np.array(blocks) == b] for b in uniq}
    means = []
    for _ in range(3000):
        pick = rng.choice(uniq, size=len(uniq), replace=True)
        m = np.concatenate([by[b] for b in pick])
        means.append(m.mean())
    return float(np.percentile(means, lo)), float(np.percentile(means, hi))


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

    cands = ["A_corr120", "D_rank120", "F_residRank", "J_blend", "M_decay40", "N_gated"]
    res = {k: {} for k in cands}
    theme = {k: {} for k in cands}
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
        Fsr = ranks(Fs)                       # 秩一次，后面复用
        Fmrz = ranks(resid(Fs))
        Q, sw = wz(Fsr, 40)                   # 指数加权秩
        n = Fs.shape[1]

        for ti in rng.choice(n, size=min(N_TARGET, n), replace=False):
            c120 = corr_to(Fz, ti, FORM)
            r120 = corr_to(Fsr, ti, FORM)
            f = corr_to(Fmrz, ti, FORM)
            jb = 0.5 * zs(r120.reshape(-1, 1)).ravel() + 0.5 * zs(f.reshape(-1, 1)).ravel()
            m40 = (sw[:, None] * Q[:, ti][:, None] * Q).sum(0)
            ng = np.where(c120 > 0.15, f, -9.0)
            scores = {"A_corr120": c120, "D_rank120": r120, "F_residRank": f,
                      "J_blend": jb, "M_decay40": m40, "N_gated": ng}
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
                    res[name].setdefault(K, {"raw": [], "res": [], "th": []})
                    res[name][K]["raw"].append(float(Cu[pick].mean()))
                    res[name][K]["res"].append(float(Cue[pick].mean()))
                    res[name][K]["th"].append(float(th[pick].mean()))

    blocks = np.array(blocks)
    print(f"样本 {len(blocks)} 个，时点 {len(set(blocks.tolist()))} 个\n")
    for K in KS:
        print(f"===== K={K} =====")
        print(f"{'口径':<13}{'原始相关':>10}{'残差相关':>10}{'命中':>8}")
        base = res["A_corr120"][K]
        for name in cands:
            a = res[name][K]
            print(f"{name:<13}{np.mean(a['raw']):>10.3f}{np.mean(a['res']):>10.3f}"
                  f"{np.mean(a['th']):>8.1%}")
        print("  配对差（vs A，90% 分块 CI）：")
        for name in cands[1:]:
            a, b = np.array(res[name][K]["res"]), np.array(base["res"])
            lo, hi = block_ci(a - b, blocks)
            ra, rb = np.array(res[name][K]["raw"]), np.array(base["raw"])
            rlo, rhi = block_ci(ra - rb, blocks)
            print(f"    {name:<12} 残差 {np.mean(a - b):+.3f} [{lo:+.3f},{hi:+.3f}]"
                  f"   原始 {np.mean(ra - rb):+.3f} [{rlo:+.3f},{rhi:+.3f}]")
        print()
    # 分块 bootstrap 的时点不独立（120 日窗、20 日间隔，高度重叠）⇒ 报"每个时点内部的差值均值"，
    # 看结论是否只靠个别时点撑起来（全正才可信）。
    for name in ("F_residRank", "J_blend"):
        d = np.array(res[name][25]["res"]) - np.array(res["A_corr120"][25]["res"])
        per = [round(float(d[blocks == t].mean()), 3) for t in sorted(set(blocks.tolist()))]
        print(f"{name} K=25 每时点残差差值：{per}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
