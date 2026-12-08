# -*- coding: utf-8 -*-
"""板块升温 + 资金介入度 → 前向收益（2026-12-08，owner 实验）。

owner 假设：选股没用到猎手星轨图的板块轮动；想在「板块开始升温」时买入，
用「板块整体资金介入度」提升收益。本脚本量化这个信号能提升多少。

信号（全部从个股日线**现算**，不用 daily_summary 里只有 ~19 天的「成交额放大倍数」）：
  · 升温（板块 5 日动量）：board_ret5 = 板块等权 close(t)/close(t-5)-1
  · 资金介入（成交额放大）：amp = 板块成交额(t) / mean(成交额(t-5..t-1))
       成交额 ≈ Σ(volume × close)，量纲在放大倍数里消掉
  · 排名变化（对照，既有判词说无增量）：Δrank = rank(t-1)-rank(t)（>0=上升）

结果口径（同 10-17 判词）：
  · 前向收益 H∈{1,3,5}，板块内**等权** close(t+H)/close(t)-1
  · 超额 = 减当日横截面均值（去大盘 beta，只留「选哪个板块」）
  · 同时报**绝对**收益（超额为正≠赚钱，见 10-17 判词）

用法：python -I scripts/experiment/sector_heat_capital_inflow_20261208.py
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
SUMMARY = os.path.join(ROOT, "stock_hunter", "history", "daily_summary.json")
HS = (1, 3, 5)
MIN_BOARDS = 16
MIN_MEMBERS = 5          # 板块当日至少 5 只有数才参与


def trading_days():
    rows = json.loads(open(os.path.join(CACHE, "index_sh000001.json"), encoding="utf-8")
                      .read())["rows"]
    return [str(r["date"])[:10] for r in rows]


def board_members():
    from modules.data_loader import DataLoader
    df = DataLoader().load_watchlist()
    out = {}
    for _, r in df.iterrows():
        b = str(r.get("概念分类") or "").strip()
        c = str(r.get("代码") or "").strip()
        if b and c.isdigit():
            out.setdefault(b, set()).add(c)
    return out


def load_panel(codes, days):
    """{code: {date: (close, volume)}} —— 只留窗口内的日期。"""
    keep = set(days)

    def one(c):
        try:
            rows = json.loads(open(os.path.join(CACHE, c + ".json"), encoding="utf-8")
                              .read())["rows"]
        except Exception:
            return c, {}
        out = {}
        for r in rows:
            d = str(r["date"])[:10]
            if d in keep and r.get("close") and r.get("volume") is not None:
                out[d] = (float(r["close"]), float(r["volume"]))
        return c, out

    panel = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for c, d in ex.map(one, codes):
            if d:
                panel[c] = d
    return panel


def board_metrics(members, panel, days):
    """逐日每板块：等权收益、成交额（volume×close 求和）、等权前向收益。"""
    by_day = {}
    for b, codes in members.items():
        for t in days:
            closes = []; amts = []
            for c in codes:
                rec = panel.get(c, {}).get(t)
                if rec:
                    closes.append(rec[0]); amts.append(rec[0] * rec[1])
            if len(closes) < MIN_MEMBERS:
                continue
            by_day.setdefault(t, []).append({
                "board": b, "n": len(closes),
                "close_sum": sum(closes), "amt": sum(amts)})
    return by_day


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
    members = board_members()
    all_codes = {c for cs in members.values() for c in cs}
    panel = load_panel(all_codes, days)
    print(f"交易日 {len(days)}｜板块 {len(members)}｜个股 {len(panel)}")

    by_day = board_metrics(members, panel, days)
    # 板块平均收盘（等权）日序列：board -> {date: avg_close}
    bclose = {}
    for day, rows in by_day.items():
        for r in rows:
            bclose.setdefault(r["board"], {})[day] = r["close_sum"] / r["n"]
    bamt = {}
    for day, rows in by_day.items():
        for r in rows:
            bamt.setdefault(r["board"], {})[day] = r["amt"]

    # 组装信号样本
    samples = []   # dict: day, board, ret5, amp, rank, fwd1/3/5
    # 先给每天算排名（按平均分，与猎手同源）
    summary = json.load(open(SUMMARY, encoding="utf-8"))
    rank_map = {}   # day -> {board: rank}
    for day in days:
        key = day.replace("-", "")
        rows = summary.get(key) or []
        rm = {}
        for r in rows:
            if r.get("板块") and r.get("排名"):
                rm[str(r["板块"])] = int(r["排名"])
        if len(rm) >= MIN_BOARDS:
            rank_map[day] = rm

    for i, t in enumerate(days):
        rows = by_day.get(t)
        if not rows or len(rows) < MIN_BOARDS:
            continue
        prev = days[i - 1] if i > 0 else None
        for r in rows:
            b = r["board"]
            cser = bclose[b]; aser = bamt[b]
            # 升温：5 日动量
            if i >= 5 and days[i - 5] in cser:
                ret5 = cser[t] / cser[days[i - 5]] - 1
            else:
                ret5 = np.nan
            # 「开始升温」= 5 日动量今日刚转正（昨日为负）
            if i >= 6 and days[i - 6] in cser and days[i - 1] in cser:
                ret5_prev = cser[days[i - 1]] / cser[days[i - 6]] - 1
                cross_up = (ret5 > 0 and ret5_prev <= 0)
            else:
                cross_up = False
            # 资金介入：成交额放大
            past_amts = [aser[days[j]] for j in range(max(0, i - 5), i) if days[j] in aser]
            if past_amts and np.mean(past_amts) > 0 and t in aser:
                amp = aser[t] / np.mean(past_amts)
            else:
                amp = np.nan
            # 排名变化
            rank = rank_map.get(t, {}).get(b)
            prev_rank = rank_map.get(days[i - 1], {}).get(b) if i > 0 else None
            drank = (prev_rank - rank) if (rank and prev_rank) else np.nan
            # 前向收益（等权）
            fwds = {}
            for H in HS:
                if i + H < len(days) and days[i + H] in cser:
                    fwds[H] = cser[days[i + H]] / cser[t] - 1
                else:
                    fwds[H] = np.nan
            samples.append({"day": t, "board": b, "ret5": ret5, "amp": amp,
                            "rank": rank, "drank": drank, "cross_up": cross_up,
                            **{f"fwd{H}": fwds[H] for H in HS}})

    # 去横截面 beta（超额）
    for t in {s["day"] for s in samples}:
        day_rows = [s for s in samples if s["day"] == t]
        for H in HS:
            vals = [s[f"fwd{H}"] for s in day_rows if np.isfinite(s[f"fwd{H}"])]
            mu = np.mean(vals) if vals else np.nan
            for s in day_rows:
                s[f"xs{H}"] = (s[f"fwd{H}"] - mu) if np.isfinite(s[f"fwd{H}"]) else np.nan

    print(f"样本（板块×日）{len(samples)}｜覆盖 {len({s['day'] for s in samples})} 天")

    def bucket_stats(sel, label):
        """给定布尔选择器，输出各 H 的 超额均值/t 与 绝对均值/t。"""
        print(f"\n=== {label} ===")
        for H in HS:
            xs = [s[f"xs{H}"] for s in samples if sel(s) and np.isfinite(s[f"xs{H}"])]
            ab = [s[f"fwd{H}"] for s in samples if sel(s) and np.isfinite(s[f"fwd{H}"])]
            tx, nx = _t(xs); ta, na = _t(ab)
            print(f"  H={H}: n={nx:4d}  超额 {np.nanmean(xs) if xs else np.nan:+6.2f}% "
                  f"(t={tx:+.2f})  绝对 {np.nanmean(ab) if ab else np.nan:+6.2f}% (t={ta:+.2f})")

    def fin(x):
        return np.isfinite(x)

    # 1) 升温（ret5 三档）
    def tercile(key):
        vals = np.array([s[key] for s in samples if fin(s[key])])
        lo, hi = np.percentile(vals, 33.3), np.percentile(vals, 66.7)
        return lo, hi
    lo, hi = tercile("ret5")
    bucket_stats(lambda s: fin(s["ret5"]) and s["ret5"] < lo, f"① 升温(5日动量) 冷1/3  ret5<{lo*100:.1f}%")
    bucket_stats(lambda s: fin(s["ret5"]) and s["ret5"] > hi, f"① 升温(5日动量) 热1/3  ret5>{hi*100:.1f}%")

    # 2) 资金介入（成交额放大）
    lo_a, hi_a = tercile("amp")
    bucket_stats(lambda s: fin(s["amp"]) and s["amp"] < lo_a, f"② 资金介入 缩量1/3  amp<{lo_a:.2f}")
    bucket_stats(lambda s: fin(s["amp"]) and s["amp"] > hi_a, f"② 资金介入 放量1/3  amp>{hi_a:.2f}")

    # 3) 交叉：升温 AND 放量 vs 降温 AND 缩量
    bucket_stats(lambda s: fin(s["ret5"]) and fin(s["amp"]) and s["ret5"] > hi and s["amp"] > hi_a,
                 f"③ 升温+放量（{hi*100:.1f}% 且 amp>{hi_a:.2f}）")
    bucket_stats(lambda s: fin(s["ret5"]) and fin(s["amp"]) and s["ret5"] < lo and s["amp"] < lo_a,
                 f"③ 降温+缩量（{lo*100:.1f}% 且 amp<{lo_a:.2f}）")

    # 4) 排名变化（对照既有判词）
    bucket_stats(lambda s: fin(s["drank"]) and s["drank"] > 0, "④ 排名上升(Δrank>0)")
    bucket_stats(lambda s: fin(s["drank"]) and s["drank"] < 0, "④ 排名下降(Δrank<0)")

    # 4b) 开始升温（转点：5日动量今日刚转正）
    bucket_stats(lambda s: s["cross_up"], "④b 开始升温(5日动量刚转正)")

    # 5) 连续量（IC）：ret5 / amp / drank → 前向超额 Spearman IC
    print("\n=== ⑤ 横截面 IC（信号 → 前向超额，逐日 Spearman 再对日取均值/t）===")
    for sig in ("ret5", "amp", "drank"):
        ics = {}
        for t in {s["day"] for s in samples}:
            day_rows = [s for s in samples if s["day"] == t and fin(s[sig])]
            for H in HS:
                pairs = [(s[sig], s[f"xs{H}"]) for s in day_rows if fin(s[f"xs{H}"])]
                if len(pairs) >= 8:
                    ic = _spearman([p[0] for p in pairs], [p[1] for p in pairs])
                    ics.setdefault(H, []).append(ic)
        for H in HS:
            a = ics.get(H, [])
            tstat, n = _t(a)
            print(f"  {sig:5s} → H={H}: IC {np.nanmean(a) if a else np.nan:+.4f} (t={tstat:+.2f}, n={n}日)")


if __name__ == "__main__":
    main()
