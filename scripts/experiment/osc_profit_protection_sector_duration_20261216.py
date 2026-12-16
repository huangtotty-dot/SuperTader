# -*- coding: utf-8 -*-
"""OSC 全持有期浮盈保护 + 板块头部持续天数（2026-12-16 提前复盘）。

只读本地账本、日线缓存与猎手历史快照；不访问网络、不改生产状态。
统计截止完整交易日 2026-12-15；2026-12-16 仅单列盘中快照，绝不混入历史统计。

口径：
1. 热度 = stock_hunter/history/daily_summary.json 的平均分排名连续位于前 K。
   这不是 OSC 买侧的「昨日大涨家数排名」，只能作为独立退潮候选信号。
2. 持续段按上证指数交易日历连接，周末重复快照剔除；样本首/尾删失单列。
3. 跌出头部收益 = 跌出日 close → close(t+H)，板块成分取当前 watchlist，
   个股等权、再减当日全板块横截面均值；同日多事件先平均，避免伪增样本。
4. 持仓最高价只是事后日线高点上界，不是可成交策略收益；今日 forming 日线不用。
"""
from __future__ import annotations

import csv
import json
import math
import os
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "stock_hunter"))

CACHE = ROOT / "t_io" / "cache" / "daily_kline"
BOOK = ROOT / "t_io" / "state" / "weak_strong_book"
SUMMARY = ROOT / "stock_hunter" / "history" / "daily_summary.json"
OUT = ROOT / "t_io" / "validation" / "osc_profit_protection_20261216"
AS_OF = "2026-12-15"
SNAPSHOT_DATE = "2026-12-16"
MIN_BOARDS = 16
K_HEADS = (5, 10)
HS = (1, 3, 5)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, obj):
    def clean(x):
        if isinstance(x, dict):
            return {str(k): clean(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [clean(v) for v in x]
        if isinstance(x, (np.integer,)):
            return int(x)
        if isinstance(x, (np.floating,)):
            x = float(x)
        if isinstance(x, float) and not math.isfinite(x):
            return None
        return x

    path.write_text(json.dumps(clean(obj), ensure_ascii=False, indent=2), encoding="utf-8")


def write_csv(path: Path, rows):
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def tstat(values):
    a = np.asarray([x for x in values if np.isfinite(x)], dtype=float)
    if len(a) < 3:
        return None
    sd = a.std(ddof=1)
    return float(a.mean() / (sd / math.sqrt(len(a)))) if sd > 0 else None


def load_inputs():
    summary_raw = read_json(SUMMARY)
    cal_rows = read_json(CACHE / "index_sh000001.json")["rows"]
    cal_all = [str(r["date"])[:10] for r in cal_rows]
    cal = [d for d in cal_all if d <= AS_OF]
    cal_set = set(cal)
    days, ranks, scores = [], {}, {}
    for compact, items in summary_raw.items():
        d = f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
        if d > AS_OF or d not in cal_set or len(items) < MIN_BOARDS:
            continue
        ranks[d] = {str(x.get("板块") or "").strip(): int(x.get("排名") or 9999)
                    for x in items if str(x.get("板块") or "").strip()}
        scores[d] = {str(x.get("板块") or "").strip(): x.get("平均分")
                     for x in items if str(x.get("板块") or "").strip()}
        days.append(d)
    days.sort()
    return summary_raw, cal, days, ranks, scores


def episodes_for_k(cal, days, ranks, k):
    """连续前 K 段；样本缺失日会中断，首段/末段标记删失。"""
    day_set = set(days)
    first, last = days[0], days[-1]
    active, finished = {}, []
    prev_observed = None
    for d in [x for x in cal if first <= x <= last]:
        if d not in day_set:
            for b, ep in active.items():
                ep.update(end=prev_observed, right_censored=False, end_reason="summary_gap")
                finished.append(ep)
            active, prev_observed = {}, None
            continue
        current = {b for b, r in ranks[d].items() if r <= k}
        for b in list(active):
            if b not in current:
                ep = active.pop(b)
                ep.update(end=prev_observed, right_censored=False, end_reason="dropped_out")
                finished.append(ep)
        for b in current:
            if b in active:
                active[b]["duration"] += 1
            else:
                active[b] = {"board": b, "k": k, "start": d, "duration": 1,
                             "left_censored": d == first}
        prev_observed = d
    for b, ep in active.items():
        ep.update(end=last, right_censored=True, end_reason="sample_end")
        finished.append(ep)
    return sorted(finished, key=lambda x: (x["start"], x["board"]))


def duration_stats(cal, days, ranks, k):
    eps = episodes_for_k(cal, days, ranks, k)
    complete = [e["duration"] for e in eps
                if not e["left_censored"] and not e["right_censored"]]
    entries = [e for e in eps if not e["left_censored"]]
    day_idx = {d: i for i, d in enumerate(days)}
    survival = {}
    for h in HS:
        eligible = [e for e in entries if day_idx[e["start"]] + h < len(days)]
        survived = [e for e in eligible if e["duration"] >= h + 1]
        survival[f"H{h}"] = {
            "definition": f"首次进入后连续留在前{k}至第{h}个后续交易日",
            "eligible_episodes": len(eligible), "survived": len(survived),
            "survival_pct": 100 * len(survived) / len(eligible) if eligible else None,
        }
    a = np.asarray(complete, dtype=float)
    return {
        "k": k, "sample_days": len(days), "episodes_total": len(eps),
        "left_censored": sum(bool(e["left_censored"]) for e in eps),
        "right_censored": sum(bool(e["right_censored"]) for e in eps),
        "complete_uncensored_episodes": len(complete),
        "duration_trading_days": {
            "mean": float(a.mean()) if len(a) else None,
            "median": float(np.median(a)) if len(a) else None,
            "p75": float(np.percentile(a, 75)) if len(a) else None,
            "max": int(a.max()) if len(a) else None,
            "one_day_pct": float((a == 1).mean() * 100) if len(a) else None,
            "le2_days_pct": float((a <= 2).mean() * 100) if len(a) else None,
            "le3_days_pct": float((a <= 3).mean() * 100) if len(a) else None,
        },
        "survival_after_first_entry": survival,
    }, eps


def board_members_and_names():
    from modules.data_loader import DataLoader
    df = DataLoader().load_watchlist()
    members, names = defaultdict(set), {}
    for _, r in df.iterrows():
        b = str(r.get("概念分类") or "").strip()
        c = str(r.get("代码") or "").strip()
        if b and c.isdigit():
            members[b].add(c)
        if c.isdigit():
            names[c] = str(r.get("名称") or r.get("股票名称") or "").strip()
    return dict(members), names


def load_daily(code):
    try:
        return read_json(CACHE / f"{code}.json")["rows"]
    except Exception:
        return []


def price_panel(codes, dates):
    dates = set(dates)

    def one(c):
        rows = load_daily(c)
        out = {}
        for r in rows:
            d = str(r.get("date"))[:10]
            if d in dates and r.get("close"):
                out[d] = {"close": float(r["close"]),
                          "high": float(r["high"]) if r.get("high") else None}
        return c, out

    with ThreadPoolExecutor(max_workers=8) as ex:
        return dict(ex.map(one, sorted(set(codes))))


def forward_dropout(cal, days, ranks, members, px, k):
    idx = {d: i for i, d in enumerate(cal)}
    samples = []
    for j in range(1, len(days)):
        prev, d = days[j - 1], days[j]
        # 日历缺日不能把“上次有快照”冒充昨日。
        if idx[d] - idx[prev] != 1:
            continue
        for b, r in ranks[d].items():
            rp = ranks[prev].get(b)
            if rp is None:
                continue
            if r <= k and rp > k:
                group = "new_entry"
            elif r <= k and rp <= k:
                group = "persistent"
            elif r > k and rp <= k:
                group = "dropout"
            else:
                group = "outside"
            rec = {"day": d, "board": b, "rank": r, "rank_prev": rp, "group": group}
            for h in HS:
                if idx[d] + h >= len(cal):
                    rec[f"raw{h}"] = None
                    continue
                d1 = cal[idx[d] + h]
                rs = []
                for c in members.get(b, set()):
                    a = px.get(c, {}).get(d, {}).get("close")
                    z = px.get(c, {}).get(d1, {}).get("close")
                    if a and z:
                        rs.append(z / a - 1)
                rec[f"raw{h}"] = float(np.mean(rs)) if len(rs) >= 5 else None
            samples.append(rec)
    for h in HS:
        by_day = defaultdict(list)
        for s in samples:
            if s.get(f"raw{h}") is not None:
                by_day[s["day"]].append(s[f"raw{h}"])
        means = {d: float(np.mean(v)) for d, v in by_day.items()}
        for s in samples:
            raw = s.get(f"raw{h}")
            s[f"xs{h}"] = raw - means[s["day"]] if raw is not None else None
    result = {}
    for group in ("dropout", "persistent", "new_entry"):
        result[group] = {}
        for h in HS:
            per_day, raws, n_events = [], [], 0
            for d in days:
                vals = [s[f"xs{h}"] for s in samples
                        if s["day"] == d and s["group"] == group and s.get(f"xs{h}") is not None]
                rv = [s[f"raw{h}"] for s in samples
                      if s["day"] == d and s["group"] == group and s.get(f"raw{h}") is not None]
                if vals:
                    per_day.append(float(np.mean(vals)))
                    raws.append(float(np.mean(rv)))
                    n_events += len(vals)
            result[group][f"H{h}"] = {
                "days": len(per_day), "events": n_events,
                "mean_raw_pct": 100 * float(np.mean(raws)) if raws else None,
                "mean_xs_pct": 100 * float(np.mean(per_day)) if per_day else None,
                "t_xs_by_day": tstat(per_day),
                "positive_day_pct": 100 * float(np.mean(np.asarray(per_day) > 0)) if per_day else None,
            }
    return result, samples


def archived_candidate(code, entry_date):
    p = BOOK / f"prescreen_{entry_date}.json"
    if not p.exists():
        return None
    try:
        return read_json(p).get("candidates", {}).get(code)
    except Exception:
        return None


def position_rows(cal, names):
    book = read_json(BOOK / "positions.json")
    cal_idx = {d: i for i, d in enumerate(cal)}
    morning_path = BOOK / f"sells_morning_{SNAPSHOT_DATE}.json"
    morning = {x["code"]: x for x in read_json(morning_path).get("sells", [])} if morning_path.exists() else {}
    rows = []
    codes = set(book["open"]) | set(book["closed"])
    px = {c: {str(r["date"])[:10]: r for r in load_daily(c) if str(r["date"])[:10] <= AS_OF}
          for c in codes}
    for status, positions in (("open", book["open"]), ("closed", book["closed"])):
        for code, rec in positions.items():
            entry = rec.get("entry_date")
            entry_px = rec.get("entry_price")
            if not entry or not entry_px or entry not in cal_idx:
                continue
            hist = px.get(code, {})
            actual_prev_date = cal[cal_idx[entry] - 1] if cal_idx[entry] > 0 else None
            cand = archived_candidate(code, entry)
            actual_prev_close = hist.get(actual_prev_date, {}).get("close") if actual_prev_date else None
            if not cand or actual_prev_close is None:
                freshness = "unknown"
            else:
                freshness = "fresh" if abs(float(cand["prev_close"]) - float(actual_prev_close)) < 1e-6 else "stale"
            start_i = cal_idx[entry] + 1
            if status == "open":
                end = AS_OF
                benchmark_date = AS_OF
                benchmark_px = hist.get(AS_OF, {}).get("close")
                exit_reason = None
                total_qty = rec.get("qty")
                actual_ret = benchmark_px / entry_px - 1 if benchmark_px else None
            else:
                end = rec.get("exit_date") or AS_OF
                benchmark_date = end
                exits = list(rec.get("partial_exits") or [])
                if rec.get("exit_price") and rec.get("exit_qty"):
                    exits.append({"price": rec["exit_price"], "qty": rec["exit_qty"]})
                total_qty = sum(float(x.get("qty") or 0) for x in exits)
                notional = sum(float(x["price"]) * float(x["qty"]) for x in exits)
                benchmark_px = notional / total_qty if total_qty else None
                actual_ret = benchmark_px / entry_px - 1 if benchmark_px else None
                exit_reason = rec.get("exit_reason")
            highs = []
            for d in cal[start_i:]:
                if d > end:
                    break
                h = hist.get(d, {}).get("high")
                if h:
                    highs.append((float(h), d))
            high, high_date = max(highs) if highs else (None, None)
            high_ret = high / entry_px - 1 if high else None
            m = morning.get(code, {})
            rows.append({
                "status": status, "code": code, "name": names.get(code, ""),
                "board": rec.get("board"), "entry_date": entry, "entry_price": entry_px,
                "exit_or_benchmark_date": benchmark_date, "exit_reason": exit_reason,
                "days_held_recorded": rec.get("days_held"), "qty_or_exit_total_qty": total_qty,
                "temp": rec.get("temp"), "prescreen_freshness": freshness,
                "archived_prev_close": cand.get("prev_close") if cand else None,
                "actual_prev_close": actual_prev_close,
                "post_entry_daily_high_through_benchmark": high, "high_date": high_date,
                "post_entry_high_return_pct": 100 * high_ret if high_ret is not None else None,
                "actual_or_benchmark_price": benchmark_px,
                "actual_gross_or_open_close_return_pct": 100 * actual_ret if actual_ret is not None else None,
                "high_to_actual_giveback_pp": 100 * (high_ret - actual_ret) if high_ret is not None and actual_ret is not None else None,
                "morning_1216_high": m.get("price"),
                "morning_1216_return_pct": 100 * (m["price"] / entry_px - 1) if m.get("price") else None,
                "morning_1216_reason": m.get("reason"),
                "note": "日线最高价为事后上界，非可成交收益；开放仓基准为12-15收盘，12-16早盘高另列",
            })
    return rows


def current_target_touch(cal, pos_rows):
    """当前开放仓：既有温度目标是否在 D+1～12-15 被日线/已有分钟棒触及。

    这只是目标限价反事实的触及检查，不代替 SL/到期优先级逐日重放。
    """
    out = []
    for r in pos_rows:
        if r["status"] != "open" or r["temp"] in (None, ""):
            continue
        temp = float(r["temp"])
        target_pct = 0.02 if temp <= 40 else (0.05 if temp > 60 else 0.03)
        cost = float(r["entry_price"])
        raw_target = cost * (1 + target_pct)
        target = round(raw_target + 1e-9, 2)
        ex = "SH" if r["code"].startswith("6") else "SZ"
        p = ROOT / "t_io" / "cache" / "tushare_mins" / f"{r['code']}.{ex}_5min.json"
        bars = read_json(p).get("rows", []) if p.exists() else []
        start_i = {d: i for i, d in enumerate(cal)}[r["entry_date"]] + 1
        valid_dates = set(cal[start_i:])
        valid = [b for b in bars if str(b.get("time", ""))[:10] in valid_dates]
        hits = [b for b in valid if float(b.get("high") or 0) >= target]
        out.append({
            "code": r["code"], "name": r["name"], "board": r["board"],
            "entry_date": r["entry_date"], "entry_price": cost, "temp": temp,
            "target_pct": target_pct, "target_price_raw": raw_target, "target_price_tick": target,
            "daily_high_through_1215": r["post_entry_daily_high_through_benchmark"],
            "daily_high_date": r["high_date"],
            "daily_high_touched_target": (float(r["post_entry_daily_high_through_benchmark"]) >= target
                                           if r["post_entry_daily_high_through_benchmark"] not in (None, "") else None),
            "minute_last_date": max((str(b.get("time", ""))[:10] for b in bars), default=None),
            "minute_bars_in_scope": len(valid), "minute_first_hit": hits[0].get("time") if hits else None,
            "minute_first_hit_high": hits[0].get("high") if hits else None,
            "close_1215": r["actual_or_benchmark_price"],
            "close_1215_return_pct": r["actual_gross_or_open_close_return_pct"],
            "freshness": r["prescreen_freshness"],
            "note": "触及≠保证成交；分钟缓存不足时只证日线触及，不断言具体触及时间",
        })
    return out


def aggregate_position_rows(rows):
    out = {}
    for status in ("open", "closed"):
        for group_name, pred in (
            ("all", lambda r: True),
            ("non_pop", lambda r: r["exit_reason"] in ("horizon_expired", "sl5_deep")),
            ("consumer", lambda r: r["board"] == "大消费"),
            ("fresh", lambda r: r["prescreen_freshness"] == "fresh"),
            ("stale", lambda r: r["prescreen_freshness"] == "stale"),
            ("unknown_freshness", lambda r: r["prescreen_freshness"] == "unknown"),
        ):
            rr = [r for r in rows if r["status"] == status and pred(r)]
            vals = [r["high_to_actual_giveback_pp"] for r in rr if r["high_to_actual_giveback_pp"] is not None]
            rets = [r["actual_gross_or_open_close_return_pct"] for r in rr if r["actual_gross_or_open_close_return_pct"] is not None]
            out[f"{status}_{group_name}"] = {
                "n": len(rr), "with_high": len(vals),
                "mean_actual_gross_or_open_close_return_pct": float(np.mean(rets)) if rets else None,
                "mean_high_to_actual_giveback_pp": float(np.mean(vals)) if vals else None,
                "median_high_to_actual_giveback_pp": float(np.median(vals)) if vals else None,
                "giveback_ge2pp_n": sum(v >= 2 for v in vals),
                "giveback_ge3pp_n": sum(v >= 3 for v in vals),
                "freshness_counts": {x: sum(r["prescreen_freshness"] == x for r in rr)
                                     for x in ("fresh", "stale", "unknown")},
            }
    return out


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    summary_raw, cal, days, ranks, scores = load_inputs()
    print(f"完整交易日样本 {len(days)} 天：{days[0]}～{days[-1]}；已剔周末及 {SNAPSHOT_DATE} forming")
    durations, all_eps = {}, []
    for k in K_HEADS:
        stat, eps = duration_stats(cal, days, ranks, k)
        durations[f"top{k}"] = stat
        all_eps.extend(eps)
        ds = stat["duration_trading_days"]
        print(f"前{k}完整段 n={ds and stat['complete_uncensored_episodes']}："
              f"均值 {ds['mean']:.2f} 中位 {ds['median']:.1f} P75 {ds['p75']:.1f} 最长 {ds['max']} 日；"
              f"≤2日 {ds['le2_days_pct']:.1f}%")
        print("  连续留存：" + "；".join(
            f"H{h}={v['survival_pct']:.1f}%({v['survived']}/{v['eligible_episodes']})"
            for h, v in ((h, stat["survival_after_first_entry"][f"H{h}"]) for h in HS)))

    members, names = board_members_and_names()
    pos_rows = position_rows(cal, names)
    target_rows = current_target_touch(cal, pos_rows)
    write_csv(OUT / "current_open_target_touch.csv", target_rows)
    # 只加载前向研究需要的日期；position_rows 自行读取持仓日线。
    need_dates = set()
    idx = {d: i for i, d in enumerate(cal)}
    for d in days:
        need_dates.add(d)
        for h in HS:
            if idx[d] + h < len(cal):
                need_dates.add(cal[idx[d] + h])
    all_codes = set(m for ss in members.values() for m in ss)
    px = price_panel(all_codes, need_dates)
    forward, event_samples = {}, []
    for k in K_HEADS:
        forward[f"top{k}"], ss = forward_dropout(cal, days, ranks, members, px, k)
        event_samples.extend({**s, "k": k} for s in ss if s["group"] == "dropout")
        for group in ("dropout", "persistent", "new_entry"):
            v = forward[f"top{k}"][group]["H5"]
            if v["days"]:
                print(f"前{k} {group} H5：超额 {v['mean_xs_pct']:+.3f}% "
                      f"t={v['t_xs_by_day']} n={v['days']}日/{v['events']}事件")

    trajectory = []
    # 逐日明确标注交易日/周末/forming。
    cal_all_rows = read_json(CACHE / "index_sh000001.json")["rows"]
    cal_all_set = {str(r["date"])[:10] for r in cal_all_rows}
    for compact in sorted(summary_raw):
        d = f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
        if not ("2026-12-01" <= d <= SNAPSHOT_DATE):
            continue
        item = next((x for x in summary_raw[compact] if x.get("板块") == "大消费"), None)
        if item:
            trajectory.append({"date": d, "rank": item.get("排名"), "avg_score": item.get("平均分"),
                               "limit_up_count": item.get("涨停数"),
                               "is_trading_day": d in cal_all_set,
                               "forming_excluded_from_stats": d == SNAPSHOT_DATE})

    result = {
        "as_of_complete_day": AS_OF, "snapshot_day_excluded": SNAPSHOT_DATE,
        "sample": {"first": days[0], "last": days[-1], "trading_days": len(days),
                   "min_boards": MIN_BOARDS,
                   "heat_definition": "猎手 daily_summary 平均分排名；不是 OSC 买侧昨日大涨家数排名",
                   "weekend_duplicate_snapshots_excluded": True},
        "duration": durations,
        "forward_after_rank_transition": forward,
        "position_high_giveback_aggregates": aggregate_position_rows(pos_rows),
        "limitations": [
            "日线最高价是事后上界，不代表可按最高价成交；本脚本不重放全持有期限价策略。",
            "当前 watchlist 成分回填历史，存在当前成分/幸存者偏差；每个板块至少5只有效价格才计收益。",
            "板块收益按日聚合并减当日全板块横截面均值，不是 OSC 实际持仓收益。",
            "12-16 盘中快照与 forming 日线不进入持续天数或前向收益统计。",
            "预筛新鲜/陈旧仅按存档 prev_close 与真实上一交易日 close 是否一致识别，unknown 不强行归类。",
            "用 daily_summary 收盘排名做卖出必须次日执行；本结果不构成生产改参。",
        ],
    }
    write_json(OUT / "summary.json", result)
    write_csv(OUT / "position_high_giveback.csv", pos_rows)
    write_csv(OUT / "sector_episodes.csv", all_eps)
    write_csv(OUT / "dropout_events.csv", event_samples)
    write_csv(OUT / "consumer_december_trajectory.csv", trajectory)
    write_json(OUT / "consumer_december_trajectory.json", trajectory)
    print(f"产物：{OUT}")


if __name__ == "__main__":
    main()
