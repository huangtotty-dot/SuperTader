# -*- coding: utf-8 -*-
"""热门板块内部细化：超跌 × 涨停家数(高) × 涨停家数加速 → 前向收益（2026-12-08 owner）。

上一轮结论：OSC 的「超跌」信号强（t≈32），且放「热门板块」比「冷门板块」更强（超跌跳空
t=18 vs 6.45）。owner 要往「热门板块内部」再挖一层：不是笼统的冷/热，而是
「涨停家数还**在加速**」的热门板块里的超跌票。

信号（个股日线现算，800 天）：
  · 超跌 = 昨收 < MA20（个股）
  · 涨停 = 收盘触及涨停价（round(昨收×(1+ratio),2)）
  · 板块涨停家数 = 板块成分当日涨停数（概念板块）
  · 加速 = 今日涨停家数 > 昨日涨停家数（Δ>0，资金还在进场）
  · 热门 = 涨停家数排名前一半

交叉：超跌 × (热门·加速 / 热门·减速 / 冷门)。

用法：python -I scripts/experiment/osc_hot_board_accel_20261208.py
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "stock_hunter"))

import numpy as np  # noqa: E402

CACHE = os.path.join(ROOT, "t_io", "cache", "daily_kline")
HS = (1, 3, 5)
OHLCV_CACHE = os.path.join(ROOT, "t_io", "validation", "d12_replay", "stock_ohlcv.json")


def trading_days():
    rows = json.loads(open(os.path.join(CACHE, "index_sh000001.json"), encoding="utf-8")
                      .read())["rows"]
    return [str(r["date"])[:10] for r in rows]


def board_members():
    from modules.data_loader import DataLoader
    df = DataLoader().load_watchlist()
    out = {}
    code2board = {}
    for _, r in df.iterrows():
        b = str(r.get("概念分类") or "").strip()
        c = str(r.get("代码") or "").strip()
        if b and c.isdigit():
            out.setdefault(b, set()).add(c)
            code2board[c] = b
    return out, code2board


def limit_ratio(code):
    if code.startswith(("920", "83", "87", "88")):
        return 0.30
    if code.startswith(("300", "688")):
        return 0.20
    return 0.10


def load_ohlcv(codes, days):
    """{code: (dates, closes, opens, limitups)}。涨停 = close>=round(昨收*(1+ratio),2)。"""
    keep = set(days)
    cache = {}
    if os.path.exists(OHLCV_CACHE):
        try:
            cache = json.load(open(OHLCV_CACHE, encoding="utf-8"))
        except Exception:
            cache = {}

    def one(c):
        if c in cache:
            return c, cache[c]
        try:
            rows = json.loads(open(os.path.join(CACHE, c + ".json"), encoding="utf-8")
                              .read())["rows"]
        except Exception:
            return c, None
        seq = [r for r in rows if str(r["date"])[:10] in keep and r.get("close")]
        seq.sort(key=lambda r: str(r["date"])[:10])
        n = len(seq)
        if n < 2:
            return c, None
        dates = [str(r["date"])[:10] for r in seq]
        closes = [float(r["close"]) for r in seq]
        opens = [float(r.get("open") or r["close"]) for r in seq]
        ratio = limit_ratio(c)
        limitups = [0] * n
        for i in range(1, n):
            lp = round(closes[i - 1] * (1 + ratio), 2)
            if closes[i] >= lp - 1e-6:
                limitups[i] = 1
        return c, [dates, closes, opens, limitups]

    out = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for c, d in ex.map(one, codes):
            if d:
                out[c] = d
    # 回写缓存（新增的票）
    merged = {c: d for c, d in out.items() if c not in cache}
    if merged:
        try:
            os.makedirs(os.path.dirname(OHLCV_CACHE), exist_ok=True)
            all_c = dict(cache); all_c.update(merged)
            with open(OHLCV_CACHE, "w", encoding="utf-8") as f:
                json.dump(all_c, f, ensure_ascii=False)
        except Exception:
            pass
    return out


def _t(a):
    a = np.asarray([x for x in a if np.isfinite(x)], dtype=float)
    if len(a) < 5:
        return float("nan"), len(a)
    m = a.mean(); se = a.std(ddof=1) / np.sqrt(len(a))
    return (m / se if se else float("nan")), len(a)


def main():
    days = trading_days()
    members, code2board = board_members()
    all_codes = list(code2board.keys())
    print(f"个股 {len(all_codes)}｜板块 {len(members)}", flush=True)

    ohlcv = load_ohlcv(all_codes, days)
    dayidx = {d: i for i, d in enumerate(days)}

    # 板块涨停家数（逐日）
    board_lu = {}   # {board: {date: 涨停家数}}
    for code, (dates, closes, opens, limitups) in ohlcv.items():
        b = code2board.get(code)
        if not b:
            continue
        for j, d in enumerate(dates):
            if limitups[j]:
                board_lu.setdefault(b, {})[d] = board_lu.setdefault(b, {}).get(d, 0) + 1

    # 板块涨停家数排名 + 加速（Δ>0）
    board_lu_rank = {}   # {date: {board: rank_pct(0=最高家数=热)}}
    board_lu_accel = {}  # {date: {board: Δ家数}}
    dates_all = sorted({d for v in board_lu.values() for d in v})
    for j, d in enumerate(dates_all):
        cnts = {b: board_lu[b].get(d, 0) for b in members if board_lu.get(b, {}).get(d, 0) > 0}
        if len(cnts) < 16:
            continue
        order = sorted(cnts, key=lambda b: -cnts[b])
        N = len(order)
        board_lu_rank[d] = {b: i / max(1, N - 1) for i, b in enumerate(order)}
        prev = dates_all[j - 1] if j > 0 else None
        if prev:
            board_lu_accel[d] = {b: cnts[b] - board_lu[b].get(prev, 0) for b in cnts}

    # 组装样本
    samples = []
    for code, (dates, closes, opens, limitups) in ohlcv.items():
        b = code2board.get(code)
        if not b:
            continue
        n = len(dates)
        loc = {d: j for j, d in enumerate(dates)}
        # MA20
        cs = np.cumsum(closes)
        for j in range(20, n):
            d = dates[j]
            if d not in board_lu_rank or b not in board_lu_rank[d]:
                continue
            ma20 = (cs[j - 1] - cs[j - 21]) / 20.0
            prev_close = closes[j - 1]
            oversold = 1 if (prev_close > 0 and prev_close < ma20) else 0
            gap_up = 1 if opens[j] > prev_close else 0
            lu_rank = board_lu_rank[d][b]
            accel = (board_lu_accel.get(d, {}).get(b, 0) > 0)
            i = dayidx[d]
            fwd = {}
            for H in HS:
                if i + H < len(days):
                    fut = loc.get(days[i + H])
                    fwd[H] = (closes[fut] / closes[j] - 1) if fut is not None else np.nan
                else:
                    fwd[H] = np.nan
            samples.append({"day": d, "oversold": oversold, "gap_up": gap_up,
                            "lu_rank": lu_rank, "hot": lu_rank < 0.5,
                            "accel": accel,
                            **{f"fwd{H}": fwd[H] for H in HS}})
    # 去横截面 beta
    fin = np.isfinite
    for d in {s["day"] for s in samples}:
        dr = [s for s in samples if s["day"] == d]
        for H in HS:
            vals = [s[f"fwd{H}"] for s in dr if fin(s[f"fwd{H}"])]
            mu = np.mean(vals) if vals else np.nan
            for s in dr:
                s[f"xs{H}"] = (s[f"fwd{H}"] - mu) if fin(s[f"fwd{H}"]) else np.nan
    print(f"样本 {len(samples)}", flush=True)

    def bucket(sel, label):
        for H in HS:
            xs = [s[f"xs{H}"] for s in samples if sel(s) and fin(s[f"xs{H}"])]
            if xs:
                t, n = _t(xs)
                print(f"  {label:24s} H={H}: n={n:6d} 超额 {np.nanmean(xs):+.4f} (t={t:+.2f})", flush=True)

    print("\n=== 热门板块内部：超跌 × 涨停家数加速 ===")
    bucket(lambda s: s["oversold"] and s["hot"] and s["accel"], "超跌·热门·加速")
    bucket(lambda s: s["oversold"] and s["hot"] and not s["accel"], "超跌·热门·减速")
    bucket(lambda s: s["oversold"] and not s["hot"], "超跌·冷门(家数后一半)")

    print("\n=== 超跌跳空(且今开>昨收) × 热门·加速 ===")
    bucket(lambda s: s["oversold"] and s["gap_up"] and s["hot"] and s["accel"], "超跌跳空·热门·加速")
    bucket(lambda s: s["oversold"] and s["gap_up"] and s["hot"] and not s["accel"], "超跌跳空·热门·减速")
    bucket(lambda s: s["oversold"] and s["gap_up"] and not s["hot"], "超跌跳空·冷门")

    print("\n=== 全样本：涨停家数加速（不要求超跌）===")
    bucket(lambda s: s["hot"] and s["accel"], "热门·加速(全)")
    bucket(lambda s: s["hot"] and not s["accel"], "热门·减速(全)")


if __name__ == "__main__":
    main()
