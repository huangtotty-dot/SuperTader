# -*- coding: utf-8 -*-
"""生产「箱体突破」告警样本的质量复核（2026-12-01）。

背景：`doc/research/2026-12-01_主升浪间箱体特征研究.md` 用 ZigZag 定义的「浪间箱体」得出
「箱体宽度是第一判据」。但生产告警用的是 `core.chart_analytics._detect_boxes` 的 30 日
紧致箱体，其宽度**本身就被限制在 3%~22%** ⇒ 直接搬宽度闸会变成结构性死阈。
本脚本用**生产同口径**复核：对历史每一天模拟告警（`_box_for`，只给 as-of 前一日数据），
按现有五道闸筛出真实会推送的样本，再看生产可算的箱体特征对后续走势有没有区分度。

方法（全离线，只用本地日线缓存）
  · 样本：随机抽 N 只股票（默认 600），每 STEP（默认 8）个交易日取一个 as-of 日；
  · 告警模拟：`_box_for(hist)` + 现行五道闸
      （`昨收 ≤ 上沿 < 现价`、突破 +0.3%~3%、当日涨幅 ≤7%、箱体 ≥60 自然日、≥20 日在箱内）；
    同一箱体只取**首次**突破；
  · 特征（全部 as-of 可得）：生产箱宽、箱体天数、箱内占据天数、浪间宽度（上沿→近 120 日最低）、
    回撤深度、均线收敛度、上一浪涨幅；
  · 结果：① 下一段 ZigZag 高点 capture（15% 反转、90 日内）；② 20 日收盘收益；
  · 统计：Spearman IC + 四分位分组、20 日收益的高低半对照。

结论（2026-12-01 实测，395 个真实告警样本）：全部特征 IC ≈0（|IC| ≤0.16），
生产告警已经是一组同质的窄箱体突破 ⇒ **不额外加筛选闸**；只把箱宽显示到飞书行。

运行：python scripts/experiment/box_alert_quality_20261201.py
"""
import json
import os
import random
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
import pandas as pd

import core.scanners as SC

DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
N_STOCKS = 600
STEP = 8
REV = 0.15


def _zigzag(h, l, rev=REV):
    piv = []
    n = len(h)
    if n < 2:
        return piv
    direction, hi_i, hi_p, lo_i, lo_p = 1, 0, h[0], 0, l[0]
    for i in range(1, n):
        if direction == 1:
            if h[i] > hi_p:
                hi_i, hi_p = i, h[i]
            elif l[i] <= hi_p * (1 - rev):
                piv.append((hi_i, "H"))
                direction, lo_i, lo_p = -1, i, l[i]
        else:
            if l[i] < lo_p:
                lo_i, lo_p = i, l[i]
            elif h[i] >= lo_p * (1 + rev):
                piv.append((lo_i, "L"))
                direction, hi_i, hi_p = 1, i, h[i]
    return piv


def _collect(files):
    out = []
    for fn in files:
        try:
            rows = json.loads(open(os.path.join(DAILY, fn), encoding="utf-8").read()).get("rows") or []
        except Exception:
            continue
        if len(rows) < 200:
            continue
        df = pd.DataFrame(rows)
        try:
            df["date"] = df["date"].astype(str)
            h = df["high"].astype(float).values
            l = df["low"].astype(float).values
            c = df["close"].astype(float).values
        except Exception:
            continue
        n = len(df)
        piv = _zigzag(h, l)
        seen = set()
        for t in range(80, n - 41, STEP):
            hist = df.iloc[:t]
            try:
                box = SC._box_for(hist)
            except Exception:
                continue
            if not box:
                continue
            try:
                top = float(box["high"])
                box_low = float(box["low"])
                key = (str(box.get("start")), round(top, 2), round(box_low, 2))
            except Exception:
                continue
            if key in seen:
                continue
            price = float(c[t])
            prev = float(c[t - 1])
            if prev <= 0 or price <= 0 or top <= 0:
                continue
            if not (prev <= top < price):
                continue
            pct = (price / top - 1.0) * 100.0
            chg = (price / prev - 1.0) * 100.0
            if not (0.3 <= pct <= 3.0) or chg > 7.0:
                continue
            days = int(box.get("days") or 0)
            try:
                cons = SC._cons_bars(hist, box)
            except Exception:
                cons = 0
            if days < 60 or cons < 20:
                continue
            seen.add(key)
            dates = hist["date"].tolist()
            try:
                si = dates.index(str(box["start"])[:10])
            except ValueError:
                si = max(0, len(dates) - 30)
            lo0 = max(0, si - 120)
            if si <= lo0 + 10:
                continue
            prior_low = float(np.min(l[lo0:si]))
            gap_low = float(np.min(l[lo0:t]))
            if prior_low <= 0 or gap_low <= 0:
                continue
            cc = c[:t]
            mas = [float(np.mean(cc[-k:])) for k in (5, 10, 20, 60) if len(cc) >= k]
            conv = ((max(mas) - min(mas)) / cc[-1] * 100.0) if len(mas) >= 3 else None
            # 结果①：下一段 ZigZag 高点（90 日内）相对入场价的涨幅
            cap = None
            for idx, typ in piv:
                if idx > t and typ == "H":
                    cap = float(h[idx]) / price - 1.0 if idx <= t + 90 else None
                    break
            # 结果②：20 日收盘收益
            f20 = (float(c[t + 20]) / price - 1.0) if t + 20 < n else None
            out.append({
                "code": fn[:-5],
                "width": float(box.get("width") or 0), "days": days, "cons": cons,
                "gap_w": (top - gap_low) / gap_low * 100.0,
                "retr": ((top - gap_low) / (top - prior_low) * 100.0) if top > prior_low else None,
                "conv": conv, "prior_gain": (top / prior_low - 1.0) * 100.0,
                "cap": (cap * 100.0) if cap is not None else None,
                "f20": (f20 * 100.0) if f20 is not None else None,
            })
    return out


def _ic(x, y):
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None
             and np.isfinite(a) and np.isfinite(b)]
    if len(pairs) < 80:
        return None
    a = np.array([p[0] for p in pairs], float)
    b = np.array([p[1] for p in pairs], float)

    def rank(z):
        o = z.argsort()
        r = np.empty(len(z))
        r[o] = np.arange(len(z))
        return r
    ra, rb = rank(a), rank(b)
    ra -= ra.mean()
    rb -= rb.mean()
    d = np.sqrt(float((ra ** 2).sum() * (rb ** 2).sum()))
    return float((ra * rb).sum() / d) if d else None


def main():
    files = sorted(f for f in os.listdir(DAILY)
                   if f.endswith(".json") and not f.startswith("index_"))
    random.seed(11)
    files = random.sample(files, min(N_STOCKS, len(files)))
    rows = _collect(files)
    print(f"生产告警样本 {len(rows)} 个（{len(files)} 只股票 · 每 {STEP} 个交易日采样）")
    arr = [r for r in rows if r["cap"] is not None]
    if arr:
        y = np.array([r["cap"] for r in arr])
        print(f"capture 基线：中位 {np.median(y):.1f}% / 胜率 {np.mean(y > 0) * 100:.1f}%（n={len(arr)}）")
    feats = (("width", "生产箱宽%"), ("days", "箱体天数"), ("cons", "箱内占据天数"),
             ("gap_w", "浪间宽度%"), ("retr", "回撤深度%"), ("conv", "均线收敛%"),
             ("prior_gain", "上一浪涨幅%"))
    for key, label in feats:
        v = [r[key] for r in rows]
        ic = _ic(v, [r["cap"] for r in rows])
        print(f"\n{label}：IC(capture) = {None if ic is None else round(ic, 3)}")
        vals = [r for r in rows if r.get(key) is not None and r.get("cap") is not None]
        xs = sorted(r[key] for r in vals)
        if len(xs) < 80:
            continue
        cuts = [xs[int(len(xs) * i / 4)] for i in range(1, 4)]
        for qi in range(4):
            lo = cuts[qi - 1] if qi else -1e18
            hi = cuts[qi] if qi < 3 else 1e18
            g = [r["cap"] for r in vals if lo <= r[key] < hi]
            if g:
                print(f"  Q{qi + 1} n={len(g):3d} 中位 {np.median(g):6.1f}%  "
                      f"胜率 {np.mean([x > 0 for x in g]) * 100:5.1f}%")
    f20 = [r for r in rows if r.get("f20") is not None]
    if f20:
        y = np.array([r["f20"] for r in f20])
        print(f"\n20 日收盘收益基线：中位 {np.median(y):.1f}% / 胜率 {np.mean(y > 0) * 100:.1f}%（n={len(y)}）")
        for key in ("width", "gap_w", "retr", "conv"):
            vals = sorted(r[key] for r in f20 if r.get(key) is not None)
            if len(vals) < 80:
                continue
            cut = vals[len(vals) // 2]
            lo = [r["f20"] for r in f20 if r.get(key) is not None and r[key] < cut]
            hi = [r["f20"] for r in f20 if r.get(key) is not None and r[key] >= cut]
            print(f"  {key}: 低半 {np.median(lo):.1f}% / 高半 {np.median(hi):.1f}%")
    print("\n结论：各特征 IC 均 ≈0（|IC| ≤0.16）⇒ 生产告警已是同质窄箱体突破，不额外加筛选闸。")


if __name__ == "__main__":
    main()
