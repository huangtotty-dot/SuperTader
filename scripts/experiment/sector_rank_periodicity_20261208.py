# -*- coding: utf-8 -*-
"""板块排名周期性挖掘（2026-12-08，owner：板块排名本质代表周期性，如何利用扩大收益）。

数据：replay_d12_score_20261208.py 重放的忠实打分面板（800 天），
板块成员用今天 watchlist（前视偏差，与 10-17 判词同口径，见局限）。

测四层：
  A. 排名水平 → 前向超额（既有判词：越冷越正）
  B. 排名变化 → 前向超额（owner 主问：升温/降温）
  C. 排名自相关（动量 vs 均值回归）+ 排名持续性
  D. 转点（冷转热 / 热转冷 / 冷+升 / 热+降）→ 前向超额 —— 「利用周期性」的关键

用法：python -I scripts/experiment/sector_rank_periodicity_20261208.py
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
    for _, r in df.iterrows():
        b = str(r.get("概念分类") or "").strip()
        c = str(r.get("代码") or "").strip()
        if b and c.isdigit():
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
    members = board_members()
    panel = json.load(open(PANEL, encoding="utf-8"))
    # 只保留交易日
    panel = {d: v for d, v in panel.items() if d in set(days)}
    day_list = sorted(panel)
    print(f"面板 {len(day_list)} 天")

    # 排名（1=最高分=最热，N=最低分=最冷）
    rank = {}
    for d in day_list:
        order = sorted(panel[d], key=lambda b: -panel[d][b]["score"])
        rank[d] = {b: i + 1 for i, b in enumerate(order)}

    # 前向收益（板块等权 close）
    all_codes = {c for cs in members.values() for c in cs}
    closes = load_closes(all_codes, days)
    bclose = {}
    for b, codes in members.items():
        for d in day_list:
            cl = [closes[c][d] for c in codes if closes.get(c, {}).get(d)]
            if len(cl) >= 5:
                bclose.setdefault(b, {})[d] = np.mean(cl)

    # 组装样本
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
                fwd[H] = (cser[days[i + H]] / cser[d] - 1) if (i + H < len(days) and days[i + H] in cser) else np.nan
            samples.append({"day": d, "board": b, "rank": r, "drank": drank,
                            "rank_pct": (r - 1) / max(1, N - 1),   # 0=最热,1=最冷
                            **{f"fwd{H}": fwd[H] for H in HS}})
    # 去横截面 beta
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
        ics = {H: [] for H in HS}
        for d in {s["day"] for s in samples}:
            dr = [s for s in samples if s["day"] == d and fin(s[sig])]
            for H in HS:
                pairs = [(s[sig], s[f"xs{H}"]) for s in dr if fin(s[f"xs{H}"])]
                if len(pairs) >= 8:
                    ics[H].append(_spearman([p[0] for p in pairs], [p[1] for p in pairs]))
        for H in HS:
            t, n = _t(ics[H])
            print(f"  IC {sig:9s} → H={H}: {np.nanmean(ics[H]) if ics[H] else np.nan:+.4f} (t={t:+.2f}, n={n}日)")

    print("\n=== A. 排名水平 → 前向超额 ===")
    ics("rank")
    ics("rank_pct")

    print("\n=== B. 排名变化 → 前向超额 ===")
    ics("drank")

    print("\n=== C. 排名自相关（逐日 Spearman，均值=动量/均值回归强度）===")
    for lag in (1, 3, 5):
        ac = []
        for j in range(lag, len(day_list)):
            d, dp = day_list[j], day_list[j - lag]
            bs = [b for b in rank[d] if b in rank[dp]]
            if len(bs) >= 10:
                ac.append(_spearman([rank[d][b] for b in bs], [rank[dp][b] for b in bs]))
        ac = [a for a in ac if fin(a)]
        print(f"  lag {lag}: 排名自相关 {np.mean(ac):.3f}（越接近1=动量，越接近0=随机）")

    print("\n=== D. 转点 → 前向超额（利用周期性的关键）===")
    # 冷/热 用 rank_pct 分位：冷=前1/3(rank_pct>0.67)，热=后1/3(rank_pct<0.33)
    def bucket(sel, label):
        for H in HS:
            xs = [s[f"xs{H}"] for s in samples if sel(s) and fin(s[f"xs{H}"])]
            if xs:
                t, n = _t(xs)
                print(f"  {label:22s} H={H}: n={n:5d} 超额 {np.nanmean(xs):+.3f}% (t={t:+.2f})")

    cold = lambda s: s["rank_pct"] > 0.67
    hot = lambda s: s["rank_pct"] < 0.33
    rising = lambda s: fin(s["drank"]) and s["drank"] > 0
    falling = lambda s: fin(s["drank"]) and s["drank"] < 0
    bucket(cold, "冷门(rank后1/3)")
    bucket(hot, "热门(rank前1/3)")
    bucket(lambda s: cold(s) and rising(s), "冷门+升温(排名升)")
    bucket(lambda s: cold(s) and falling(s), "冷门+继续降温")
    bucket(lambda s: hot(s) and falling(s), "热门+降温")
    bucket(lambda s: hot(s) and rising(s), "热门+继续升温")

    # 转点事件：冷转热（昨日冷今日热，drank 大幅）vs 热转冷
    def crossed(s):
        return fin(s["drank"]) and abs(s["drank"]) >= 3
    bucket(lambda s: crossed(s) and s["drank"] > 0 and not hot(s), "大幅升温(Δrank>=3)")
    bucket(lambda s: crossed(s) and s["drank"] < 0 and not cold(s), "大幅降温(Δrank<=-3)")


if __name__ == "__main__":
    main()
