# -*- coding: utf-8 -*-
"""OSC ORF-1：Opening Range Failure 阶段 0 纯函数（数据预审与事件覆盖）。

只使用入场日 09:35..10:00 已完成六根 5 分钟棒定义唯一开盘区间，并在 D+1..D+5
观察窗口内按唯一状态机产生首次 ORF_RECLAIM_FAILURE。本模块不计算任何收益、
标签、IC、t、MDD 或成本情景。
"""
from __future__ import annotations

import math

VERSION = "osc-orf-1-data-audit-v1"
SCHEMA = "osc-orf-1.v1"

OPENING_CLOCKS = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")
# 与既有冻结 5min 日时钟一致：09:35..11:30、13:05..14:50（09:30 快照不使用）
ALL_DAY_CLOCKS = tuple(
    [f"09:{m:02d}" for m in range(35, 60, 5)]
    + [f"10:{m:02d}" for m in range(0, 60, 5)]
    + [f"11:{m:02d}" for m in range(0, 31, 5)]
    + [f"13:{m:02d}" for m in range(5, 60, 5)]
    + [f"14:{m:02d}" for m in range(0, 51, 5)]
)
ACTION_END_CLOCK = "14:35"
ACTION_CLOCKS = tuple(c for c in ALL_DAY_CLOCKS if c <= ACTION_END_CLOCK)
D1_STATE_CLOCKS = tuple(c for c in ACTION_CLOCKS if c >= "10:05")
D2_D5_STATE_CLOCKS = ACTION_CLOCKS
MFE_PRE_CLOCKS = OPENING_CLOCKS
NEXT_CLOCK_MAP = {
    ALL_DAY_CLOCKS[i]: ALL_DAY_CLOCKS[i + 1]
    for i in range(len(ALL_DAY_CLOCKS) - 1)
}
LOW_MFE_THRESHOLD = 0.02
HORIZON_DAYS = 5
BREAK_RULE = "close[t] < OR_LOW"
RECLAIM_FAILURE_RULE = "high[t] >= OR_LOW and close[t] < OR_LOW"
RECLAIM_SUCCESS_RULE = "high[t] >= OR_LOW and close[t] >= OR_LOW"
EVENT_NAME = "ORF_RECLAIM_FAILURE"

SIMULATION_TIME = "2026-12-17 23:59:59"
STRICT_PIT_DAYS_REQUIRED = 23
CANDIDATE_ROWS_REQUIRED = 513
RANGE_COVERAGE_MIN = 0.95

BLOCKS = (
    ("E1", "2026-10-19", "2026-11-13", "TRAIN", 13),
    ("E2", "2026-11-16", "2026-11-27", "VALIDATION", 4),
    ("E3", "2026-11-30", "2026-12-17", "VALIDATION", 6),
)
COVERAGE_GATE_MINIMUMS = {
    "all_events": 40,
    "all_event_entry_dates": 12,
    "train_events": 12,
    "train_event_entry_dates": 5,
    "validation_events": 12,
    "validation_event_entry_dates": 5,
    "e2_event_entry_dates": 3,
    "e3_event_entry_dates": 3,
    "low_mfe_events": 20,
    "low_mfe_event_entry_dates": 8,
}


def block_for_date(date: str):
    for name, start, end, role, _days in BLOCKS:
        if start <= str(date) <= end:
            return name, role
    return None, None


def _finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def bar_problem(bar) -> str | None:
    """5 分钟棒 OHLC 合法性；非正、非有限、high<low、开收越界均 invalid。"""
    if not isinstance(bar, dict):
        return "missing_bar"
    values = {}
    for key in ("open", "high", "low", "close"):
        number = _finite(bar.get(key))
        if number is None:
            return "non_finite_or_missing_ohlc"
        if number <= 0:
            return "ohlc_not_positive"
        values[key] = number
    if values["high"] < values["low"]:
        return "high_below_low"
    if not (values["low"] <= values["open"] <= values["high"]):
        return "open_outside_high_low"
    if not (values["low"] <= values["close"] <= values["high"]):
        return "close_outside_high_low"
    return None


def bar_minute_key(bar) -> str:
    raw = str((bar or {}).get("time") or "").strip().replace("T", " ")
    if len(raw) >= 16:
        return raw[:16]
    return raw


def index_bars(rows) -> dict:
    """按分钟键分组，保留重复行供 duplicate/invalid 审计，不做静默覆盖。"""
    by = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        key = bar_minute_key(row)
        if not key:
            continue
        by.setdefault(key, []).append(row)
    return by


def unique_valid_bar(by_key, date: str, clock: str):
    key = f"{date} {clock}"
    rows = (by_key or {}).get(key) or []
    if not rows:
        return None, "missing_bar", f"missing:{date} {clock}"
    if len(rows) > 1:
        return None, "duplicate_bar", f"duplicate:{date} {clock}:n={len(rows)}"
    problem = bar_problem(rows[0])
    if problem:
        return None, "invalid_bar", f"invalid:{date} {clock}:{problem}"
    return rows[0], None, None


def compute_opening_range(entry_date: str, by_key) -> dict:
    """仅用入场日 09:35..10:00 六根已完成棒；缺/重/非法即 insufficient。"""
    bars = []
    reasons = []
    missing = []
    duplicates = []
    invalid = []
    found = 0
    valid_n = 0
    for clock in OPENING_CLOCKS:
        key = f"{entry_date} {clock}"
        rows = (by_key or {}).get(key) or []
        if not rows:
            missing.append(clock)
            reasons.append(f"missing_{clock}")
            continue
        found += 1
        if len(rows) > 1:
            duplicates.append(clock)
            reasons.append(f"duplicate_{clock}:n={len(rows)}")
            continue
        problem = bar_problem(rows[0])
        if problem:
            invalid.append(f"{clock}:{problem}")
            reasons.append(f"invalid_{clock}:{problem}")
            continue
        valid_n += 1
        bars.append(rows[0])
    entry_ref = None
    if len(bars) == len(OPENING_CLOCKS):
        close_1000 = _finite(bars[-1].get("close"))
        if close_1000 is not None and close_1000 > 0:
            entry_ref = close_1000
        else:
            reasons.append("entry_ref_non_positive")
    if reasons or entry_ref is None or len(bars) != len(OPENING_CLOCKS):
        return {
            "entry_date": str(entry_date),
            "range_status": "insufficient",
            "status_reasons": sorted(set(reasons)) or ["opening_range_incomplete"],
            "bars_required": len(OPENING_CLOCKS),
            "bars_found": found,
            "bars_valid": valid_n,
            "missing_clocks": missing,
            "duplicate_clocks": duplicates,
            "invalid_clocks": invalid,
            "OR_HIGH": None,
            "OR_LOW": None,
            "zero_range": False,
            "entry_ref": entry_ref,
        }
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    or_high = max(highs)
    or_low = min(lows)
    return {
        "entry_date": str(entry_date),
        "range_status": "complete",
        "status_reasons": [],
        "bars_required": len(OPENING_CLOCKS),
        "bars_found": found,
        "bars_valid": valid_n,
        "missing_clocks": [],
        "duplicate_clocks": [],
        "invalid_clocks": [],
        "OR_HIGH": or_high,
        "OR_LOW": or_low,
        "zero_range": bool(or_high == or_low),
        "entry_ref": entry_ref,
    }


def forward_trading_days(entry_date: str, calendar_dates, horizon: int = HORIZON_DAYS) -> dict:
    """从冻结交易日历取 entry_date 的 D+1..D+n；不足部分属于未来开放删失。"""
    dates = sorted({str(d) for d in (calendar_dates or [])})
    if str(entry_date) not in dates:
        return {"days": [], "formed_count": 0, "open_censored_tail": True,
                "reason": "entry_date_not_in_calendar"}
    idx = dates.index(str(entry_date))
    days = dates[idx + 1: idx + 1 + horizon]
    return {
        "days": days,
        "formed_count": len(days),
        "open_censored_tail": len(days) < horizon,
        "reason": "" if len(days) >= horizon else "future_trading_day_after_simulation_time",
    }


def _next_bar_exists(by_key, event_date: str, event_clock: str) -> tuple[bool, str, str]:
    next_clock = NEXT_CLOCK_MAP.get(event_clock)
    if not next_clock or next_clock > "14:50":
        return False, "", "next_bar_clock_unavailable"
    bar, err, detail = unique_valid_bar(by_key, event_date, next_clock)
    if err:
        return False, f"{event_date} {next_clock}", detail
    return True, f"{event_date} {next_clock}", ""


def simulate_candidate(entry_date: str, code: str, by_key, calendar_dates,
                       opening_range: dict | None = None) -> dict:
    """单候选唯一路径状态机；每候选最多一个 ORF_RECLAIM_FAILURE。"""
    if opening_range is None:
        opening_range = compute_opening_range(entry_date, by_key)
    out = {
        "entry_date": str(entry_date),
        "code": str(code),
        "opening_range": opening_range,
        "status": "not_run",
        "gap_reason": "",
        "gap_time": "",
        "invalid_rows": [],
        "event": None,
        "break_count": 0,
        "reclaim_success_count": 0,
        "broken_at_end": False,
        "forward_days": [],
        "formed_days": 0,
        "open_censored_tail": False,
    }
    if opening_range.get("range_status") != "complete":
        out["status"] = "insufficient_opening_range"
        out["invalid_rows"].append({
            "sample_type": "opening_range",
            "time": str(entry_date),
            "reason": ";".join(opening_range.get("status_reasons") or []),
        })
        return out
    or_high = float(opening_range["OR_HIGH"])
    or_low = float(opening_range["OR_LOW"])
    entry_ref = float(opening_range["entry_ref"])
    if not (entry_ref > 0 and or_high >= or_low > 0):
        out["status"] = "insufficient_opening_range"
        out["invalid_rows"].append({
            "sample_type": "opening_range", "time": str(entry_date),
            "reason": "invalid_opening_range_values",
        })
        return out
    fwd = forward_trading_days(entry_date, calendar_dates)
    days = fwd["days"]
    out["forward_days"] = days
    out["formed_days"] = len(days)
    out["open_censored_tail"] = bool(fwd["open_censored_tail"])
    if not days:
        out["status"] = "open_censored"
        out["invalid_rows"].append({
            "sample_type": "open_censored", "time": str(entry_date),
            "reason": fwd["reason"] or "no_forward_trading_day_by_simulation_time",
        })
        return out

    max_high = None
    broken = False
    break_time = None

    # D+1 09:35..10:00：不产生 ORF，但必须计入当时 MFE；缺/重/非法即断链。
    d1 = days[0]
    for clock in MFE_PRE_CLOCKS:
        bar, err, detail = unique_valid_bar(by_key, d1, clock)
        if err:
            out["status"] = "insufficient_after_gap"
            out["gap_reason"] = f"d1_pre_mfe_{err}:{detail}"
            out["gap_time"] = f"{d1} {clock}"
            out["invalid_rows"].append({
                "sample_type": err, "time": f"{d1} {clock}",
                "reason": out["gap_reason"],
            })
            return out
        high = float(bar["high"])
        max_high = high if max_high is None else max(max_high, high)

    event_obj = None
    for day_i, day in enumerate(days, start=1):
        clocks = D1_STATE_CLOCKS if day_i == 1 else D2_D5_STATE_CLOCKS
        for clock in clocks:
            bar, err, detail = unique_valid_bar(by_key, day, clock)
            if err:
                out["status"] = "insufficient_after_gap"
                out["gap_reason"] = f"{err}:{detail}"
                out["gap_time"] = f"{day} {clock}"
                out["invalid_rows"].append({
                    "sample_type": err, "time": f"{day} {clock}",
                    "reason": out["gap_reason"],
                })
                out["broken_at_end"] = broken
                return out
            high = float(bar["high"])
            close = float(bar["close"])
            max_high = high if max_high is None else max(max_high, high)
            ts = f"{day} {clock}"
            if not broken:
                if close < or_low:
                    broken = True
                    break_time = ts
                    out["break_count"] += 1
                continue
            # broken: only bars strictly after break_time arrive here
            if high < or_low:
                continue
            if close < or_low:
                mfe = max_high / entry_ref - 1.0
                next_exists, next_time, next_reason = _next_bar_exists(by_key, day, clock)
                event_obj = {
                    "event_name": EVENT_NAME,
                    "entry_date": str(entry_date),
                    "code": str(code),
                    "event_date": day,
                    "event_time": ts + ":00" if len(ts) == 16 else ts,
                    "event_clock": clock,
                    "break_time": break_time + ":00" if len(break_time) == 16 else break_time,
                    "OR_HIGH": or_high,
                    "OR_LOW": or_low,
                    "entry_ref": entry_ref,
                    "close_at_event": close,
                    "high_at_event": high,
                    "mfe_to_event": mfe,
                    "low_mfe_to_event": bool(mfe < LOW_MFE_THRESHOLD),
                    "next_bar_exists": bool(next_exists),
                    "next_bar_time": next_time,
                    "next_bar_reason": next_reason,
                    "data_status": "complete",
                    "day_offset": day_i,
                    "zero_range": bool(opening_range.get("zero_range")),
                }
                if not next_exists:
                    out["invalid_rows"].append({
                        "sample_type": "next_bar_missing",
                        "time": next_time or ts,
                        "reason": next_reason or "next_bar_missing",
                    })
                break
            # high >= OR_LOW and close >= OR_LOW: reclaim success, reset BROKEN
            broken = False
            break_time = None
            out["reclaim_success_count"] += 1
        if event_obj is not None:
            break

    if event_obj is not None:
        out["status"] = "complete_event"
        out["event"] = event_obj
        out["broken_at_end"] = False
        return out
    out["broken_at_end"] = broken
    if len(days) < HORIZON_DAYS or fwd.get("open_censored_tail"):
        out["status"] = "open_censored"
        out["invalid_rows"].append({
            "sample_type": "open_censored",
            "time": f"{days[-1]} {ACTION_END_CLOCK}" if days else str(entry_date),
            "reason": "d1_to_d5_horizon_not_formed_by_simulation_time",
        })
        return out
    out["status"] = "complete_no_event"
    return out


def evaluate_coverage_gates(events, candidate_dates) -> dict:
    """第九节事件覆盖闸门；只读取事件字段与日期，不读取任何收益。"""
    events = list(events or [])
    all_dates = {str(e.get("entry_date")) for e in events if e.get("entry_date")}
    train = [e for e in events
             if (block_for_date(e.get("entry_date"))[0] == "E1")]
    val = [e for e in events
           if block_for_date(e.get("entry_date"))[0] in ("E2", "E3")]
    e2 = [e for e in events if block_for_date(e.get("entry_date"))[0] == "E2"]
    e3 = [e for e in events if block_for_date(e.get("entry_date"))[0] == "E3"]
    low = [e for e in events if e.get("low_mfe_to_event") is True]
    low_dates = {str(e.get("entry_date")) for e in low}
    val_dates = {str(e.get("entry_date")) for e in val}
    train_dates = {str(e.get("entry_date")) for e in train}
    e2_dates = {str(e.get("entry_date")) for e in e2}
    e3_dates = {str(e.get("entry_date")) for e in e3}

    def gate(actual, key):
        minimum = COVERAGE_GATE_MINIMUMS[key]
        return {"actual": int(actual), "minimum": int(minimum),
                "pass": bool(actual >= minimum)}

    gates = {
        "all_events": gate(len(events), "all_events"),
        "all_event_entry_dates": gate(len(all_dates), "all_event_entry_dates"),
        "train_events": gate(len(train), "train_events"),
        "train_event_entry_dates": gate(len(train_dates), "train_event_entry_dates"),
        "validation_events": gate(len(val), "validation_events"),
        "validation_event_entry_dates": gate(len(val_dates), "validation_event_entry_dates"),
        "e2_event_entry_dates": gate(len(e2_dates), "e2_event_entry_dates"),
        "e3_event_entry_dates": gate(len(e3_dates), "e3_event_entry_dates"),
        "low_mfe_events": gate(len(low), "low_mfe_events"),
        "low_mfe_event_entry_dates": gate(len(low_dates), "low_mfe_event_entry_dates"),
    }
    return {
        "gates": gates,
        "all_pass": all(g["pass"] for g in gates.values()),
        "actuals": {
            "all_events": len(events),
            "all_event_entry_dates": len(all_dates),
            "train_events": len(train),
            "train_event_entry_dates": len(train_dates),
            "validation_events": len(val),
            "validation_event_entry_dates": len(val_dates),
            "e2_events": len(e2),
            "e2_event_entry_dates": len(e2_dates),
            "e3_events": len(e3),
            "e3_event_entry_dates": len(e3_dates),
            "low_mfe_events": len(low),
            "low_mfe_event_entry_dates": len(low_dates),
            "candidate_dates_n": len({str(d) for d in (candidate_dates or [])}),
        },
    }


def decide_audit_status(data_integrity_ok: bool, event_gates_all_pass: bool) -> str:
    if not data_integrity_ok:
        return "BLOCKED_DATA"
    if not event_gates_all_pass:
        return "INSUFFICIENT_EVENT_COVERAGE"
    return "READY_FOR_KIMI_PHASE_A_REVIEW"
