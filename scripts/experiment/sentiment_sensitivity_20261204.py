# -*- coding: utf-8 -*-
"""市场情绪温度「灵敏度」研究（2026-12-04 owner）。

现状：综合温度 = 0.37×涨跌停(sent_ma) + 0.33×上涨家数(5日均) + 0.30×量能(5d/20d)。
三个分项都做了 5 日均值 ⇒ owner 感觉「过度平滑、反应慢」。

本脚本比较不同平滑强度（5日/3日/2日/原始/半衰混合）：
  · 灵敏度：温度日变化的平均幅度、与**当日**指数涨跌的相关、变化对指数的领先/滞后；
  · 稳定性：40/60 分区切换次数、切换后 3 日内反向的 whipsaw 比例；
  · 对照：未来 5/20 日 rank IC（只作参考，不用来定权）。

运行：python scripts/experiment/sentiment_sensitivity_20261204.py
"""
import json
import math
import os
import sys
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np

W = (0.37, 0.33, 0.30)


def _ma(vals, n):
    out = []
    for i in range(len(vals)):
        seg = [v for v in vals[max(0, i - n + 1):i + 1] if v is not None]
        out.append(sum(seg) / len(seg) if len(seg) >= max(2, n - 1) else None)
    return out


def _ewma(vals, alpha=0.5):
    out = []
    prev = None
    for v in vals:
        if v is None:
            out.append(prev)
        else:
            prev = v if prev is None else alpha * v + (1 - alpha) * prev
            out.append(prev)
    return out


def _ic(x, y):
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None and np.isfinite(b)]
    if len(pairs) < 100:
        return None
    a = np.array([p[0] for p in pairs], float)
    b = np.array([p[1] for p in pairs], float)

    def rk(z):
        o = z.argsort()
        r = np.empty(len(z))
        r[o] = np.arange(len(z))
        return r
    ra, rb = rk(a), rk(b)
    ra -= ra.mean(); rb -= rb.mean()
    d = math.sqrt(float((ra ** 2).sum() * (rb ** 2).sum()))
    return float((ra * rb).sum() / d) if d else None


def _corr(x, y):
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None]
    if len(pairs) < 50:
        return None
    a = np.array([p[0] for p in pairs]); b = np.array([p[1] for p in pairs])
    if a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def _zone(v):
    return "weak" if v < 40 else ("strong" if v >= 60 else "mid")


def _stats(name, vals, idx_ret, fwd5, fwd20):
    diff = [abs(vals[i] - vals[i - 1]) for i in range(1, len(vals))
            if vals[i] is not None and vals[i - 1] is not None]
    # 同日相关：温度 vs 当日指数涨跌
    same = _corr(vals, idx_ret)
    # 变化量 vs 指数收益的滞后相关（正 lag = 温度滞后于指数）
    best = (None, None)
    for lag in range(-3, 4):
        xs, ys = [], []
        for i in range(len(vals)):
            j = i + lag
            if 0 <= j < len(vals) and vals[i] is not None and vals[i - 1] is not None:
                xs.append(vals[i] - vals[i - 1]); ys.append(idx_ret[j])
        cc = _corr(xs, ys)
        if cc is not None and (best[0] is None or abs(cc) > abs(best[0])):
            best = (cc, lag)
    # 分区切换与 whipsaw
    trans = []
    last = None
    for i, v in enumerate(vals):
        if v is None:
            continue
        z = _zone(v)
        if last is not None and z != last:
            trans.append(i)
        last = z
    whip = 0
    for a, b in zip(trans, trans[1:]):
        if b - a <= 3:
            whip += 1
    years = len(vals) / 244
    print(f"{name:16} mean={np.mean([v for v in vals if v is not None]):5.1f} "
          f"|Δ|={np.mean(diff):5.2f} 同日r={same:+.3f} "
          f"滞后峰 r={best[0]:+.3f}@{best[1]} "
          f"切换/年={len(trans)/years:5.1f} whipsaw={whip} "
          f"IC5={_ic(vals, fwd5)} IC20={_ic(vals, fwd20)}")


def main():
    import gui
    rows = (gui.Api().load_market_sentiment(1200) or {}).get("series") or []
    # 只保留有涨跌家数的日期
    rows = [r for r in rows if r.get("up") is not None and r.get("dn") is not None]
    dates = [str(r["date"])[:10] for r in rows]
    c1_raw = [r.get("sent") for r in rows]
    c2_raw = [100.0 * r["up"] / (r["up"] + r["dn"]) if (r["up"] + r["dn"]) else None for r in rows]
    c3 = [r.get("vol_temp") for r in rows]

    # 指数日收益/前向
    try:
        idx = json.loads(open(os.path.join(ROOT, "t_io", "cache", "daily_kline",
                                           "index_sh000001.json"), encoding="utf-8").read())["rows"]
        close = {str(x["date"])[:10]: float(x.get("close") or 0) for x in idx}
    except Exception:
        close = {}
    cls = [close.get(d) for d in dates]
    idx_ret = [None] + [((cls[i] / cls[i - 1] - 1) * 100 if cls[i] and cls[i - 1] else None)
                        for i in range(1, len(cls))]
    fwd5 = [None] * len(rows); fwd20 = [None] * len(rows)
    for i in range(len(rows)):
        for h, out in ((5, fwd5), (20, fwd20)):
            if i + h < len(rows) and cls[i] and cls[i + h]:
                out[i] = (cls[i + h] / cls[i] - 1) * 100

    variants = {}
    for n in (5, 3, 2):
        a, b = _ma(c1_raw, n), _ma(c2_raw, n)
        variants[f"{n}日均"] = [None if None in (a[i], b[i], c3[i]) else
                                W[0] * a[i] + W[1] * b[i] + W[2] * c3[i]
                                for i in range(len(rows))]
    variants["原始(1日)"] = [None if None in (c1_raw[i], c2_raw[i], c3[i]) else
                          W[0] * c1_raw[i] + W[1] * c2_raw[i] + W[2] * c3[i]
                          for i in range(len(rows))]
    a5, b5 = _ma(c1_raw, 5), _ma(c2_raw, 5)
    Bl = [None if None in (a5[i], b5[i], c1_raw[i], c2_raw[i], c3[i]) else
          0.5 * (W[0] * a5[i] + W[1] * b5[i] + W[2] * c3[i])
          + 0.5 * (W[0] * c1_raw[i] + W[1] * c2_raw[i] + W[2] * c3[i])
          for i in range(len(rows))]
    variants["5日+原始各半"] = Bl
    a2, b2 = _ma(c1_raw, 2), _ma(c2_raw, 2)
    variants["2日+原始各半"] = [None if None in (a2[i], b2[i], c1_raw[i], c2_raw[i], c3[i]) else
                              0.5 * (W[0] * a2[i] + W[1] * b2[i] + W[2] * c3[i])
                              + 0.5 * (W[0] * c1_raw[i] + W[1] * c2_raw[i] + W[2] * c3[i])
                              for i in range(len(rows))]
    variants["EWMA(0.5)"] = (lambda a, b: [
        None if None in (a[i], b[i], c3[i]) else W[0] * a[i] + W[1] * b[i] + W[2] * c3[i]
        for i in range(len(rows))])(_ewma(c1_raw, 0.5), _ewma(c2_raw, 0.5))

    print(f"样本 {len(rows)} 天（{dates[0]} ~ {dates[-1]}）")
    for k, v in variants.items():
        _stats(k, v, idx_ret, fwd5, fwd20)


if __name__ == "__main__":
    main()
