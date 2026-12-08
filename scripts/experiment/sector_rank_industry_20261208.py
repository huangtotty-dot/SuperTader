# -*- coding: utf-8 -*-
"""行业口径（sector 首段）板块排名 → 前向收益（2026-12-08，无前视偏差大样本）。

概念口径有前视偏差（后验标签回溯会把排名水平信号翻号），故用行业口径复核：
  · 行业归属本质稳定（化工公司 2024 年也是化工），横截面 ~125 组；
  · 打分 = 忠实重放 D1~D12（replay_d12_score_20261208.py 产出 industry_score_panel.json）。

测：排名水平 / 排名变化 / 排名自相关 / 转点（冷转热·热转冷）→ 前向超额。

用法：python -I scripts/experiment/sector_rank_industry_20261208.py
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
PANEL = os.path.join(ROOT, "t_io", "validation", "d12_replay", "industry_score_panel.json")
HS = (1, 3, 5)


def trading_days():
    rows = json.loads(open(os.path.join(CACHE, "index_sh000001.json"), encoding="utf-8")
                      .read())["rows"]
    return [str(r["date"])[:10] for r in rows]


def industry_members():
    wl = json.load(open(os.path.join(ROOT, "stock_hunter", "watchlist_concept.json"),
                       encoding="utf-8"))
    out = {}
    for c, v in wl.items():
        if not isinstance(v, dict) or not c.isdigit():
            continue
        seg = (str(v.get("sector") or "") or "").split("/")
        b = seg[0].strip() if seg else ""
        if b and b not in ("其他", ""):
            out.setdefault(b, set()).add(c)
    return out


def load_closes(codes, days):
    keep = set(days)

    def one(c):
        try:
            rows = json.loads(open(os.path.join(CACHE, c + ".json"), encoding="utf-8")
                              .read())["rows"]
        except Exception:
            return c, {}
        return c, {str(r["date"])[:10]: float(r["close"]) for r in rows
                   if str(r["date"])[:10] in keep and r.get("close")}

    out = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for c, d in ex.map(one, codes):
            if d:
                out[c] = d
    return out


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
    members = industry_members()
    panel = json.load(open(PANEL, encoding="utf-8"))
    panel = {d: v for d, v in panel.items() if d in set(days)}
    day_list = sorted(panel)
    print(f"行业 {len(members)} 组｜面板 {len(day_list)} 天")

    rank = {}
    for d in day_list:
        order = sorted(panel[d], key=lambda b: -panel[d][b]["score"])
        rank[d] = {b: i + 1 for i, b in enumerate(order)}

    all_codes = {c for cs in members.values() for c in cs}
    closes = load_closes(all_codes, days)
    bclose = {}
    for b, codes in members.items():
        for d in day_list:
            cl = [closes[c][d] for c in codes if closes.get(c, {}).get(d)]
            if len(cl) >= 5:
                bclose.setdefault(b, {})[d] = np.mean(cl)

    idx = {d: i for i, d in enumerate(days)}
    samples = []
    for j, d in enumerate(day_list):
        prev = day_list[j - 1] if j > 0 else None
        N = len(rank[d])
        for b in rank[d]:
            r = rank[d][b]
            drank = (rank[prev][b] - r) if (prev and b in rank[prev]) else np.nan
            fwd = {}
            i = idx[d]
            cser = bclose.get(b, {})
            for H in HS:
                fwd[H] = (cser[days[i + H]] / cser[d] - 1) \
                    if (d in cser and i + H < len(days) and days[i + H] in cser) else np.nan
            samples.append({"day": d, "board": b, "rank": r, "drank": drank,
                            "rank_pct": (r - 1) / max(1, N - 1),
                            **{f"fwd{H}": fwd[H] for H in HS}})
    for d in {s["day"] for s in samples}:
        dr = [s for s in samples if s["day"] == d]
        for H in HS:
            vals = [s[f"fwd{H}"] for s in dr if np.isfinite(s[f"fwd{H}"])]
            mu = np.mean(vals) if vals else np.nan
            for s in dr:
                s[f"xs{H}"] = (s[f"fwd{H}"] - mu) if np.isfinite(s[f"fwd{H}"]) else np.nan
    fin = np.isfinite
    print(f"样本 {len(samples)}")

    def ics(sig):
        out = {H: [] for H in HS}
        for d in {s["day"] for s in samples}:
            dr = [s for s in samples if s["day"] == d and fin(s[sig])]
            for H in HS:
                pairs = [(s[sig], s[f"xs{H}"]) for s in dr if fin(s[f"xs{H}"])]
                if len(pairs) >= 8:
                    out[H].append(_spearman([p[0] for p in pairs], [p[1] for p in pairs]))
        for H in HS:
            t, n = _t(out[H])
            print(f"  IC {sig:9s} → H={H}: {np.nanmean(out[H]) if out[H] else np.nan:+.4f} (t={t:+.2f}, n={n}日)")

    print("\n=== A. 排名水平（行业）→ 前向超额 ===")
    ics("rank")
    ics("rank_pct")

    print("\n=== B. 排名变化（行业）→ 前向超额 ===")
    ics("drank")

    print("\n=== C. 排名自相关 ===")
    for lag in (1, 3, 5):
        ac = []
        for j in range(lag, len(day_list)):
            d, dp = day_list[j], day_list[j - lag]
            bs = [b for b in rank[d] if b in rank[dp]]
            if len(bs) >= 15:
                ac.append(_spearman([rank[d][b] for b in bs], [rank[dp][b] for b in bs]))
        ac = [a for a in ac if fin(a)]
        print(f"  lag {lag}: {np.mean(ac):.3f}")

    print("\n=== D. 转点 → 前向超额 ===")
    def bucket(sel, label):
        for H in HS:
            xs = [s[f"xs{H}"] for s in samples if sel(s) and fin(s[f"xs{H}"])]
            if xs:
                t, n = _t(xs)
                print(f"  {label:20s} H={H}: n={n:5d} 超额 {np.nanmean(xs):+.3f}% (t={t:+.2f})")

    cold = lambda s: s["rank_pct"] > 0.67
    hot = lambda s: s["rank_pct"] < 0.33
    rising = lambda s: fin(s["drank"]) and s["drank"] > 0
    falling = lambda s: fin(s["drank"]) and s["drank"] < 0
    bucket(cold, "冷门(后1/3)")
    bucket(hot, "热门(前1/3)")
    bucket(lambda s: cold(s) and rising(s), "冷门+升温")
    bucket(lambda s: cold(s) and falling(s), "冷门+继续降温")
    bucket(lambda s: hot(s) and falling(s), "热门+降温")
    bucket(lambda s: hot(s) and rising(s), "热门+继续升温")


if __name__ == "__main__":
    main()
