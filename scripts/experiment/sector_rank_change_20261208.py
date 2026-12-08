# -*- coding: utf-8 -*-
"""板块打分/排名 → 排名变化 → 前向收益（2026-12-08，owner 修正版）。

owner 修正：升温/降温用「板块打分」，主要看「板块排名变化」。打分管线 D1~D12
以涨停/涨幅/新高/均线为主，而个股日线缓存（t_io/cache/daily_kline）铺了 800+ 天
OHLCV ⇒ 本脚本离线重建「板块打分」，把样本从 daily_summary 的 ~6 个月扩到全历史。

重建打分（对齐 D 维度主导项）：
  score_board = 涨停率*10 + 平均涨幅(%)   （涨停率 = 当日涨幅>=涨停阈值的成分占比）
  涨停阈值按板块代码近似：主板 9.5%、创业/科创 19.5%、北交 29.5%

步骤：
  1) 校验：用 daily_summary 里**真排名**（按真实平均分）对比重建排名，算 Spearman；
  2) 主测：重建排名 → 排名变化(Δrank) → 前向超额（H=1/3/5），分桶 + IC；
  3) 对照：真排名(123天) → Δrank → 前向超额。

用法：python -I scripts/experiment/sector_rank_change_20261208.py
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


def limit_ratio(code):
    if code.startswith("920") or code.startswith("8"):
        return 0.295
    if code.startswith("300") or code.startswith("688"):
        return 0.195
    return 0.095


def load_panel(codes, days):
    keep = set(days)

    def one(c):
        try:
            rows = json.loads(open(os.path.join(CACHE, c + ".json"), encoding="utf-8")
                              .read())["rows"]
        except Exception:
            return c, {}
        seq = [r for r in rows if str(r["date"])[:10] in keep and r.get("close")]
        seq.sort(key=lambda r: str(r["date"])[:10])
        out = {}
        for i, r in enumerate(seq):
            d = str(r["date"])[:10]
            pct = (float(r["close"]) / float(seq[i - 1]["close"]) - 1) * 100 if i > 0 else 0.0
            out[d] = (float(r["close"]), pct)
        return c, out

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
    members = board_members()
    all_codes = {c for cs in members.values() for c in cs}
    panel = load_panel(all_codes, days)
    print(f"交易日 {len(days)}｜板块 {len(members)}｜个股 {len(panel)}")

    # 逐日逐板块：涨停率、平均涨幅、等权收盘、前向收益
    rows_by_day = {}
    for b, codes in members.items():
        for di, t in enumerate(days):
            gs = []; lus = []; cls = []
            for c in codes:
                rec = panel.get(c, {}).get(t)
                if rec:
                    cls.append(rec[0])
                    gs.append(rec[1])
                    if rec[1] >= limit_ratio(c) * 100:
                        lus.append(1)
            if len(cls) < 5:
                continue
            rows_by_day.setdefault(t, []).append({
                "board": b, "n": len(cls),
                "lu_rate": sum(lus) / len(cls),
                "avg_gain": np.mean(gs),
                "avg_close": np.mean(cls)})

    # 重建打分 + 排名
    score = {}; rank = {}; bclose = {}
    for t, rows in rows_by_day.items():
        if len(rows) < MIN_BOARDS:
            continue
        for r in rows:
            score.setdefault(t, {})[r["board"]] = r["lu_rate"] * 10 + r["avg_gain"]
            bclose.setdefault(r["board"], {})[t] = r["avg_close"]
        order = sorted(rows, key=lambda r: -score[t][r["board"]])
        rank[t] = {r["board"]: i + 1 for i, r in enumerate(order)}

    # 真排名（daily_summary 的平均分）——只留交易日（周末补跑的日不参与前向收益）
    summary = json.load(open(SUMMARY, encoding="utf-8"))
    trade_set = set(days)
    true_rank = {}
    for key, rows in summary.items():
        t = f"{key[:4]}-{key[4:6]}-{key[6:8]}"
        if t not in trade_set or len(rows) < MIN_BOARDS:
            continue
        order = sorted(rows, key=lambda r: -float(r.get("平均分") or 0))
        true_rank[t] = {r["板块"]: i + 1 for i, r in enumerate(order)}

    # 校验：重建排名 vs 真排名（Spearman，逐日取均值）
    corrs = []
    for t in set(rank) & set(true_rank):
        boards = [b for b in rank[t] if b in true_rank[t]]
        if len(boards) >= 10:
            corrs.append(_spearman([rank[t][b] for b in boards],
                                   [true_rank[t][b] for b in boards]))
    corrs = [c for c in corrs if np.isfinite(c)]
    print(f"\n=== 重建排名 vs 真排名：Spearman {np.mean(corrs):.3f}（n={len(corrs)} 天，共 {len(set(rank)&set(true_rank))} 天重叠）===")

    # 排名变化 → 前向超额（重建排名，全历史）
    def build_samples(rank_map):
        day_list = sorted(rank_map)
        idx = {d: i for i, d in enumerate(days)}
        samples = []
        for j, t in enumerate(day_list):
            p = day_list[j - 1] if j > 0 else None
            for b in rank_map[t]:
                drank = (rank_map[p][b] - rank_map[t][b]) if p and b in rank_map[p] else np.nan
                cser = bclose.get(b, {})
                fwd = {}
                i = idx[t]
                for H in HS:
                    fwd[H] = (cser[days[i + H]] / cser[t] - 1) if (i + H < len(days) and days[i + H] in cser) else np.nan
                samples.append({"day": t, "board": b, "drank": drank, "rank": rank_map[t][b],
                                **{f"fwd{H}": fwd[H] for H in HS}})
        for t in {s["day"] for s in samples}:
            dr = [s for s in samples if s["day"] == t]
            for H in HS:
                vals = [s[f"fwd{H}"] for s in dr if np.isfinite(s[f"fwd{H}"])]
                mu = np.mean(vals) if vals else np.nan
                for s in dr:
                    s[f"xs{H}"] = (s[f"fwd{H}"] - mu) if np.isfinite(s[f"fwd{H}"]) else np.nan
        return samples

    def report(samples, label):
        print(f"\n=== {label}（样本 {len(samples)}）===")
        fin = np.isfinite
        # 分桶：排名上升 / 下降
        for name, sel in (("排名上升 Δrank>0", lambda s: fin(s["drank"]) and s["drank"] > 0),
                          ("排名下降 Δrank<0", lambda s: fin(s["drank"]) and s["drank"] < 0),
                          ("大幅上升 Δrank>=3", lambda s: fin(s["drank"]) and s["drank"] >= 3),
                          ("大幅下降 Δrank<=-3", lambda s: fin(s["drank"]) and s["drank"] <= -3)):
            for H in HS:
                xs = [s[f"xs{H}"] for s in samples if sel(s) and fin(s[f"xs{H}"])]
                if xs:
                    tstat, n = _t(xs)
                    print(f"  {name:16s} H={H}: n={n:4d} 超额 {np.nanmean(xs):+.3f}% (t={tstat:+.2f})")
        # IC
        for sig in ("drank", "rank"):
            ics = {H: [] for H in HS}
            for t in {s["day"] for s in samples}:
                dr = [s for s in samples if s["day"] == t and fin(s[sig])]
                for H in HS:
                    pairs = [(s[sig], s[f"xs{H}"]) for s in dr if fin(s[f"xs{H}"])]
                    if len(pairs) >= 8:
                        ics[H].append(_spearman([p[0] for p in pairs], [p[1] for p in pairs]))
            for H in HS:
                a = ics[H]
                tstat, n = _t(a)
                print(f"  IC {sig:5s} → H={H}: {np.nanmean(a) if a else np.nan:+.4f} (t={tstat:+.2f}, n={n}日)")

    report(build_samples(rank), "① 重建排名（全历史）")
    report(build_samples(true_rank), "② 真排名（daily_summary 123天）")


if __name__ == "__main__":
    main()
