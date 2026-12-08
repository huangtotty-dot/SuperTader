# -*- coding: utf-8 -*-
"""OSC 超跌信号 × 板块冷热度 → 前向收益（2026-12-08，owner：和 OSC 结合起来）。

背景：OSC 预筛 = 「前一日涨停家数 top-N 板块」∩「昨收<MA20 超跌票」。而我们实验证明
「冷门板块（打分排名靠后）→ 前向超额更高」。这条缝 = 超跌信号放在**冷门**还是**热门**
板块里，前向收益差多少。

口径（全部从个股日线现算，800 天）：
  · 超跌 = 昨收 < MA20（20 日均线，含昨收）
  · 板块冷热度 = 概念板块的 D1~D12 打分排名（replay 产出 score_panel.json）
    冷 = rank_pct > 0.5（排名后一半），热 = rank_pct < 0.5（前一半）
  · 前向收益 = close(t+H)/close(t)-1，超额 = 减当日横截面均值

交叉四象限：超跌×冷门 / 超跌×热门 / 非超跌×冷门 / 非超跌×热门。

用法：python -I scripts/experiment/osc_x_sector_coldness_20261208.py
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
PANEL = os.path.join(ROOT, "t_io", "validation", "d12_replay", "score_panel.json")
HS = (1, 3, 5)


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


def load_panel(codes, days):
    """{code: (dates, closes, opens, ma20)} —— 向量化 MA20，省内存省 CPU。"""
    keep = set(days)

    def one(c):
        try:
            rows = json.loads(open(os.path.join(CACHE, c + ".json"), encoding="utf-8")
                              .read())["rows"]
        except Exception:
            return c, None
        seq = [r for r in rows if str(r["date"])[:10] in keep and r.get("close")]
        seq.sort(key=lambda r: str(r["date"])[:10])
        n = len(seq)
        if n < 21:
            return c, None
        dates = [str(r["date"])[:10] for r in seq]
        closes = np.array([float(r["close"]) for r in seq])
        opens = np.array([float(r.get("open") or r["close"]) for r in seq])
        # ma20[i] = mean(closes[i-20..i-1])，向量化 cumsum
        cs = np.cumsum(closes)
        upper = cs[19:n - 1]
        lower = np.concatenate(([0.0], cs[:n - 21]))
        ma20 = np.full(n, np.nan)
        ma20[20:] = (upper - lower) / 20.0
        return c, (dates, closes, opens, ma20)

    panel = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for c, d in ex.map(one, codes):
            if d:
                panel[c] = d
    return panel


def _spearman(x, y):
    if len(x) < 3:
        return float("nan")
    rx = np.argsort(np.argsort(np.asarray(x))).astype(float)
    ry = np.argsort(np.argsort(np.asarray(y))).astype(float)
    rx -= rx.mean(); ry -= ry.mean()
    den = np.sqrt((rx ** 2).sum() * (ry ** 2).sum())
    return float((rx * ry).sum() / den) if den else float("nan")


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
    print(f"个股 {len(all_codes)}｜板块 {len(members)}")

    # 板块排名（score_panel.json，概念口径）
    sp = json.load(open(PANEL, encoding="utf-8"))
    sp = {d: v for d, v in sp.items() if d in set(days)}
    board_rank_pct = {}
    for d, boards in sp.items():
        order = sorted(boards, key=lambda b: -boards[b]["score"])
        N = len(order)
        board_rank_pct[d] = {b: i / max(1, N - 1) for i, b in enumerate(order)}

    # 个股面板（超跌 + 前向）
    stock_panel = load_panel(all_codes, days)
    dayidx = {d: i for i, d in enumerate(days)}
    fin = np.isfinite
    samples = []
    for code, (dates, closes, opens, ma20) in stock_panel.items():
        board = code2board.get(code)
        if not board:
            continue
        loc = {d: j for j, d in enumerate(dates)}
        n = len(dates)
        for j, d in enumerate(dates):
            if d not in board_rank_pct or board not in board_rank_pct[d]:
                continue
            close = closes[j]
            prev_close = closes[j - 1] if j > 0 else 0.0
            open_ = opens[j]
            m20 = ma20[j]
            oversold = 1 if (prev_close > 0 and prev_close < m20) else 0
            gap_up = 1 if open_ > prev_close else 0
            rank_pct = board_rank_pct[d][board]
            i = dayidx[d]
            fwd = {}
            for H in HS:
                if i + H < len(days):
                    fut = loc.get(days[i + H])
                    fwd[H] = (closes[fut] / close - 1) if fut is not None else np.nan
                else:
                    fwd[H] = np.nan
            samples.append({"day": d, "code": code, "board": board,
                            "oversold": oversold, "gap_up": gap_up,
                            "rank_pct": rank_pct, "cold": rank_pct > 0.5,
                            **{f"fwd{H}": fwd[H] for H in HS}})
    # 去横截面 beta
    for d in {s["day"] for s in samples}:
        dr = [s for s in samples if s["day"] == d]
        for H in HS:
            vals = [s[f"fwd{H}"] for s in dr if fin(s[f"fwd{H}"])]
            mu = np.mean(vals) if vals else np.nan
            for s in dr:
                s[f"xs{H}"] = (s[f"fwd{H}"] - mu) if fin(s[f"fwd{H}"]) else np.nan
    print(f"样本 {len(samples)}")

    def bucket(sel, label):
        for H in HS:
            xs = [s[f"xs{H}"] for s in samples if sel(s) and fin(s[f"xs{H}"])]
            ab = [s[f"fwd{H}"] for s in samples if sel(s) and fin(s[f"fwd{H}"])]
            if xs:
                tx, nx = _t(xs); ta, na = _t(ab)
                print(f"  {label:18s} H={H}: n={nx:6d} 超额 {np.nanmean(xs):+.3f}% (t={tx:+.2f}) | 绝对 {np.nanmean(ab):+.3f}% (t={ta:+.2f})")

    print("\n=== 四象限：超跌 × 冷热度 → 前向超额 ===")
    bucket(lambda s: s["oversold"] and s["cold"], "超跌×冷门")
    bucket(lambda s: s["oversold"] and not s["cold"], "超跌×热门")
    bucket(lambda s: not s["oversold"] and s["cold"], "非超跌×冷门")
    bucket(lambda s: not s["oversold"] and not s["cold"], "非超跌×热门")

    print("\n=== 单因素：超跌 / 冷热度 ===")
    bucket(lambda s: s["oversold"], "超跌(全部)")
    bucket(lambda s: not s["oversold"], "非超跌(全部)")
    bucket(lambda s: s["cold"], "冷门(全部)")
    bucket(lambda s: not s["cold"], "热门(全部)")

    print("\n=== 超跌跳空(超跌且今开>昨收) × 冷热度 ===")
    bucket(lambda s: s["oversold"] and s["gap_up"] and s["cold"], "超跌跳空×冷门")
    bucket(lambda s: s["oversold"] and s["gap_up"] and not s["cold"], "超跌跳空×热门")

    print("\n=== 连续量 IC（超跌后，rank_pct → 前向超额）===")
    for H in HS:
        ics = []
        for d in {s["day"] for s in samples}:
            dr = [s for s in samples if s["day"] == d and s["oversold"] and fin(s[f"xs{H}"])]
            if len(dr) >= 8:
                ics.append(_spearman([s["rank_pct"] for s in dr], [s[f"xs{H}"] for s in dr]))
        t, n = _t(ics)
        print(f"  超跌组内 rank_pct → H={H}: IC {np.nanmean(ics) if ics else np.nan:+.4f} (t={t:+.2f}, n={n}日)")


if __name__ == "__main__":
    main()
