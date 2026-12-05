# -*- coding: utf-8 -*-
"""箱体突破买入因子：55 日均线多头 + 箱体突破 + 量能充沛（2026-12-05）。

owner 口径：
  1. 整个股票确定在多头状态，55 日均线走平上翘；
  2. 突破箱体，并且量能充沛；
  3. 买入；卖出规则本研究对比。

预注册（跑之前定的，不按结果改）：
  · 箱体：W=40 个交易日（截至 t-1），高度 3%~25%，上下沿各至少 2 次触及
    （high ≥ top×0.98 / low ≤ bottom×1.02）；
  · 突破：close[t] > top×1.003 且 ≤ top×1.05，当日涨幅 ≤7%，
    且过去 20 日没有收盘站上当前箱顶×1.003（同一箱体只取首次）；
  · 多头：close[t] > MA55[t] 且 MA55[t] ≥ MA55[t-5]×0.999（走平上翘）；
  · 量能：vol[t] ≥ 1.5 × MA20(vol)（主口径；另跑 1.2/2.0/3.0 分桶）；
  · 入场：次日开盘；跳空 >5% 视为追不到，剔除；
  · 卖出（同入场同样本对比）：
      S1/S2/S3 持有 5/10/20 日收盘（自入场日起算 h 根）；
      S4 MA10 跟踪（收盘跌破 MA10 → 次日开盘卖，最长 40 日）；
      S5 MA20 跟踪（最长 60 日）；
      S6 箱顶止损（收盘跌破箱顶 → 次日开盘卖，最长 40 日）；
      S7 ATR14×2 止损（盘中最低触发，跳空按开盘价，最长 40 日）；
      S8 +10% 止盈 或 MA10 跟踪（最长 40 日）；
      S9 Chandelier：持仓最高收盘 − 2.5×ATR14（最长 60 日）；
  · 基准：同一入场日的全市场等权「开盘→h 日收盘」收益（open-to-close，不用箱体样本均值）；
  · 成本：core.cost_model 股票往返 0.06908%；
  · 统计：n / 均值 / 中位 / 胜率 / t；固定持有臂另报同日在场超额。

数据：t_io/cache/daily_kline/*.json（约 5500 只 × 800 日，2023-08-16~2026-12-04），全离线。
局限：日线级；涨跌停/停牌不可成交未逐笔判；拆分/数据跳变按 |日收益|>35% 剔除。

运行：python scripts/experiment/box_breakout_55ma_volume_20261205.py [--all]
      默认抽 1500 只（确定性等距），--all 全市场。
"""
import argparse
import glob
import json
import os
import sys

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
COMP = os.path.join(ROOT, "t_io", "index_regime", "composite_temp.json")
OUT = os.path.join(ROOT, "t_io", "validation", "box_breakout_55ma", "result.json")

COST = 0.0006908
W = 40
BOX_MIN, BOX_MAX = 0.03, 0.25
BRK_MIN, BRK_MAX = 0.003, 0.05
DAY_CHG_MAX = 0.07
VOL_K = 1.5
GAP_MAX = 0.05
MA_N = 55


def rolling_mean(x, n):
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    cs = np.cumsum(np.insert(x, 0, 0.0))
    out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def rolling_max_prev(x, n):
    """[t-n, t) 的最大值（不含 t）。"""
    out = np.full(len(x), np.nan)
    if len(x) <= n:
        return out
    sw = np.lib.stride_tricks.sliding_window_view(x, n)
    out[n:] = sw[:len(x) - n].max(axis=1)
    return out


def rolling_min_prev(x, n):
    out = np.full(len(x), np.nan)
    if len(x) <= n:
        return out
    sw = np.lib.stride_tricks.sliding_window_view(x, n)
    out[n:] = sw[:len(x) - n].min(axis=1)
    return out


def atr14(h, l, c):
    n = len(c)
    tr = np.zeros(n)
    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    cs = np.cumsum(tr)
    out = np.full(n, np.nan)
    if n > 14:
        out[14:] = (cs[14:] - cs[:-14]) / 14.0
    return out


def arm_hold(e, px, c, n, h):
    j = e + h - 1
    if j >= n:
        return None
    return c[j] / px - 1.0


def arm_ma(e, px, c, ma, n, max_days):
    for j in range(e, min(n, e + max_days)):
        if np.isnan(ma[j]):
            continue
        if c[j] < ma[j]:
            k = j + 1
            return (c[k] if k < n else c[j]) / px - 1.0
    j = min(n - 1, e + max_days - 1)
    return c[j] / px - 1.0


def arm_boxstop(e, px, c, top, n, max_days):
    for j in range(e, min(n, e + max_days)):
        if c[j] < top:
            k = j + 1
            return (c[k] if k < n else c[j]) / px - 1.0
    j = min(n - 1, e + max_days - 1)
    return c[j] / px - 1.0


def arm_atr(e, px, o, l, c, a, n, mult, max_days):
    stop = px - mult * a
    for j in range(e, min(n, e + max_days)):
        if l[j] <= stop:
            return min(stop, o[j]) / px - 1.0
    j = min(n - 1, e + max_days - 1)
    return c[j] / px - 1.0


def arm_tp_ma(e, px, o, h, c, ma, n, tp, max_days):
    for j in range(e, min(n, e + max_days)):
        tx = px * (1 + tp)
        if h[j] >= tx:
            return (max(tx, o[j]) if o[j] > tx else tx) / px - 1.0
        if not np.isnan(ma[j]) and c[j] < ma[j]:
            k = j + 1
            return (c[k] if k < n else c[j]) / px - 1.0
    j = min(n - 1, e + max_days - 1)
    return c[j] / px - 1.0


def arm_chandelier(e, px, o, c, a, n, mult, max_days):
    peak = c[e]
    for j in range(e, min(n, e + max_days)):
        peak = max(peak, c[j])
        if c[j] < peak - mult * a:
            k = j + 1
            return (c[k] if k < n else c[j]) / px - 1.0
    j = min(n - 1, e + max_days - 1)
    return c[j] / px - 1.0


def summarize(xs):
    if not xs:
        return {"n": 0}
    a = np.array(xs, dtype=float)
    m = float(a.mean())
    sd = float(a.std(ddof=1)) if len(a) > 1 else 0.0
    return {"n": int(len(a)), "mean": m, "median": float(np.median(a)),
            "win": float((a > 0).mean()), "p10": float(np.percentile(a, 10)),
            "p90": float(np.percentile(a, 90)),
            "t": float(m / (sd / np.sqrt(len(a)))) if sd > 0 else None}


def main():
    global W, BOX_MIN, BOX_MAX, VOL_K, MA_N
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--json", default=OUT)
    ap.add_argument("--w", type=int, default=W, help="箱体窗口")
    ap.add_argument("--box-min", type=float, default=BOX_MIN)
    ap.add_argument("--box-max", type=float, default=BOX_MAX)
    ap.add_argument("--vol-k", type=float, default=VOL_K)
    ap.add_argument("--ma", type=int, default=MA_N)
    ap.add_argument("--strict-slope", action="store_true", help="MA55 严格上翘（>+0.1%）")
    ap.add_argument("--bull-long", action="store_true", help="多头加强：MA55 20日向上 且 close>MA20")
    args = ap.parse_args()
    W, BOX_MIN, BOX_MAX, VOL_K, MA_N = args.w, args.box_min, args.box_max, args.vol_k, args.ma

    files = sorted(glob.glob(os.path.join(DAILY, "*.json")))
    files = [f for f in files if os.path.basename(f)[0] not in ("4", "8")]
    if not args.all:
        files = [files[i] for i in np.linspace(0, len(files) - 1, 1500).astype(int)]

    cal = sorted(json.load(open(COMP, encoding="utf-8")))
    didx = {d: i for i, d in enumerate(cal)}
    nd = len(cal)
    bsum = {h: np.zeros(nd) for h in (5, 10, 20)}
    bcnt = {h: np.zeros(nd) for h in (5, 10, 20)}

    events = []
    n_loaded = 0

    for fp in files:
        try:
            rows = json.loads(open(fp, encoding="utf-8").read()).get("rows") or []
        except Exception:
            continue
        if len(rows) < 300:
            continue
        dates = [r["date"] for r in rows]
        o = np.array([r["open"] for r in rows], dtype=float)
        hi = np.array([r["high"] for r in rows], dtype=float)
        lo = np.array([r["low"] for r in rows], dtype=float)
        c = np.array([r["close"] for r in rows], dtype=float)
        v = np.array([r["volume"] for r in rows], dtype=float)
        n = len(c)
        if np.any(~np.isfinite(c)) or np.nanmax(c) <= 0:
            continue
        ret1 = np.diff(c) / c[:-1]
        if np.any(np.abs(ret1) > 0.35):
            continue
        n_loaded += 1

        ma55 = rolling_mean(c, MA_N)
        ma10 = rolling_mean(c, 10)
        ma20 = rolling_mean(c, 20)
        vma20 = rolling_mean(v, 20)
        a14 = atr14(hi, lo, c)
        btop = rolling_max_prev(hi, W)
        bbot = rolling_min_prev(lo, W)

        di = np.array([didx.get(d, -1) for d in dates], dtype=int)
        for hz in (5, 10, 20):
            m = n - hz + 1
            if m <= 0:
                continue
            r = c[hz - 1:] / o[:m] - 1.0
            ok = (di[:m] >= 0) & np.isfinite(r)
            if ok.any():
                idx = di[:m][ok]
                bsum[hz] += np.bincount(idx, weights=r[ok], minlength=nd)
                bcnt[hz] += np.bincount(idx, minlength=nd)

        with np.errstate(invalid="ignore", divide="ignore"):
            height = btop / bbot - 1.0
            brk = c / btop - 1.0
            day_chg = c / np.roll(c, 1) - 1.0
            volr = v / vma20
            slope5 = (ma55 - np.roll(ma55, 5)) / ma55

        valid = (np.isfinite(ma55) & np.isfinite(btop) & np.isfinite(bbot) & np.isfinite(volr)
                 & np.isfinite(height) & (vma20 > 0))
        base = (valid & (height >= BOX_MIN) & (height <= BOX_MAX)
                & (brk >= BRK_MIN) & (brk <= BRK_MAX) & (day_chg <= DAY_CHG_MAX))
        bull = (c > ma55) & (slope5 >= (0.001 if args.strict_slope else -0.001))
        if args.bull_long:
            bull = bull & (ma55 > np.roll(ma55, 20)) & (c > ma20)
        vol15 = volr >= VOL_K

        for kind, mask in (("full", base & bull & vol15),
                           ("no_vol", base & bull),
                           ("no_bull", base & vol15),
                           ("raw", base)):
            for t in np.where(mask)[0]:
                t = int(t)
                if t < W + 60 or t + 2 >= n:
                    continue
                top, bot = btop[t], bbot[t]
                if np.count_nonzero(hi[t - W:t] >= top * 0.98) < 2:
                    continue
                if np.count_nonzero(lo[t - W:t] <= bot * 1.02) < 2:
                    continue
                if np.any(c[t - 20:t] > top * (1 + BRK_MIN)):
                    continue
                e = t + 1
                px = o[e]
                if px <= 0 or (px / c[t] - 1.0) > GAP_MAX:
                    continue
                rec = {"code": os.path.basename(fp)[:-5], "t": t, "kind": kind,
                       "date": dates[e], "volr": float(volr[t]), "slope5": float(slope5[t])}
                if kind == "full":
                    for hz in (5, 10, 20):
                        rec["h%d" % hz] = arm_hold(e, px, c, n, hz)
                    rec["ma10"] = arm_ma(e, px, c, ma10, n, 40)
                    rec["ma20"] = arm_ma(e, px, c, ma20, n, 60)
                    rec["boxst"] = arm_boxstop(e, px, c, top, n, 40)
                    if np.isfinite(a14[t]):
                        rec["atr2"] = arm_atr(e, px, o, lo, c, a14[t], n, 2.0, 40)
                        rec["chand"] = arm_chandelier(e, px, o, c, a14[t], n, 2.5, 60)
                    rec["tp10ma"] = arm_tp_ma(e, px, o, hi, c, ma10, n, 0.10, 40)
                else:
                    for hz in (5, 10, 20):
                        rec["h%d" % hz] = arm_hold(e, px, c, n, hz)
                events.append(rec)

    def bench(d, hz):
        i = didx.get(d)
        if i is None or bcnt[hz][i] <= 0:
            return None
        return bsum[hz][i] / bcnt[hz][i]

    def arm_stats(kind, key, excess=False):
        xs, ex = [], []
        for ev in events:
            if ev["kind"] != kind or ev.get(key) is None:
                continue
            xs.append(ev[key] - COST)
            if excess:
                b = bench(ev["date"], int(key[1:]))
                if b is not None:
                    ex.append(ev[key] - b)
        s = summarize(xs)
        if excess:
            s["excess"] = summarize(ex)
        return s

    report = {"meta": {"files": len(files), "loaded": n_loaded, "events": len(events),
                       "cost": COST, "params": {"W": W, "box": [BOX_MIN, BOX_MAX],
                                                "brk": [BRK_MIN, BRK_MAX], "vol_k": VOL_K,
                                                "ma": MA_N, "gap_max": GAP_MAX}},
              "arms": {}, "ablation": {}, "by_year": {}, "by_vol": {}, "by_slope": {}}

    for kind in ("full", "no_vol", "no_bull", "raw"):
        report["ablation"][kind] = {"n": sum(1 for e in events if e["kind"] == kind)}
        for k in ("h5", "h10", "h20"):
            report["ablation"][kind][k] = arm_stats(kind, k, excess=True)

    for key in ("h5", "h10", "h20", "ma10", "ma20", "boxst", "atr2", "chand", "tp10ma"):
        report["arms"][key] = arm_stats("full", key, excess=key.startswith("h"))

    full = [e for e in events if e["kind"] == "full"]

    def group_stats(key, grouper, buckets):
        out = {}
        hz = int(key[1:]) if key.startswith("h") else None
        for b in buckets:
            xs, ex = [], []
            for e in full:
                if e.get(key) is None or grouper(e) != b:
                    continue
                xs.append(e[key] - COST)
                if hz:
                    bm = bench(e["date"], hz)
                    if bm is not None:
                        ex.append(e[key] - bm)
            s = summarize(xs)
            if hz:
                s["excess"] = summarize(ex)
            out[str(b)] = s
        return out

    report["by_year"] = group_stats("h10", lambda e: e["date"][:4], ["2024", "2025", "2026"])
    report["by_vol"] = group_stats("h10", lambda e: ("1.5-2" if e["volr"] < 2 else
                                                     "2-3" if e["volr"] < 3 else ">3"),
                                   ["1.5-2", "2-3", ">3"])
    report["by_slope"] = group_stats("h10", lambda e: ("0-1%" if e["slope5"] < 0.01 else
                                                       "1-3%" if e["slope5"] < 0.03 else ">3%"),
                                     ["0-1%", "1-3%", ">3%"])

    os.makedirs(os.path.dirname(args.json), exist_ok=True)
    json.dump(report, open(args.json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def show(name, s):
        if not s or not s.get("n"):
            print("%-18s n=0" % name)
            return
        ex = s.get("excess") or {}
        exs = ("  excess %+6.2f%% t=%5.2f" % (100 * ex["mean"], ex["t"])) if ex.get("n") else ""
        print("%-18s n=%5d mean %+6.2f%% med %+6.2f%% win %5.1f%% t=%5.2f p10 %+6.1f p90 %+6.1f%s" % (
            name, s["n"], 100 * s["mean"], 100 * s["median"], 100 * s["win"],
            s["t"] or 0, 100 * s["p10"], 100 * s["p90"], exs))

    print("files %d loaded %d events %d" % (len(files), n_loaded, len(events)))
    print("\n== 消融（同信号不同过滤，固定持有）==")
    for kind in ("full", "no_vol", "no_bull", "raw"):
        for k in ("h5", "h10", "h20"):
            show("%s %s" % (kind, k), report["ablation"][kind][k])
    print("\n== 卖出规则（full 信号，同入场）==")
    for k in ("h5", "h10", "h20", "ma10", "ma20", "boxst", "atr2", "chand", "tp10ma"):
        show(k, report["arms"][k])
    print("\n== 分组（full，持有10日）==")
    for g, title in (("by_year", "year"), ("by_vol", "vol"), ("by_slope", "MA55斜率")):
        for b, s in report[g].items():
            show("%s %s" % (title, b), s)
    print("\nwrote", args.json)


if __name__ == "__main__":
    main()
