# -*- coding: utf-8 -*-
"""箱体定义对比实验：现行 30 日紧致箱（3~22%） vs 放宽上限 vs 浪间区间箱（2026-12-01）。

问题：`doc/research/2026-12-01_主升浪间箱体特征研究.md` 的宽度/回撤结论建立在
**ZigZag 浪间箱体**上，而生产 `_detect_boxes` 是 30 日窗口且宽度限死 3~22%。
本实验在同一批股票、同一套「刚突破」入场条件下比较三种**箱体定义**的推送质量：

  A. 现行生产定义（30 日窗口，宽度 3~22%，现成的 `core.scanners._box_for`）；
  B. 放宽宽度上限（同一算法，宽度 3~30% / 3~40%）；
  C. **浪间区间箱**：ZigZag 15% 反转、上一段主升浪 ≥30%，取「浪高点 → 下一浪低点」为箱体；
     突破条件 = 首次「昨收 ≤ 浪高点 < 现价」且突破 +0.3%~3%、当日涨幅 ≤7%；
     箱体持续 ≥40 个交易日。

统一入场口径（与生产告警一致）：
  · 同一箱体只取**首次**突破；价格用当日收盘（生产用实时价）；
  · 结果变量：①下一段 ZigZag 高点 capture（90 日内）；②20 日收盘收益；
  · 统计：样本数、capture 中位/胜率、20 日收益中位/胜率；B/C 再按宽度分组看能否改善。

运行：python scripts/experiment/box_definition_compare_20261201.py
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
N_STOCKS = 400
STEP = 8
REV = 0.15
WIN = 30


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


def _detect_param(daily, wmin=3.0, wmax=22.0, win=WIN):
    """`core.chart_analytics._detect_boxes` 的参数化副本（仅宽度区间可变）。

    ⚠️ 只为实验对比；与生产实现的差异仅为 `wmin/wmax` 参数。用 (3,22) 跑时应与生产一致。
    """
    d = daily
    if len(d) < 30:
        return []
    recent = d.tail(150).reset_index(drop=True)
    closes = recent["close"].values.astype(float)
    highs = recent["high"].values.astype(float)
    lows = recent["low"].values.astype(float)
    dates = recent["date"].values
    n = len(recent)
    last_close = float(closes[-1])
    last_date = dates[-1]
    from numpy.lib.stride_tricks import sliding_window_view
    wh = sliding_window_view(highs, win)
    wl = sliding_window_view(lows, win)
    wc = sliding_window_view(closes, win)
    ups = np.percentile(wh, 88, axis=1)
    dns = np.percentile(wl, 12, axis=1)
    xc = np.arange(win) - (win - 1) / 2.0
    denom = float(np.sum(xc * xc))
    slopes = (wc @ xc) / denom
    means = wc.mean(axis=1)
    rel_slopes = np.abs(slopes) / np.where(means == 0, 1e-9, means)
    up_touches = np.sum(wh >= (ups * 0.995)[:, None], axis=1)
    dn_touches = np.sum(wl <= (dns * 1.005)[:, None], axis=1)
    widths = (ups - dns) / np.where(means == 0, 1e-9, means) * 100
    boxes = {}
    for start in range(0, n - win + 1, 3):
        up = float(ups[start]); dn = float(dns[start])
        rel_slope = float(rel_slopes[start])
        up_touch = int(up_touches[start]); dn_touch = int(dn_touches[start])
        width_pct = float(widths[start])
        if rel_slope < 0.003 and wmin <= width_pct <= wmax and up_touch >= 2 and dn_touch >= 2:
            key = (round(up, 3), round(dn, 3))
            touch_quality = (up_touch + dn_touch) * 2.0
            flatness = max(0.0, (0.003 - rel_slope) / 0.003) * 2.0
            if 5 <= width_pct <= 15:
                wscore = 1.5
            elif 3 <= width_pct < 5 or 15 < width_pct <= 22:
                wscore = 0.5
            else:
                wscore = 0.0
            conf = touch_quality + flatness + wscore
            if key not in boxes or conf > boxes[key]["conf"]:
                s = dates[start].strftime("%Y-%m-%d") if hasattr(dates[start], "strftime") else str(dates[start])[:10]
                e = dates[start + win - 1]
                e = e.strftime("%Y-%m-%d") if hasattr(e, "strftime") else str(e)[:10]
                boxes[key] = {"start": s, "end": e, "low": round(dn, 3), "high": round(up, 3),
                              "touches": (up_touch, dn_touch), "width": round(width_pct, 1),
                              "conf": round(conf, 1), "rel": 0}
    result = []
    for b in boxes.values():
        try:
            days_since = int((pd.Timestamp(last_date) - pd.Timestamp(b["end"])).days)
        except Exception:
            days_since = 999
        w = b["width"]
        if w < 5:
            recently = days_since <= 5 and (last_close - b["high"]) / b["high"] < 0.10 if b["high"] else False
        elif w < 15:
            recently = days_since <= 10 and (last_close - b["high"]) / b["high"] < 0.12 if b["high"] else False
        else:
            recently = days_since <= 15 and (last_close - b["high"]) / b["high"] < 0.15 if b["high"] else False
        if b["low"] <= last_close <= b["high"]:
            b["rel"] = 0
        elif last_close > b["high"] and recently:
            b["rel"] = 1
        elif last_close > b["high"]:
            b["rel"] = -1
        else:
            b["rel"] = -2
        result.append(b)

    def overlap(a, b):
        po = min(a["high"], b["high"]) - max(a["low"], b["low"])
        span = min(a["high"] - a["low"], b["high"] - b["low"])
        pct = po / max(span, 1e-9) if span > 0 else 0
        try:
            od = (min(pd.Timestamp(a["end"]), pd.Timestamp(b["end"]))
                  - max(pd.Timestamp(a["start"]), pd.Timestamp(b["start"]))).days
            t_ov = od >= 5
        except Exception:
            t_ov = a["end"] > b["start"] and b["end"] > a["start"]
        return pct > 0.8 and t_ov

    merged = []
    for b in result:
        hit = next((m for m in merged if overlap(m, b)), None)
        if hit:
            hit["low"] = min(hit["low"], b["low"])
            hit["high"] = max(hit["high"], b["high"])
            hit["start"] = min(hit["start"], b["start"])
            hit["end"] = max(hit["end"], b["end"])
            hit["conf"] = round(hit["conf"] + b["conf"], 1)
        else:
            merged.append(dict(b))
    now_dt = pd.Timestamp(last_date)
    out = []
    for b in merged:
        b["days"] = int((pd.Timestamp(b["end"]) - pd.Timestamp(b["start"])).days)
        b["days_since_end"] = int((now_dt - pd.Timestamp(b["end"])).days)
        if b["days_since_end"] > 45:
            continue
        if b["low"] <= last_close <= b["high"]:
            b["rel"] = 0
        elif last_close > b["high"]:
            b["rel"] = -1
        else:
            b["rel"] = -2
        out.append(b)
    out.sort(key=lambda x: (0 if x["rel"] == 0 else 1 if x["rel"] == -1 else 2, -x["conf"]))
    return out


def _box_param(hist, wmin, wmax):
    try:
        for b in _detect_param(hist, wmin, wmax):
            if b.get("rel") == 0 and b.get("high"):
                return b
    except Exception:
        return None
    return None


def _entry(prev, price, top):
    if prev <= 0 or price <= 0 or top <= 0:
        return None
    if not (prev <= top < price):
        return None
    pct = (price / top - 1.0) * 100.0
    chg = (price / prev - 1.0) * 100.0
    if not (0.3 <= pct <= 3.0) or chg > 7.0:
        return None
    return pct, chg


def _outcomes(piv, h, c, t, n, price):
    cap = None
    for idx, typ in piv:
        if idx > t and typ == "H":
            cap = float(h[idx]) / price - 1.0 if idx <= t + 90 else None
            break
    f20 = (float(c[t + 20]) / price - 1.0) if t + 20 < n else None
    return (cap * 100.0 if cap is not None else None,
            f20 * 100.0 if f20 is not None else None)


def _sim_flat(df, h, l, c, piv, wmin, wmax, need_days=True):
    """现行/放宽生产定义：30 日紧致箱 + 五道闸模拟。"""
    out = []
    n = len(df)
    seen = set()
    for t in range(80, n - 41, STEP):
        hist = df.iloc[:t]
        box = _box_param(hist, wmin, wmax)
        if not box:
            continue
        top = float(box["high"])
        key = (str(box.get("start")), round(top, 2), round(float(box["low"]), 2))
        if key in seen:
            continue
        e = _entry(float(c[t - 1]), float(c[t]), top)
        if not e:
            continue
        days = int(box.get("days") or 0)
        try:
            cons = SC._cons_bars(hist, box)
        except Exception:
            cons = 0
        if need_days and (days < 60 or cons < 20):
            continue
        seen.add(key)
        cap, f20 = _outcomes(piv, h, c, t, n, float(c[t]))
        out.append({"width": float(box.get("width") or 0), "days": days,
                    "cap": cap, "f20": f20})
    return out


def _sim_wave(df, h, l, c, piv, min_wave=0.30, min_box_days=40):
    """浪间区间箱：主升浪高点 → 下一浪低点；突破条件同生产入场口径。"""
    out = []
    n = len(df)
    for k in range(len(piv) - 3):
        (i0, t0), (i1, t1), (i2, t2) = piv[k], piv[k + 1], piv[k + 2]
        if not (t0 == "L" and t1 == "H" and t2 == "L"):
            continue
        if float(l[i0]) <= 0 or float(h[i1]) / float(l[i0]) - 1.0 < min_wave:
            continue
        box_days = i2 - i1
        if box_days < min_box_days:
            continue
        top = float(h[i1])
        cap_low = float(min(l[i1:i2 + 1]))
        width = (top - cap_low) / cap_low * 100.0 if cap_low > 0 else None
        # 从浪低确认之后开始找首次突破（限 120 个交易日内，别把几年后的突破算进来）
        entered = None
        for t in range(i2 + 1, min(n - 1, i2 + 121)):
            e = _entry(float(c[t - 1]), float(c[t]), top)
            if e:
                entered = t
                break
        if entered is None:
            continue
        cap, f20 = _outcomes(piv, h, c, entered, n, float(c[entered]))
        out.append({"width": width, "days": box_days, "cap": cap, "f20": f20})
    return out


def _stats(rows, tag):
    cap = [r["cap"] for r in rows if r.get("cap") is not None]
    f20 = [r["f20"] for r in rows if r.get("f20") is not None]
    if not cap:
        print(f"{tag}: 无样本")
        return
    print(f"{tag}: n={len(cap):4d} capture 中位 {np.median(cap):6.1f}% "
          f"胜率 {np.mean([x > 0 for x in cap]) * 100:5.1f}% | "
          f"20日收益 中位 {np.median(f20):5.1f}% 胜率 {np.mean([x > 0 for x in f20]) * 100:5.1f}%")


def main():
    files = sorted(f for f in os.listdir(DAILY)
                   if f.endswith(".json") and not f.startswith("index_"))
    random.seed(11)
    files = random.sample(files, min(N_STOCKS, len(files)))
    flat22, flat30, flat40, wave, wave_narrow = [], [], [], [], []
    n_used = 0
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
        n_used += 1
        piv = _zigzag(h, l)
        flat22.extend(_sim_flat(df, h, l, c, piv, 3.0, 22.0))
        flat30.extend(_sim_flat(df, h, l, c, piv, 3.0, 30.0))
        flat40.extend(_sim_flat(df, h, l, c, piv, 3.0, 40.0))
        w = _sim_wave(df, h, l, c, piv)
        wave.extend(w)
        wave_narrow.extend([r for r in w if r.get("width") is not None and r["width"] <= 25.0])
    print(f"样本股 {n_used} 只 · 每 {STEP} 个交易日采样 · 同一箱体只记首次突破\n")
    _stats(flat22, "A 现行 30日箱 宽3~22%     ")
    _stats(flat30, "B1 放宽宽3~30%             ")
    _stats(flat40, "B2 放宽宽3~40%             ")
    _stats(wave, "C 浪间箱（≥40交易日）       ")
    _stats(wave_narrow, "C-narrow 浪间箱 宽≤25%      ")
    print("\nA 与生产 `_box_for` 等价性：", end="")
    # 抽 100 只、每 20 个交易日对拍参数化副本与生产实现（rel==0 的 high/low）
    same = tot = 0
    for fn in files[:100]:
        try:
            rows = json.loads(open(os.path.join(DAILY, fn), encoding="utf-8").read()).get("rows") or []
        except Exception:
            continue
        if len(rows) < 200:
            continue
        df = pd.DataFrame(rows); df["date"] = df["date"].astype(str)
        for t in range(80, len(df) - 1, 20):
            hist = df.iloc[:t]
            try:
                a = SC._box_for(hist)
            except Exception:
                a = None
            b = _box_param(hist, 3.0, 22.0)
            if a is None and b is None:
                same += 1; tot += 1
            elif a and b:
                tot += 1
                if abs(float(a["high"]) - float(b["high"])) < 1e-6 and abs(float(a["low"]) - float(b["low"])) < 1e-6:
                    same += 1
    print(f"{same}/{tot} 个 as-of 点 high/low 完全一致" if tot else "无样本")


if __name__ == "__main__":
    main()
