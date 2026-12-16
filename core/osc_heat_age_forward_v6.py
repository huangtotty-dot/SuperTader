# -*- coding: utf-8 -*-
"""OSC V6 前向覆盖：冻结年龄先验的只读逐日记录与保留集隔离。

不产生订单、不修改真实账本；未来标签只允许留在 V5 原始产物，不能进入年龄映射。
"""
from __future__ import annotations

from core import osc_heat_age_p1_v6 as V6
from core import osc_heat_survival_v5 as V5

VERSION = "osc-heat-age-forward-v6.1"
RESERVED_ENTRY_START = "2026-12-16"
HISTORICAL_AS_OF = "2026-12-15"
SIGNAL_HHMM = "10:00"
NEXT_HHMM = "10:05"
TICK = 0.01


def config(model):
    return {
        "version": VERSION,
        "decision_version": V6.VERSION,
        "model_version": V6.MODEL_VERSION,
        "reserved_entry_start": RESERVED_ENTRY_START,
        "historical_as_of": HISTORICAL_AS_OF,
        "signal_time": SIGNAL_HHMM,
        "next_bar_time": NEXT_HHMM,
        "frozen_age_model": model,
        "probability_threshold_strictly_below": V6.THRESHOLD,
        "late_start_is_natural": False,
        "open_positions_can_pair": False,
        "pre_reserved_can_count_independent": False,
        "production_change_authorized": False,
        "live_hook_connected": False,
    }


def position_key(row):
    return "%s|%s" % (row["code"], row["entry_date"])


def cohort_for_entry(entry_date):
    return "reserved" if str(entry_date) >= RESERVED_ENTRY_START else "coverage_only_pre_reserved"


def independent_eligible(row):
    return (str(row.get("entry_date")) >= RESERVED_ENTRY_START
            and row.get("freshness") == "fresh")


def load_age_map(summary_path, calendar_path, as_of):
    """只用截至 as_of 的完整 EOD 重建年龄；模型本身保持 V5 冻结版本。"""
    cal, days, panel, ingest = V5.load_panel(summary_path, calendar_path, as_of=as_of)
    episodes = V5.build_episodes(cal, days, panel, 5)
    rows = V5.build_board_day_rows(cal, days, panel, episodes, 5)
    return V6.safe_age_map(rows), {"first_day": days[0], "last_day": days[-1],
                                   "valid_days": len(days), "ingest": ingest}


def _p1_fill(records, target):
    """与历史 P1 相同的目标限价检查，仅扫描 10:00 及以前。"""
    for bar in records:
        hhmm = bar["time"][11:16]
        if hhmm > SIGNAL_HHMM:
            break
        if bar["high"] >= float(target) + TICK - 1e-9:
            return max(float(target), float(bar["open"])), bar["time"]
    return None, None


def _actual_for(book, code, entry_date):
    rec = ((book or {}).get("closed") or {}).get(str(code)) or {}
    if str(rec.get("entry_date") or "") == str(entry_date):
        return rec
    return {}


def daily_coverage(plan, book, date, calendar, age_map, model, frames, completed=None):
    """记录计划内持仓在 10:00 的当时已知年龄；不在收盘后改写信号时点。

    completed 只应含当前日期以前的事件。调用方负责过滤，同日重跑由原始棒复现。
    """
    completed = completed or {}
    idx = {day: i for i, day in enumerate(calendar)}
    output = []
    for original in plan.get("positions") or []:
        row = dict(original)
        code, entry_date = str(row["code"]), str(row["entry_date"])
        key = position_key(row)
        base = {
            "key": key, "code": code, "entry_date": entry_date, "board": row.get("board"),
            "record_date": str(date), "cohort": cohort_for_entry(entry_date),
            "plan_natural": bool(plan.get("natural")), "plan_late_start": bool(plan.get("late_start")),
            "production_action": "NONE", "v6_price": None, "v6_exit_date": None,
            "v6_signal_time": None, "v6_next_bar_time": None,
        }
        if str(date) not in idx or entry_date not in idx:
            output.append({**base, "coverage_status": "invalid_calendar", "v6_status": "invalid_calendar"})
            continue
        held = idx[str(date)] - idx[entry_date]
        signal = V6.evaluate_age_signal(str(date), SIGNAL_HHMM, held, str(row.get("board") or ""),
                                        calendar, age_map, model, entry_date=entry_date)
        base.update({"held_trading_day": held, "sector_eod_date": signal.get("sector_eod_date"),
                     "sector_age": signal.get("sector_age"),
                     "sector_age_left_censored": signal.get("sector_age_left_censored"),
                     "sector_h2_probability": signal.get("sector_h2_probability"),
                     "coverage_status": signal["status"]})
        actual = _actual_for(book, code, entry_date)
        actual_pop = (str(actual.get("exit_date") or "") == str(date)
                      and actual.get("exit_reason") == "pop_sell")
        prior = completed.get(key) or {}
        frame = frames.get(code)
        records = [] if frame is None else frame.to_dict("records")
        by_time = {r["time"]: r for r in records}
        signal_bar = by_time.get(f"{date} {SIGNAL_HHMM}:00")
        next_bar = by_time.get(f"{date} {NEXT_HHMM}:00")
        p1_price, p1_time = (None, None)
        if row.get("p1_active", True):
            day_records = sorted((r for r in records if r["time"][:10] == str(date)
                                  and r["time"][11:16] <= SIGNAL_HHMM), key=lambda r: r["time"])
            p1_price, p1_time = _p1_fill(day_records, row["target_px"])
        base.update({"p1_price_before_or_at_1000": p1_price, "p1_fill_time_before_or_at_1000": p1_time})
        if actual_pop:
            status = "actual_pop_before_next_bar"
        elif not row.get("p1_active", True):
            status = "p1_completed_prior"
        elif prior:
            status = "v6_completed_prior"
            base.update({"v6_price": prior.get("price"), "v6_exit_date": prior.get("date"),
                         "v6_signal_time": prior.get("signal_time"),
                         "v6_next_bar_time": prior.get("next_bar_time")})
        elif p1_price is not None:
            status = "p1_target_priority"
        elif signal_bar is None or next_bar is None:
            status = "invalid_coverage_missing_1000_or_1005"
        elif signal["signal"] != V6.RULE:
            status = "age_observed_hold" if signal["status"] == "ok" else "age_unavailable_no_signal"
        elif not V6.next_bar_sell_feasible(signal_bar, next_bar):
            status = "locked_sell_skip"
        else:
            status = "hypothetical_age_next_open"
            base.update({"v6_price": float(next_bar["open"]), "v6_exit_date": str(date),
                         "v6_signal_time": f"{date} {SIGNAL_HHMM}:00",
                         "v6_next_bar_time": f"{date} {NEXT_HHMM}:00"})
        output.append({**base, "v6_status": status})
    return output


def update_completed(existing, coverage_rows, date):
    """同日重跑保留首次事件；后续日期不得重复开仓。"""
    output = {key: dict(value) for key, value in (existing or {}).items()
              if str((value or {}).get("date") or "") != str(date)}
    for row in coverage_rows:
        if row.get("v6_status") == "hypothetical_age_next_open" and row["key"] not in output:
            output[row["key"]] = {"date": row["v6_exit_date"], "price": row["v6_price"],
                                  "signal_time": row["v6_signal_time"],
                                  "next_bar_time": row["v6_next_bar_time"],
                                  "cohort": row["cohort"]}
    return output


def independent_progress(rows):
    values = [r for r in rows if independent_eligible(r)]
    days = {r["actual_exit_date"] for r in values}
    pop = sum(r["actual_reason"] == "pop_sell" for r in values)
    nonpop = len(values) - pop
    return {
        "paired_fresh_n": len(values), "pop_n": pop, "nonpop_n": nonpop,
        "actual_exit_days": len(days),
        "gates": {"paired_at_least_30": len(values) >= 30,
                  "pop_at_least_10": pop >= 10, "nonpop_at_least_10": nonpop >= 10,
                  "actual_exit_days_at_least_15": len(days) >= 15},
        "status": "insufficient_new_settled_samples",
        "performance_verdict_allowed": False,
    }
