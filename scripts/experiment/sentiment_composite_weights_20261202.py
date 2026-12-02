# -*- coding: utf-8 -*-
"""综合情绪温度的三分项权重研究（2026-12-02 owner）。

问题：「每日上涨家数 / 涨停跌停家数 / 量能」三者合成综合情绪温度时，比例怎么定？
同时把「量能」接进现有综合温度（当前是 0.5×涨跌停温度 + 0.5×上涨家数占比）。

方法（全离线）：
  · 数据：`gui.load_market_sentiment(1200)`（2023-07-26 ~ 至今，812 行，涨跌停 + 涨跌家数）
    + 本地指数日线成交额（`index_sh000001.amount + index_sz399001.amount` = 两市总成交额）。
  · 三个分项（均归一到 0~100 的"热"方向）：
      ① T_limit  = 现成的 `sent_ma`（触板分位 0.5 + 封板质量 0.3 + 跌停反向 0.2，5 日均值）
      ② T_breadth= 上涨占比（up/(up+dn)）的 5 日均值
      ③ T_volume = 两市成交额 5 日均值的 **60 日滚动分位**（今天量能在近 60 日里的位置）
  · 定权：
      A. **PCA 第一主成分**载荷（标准化后）→ 归一化成权重 —— "共识温度"：三者共同波动的方向；
      B. 时间对半（前/后半段）稳定性复核；
      C. 作为对照，报告各分项/合成与上证未来 5/20 日收益的 rank IC
         （此前判词：情绪指标 H=20 偏反指、H=5 无信号 ⇒ 权重不按预测力定，只做温度计）。
  · 输出：建议权重（四舍五入到 0.05）+ 与几种候选权重的相关。

运行：python scripts/experiment/sentiment_composite_weights_20261202.py
"""
import json
import math
import os
import sys
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np

DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")


def _load_rows():
    import gui
    return (gui.Api().load_market_sentiment(1200) or {}).get("series") or []


def _amounts(name):
    fp = os.path.join(DAILY, name)
    try:
        rows = json.loads(open(fp, encoding="utf-8").read()).get("rows") or []
    except Exception:
        return {}, {}
    amt, cls = {}, {}
    for r in rows:
        d = str(r.get("date"))[:10]
        try:
            amt[d] = float(r.get("amount") or 0)
            cls[d] = float(r.get("close") or 0)
        except (TypeError, ValueError):
            continue
    return amt, cls


def _tdx_amounts():
    """TDX 日线 parquet 的 999999/399001 成交额 → {date: 元}（补 2021-08 起的老历史）。

    与指数缓存重叠段数值完全一致（实测 2026-10-20/23：7000/8987 亿、7561/10576 亿），
    只用来把研究样本的量能序列往前延伸。
    """
    try:
        import pandas as pd
        fp = os.path.join(ROOT, "t_io", "tdx", "tdx_daily.parquet")
        df = pd.read_parquet(fp, columns=["code", "date", "amount"],
                             filters=[("code", "in", ["999999", "399001"])])
        out = {}
        for date, amt in zip(df["date"].astype(str), df["amount"]):
            d = str(date)[:10]
            try:
                a = float(amt or 0)
            except (TypeError, ValueError):
                continue
            if len(d) == 10 and a > 0:
                out[d] = out.get(d, 0.0) + a
        return out
    except Exception:
        return {}


def _pct_rank(vals, win=60):
    """滚动分位（含当日，窗口 win；至少 30 个有效值才出数），返回 0~100。"""
    out = []
    for i in range(len(vals)):
        seg = [v for v in vals[max(0, i - win + 1):i + 1] if v is not None]
        cur = vals[i]
        if cur is None or len(seg) < 30:
            out.append(None)
        else:
            out.append(100.0 * sum(1 for v in seg if v <= cur) / len(seg))
    return out


def _ma(vals, n):
    out = []
    for i in range(len(vals)):
        seg = [v for v in vals[max(0, i - n + 1):i + 1] if v is not None]
        out.append(sum(seg) / len(seg) if len(seg) >= max(2, n - 2) else None)
    return out


def _pca_weights(mat):
    """标准化后第一主成分载荷（sign 统一为正）→ 权重。"""
    m = np.asarray(mat, dtype=float)
    sd = m.std(axis=0)
    if np.any(sd == 0):
        return None
    z = (m - m.mean(axis=0)) / sd
    cov = np.cov(z, rowvar=False)
    w, v = np.linalg.eigh(cov)
    pc = v[:, int(np.argmax(w))]
    if (pc < 0).sum() > len(pc) / 2:
        pc = -pc
    s = float(pc.sum())
    return [float(x / s) for x in pc]


def _ic(x, y):
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None and np.isfinite(b)]
    if len(pairs) < 80:
        return None
    a = np.array([p[0] for p in pairs], float)
    b = np.array([p[1] for p in pairs], float)

    def rk(z):
        o = z.argsort()
        r = np.empty(len(z))
        r[o] = np.arange(len(z))
        return r
    ra, rb = rk(a), rk(b)
    ra -= ra.mean()
    rb -= rb.mean()
    d = math.sqrt(float((ra ** 2).sum() * (rb ** 2).sum()))
    return float((ra * rb).sum() / d) if d else None


def main():
    rows = _load_rows()
    print(f"情绪行 {len(rows)}（{rows[0]['date']} ~ {rows[-1]['date']}）" if rows else "无数据")
    a_sh, close_sh = _amounts("index_sh000001.json")
    a_sz, _ = _amounts("index_sz399001.json")
    dates = [str(r.get("date"))[:10] for r in rows]
    turnover_map = _tdx_amounts()
    for d in dates:
        if a_sh.get(d) and a_sz.get(d):
            turnover_map[d] = a_sh[d] + a_sz[d]       # 指数缓存覆盖（同值，更新到今日）
    turnover = [turnover_map.get(d) for d in dates]
    ratio = []
    for r in rows:
        u, n = r.get("up"), r.get("dn")
        ratio.append(100.0 * u / (u + n) if (u is not None and n is not None and (u + n) > 0) else None)
    t_limit = [r.get("sent_ma") for r in rows]
    t_breadth = _ma(ratio, 5)
    amt5 = _ma(turnover, 5)
    t_volume = _pct_rank(amt5, 60)

    # 完整样本
    idx = [i for i in range(len(rows))
           if None not in (t_limit[i], t_breadth[i], t_volume[i])]
    print(f"三分项齐全样本 {len(idx)} 天（{dates[idx[0]]} ~ {dates[idx[-1]]}）")
    C = [[t_limit[i], t_breadth[i], t_volume[i]] for i in idx]
    names = ["涨跌停温度", "上涨家数占比", "量能温度"]
    arr = np.array(C, float)
    print("\n均值/标准差：")
    for j, nm in enumerate(names):
        print(f"  {nm}: mean {arr[:, j].mean():.1f}  sd {arr[:, j].std():.1f}")
    print("\n相关系数矩阵：")
    corr = np.corrcoef(arr, rowvar=False)
    for j, nm in enumerate(names):
        print(f"  {nm}: " + "  ".join(f"{corr[j][k]:+.3f}" for k in range(3)))

    w_all = _pca_weights(C)
    print("\nPCA 第一主成分权重（全样本）：" + "  ".join(
        f"{nm} {w:.3f}" for nm, w in zip(names, w_all)))
    half = len(C) // 2
    w1 = _pca_weights(C[:half])
    w2 = _pca_weights(C[half:])
    print(f"前半段（{dates[idx[0]]}~{dates[idx[half-1]]}）: " + "  ".join(f"{x:.3f}" for x in w1))
    print(f"后半段（{dates[idx[half]]}~{dates[idx[-1]]}）: " + "  ".join(f"{x:.3f}" for x in w2))

    def blend(weights):
        return [sum(w * c[j] for j, w in enumerate(weights)) for c in C]

    # 候选权重（与建议值的相关）
    cands = {
        "PCA(全样本)": w_all,
        "等权 1/3": [1 / 3, 1 / 3, 1 / 3],
        "0.5/0.3/0.2（原温度配比思路）": [0.5, 0.3, 0.2],
        "0.4/0.4/0.2": [0.4, 0.4, 0.2],
        "0.4/0.3/0.3": [0.4, 0.3, 0.3],
    }
    base = blend(w_all)
    print("\n候选权重与 PCA 合成值相关：")
    for k, w in cands.items():
        b = blend(w)
        r = np.corrcoef(base, b)[0, 1]
        print(f"  {k}: {r:.4f}")

    # 预测力对照（不用于定权）
    fwd5, fwd20 = [None] * len(rows), [None] * len(rows)
    cls = [close_sh.get(d) for d in dates]
    for i in range(len(rows)):
        for h, out in ((5, fwd5), (20, fwd20)):
            if i + h < len(rows) and cls[i] and cls[i + h]:
                out[i] = (cls[i + h] / cls[i] - 1) * 100
    series = {
        "涨跌停温度": t_limit, "上涨家数占比": t_breadth, "量能温度": t_volume,
    }
    comp_map = {i: v for i, v in zip(idx, base)}
    series["PCA 合成"] = [comp_map.get(i) for i in range(len(rows))]
    print("\n与上证未来收益的 rank IC（对照；只说明它不是信号）：")
    for nm, sv in series.items():
        print(f"  {nm}: fwd5 {_ic(sv, fwd5)}  fwd20 {_ic(sv, fwd20)}")

    # 建议权重：PCA → 整数百分比，且**合计恰为 100%**（最大余数法，避免整体抬高 1%）
    raw = [w * 100.0 for w in w_all]
    base = [int(x) for x in raw]
    for i in sorted(range(len(raw)), key=lambda k: -(raw[k] - base[k]))[:100 - sum(base)]:
        base[i] += 1
    print("\n建议权重（PCA → 整数百分比，合计 100%）：" + "  ".join(
        f"{nm} {p}%" for nm, p in zip(names, base)))
    print("  → 综合温度 = %.2f×涨跌停温度 + %.2f×上涨家数占比 + %.2f×量能温度"
          % tuple(p / 100.0 for p in base))


if __name__ == "__main__":
    main()
