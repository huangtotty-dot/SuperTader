# -*- coding: utf-8 -*-
"""板块「新晋级头部」→ 前向收益（2026-12-14，owner 议题候选㊺）。

与判词脚本 `star_map_rank_forward_20261017.py` 完全同口径（真排名 + 个股等权收益），
只新增「新晋级头部 vs 常驻头部」的分组：
  · 新晋级头部 = 今日排名 ≤ K 且 昨日排名 > K（今天才跨入头部）
  · 常驻头部 = 今日排名 ≤ K 且 昨日排名 ≤ K（一直待头部）
  · 跌出头部 = 今日排名 > K 且 昨日排名 ≤ K
看「新晋级头部」的未来超额是否优于「常驻头部」。

口径：daily_summary 真排名（≥16 板块的交易日）；板块成分 = watchlist 概念分类；
前向收益 = 板块内个股等权 close(t+H)/close(t)-1；超额 = 减当日横截面均值；H=1/3/5。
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
K_HEADS = (3, 5, 10)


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


def close_table(codes, keep_dates):
    keep = set(keep_dates)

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


def _tstat(a):
    a = np.asarray([x for x in a if np.isfinite(x)], dtype=float)
    if len(a) < 3:
        return float("nan"), len(a)
    sd = a.std(ddof=1)
    return (float(a.mean() / (sd / np.sqrt(len(a)))) if sd > 0 else float("nan")), len(a)


def main():
    cal = trading_days()
    idx = {d: i for i, d in enumerate(cal)}

    summary = json.loads(open(SUMMARY, encoding="utf-8").read())
    days = [d for d in sorted(summary) if len(summary[d]) >= MIN_BOARDS]
    days = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in days]
    days = [d for d in days if d in idx]
    hmax = max(HS)
    days = [d for d in days if idx[d] + hmax < len(cal)]
    print(f"样本日 {len(days)} 天：{days[0]} ~ {days[-1]}（≥{MIN_BOARDS} 板块）")

    members = board_members()
    all_codes = sorted({c for s in members.values() for c in s})
    need = set()
    for d in days:
        i = idx[d]
        for h in HS:
            need.add(cal[i]); need.add(cal[i + h])
    px = close_table(all_codes, need)
    print(f"板块 {len(members)} 个 · 成分股 {len(all_codes)} 只 · 取到价表 {len(px)} 只")

    # 逐日逐板块：rank + 个股等权前向收益
    rank_by_day = {}
    for d in days:
        items = summary[d.replace("-", "")]
        rank_by_day[d] = {str(it.get("板块") or "").strip(): int(it.get("排名") or 9999)
                          for it in items}

    day_list = days
    samples = []
    for j, d in enumerate(day_list):
        i = idx[d]
        prev = day_list[j - 1] if j > 0 else None
        for b, r_t in rank_by_day[d].items():
            mem = members.get(b) or set()
            fwd = {}
            for h in HS:
                d0, d1 = cal[i], cal[i + h]
                rs = []
                for c in mem:
                    t = px.get(c) or {}
                    a, b2 = t.get(d0), t.get(d1)
                    if a and b2:
                        rs.append(b2 / a - 1.0)
                fwd[h] = float(np.mean(rs)) if len(rs) >= 5 else np.nan
            r_p = rank_by_day[prev].get(b) if prev else None
            samples.append({"day": d, "board": b, "rank": r_t, "rank_prev": r_p,
                            **{f"fwd{h}": fwd[h] for h in HS}})

    # 横截面去均值 → 超额
    for d in {s["day"] for s in samples}:
        dr = [s for s in samples if s["day"] == d]
        for h in HS:
            vals = [s[f"fwd{h}"] for s in dr if np.isfinite(s[f"fwd{h}"])]
            m = float(np.mean(vals)) if vals else np.nan
            for s in dr:
                s[f"xs{h}"] = s[f"fwd{h}"] - m if np.isfinite(s[f"fwd{h}"]) else np.nan

    fin = np.isfinite
    print(f"\n样本 {len(samples)} 板块·日（含 rank_prev=None 的首日）")

    def per_day_summary(sel, h):
        # 按日均值序列（避免同日多板块膨胀样本），返回 (mean_pp, t, n_days, n_samples)
        xs_day = []
        n_samp = 0
        for d in day_list:
            vv = [s[f"xs{h}"] for s in samples if s["day"] == d and sel(s) and fin(s[f"xs{h}"])]
            if vv:
                xs_day.append(float(np.mean(vv)))
                n_samp += len(vv)
        m, n = _tstat(xs_day)
        return np.mean(xs_day) * 100 if xs_day else float("nan"), m, n, n_samp

    for K in K_HEADS:
        print(f"\n===== 头部口径 K={K}（前{K}名）=====")
        groups = {
            "新晋级头部(今≤K 昨>K)": lambda s: s["rank_prev"] is not None and s["rank"] <= K and s["rank_prev"] > K,
            "常驻头部(今≤K 昨≤K)": lambda s: s["rank_prev"] is not None and s["rank"] <= K and s["rank_prev"] <= K,
            "跌出头部(今>K 昨≤K)": lambda s: s["rank_prev"] is not None and s["rank"] > K and s["rank_prev"] <= K,
        }
        for name, sel in groups.items():
            for h in HS:
                mean_pp, t, n_days, n_samp = per_day_summary(sel, h)
                if n_days >= 3:
                    print(f"  {name:24s} H={h}: 超额 {mean_pp:+.3f}%  (t={t:+.2f}, n={n_days}日/{n_samp}样本)")

        # 新晋级 − 常驻（同日均值差，配对）
        for h in HS:
            diffs = []
            for d in day_list:
                new = [s[f"xs{h}"] for s in samples if s["day"] == d and s["rank_prev"] is not None
                       and s["rank"] <= K and s["rank_prev"] > K and fin(s[f"xs{h}"])]
                old = [s[f"xs{h}"] for s in samples if s["day"] == d and s["rank_prev"] is not None
                       and s["rank"] <= K and s["rank_prev"] <= K and fin(s[f"xs{h}"])]
                if new and old:
                    diffs.append(np.mean(new) - np.mean(old))
            if len(diffs) >= 3:
                m, n = _tstat(diffs)
                print(f"  新晋级 − 常驻  H={h}: {np.mean(diffs)*100:+.3f}pp  (t={m:+.2f}, n={n}日)")


if __name__ == "__main__":
    main()
