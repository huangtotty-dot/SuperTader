# -*- coding: utf-8 -*-
"""候选㊲：全持有期目标限价与板块退潮退出，预注册逐日重放。

只读生产账本、卖侧决策记录和本地行情；只写独立 validation 目录。
预注册：doc/research/2026-12-16_候选㊲_全持有期盈利保护_预注册重放.md
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
BOOK_DIR = ROOT / "t_io" / "state" / "weak_strong_book"
DAILY_DIR = ROOT / "t_io" / "cache" / "daily_kline"
MINS_DIR = ROOT / "t_io" / "cache" / "tushare_mins"
SUMMARY_FP = ROOT / "stock_hunter" / "history" / "daily_summary.json"
OUT = ROOT / "t_io" / "validation" / "osc_profit_protection_replay_20261216"
AS_OF = "2026-12-15"
COST = 0.0006908
TICK = 0.01
MIN_POP = 20
MIN_NONPOP = 20
MIN_P2_EVENTS = 20
MIN_P2_DAYS = 10
MIN_CLUSTER_T = 2.0
WORST_DELTA_FLOOR_PP = -2.0
MDD_TOLERANCE_PP = 0.50


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        value = float(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_json(path: Path, value):
    path.write_text(json.dumps(clean(value), ensure_ascii=False, indent=2,
                               allow_nan=False), encoding="utf-8")


def write_csv(path: Path, rows):
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def number(value):
    try:
        x = float(value)
        return x if math.isfinite(x) and x > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def tstat(values):
    a = np.asarray([float(v) for v in values if v is not None and math.isfinite(v)])
    if len(a) < 3:
        return None
    sd = float(a.std(ddof=1))
    return float(a.mean() / (sd / math.sqrt(len(a)))) if sd > 0 else None


def mdd_daily(rows, key):
    by_day = defaultdict(list)
    for r in rows:
        by_day[r["actual_exit_date"]].append(float(r[key]))
    curve, peak, worst = 0.0, 0.0, 0.0
    for day in sorted(by_day):
        curve += 100.0 * float(np.mean(by_day[day]))
        peak = max(peak, curve)
        worst = max(worst, peak - curve)
    return worst


def metrics(rows, prefix):
    if not rows:
        return {"n": 0}
    a = np.asarray([r["a_net"] for r in rows], dtype=float)
    p = np.asarray([r[prefix + "_net"] for r in rows], dtype=float)
    d = (p - a) * 100.0
    by_day = defaultdict(list)
    for r, delta in zip(rows, d):
        by_day[r["actual_exit_date"]].append(float(delta))
    day_deltas = [float(np.mean(by_day[k])) for k in sorted(by_day)]
    return {
        "n": len(rows), "pop_n": sum(r["actual_reason"] == "pop_sell" for r in rows),
        "nonpop_n": sum(r["actual_reason"] != "pop_sell" for r in rows),
        "fresh_n": sum(r["freshness"] == "fresh" for r in rows),
        "a_mean_net_pct": float(a.mean() * 100),
        "candidate_mean_net_pct": float(p.mean() * 100),
        "delta_mean_pp": float(d.mean()), "delta_median_pp": float(np.median(d)),
        "delta_min_pp": float(d.min()), "delta_max_pp": float(d.max()),
        "improved_n": int((d > 0).sum()), "worsened_n": int((d < 0).sum()),
        "unchanged_n": int((d == 0).sum()), "naive_trade_t": tstat(d),
        "cluster_days": len(day_deltas), "cluster_delta_mean_pp": float(np.mean(day_deltas)),
        "cluster_t": tstat(day_deltas),
        "a_mdd_pp": mdd_daily(rows, "a_net"),
        "candidate_mdd_pp": mdd_daily(rows, prefix + "_net"),
    }


def target_pct(temp):
    try:
        t = float(temp)
    except (TypeError, ValueError, OverflowError):
        return 0.03
    return 0.02 if t <= 40 else (0.05 if t > 60 else 0.03)


def suffix(code):
    if code.startswith(("6", "9")):
        return ".SH"
    if code.startswith(("4", "8")):
        return ".BJ"
    return ".SZ"


def load_calendar():
    rows = read_json(DAILY_DIR / "index_sh000001.json", {})["rows"]
    return [str(r["date"])[:10] for r in rows if str(r["date"])[:10] <= AS_OF]


def load_bars(code):
    raw = read_json(MINS_DIR / f"{code}{suffix(code)}_5min.json", {}) or {}
    by_date = {}
    for row in raw.get("rows") or []:
        time = str(row.get("time") or "")
        values = {k: number(row.get(k)) for k in ("open", "high", "low", "close")}
        if len(time) < 16 or any(v is None for v in values.values()):
            continue
        if values["high"] < values["low"]:
            continue
        by_date.setdefault(time[:10], []).append({"time": time, **values})
    for rows in by_date.values():
        rows.sort(key=lambda r: r["time"])
    return by_date


def expected_times(pop_day=False):
    morning = [f"09:{m:02d}" for m in range(35, 60, 5)] + [f"10:{m:02d}" for m in range(0, 60, 5)]
    morning += [f"11:{m:02d}" for m in range(0, 31, 5)]
    if pop_day:
        return morning[:6]
    afternoon = [f"13:{m:02d}" for m in range(5, 60, 5)] + [f"14:{m:02d}" for m in range(0, 51, 5)]
    return morning + afternoon


def limit_fill(rows, target):
    for bar in rows:
        if bar["high"] >= target + TICK - 1e-9:
            return max(target, bar["open"]), bar["time"]
    return None, None


def load_close_decisions():
    out = {}
    for fp in BOOK_DIR.glob("sells_close_2026-*.json"):
        date = fp.stem[-10:]
        if date > AS_OF:
            continue
        payload = read_json(fp, {}) or {}
        for row in payload.get("sells") or []:
            code = str(row.get("code") or "")
            entry = str(row.get("entry_date") or "")
            if code and entry:
                out[(code, entry, date)] = {
                    "price": number(row.get("price")), "reason": row.get("reason"),
                    "days_held": row.get("days_held"), "source_file": fp.name,
                }
    return out


def load_ranks(calendar):
    raw = read_json(SUMMARY_FP, {}) or {}
    cal_set = set(calendar)
    ranks = {}
    for compact, items in raw.items():
        if len(compact) != 8 or not compact.isdigit():
            continue
        day = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
        if day > AS_OF or day not in cal_set or len(items) < 16:
            continue
        ranks[day] = {str(x.get("板块") or "").strip(): int(x.get("排名") or 9999)
                      for x in items if str(x.get("板块") or "").strip()}
    return ranks


def baseline_rows(calendar):
    book = read_json(BOOK_DIR / "positions.json", {}) or {}
    cal_idx = {d: i for i, d in enumerate(calendar)}
    rows, invalid = [], []
    for code, rec in (book.get("closed") or {}).items():
        entry_date = str(rec.get("entry_date") or "")
        entry = number(rec.get("entry_price"))
        exits = list(rec.get("partial_exits") or [])
        if number(rec.get("exit_price")) and rec.get("exit_qty"):
            exits.append({"price": rec["exit_price"], "qty": rec["exit_qty"]})
        valid_exits = [(number(x.get("price")), number(x.get("qty")), str(x.get("date") or ""))
                       for x in exits]
        exit_date = str(rec.get("exit_date") or "")
        reason = str(rec.get("exit_reason") or "")
        base = {"code": str(code), "entry_date": entry_date, "entry_price": entry,
                "board": str(rec.get("board") or ""), "temp": rec.get("temp"),
                "dev20": rec.get("dev20"), "actual_exit_date": exit_date,
                "actual_reason": reason}
        if (not entry or entry_date not in cal_idx or not exit_date or exit_date > AS_OF
                or not valid_exits or any(p is None or q is None for p, q, _ in valid_exits)
                or any(d and d != exit_date for _, _, d in valid_exits)
                or reason not in ("pop_sell", "sl5_deep", "horizon_expired")):
            invalid.append({**base, "arm": "both", "status": "invalid_baseline",
                            "detail": "缺结构化同日退出价/量，或退出原因非现行三类"})
            continue
        qty = sum(q for _, q, _ in valid_exits)
        weighted = sum(p * q for p, q, _ in valid_exits) / qty
        daily = read_json(DAILY_DIR / f"{code}.json", {}) or {}
        daily_rows = {str(x.get("date"))[:10]: x for x in daily.get("rows") or []}
        prev_day = calendar[cal_idx[entry_date] - 1] if cal_idx[entry_date] > 0 else None
        actual_prev = number((daily_rows.get(prev_day) or {}).get("close")) if prev_day else None
        cand = (read_json(BOOK_DIR / f"prescreen_{entry_date}.json", {}) or {}).get("candidates") or {}
        archived = number((cand.get(code) or {}).get("prev_close"))
        freshness = "unknown" if archived is None or actual_prev is None else (
            "fresh" if abs(archived - actual_prev) < 1e-6 else "stale")
        tp = target_pct(rec.get("temp"))
        rows.append({**base, "qty_total": qty, "a_price": weighted,
                     "a_net": weighted / entry - 1 - COST,
                     "freshness": freshness, "archived_prev_close": archived,
                     "actual_prev_close": actual_prev, "target_pct": tp,
                     "target_price": round(entry * (1 + tp) + 1e-9, 2),
                     "actual_exit_legs": len(valid_exits)})
    open_rows = []
    for code, rec in (book.get("open") or {}).items():
        open_rows.append({"code": str(code), "entry_date": rec.get("entry_date"),
                          "entry_price": rec.get("entry_price"), "board": rec.get("board"),
                          "temp": rec.get("temp"), "target_pct": target_pct(rec.get("temp")),
                          "status": "open_right_censored", "as_of": AS_OF})
    return rows, invalid, open_rows, book


def original_rule(rec, day, held, price):
    temp = rec.get("temp")
    weak = False
    try:
        weak = float(temp) <= 40
    except (TypeError, ValueError, OverflowError):
        pass
    hold_days = 3 if weak and temp is not None else 5
    stop_pct = 0.03 if weak and temp is not None else 0.05
    try:
        deep = float(rec.get("dev20")) < -0.07
    except (TypeError, ValueError, OverflowError):
        deep = False
    deep_eff = deep or (weak and temp is not None)
    if held >= hold_days:
        return "horizon_expired"
    if deep_eff and price < rec["entry_price"] * (1 - stop_pct):
        return "sl5_deep"
    return "hold"


def replay_p1(rows, calendar, decisions):
    idx = {d: i for i, d in enumerate(calendar)}
    valid, invalid, traces = [], [], []
    for rec in rows:
        code, entry_date, actual_exit = rec["code"], rec["entry_date"], rec["actual_exit_date"]
        bars = load_bars(code)
        pop = rec["actual_reason"] == "pop_sell"
        end_i = idx[actual_exit]
        result, failure = None, None
        for day_i in range(idx[entry_date] + 1, end_i + 1):
            day = calendar[day_i]
            is_pop_day = pop and day == actual_exit
            expected = expected_times(pop_day=is_pop_day)
            day_bars = bars.get(day) or []
            by_time = {r["time"][11:16]: r for r in day_bars}
            missing = [t for t in expected if t not in by_time]
            if missing:
                failure = {"status": "invalid_coverage", "detail": f"{day} 缺5分钟棒 {len(missing)}个"}
                traces.append({"code": code, "entry_date": entry_date, "date": day,
                               "arm": "P1", "status": "invalid_coverage",
                               "missing_bar_count": len(missing), "missing_first": missing[0]})
                break
            scan = [by_time[t] for t in expected]
            px, tm = limit_fill(scan, rec["target_price"])
            trace = {"code": code, "entry_date": entry_date, "date": day, "arm": "P1",
                     "bars": len(scan), "target_price": rec["target_price"],
                     "limit_hit": px is not None, "limit_fill_time": tm}
            if px is not None:
                result = {"p1_price": px, "p1_exit_date": day, "p1_exit_time": tm,
                          "p1_reason": "target_limit", "p1_price_source": "tushare_5min",
                          "p1_same_day_baseline_assumption": False}
                traces.append({**trace, "status": "target_limit"})
                break
            if is_pop_day:
                result = {"p1_price": rec["a_price"], "p1_exit_date": day,
                          "p1_exit_time": "10:00", "p1_reason": "pop_sell",
                          "p1_price_source": "actual_baseline_same_day",
                          "p1_same_day_baseline_assumption": rec["actual_exit_legs"] > 1}
                traces.append({**trace, "status": "original_pop_exit"})
                break
            decision = decisions.get((code, entry_date, day))
            if not decision or decision["price"] is None:
                failure = {"status": "invalid_coverage", "detail": f"{day} 缺14:50原决策价"}
                traces.append({**trace, "status": "invalid_close_decision"})
                break
            held = day_i - idx[entry_date]
            reason = original_rule(rec, day, held, decision["price"])
            trace.update(close_decision_price=decision["price"], close_rule_reason=reason,
                         close_decision_source=decision["source_file"], days_held=held)
            if reason != "hold":
                if day != actual_exit or reason != rec["actual_reason"]:
                    failure = {"status": "invalid_baseline_trajectory",
                               "detail": f"{day} 原规则应{reason}，与真实退出轨迹不一致"}
                    traces.append({**trace, "status": failure["status"]})
                    break
                result = {"p1_price": rec["a_price"], "p1_exit_date": day,
                          "p1_exit_time": "14:50", "p1_reason": reason,
                          "p1_price_source": "actual_baseline_same_day",
                          "p1_same_day_baseline_assumption": True}
                traces.append({**trace, "status": "original_close_exit"})
                break
            traces.append({**trace, "status": "hold"})
        if failure:
            invalid.append({**rec, "arm": "P1", **failure})
        elif result is None:
            invalid.append({**rec, "arm": "P1", "status": "invalid_coverage",
                            "detail": "未形成可结算反事实退出"})
        else:
            p1_net = result["p1_price"] / rec["entry_price"] - 1 - COST
            valid.append({**rec, **result, "p1_net": p1_net,
                          "p1_delta_pp": 100 * (p1_net - rec["a_net"])})
    return valid, invalid, traces


def replay_p2(rows, calendar, ranks):
    idx = {d: i for i, d in enumerate(calendar)}
    observed = sorted(ranks)
    valid, invalid, no_event = [], [], []
    for rec in rows:
        code, board = rec["code"], rec["board"]
        event = None
        for j in range(1, len(observed)):
            prev, day = observed[j - 1], observed[j]
            if day < rec["entry_date"] or idx[day] - idx[prev] != 1:
                continue
            old_rank = ranks[prev].get(board)
            new_rank = ranks[day].get(board)
            if old_rank is None or new_rank is None or not (old_rank <= 5 < new_rank):
                continue
            if idx[day] + 1 >= len(calendar):
                continue
            execution = calendar[idx[day] + 1]
            if execution <= rec["entry_date"]:
                continue
            if execution > rec["actual_exit_date"]:
                break
            event = {"signal_date": day, "rank_prev": old_rank, "rank_dropout": new_rank,
                     "p2_exit_date": execution}
            break
        if event is None:
            no_event.append({**rec, "arm": "P2", "status": "no_dropout_before_actual_exit"})
            continue
        bars = load_bars(code).get(event["p2_exit_date"]) or []
        bar10 = next((b for b in bars if b["time"][11:16] == "10:00"), None)
        if bar10 is None:
            invalid.append({**rec, **event, "arm": "P2", "status": "missing_10am_price",
                            "detail": "真实5分钟缓存无10:00棒"})
            continue
        px = bar10["close"]
        p2_net = px / rec["entry_price"] - 1 - COST
        valid.append({**rec, **event, "p2_price": px, "p2_exit_time": "10:00",
                      "p2_reason": "sector_dropout_top5", "p2_price_source": "tushare_5min_close",
                      "p2_net": p2_net, "p2_delta_pp": 100 * (p2_net - rec["a_net"])})
    return valid, invalid, no_event


def heat_cycles(rows, calendar, ranks):
    if not rows:
        return 0
    first, last = min(r["entry_date"] for r in rows), max(r["actual_exit_date"] for r in rows)
    active, complete = set(), 0
    days = sorted(ranks)
    prev = None
    for day in days:
        if day < first or day > last:
            continue
        if prev and calendar.index(day) - calendar.index(prev) != 1:
            active = set()
        current = {b for b, rank in ranks[day].items() if rank <= 5}
        if prev:
            complete += len(active - current)
        active = current
        prev = day
    return complete


def gate(rows, prefix, arm):
    fresh = [r for r in rows if r["freshness"] == "fresh"]
    m = metrics(fresh, prefix)
    if arm == "P1":
        sample_ok = m.get("pop_n", 0) >= MIN_POP and m.get("nonpop_n", 0) >= MIN_NONPOP
        sample_text = f"fresh pop {m.get('pop_n', 0)}/20，非 pop {m.get('nonpop_n', 0)}/20"
    else:
        sample_ok = m.get("n", 0) >= MIN_P2_EVENTS and m.get("cluster_days", 0) >= MIN_P2_DAYS
        # P2 独立性另按 signal_date 计算；这里先占位，main 中覆盖。
        sample_ok = sample_ok and len({r["signal_date"] for r in fresh}) >= MIN_P2_DAYS
        sample_text = f"fresh退潮 {m.get('n', 0)}/20，触发日 {len({r['signal_date'] for r in fresh})}/10"
    heat_ok = bool(fresh) and len({r["actual_exit_date"] for r in fresh}) > 0
    checks = {
        "sample": sample_ok,
        "mean_positive": m.get("delta_mean_pp") is not None and m["delta_mean_pp"] > 0,
        "cluster_t": m.get("cluster_t") is not None and m["cluster_t"] >= MIN_CLUSTER_T,
        "median_nonnegative": m.get("delta_median_pp") is not None and m["delta_median_pp"] >= 0,
        "worst_tail": m.get("delta_min_pp") is not None and m["delta_min_pp"] >= WORST_DELTA_FLOOR_PP,
        "mdd": (m.get("candidate_mdd_pp") is not None
                and m["candidate_mdd_pp"] <= m["a_mdd_pp"] + MDD_TOLERANCE_PP),
        "heat_cycle": heat_ok,
    }
    verdict = "eligible_for_independent_review" if all(checks.values()) else (
        "insufficient_evidence" if not sample_ok else "not_advanced")
    return {"arm": arm, "fresh_metrics": m, "sample_text": sample_text,
            "checks": checks, "verdict": verdict,
            "production_change_authorized": False,
            "next": "独立执行复核与受控paper设计" if all(checks.values()) else "仅启动独立前向影子，真实委托不改"}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    calendar = load_calendar()
    rows, baseline_invalid, open_rows, book = baseline_rows(calendar)
    decisions = load_close_decisions()
    ranks = load_ranks(calendar)
    p1, p1_invalid, p1_trace = replay_p1(rows, calendar, decisions)
    p2, p2_invalid, p2_no_event = replay_p2(rows, calendar, ranks)
    # CSV 增量与汇总统一为候选净收益减 A 净收益，禁止使用价格比值代替收益差。
    assert all(math.isclose(r["p1_delta_pp"], 100 * (r["p1_net"] - r["a_net"]),
                            rel_tol=0, abs_tol=1e-9) for r in p1)
    assert all(math.isclose(r["p2_delta_pp"], 100 * (r["p2_net"] - r["a_net"]),
                            rel_tol=0, abs_tol=1e-9) for r in p2)
    all_invalid = baseline_invalid + p1_invalid + p2_invalid

    p1_groups, p2_groups = {}, {}
    for name, pred in (
        ("all", lambda r: True), ("fresh", lambda r: r["freshness"] == "fresh"),
        ("stale", lambda r: r["freshness"] == "stale"),
        ("unknown", lambda r: r["freshness"] == "unknown"),
        ("pop", lambda r: r["actual_reason"] == "pop_sell"),
        ("nonpop", lambda r: r["actual_reason"] != "pop_sell"),
        ("consumer", lambda r: r["board"] == "大消费"),
    ):
        p1_groups[name] = metrics([r for r in p1 if pred(r)], "p1")
        p2_groups[name] = metrics([r for r in p2 if pred(r)], "p2")
    p1_gate = gate(p1, "p1", "P1")
    p2_gate = gate(p2, "p2", "P2")
    heat_n = heat_cycles(rows, calendar, ranks)
    for g in (p1_gate, p2_gate):
        g["complete_heat_cycles_in_baseline_window"] = heat_n
        g["checks"]["heat_cycle"] = heat_n >= 1
        if not g["checks"]["heat_cycle"]:
            g["verdict"] = "insufficient_evidence"
        elif g["verdict"] == "eligible_for_independent_review" and not all(g["checks"].values()):
            g["verdict"] = "not_advanced"

    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "as_of_complete_day": AS_OF, "cost_roundtrip": COST,
        "preregistered": "doc/research/2026-12-16_候选㊲_全持有期盈利保护_预注册重放.md",
        "ledger_updated_at": book.get("updated_at"),
        "baseline": {"closed_total": len((book.get("closed") or {})),
                     "valid_structured": len(rows), "invalid": len(baseline_invalid),
                     "open_censored": len(open_rows),
                     "pop": sum(r["actual_reason"] == "pop_sell" for r in rows),
                     "nonpop": sum(r["actual_reason"] != "pop_sell" for r in rows),
                     "freshness": {k: sum(r["freshness"] == k for r in rows)
                                   for k in ("fresh", "stale", "unknown")}},
        "p1": {"valid": len(p1), "invalid": len(p1_invalid), "groups": p1_groups, "gate": p1_gate},
        "p2": {"valid": len(p2), "invalid": len(p2_invalid), "no_event": len(p2_no_event),
               "groups": p2_groups, "gate": p2_gate},
        "limitations": [
            "历史反事实不是前向自然影子；5分钟high>=target+0.01仍假设全量成交，不含排队与部分成交。",
            "未成交后沿用原同日真实退出价是明确标注的同日出假设，不是新增可验证成交。",
            "P2使用账本当时板块标签与EOD排名，但历史分钟缓存缺失的触发不得补价。",
            "任一eligible结论仍需独立复核与受控paper；本脚本永不授权真实委托。",
        ],
        "input_manifest": {str(p.relative_to(ROOT)): sha256(p) for p in
                           (BOOK_DIR / "positions.json", SUMMARY_FP, DAILY_DIR / "index_sh000001.json")},
    }
    write_json(OUT / "summary.json", summary)
    write_csv(OUT / "p1_pairs.csv", p1)
    write_csv(OUT / "p1_daily_trace.csv", p1_trace)
    write_csv(OUT / "p2_pairs.csv", p2)
    write_csv(OUT / "invalid_samples.csv", all_invalid)
    write_csv(OUT / "p2_no_event.csv", p2_no_event)
    write_csv(OUT / "open_censored.csv", open_rows)

    def verdict_text(g):
        m = g["fresh_metrics"]
        if not m.get("n"):
            return "无 fresh 有效样本"
        return (f"{g['sample_text']}；P−A 均值 {m['delta_mean_pp']:+.3f}pp，"
                f"中位 {m['delta_median_pp']:+.3f}pp，聚簇t={m['cluster_t']}，"
                f"最差 {m['delta_min_pp']:+.3f}pp，MDD {m['candidate_mdd_pp']:.2f}/{m['a_mdd_pp']:.2f}pp")

    decision = f"""# 候选㊲重放裁决（机器生成）

- 数据截止：{AS_OF}；账本更新时间：{book.get('updated_at')}。
- 结构化已结算：{len(rows)}；P1 有效/无效：{len(p1)}/{len(p1_invalid)}；P2 有效/缺价/无事件：{len(p2)}/{len(p2_invalid)}/{len(p2_no_event)}。
- P1：**{p1_gate['verdict']}**。{verdict_text(p1_gate)}
- P2：**{p2_gate['verdict']}**。{verdict_text(p2_gate)}
- 真实生产卖侧：**未获本重放授权改动**。下一步：{p1_gate['next']}。

详细数字见 `summary.json`；缺棒和无效基线全部见 `invalid_samples.csv`，开放仓只见 `open_censored.csv`。
"""
    (OUT / "decision.md").write_text(decision, encoding="utf-8")
    print(decision)
    print(f"产物：{OUT}")
    # 关键不变量：任何有效 P1 都必须有真实反事实退出；缺失不得静默回退。
    assert all(r.get("p1_exit_date") and r.get("p1_price") for r in p1)
    assert all(r.get("p2_exit_date") and r.get("p2_price") for r in p2)
    assert not any(r.get("status") == "invalid_coverage" and r in p1 for r in p1_invalid)


if __name__ == "__main__":
    main()
