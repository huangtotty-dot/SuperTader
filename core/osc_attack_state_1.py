# -*- coding: utf-8 -*-
"""OSC ATTACK-STATE-1：个股攻击延续／转弱状态因子与 AS1 动态退出（纯函数研究模块）。

只使用统一 5 分钟 OHLCV 的价格结构；不使用旧 EMA/MACD/RSI/ATR/VWAP 作为主特征，
不使用行业板块/当前 watchlist/不存在的选股猎手历史分数。
"""
from __future__ import annotations

import hashlib
import json
import math

VERSION = "osc-attack-state-1"
SCHEMA = "osc-attack-state-1.v1"
COST = 0.0006908
TICK = 0.01
ARM_RETURN = 0.02
LOOKBACK = 6
NO_NEW_HIGH_MIN = 6
BREAKOUT_SCALE = 0.02
TIME_SPLIT = "2026-11-24"
MIN_ENTRY_DATES = 15
FDR_Q = 0.10
BLOCKS = (("E1", "2026-10-19", "2026-11-13"),
          ("E2", "2026-11-16", "2026-11-27"),
          ("E3", "2026-11-30", "2026-12-17"))
FACTORS = ("F1_breakout_hold_30m", "F2_hh_hl_state_30m", "F3_attack_efficiency_30m",
           "F4_no_new_high_bars", "F5_attack_score", "F6_attack_score_delta_30m")
EXPECTED_DIRECTION = {
    "F1_breakout_hold_30m": 1,
    "F2_hh_hl_state_30m": 1,
    "F3_attack_efficiency_30m": 1,
    "F4_no_new_high_bars": -1,
    "F5_attack_score": 1,
    "F6_attack_score_delta_30m": 1,
}
RAW_FIELDS = {
    "F1_breakout_hold_30m": "breakout_hold_30m",
    "F2_hh_hl_state_30m": "hh_hl_state_30m",
    "F3_attack_efficiency_30m": "attack_efficiency_30m",
    "F4_no_new_high_bars": "no_new_high_bars",
    "F5_attack_score": "attack_score",
    "F6_attack_score_delta_30m": "attack_score_delta_30m",
}
LABELS = ("forward_close_return_30m", "forward_high_return_30m",
          "forward_adverse_from_high_30m", "forward_new_high_30m")
AS1_RULE = "EXIT_ATTACK_STATE_AS1"
D_NO_FRESHNESS_RULE = "D_NO_FRESHNESS"
D_NO_STRUCTURE_RULE = "D_NO_STRUCTURE"
RESIDUAL_RULES = (AS1_RULE, D_NO_FRESHNESS_RULE, D_NO_STRUCTURE_RULE)
SHARED_EXIT_REASONS = ("p1_target_limit", "original_pop_sell",
                       "original_sl5_deep", "original_horizon_expired")

ALL_DAY_CLOCKS = tuple(
    [f"09:{m:02d}" for m in range(35, 60, 5)] +
    [f"10:{m:02d}" for m in range(0, 60, 5)] +
    [f"11:{m:02d}" for m in range(0, 31, 5)] +
    [f"13:{m:02d}" for m in range(5, 60, 5)] +
    [f"14:{m:02d}" for m in range(0, 51, 5)]
)
POP_DAY_CLOCKS = ALL_DAY_CLOCKS[:6]


def config():
    return {
        "version": VERSION,
        "schema": SCHEMA,
        "default_baseline": "candidate_37_P1",
        "roundtrip_cost": COST,
        "tick": TICK,
        "arm_high_return": ARM_RETURN,
        "lookback_bars": LOOKBACK,
        "no_new_high_min": NO_NEW_HIGH_MIN,
        "breakout_scale": BREAKOUT_SCALE,
        "score_formula": "mean(clip(F1/0.02,-1,1), F2/2, F3, exp(-F4/6))",
        "factors": list(FACTORS),
        "factor_expected_direction": EXPECTED_DIRECTION,
        "label_horizon_bars": 6,
        "labels": list(LABELS),
        "rolling_window_policy": "same_trading_day_6bar_window_warmup_otherwise",
        "feature_time_lt_label_time": True,
        "state_events_require_armed_and_complete_lookback_and_labels": True,
        "as1_conditions": ["H_t>=entry*1.02", "close>entry", "no_new_high_bars>=6",
                           "attack_score_delta_30m<0", "hh_hl_state_30m==0"],
        "as1_ablations": {"D-NO-FRESHNESS": "drop no_new_high_bars>=6",
                          "D-NO-STRUCTURE": "drop hh_hl_state_30m==0"},
        "early_pop_window": "held_trading_day==1 and signal_hhmm<=10:00",
        "p1_target_priority": True,
        "single_exit_only": True,
        "locked_sell_rule": "one_price_bar_open_below_signal_close_skips_and_retries",
        "next_bar_open_only": True,
        "parameter_search": False,
        "old_indicators_main_feature_allowed": False,
        "sector_membership_used": False,
        "current_watchlist_used": False,
        "fdr_q": FDR_Q,
        "min_independent_entry_dates": MIN_ENTRY_DATES,
        "old_signal_high_synonym_corr_threshold": 0.85,
        "time_split": TIME_SPLIT,
        "blocks": [list(x) for x in BLOCKS],
        "formal_challenger_authorized": False,
        "production_change_authorized": False,
    }


def config_hash(cfg=None):
    value = cfg if cfg is not None else config()
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _finite(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None


def valid_bar(bar) -> bool:
    if not isinstance(bar, dict):
        return False
    vals = [_finite(bar.get(k)) for k in ("open", "high", "low", "close", "volume")]
    if any(v is None for v in vals):
        return False
    o, h, l, c, v = vals
    if min(o, h, l, c) <= 0 or v <= 0 or h < l:
        return False
    if l > min(o, c) or h < max(o, c) or l > h:
        return False
    return True


def expected_clocks(pop_day=False):
    return POP_DAY_CLOCKS if pop_day else ALL_DAY_CLOCKS


def _day_bars_map(rows, day, cutoff=None):
    by_stamp = {}
    duplicates = []
    invalid = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        stamp = str(row.get("time") or "")
        if not stamp.startswith(str(day)):
            continue
        if cutoff is not None and stamp > cutoff:
            continue
        if stamp in by_stamp:
            duplicates.append(stamp)
        else:
            by_stamp[stamp] = row
        if not valid_bar(row):
            invalid.append(stamp)
    out = {stamp[11:16]: row for stamp, row in by_stamp.items()}
    return out, duplicates, invalid


def validate_path_coverage(bars_by_day, days, required_clocks=None):
    """检查 D+1..D+5 路径必要日期/46时钟/重复/非法棒；缺数不填 0。"""
    required = tuple(required_clocks or ALL_DAY_CLOCKS)
    res = {
        "status": "valid", "required_days": list(days),
        "missing_dates": [], "missing_bars_n": 0, "duplicate_bars_n": 0,
        "invalid_bars_n": 0, "missing_1500_tail_n": 0,
        "reasons": [],
    }
    if not days:
        res.update(status="invalid", reasons=["empty_required_days"])
        return res
    for day in days:
        rows = (bars_by_day or {}).get(day)
        if rows is None:
            res["missing_dates"].append(day)
            res["missing_bars_n"] += len(required)
            continue
        by_clock, duplicates, invalid = _day_bars_map(rows, day)
        if duplicates:
            res["duplicate_bars_n"] += len(set(duplicates))
            res["reasons"].append(f"duplicate_bars:{day}:{sorted(set(duplicates))[0]}")
        if invalid:
            res["invalid_bars_n"] += len(invalid)
            res["reasons"].append(f"invalid_bars:{day}:{invalid[0]}")
        missing = [c for c in required if c not in by_clock]
        res["missing_bars_n"] += len(missing)
        if missing:
            res["reasons"].append(f"missing_bars:{day}:{missing[0]}")
        if "15:00" not in {str(r.get("time"))[11:16] for r in rows or [] if isinstance(r, dict)}:
            res["missing_1500_tail_n"] += 1
    if res["missing_dates"] or res["missing_bars_n"] or res["duplicate_bars_n"] or res["invalid_bars_n"]:
        res["status"] = "invalid"
    return res


def _score_from_components(f1, f2, f3, no_new_high_bars):
    if any(x is None for x in (f1, f2, f3, no_new_high_bars)):
        return None
    s1 = max(-1.0, min(1.0, float(f1) / BREAKOUT_SCALE))
    s2 = float(f2) / 2.0
    s3 = float(f3)
    s4 = math.exp(-float(no_new_high_bars) / float(NO_NEW_HIGH_MIN))
    vals = [s1, s2, s3, s4]
    return sum(vals) / 4.0


def build_attack_series(entry_reference, days, bars_by_day):
    """按时间顺序（D+1..D+n）生成逐棒因果状态；每字段只用 <= t 棒。"""
    entry_ref = _finite(entry_reference)
    out = []
    if entry_ref is None or entry_ref <= 0 or not days:
        return {"status": "invalid", "reason": "invalid_entry_reference", "bars": []}
    # 先把所有日期校验成完整一天，避免中途 missing 后错位
    day_maps = []
    for day in days:
        rows = (bars_by_day or {}).get(day) or []
        by_clock, duplicates, invalid = _day_bars_map(rows, day)
        if duplicates:
            return {"status": "invalid", "reason": f"duplicate_bar:{day}:{duplicates[0]}", "bars": []}
        if invalid:
            return {"status": "invalid", "reason": f"invalid_bar:{day}:{invalid[0]}", "bars": []}
        missing = [c for c in ALL_DAY_CLOCKS if c not in by_clock]
        if missing:
            return {"status": "invalid", "reason": f"missing_bar:{day}:{missing[0]}", "bars": []}
        day_maps.append([by_clock[c] for c in ALL_DAY_CLOCKS])
    # 连续序列（仅用于 running high / no_new_high 跨日计数）；特征窗口强制同日
    flat = []
    for day_i, (day, bars) in enumerate(zip(days, day_maps)):
        for di, bar in enumerate(bars):
            flat.append({"day": day, "day_i": day_i, "di": di, "bar": bar,
                         "gi": len(flat)})
    running_high = None
    last_new_high_gi = None
    armed = False
    h_run_series = []
    states = []
    for i, item in enumerate(flat):
        bar = item["bar"]
        high = float(bar["high"])
        close = float(bar["close"])
        low = float(bar["low"])
        prev_high = running_high
        if running_high is None or high > running_high:
            running_high = high
            last_new_high_gi = i
        if not armed and running_high >= entry_ref * (1.0 + ARM_RETURN):
            armed = True
        h_run_series.append(running_high)
        no_new_high = i - last_new_high_gi if last_new_high_gi is not None else None
        di = item["di"]
        item_state = {
            "global_bar_idx": i, "day_bar_idx": di, "event_date": item["day"],
            "event_time": str(bar.get("time") or f"{item['day']} {ALL_DAY_CLOCKS[di]}:00"),
            "close": close, "high": high, "low": low,
            "H_t": running_high, "armed": bool(armed),
            "no_new_high_bars": no_new_high, "profit_no_progress": None,
            "breakout_hold_30m": None, "HH": None, "HL": None,
            "hh_hl_state_30m": None, "attack_efficiency_30m": None,
            "attack_score": None, "target_attack_score": None,
            "attack_score_delta_30m": None, "feature_status": "warmup",
            "invalid_reason": None,
        }
        # 特征回看要求同日 di>=6（F1/F3 用 t-6）；F2 最近六棒；F4 armed 后正式值
        if armed and di >= LOOKBACK:
            f1 = close / h_run_series[i - LOOKBACK] - 1.0 if h_run_series[i - LOOKBACK] > 0 else None
            window6 = [flat[j]["bar"] for j in range(i - 5, i + 1)]
            highA = max(float(b["high"]) for b in window6[:3])
            highB = max(float(b["high"]) for b in window6[3:])
            lowA = min(float(b["low"]) for b in window6[:3])
            lowB = min(float(b["low"]) for b in window6[3:])
            HH = highB > highA
            HL = lowB > lowA
            f2 = int(HH) + int(HL)
            net = close - float(flat[i - LOOKBACK]["bar"]["close"])
            path = sum(abs(float(flat[j]["bar"]["close"]) - float(flat[j - 1]["bar"]["close"]))
                       for j in range(i - LOOKBACK + 1, i + 1))
            f3 = (net / path) if path > 0 else None
            f4 = no_new_high
            score = _score_from_components(f1, f2, f3, f4)
            item_state.update({
                "breakout_hold_30m": f1, "HH": bool(HH), "HL": bool(HL),
                "hh_hl_state_30m": f2, "attack_efficiency_30m": f3,
                "profit_no_progress": bool(close > entry_ref and (no_new_high or 0) >= NO_NEW_HIGH_MIN),
                "attack_score": score,
            })
            if f3 is None:
                item_state["invalid_reason"] = "path_zero"
                item_state["feature_status"] = "invalid"
            else:
                item_state["feature_status"] = "valid"
            # F6: score[t] - score[t-6]，需要 t-6 同日且已 armed 且有有效 score
            if di >= 2 * LOOKBACK:
                prev_state = states[i - LOOKBACK]
                prev_score = prev_state.get("attack_score")
                if score is not None and prev_score is not None:
                    item_state["attack_score_delta_30m"] = score - prev_score
        states.append(item_state)
    # 修正 F6：item_state target_attack_score 不必须，直接 delta；上面 states 已含 t-6
    for item in states:
        item["entry_reference"] = entry_ref
    return {"status": "valid", "bars": states, "entry_reference": entry_ref}


def build_state_events(entry_reference, days, bars_by_day, code="", entry_date="",
                       actual_exit_date=None, outcome_status="closed_data_complete"):
    """从 D+1..D+5 序列生成 armed 后、完整回看与 t+1..t+6 标签可得的 state_events。"""
    series = build_attack_series(entry_reference, days, bars_by_day)
    if series.get("status") != "valid":
        return {"status": series.get("status"), "reason": series.get("reason"), "events": []}
    bars = series["bars"]
    if not bars:
        return {"status": "invalid", "reason": "empty_series", "events": []}
    # 按 (day_i, di) 索引
    day_idx = {}
    for item in bars:
        day_idx.setdefault(item["event_date"], {})[item["day_bar_idx"]] = item
    events = []
    for i, item in enumerate(bars):
        day = item["event_date"]
        di = item["day_bar_idx"]
        if not item.get("armed"):
            continue
        # 完整回看：F1-F5 需同日 di>=6，F6 需 di>=12 且 t-6 score 有效；未来标签需 di+6<=45
        if di < 2 * LOOKBACK or di + LOOKBACK >= len(ALL_DAY_CLOCKS):
            continue
        if item.get("attack_score_delta_30m") is None:
            continue
        # 标签 t+1..t+6 同日
        fwd = [day_idx[day].get(j) for j in range(di + 1, di + LOOKBACK + 1)]
        if any(x is None for x in fwd):
            continue
        close_t = float(item["close"])
        H_t = float(item["H_t"])
        fwd_close = float(fwd[-1]["close"])
        fwd_max_high = max(float(x["high"]) for x in fwd)
        fwd_min_low = min(float(x["low"]) for x in fwd)
        event = {
            "candidate_code": str(code).zfill(6) if code else "",
            "entry_date": str(entry_date), "event_date": day, "event_time": item["event_time"],
            "day_bar_idx": di, "global_bar_idx": item["global_bar_idx"],
            "armed": True, "entry_reference": float(entry_reference),
            "H_t": H_t, "close": close_t,
            "breakout_hold_30m": item["breakout_hold_30m"],
            "HH": item["HH"], "HL": item["HL"],
            "hh_hl_state_30m": item["hh_hl_state_30m"],
            "attack_efficiency_30m": item["attack_efficiency_30m"],
            "no_new_high_bars": item["no_new_high_bars"],
            "profit_no_progress": item["profit_no_progress"],
            "attack_score": item["attack_score"],
            "attack_score_delta_30m": item["attack_score_delta_30m"],
            "forward_close_return_30m": fwd_close / close_t - 1.0 if close_t > 0 else None,
            "forward_high_return_30m": fwd_max_high / close_t - 1.0 if close_t > 0 else None,
            "forward_adverse_from_high_30m": (1.0 - fwd_min_low / H_t) if H_t > 0 else None,
            "forward_new_high_30m": bool(fwd_max_high > H_t),
            "feature_status": item.get("feature_status"),
            "invalid_reason": item.get("invalid_reason"),
            "actual_exit_date": actual_exit_date, "outcome_status": outcome_status,
        }
        events.append(event)
    return {"status": "valid", "events": events, "series": series}


def evaluate_as1_bar(bar, state, attack_state, entry_price, held_trading_day, signal_hhmm,
                     rule="AS1"):
    """AS1 单棒状态判定；信号只供下一棒 open 执行。"""
    entry = float(entry_price)
    # 状态以 build_attack_series 的 running high/armed 为准；若没有传入则退化用当前 bar
    if attack_state is not None and attack_state.get("H_t") is not None:
        running_high = float(attack_state["H_t"])
        armed = bool(attack_state.get("armed"))
    else:
        prev_high = _finite((state or {}).get("running_high"))
        high = _finite((bar or {}).get("high"))
        running_high = high if prev_high is None else max(prev_high, high or prev_high)
        armed = bool((state or {}).get("armed")) or (running_high is not None
                                                     and running_high >= entry * (1.0 + ARM_RETURN))
    close = _finite((bar or {}).get("close"))
    early = int(held_trading_day) == 1 and str(signal_hhmm) <= "10:00"
    out = {
        "signal": "HOLD", "rules": [], "armed": armed,
        "status": "early_pop_window" if early else "evaluated",
        "H_t": running_high, "close": close,
        "no_new_high_bars": (attack_state or {}).get("no_new_high_bars") if isinstance(attack_state, dict) else None,
        "attack_score_delta_30m": (attack_state or {}).get("attack_score_delta_30m") if isinstance(attack_state, dict) else None,
        "hh_hl_state_30m": (attack_state or {}).get("hh_hl_state_30m") if isinstance(attack_state, dict) else None,
        "attack_score": (attack_state or {}).get("attack_score") if isinstance(attack_state, dict) else None,
        "h_t_ok": False, "close_above_entry_ok": False,
        "freshness_ok": False, "score_delta_ok": False, "structure_ok": False,
        "rule": rule,
    }
    if close is None or running_high is None or entry <= 0:
        out["status"] = "invalid_bar"
        return out
    h_t_ok = running_high >= entry * (1.0 + ARM_RETURN) - 1e-15
    close_ok = close > entry
    no_new = _finite(out["no_new_high_bars"])
    fresh_ok = no_new is not None and no_new >= NO_NEW_HIGH_MIN
    delta = _finite(out["attack_score_delta_30m"])
    delta_ok = delta is not None and delta < 0
    hhstate = _finite(out["hh_hl_state_30m"])
    struct_ok = hhstate is not None and int(hhstate) == 0
    out.update({"h_t_ok": bool(h_t_ok), "close_above_entry_ok": bool(close_ok),
                "freshness_ok": bool(fresh_ok), "score_delta_ok": bool(delta_ok),
                "structure_ok": bool(struct_ok)})
    if early or rule == "P1":
        return out
    if rule == "AS1":
        triggered = bool(armed and h_t_ok and close_ok and fresh_ok and delta_ok and struct_ok)
    elif rule == "D_NO_FRESHNESS":
        triggered = bool(armed and h_t_ok and close_ok and delta_ok and struct_ok)
    elif rule == "D_NO_STRUCTURE":
        triggered = bool(armed and h_t_ok and close_ok and fresh_ok and delta_ok)
    else:
        raise ValueError("unknown attack-state rule: %s" % rule)
    if triggered:
        name = {"AS1": AS1_RULE, "D_NO_FRESHNESS": D_NO_FRESHNESS_RULE,
                "D_NO_STRUCTURE": D_NO_STRUCTURE_RULE}[rule]
        out["rules"] = [name]
        out["signal"] = name
    return out


def limit_fill_price(bar, target_price, tick=TICK):
    if not isinstance(bar, dict):
        return None
    high = _finite(bar.get("high"))
    open_px = _finite(bar.get("open"))
    target = _finite(target_price)
    if high is None or open_px is None or target is None:
        return None
    if high >= target + float(tick) - 1e-9:
        return max(target, open_px)
    return None


def next_bar_sell_feasible(signal_bar, next_bar) -> bool:
    if not isinstance(signal_bar, dict) or not isinstance(next_bar, dict):
        return False
    high = _finite(next_bar.get("high"))
    low = _finite(next_bar.get("low"))
    open_px = _finite(next_bar.get("open"))
    sig_close = _finite(signal_bar.get("close"))
    if None in (high, low, open_px, sig_close):
        return False
    if high == low:
        return open_px >= sig_close
    return True


def _positions_days(calendar, entry_date, actual_exit_date):
    if entry_date not in calendar or actual_exit_date not in calendar:
        return None
    ei, xi = calendar.index(entry_date), calendar.index(actual_exit_date)
    if xi <= ei:
        return None
    return calendar[ei + 1:xi + 1]


def replay_position(rec: dict, calendar, bars_by_date, rule="AS1", cost=COST):
    """B 阶段 AS1 单持仓逐棒重放；状态因子由统一 overlay 路径纯因果构建。"""
    code = str(rec.get("code") or "")
    entry_date = str(rec.get("entry_date") or "")
    actual_exit = str(rec.get("actual_exit_date") or "")
    entry_price = _finite(rec.get("entry_price"))
    a_price = _finite(rec.get("a_price"))
    if entry_price is None or entry_price <= 0 or a_price is None or a_price <= 0:
        return {"status": "invalid_coverage", "reason": "invalid_entry_or_a_price",
                "row": None, "traces": []}
    days = _positions_days(calendar, entry_date, actual_exit)
    if days is None:
        return {"status": "invalid_coverage", "reason": "entry_or_exit_date_not_in_calendar",
                "row": None, "traces": []}
    # path coverage 按实际持有路径各日 46 时钟完整（pop 日只要求 6 棒）
    pop = str(rec.get("actual_reason") or "") == "pop_sell"
    path_for_series = []
    bars_for_series = {}
    for day in days:
        expected = expected_clocks(pop_day=(pop and day == actual_exit))
        rows = (bars_by_date or {}).get(day) or []
        by_clock, duplicates, invalid = _day_bars_map(rows, day)
        if duplicates or invalid:
            return {"status": "invalid_coverage",
                    "reason": f"duplicate_or_invalid_bar:{day}", "row": None, "traces": []}
        missing = [c for c in expected if c not in by_clock]
        if missing:
            return {"status": "invalid_coverage", "reason": f"missing_bar:{day}:{missing[0]}",
                    "row": None, "traces": []}
    # 为了特征完整回看，如果 actual_exit 日 pop 只有6棒，则不能形成/使用 AS1；
    # 用完整 D+1..actual_exit 的天序列构建，pop 日缺失棒则只用可得的6棒（AS1 早期窗口本来不触发）
    # 简化：特征构建需要每日完整46时钟；若 pop 日只有6棒且前面已 armed，则信号不会在最后 pop 日
    # 的10:00前触发；为避免误用，仅当该日完整46棒才纳入 series；其余日需完整。
    for day in days:
        rows = (bars_by_date or {}).get(day) or []
        by_clock, duplicates, invalid = _day_bars_map(rows, day)
        if len(by_clock) >= len(ALL_DAY_CLOCKS) and all(c in by_clock for c in ALL_DAY_CLOCKS):
            path_for_series.append(day)
            bars_for_series[day] = rows
        elif day != actual_exit or not pop:
            return {"status": "invalid_coverage", "reason": f"feature_path_incomplete:{day}",
                    "row": None, "traces": []}
    if path_for_series:
        series = build_attack_series(entry_price, path_for_series, bars_for_series)
        if series.get("status") != "valid":
            return {"status": "invalid_coverage", "reason": "attack_series_invalid:" + str(series.get("reason")),
                    "row": None, "traces": []}
        state_by_time = {x["event_time"]: x for x in series["bars"]}
    else:
        # 真实 pop 日只有 D+1 6根早盘棒，不构成完整特征日；早盘窗口禁止 AS1，只执行 pop/P1 兜底。
        state_by_time = {}
    target_price = _finite(rec.get("target_price"))
    if target_price is None:
        tp = _finite(rec.get("target_pct")) or 0.03
        target_price = entry_price * (1.0 + tp)
    state = {"armed": False, "running_high": None}
    pending = None
    traces = []
    result = None
    for pos, day in enumerate(days, 1):
        expected = expected_clocks(pop_day=(pop and day == actual_exit))
        rows = (bars_by_date or {}).get(day) or []
        by_clock, _, _ = _day_bars_map(rows, day)
        held = pos
        for j, clock in enumerate(expected):
            bar = by_clock[clock]
            current_time = str(bar.get("time") or f"{day} {clock}:00")
            if pending is not None:
                if not next_bar_sell_feasible(pending["bar"], bar):
                    traces.append({
                        "code": code, "entry_date": entry_date, "held_trading_day": held,
                        "bar_time": current_time, "signal_time": pending["signal_time"],
                        "execution": "locked_sell_skip", "reason": pending["rule"],
                        "signal_bar_close": _finite(pending["bar"].get("close")),
                        "next_bar_open": _finite(bar.get("open")),
                        "next_bar_high": _finite(bar.get("high")),
                        "next_bar_low": _finite(bar.get("low")),
                        "armed": pending.get("armed"), "rules": pending["rule"],
                        "status": "locked_sell_skip",
                    })
                    pending = None
                else:
                    exit_px = float(bar["open"])
                    result = {
                        "h_price": exit_px, "h_exit_date": day, "h_exit_time": current_time,
                        "h_reason": pending["rule"], "h_signal_time": pending["signal_time"],
                        "h_price_source": "next_bar_open",
                        "h_same_day_baseline_assumption": False,
                    }
                    traces.append({
                        "code": code, "entry_date": entry_date, "held_trading_day": held,
                        "bar_time": current_time, "signal_time": pending["signal_time"],
                        "execution": "hypothetical_next_open", "reason": pending["rule"],
                        "signal_bar_close": _finite(pending["bar"].get("close")),
                        "next_bar_open": exit_px, "armed": pending.get("armed"),
                        "rules": pending["rule"], "status": "executed",
                    })
                    break
            p1_fill = limit_fill_price(bar, target_price)
            if p1_fill is not None:
                result = {
                    "h_price": float(p1_fill), "h_exit_date": day, "h_exit_time": current_time,
                    "h_reason": "p1_target_limit", "h_signal_time": None,
                    "h_price_source": "p1_limit_fill",
                    "h_same_day_baseline_assumption": False,
                }
                break
            if pop and clock == "10:00":
                result = {
                    "h_price": float(a_price), "h_exit_date": day, "h_exit_time": current_time,
                    "h_reason": "original_pop_sell", "h_signal_time": None,
                    "h_price_source": "actual_baseline_same_day",
                    "h_same_day_baseline_assumption": int(float(rec.get("actual_exit_legs") or 1)) > 1,
                }
                break
            if j == len(expected) - 1:
                reason = str(rec.get("actual_reason") or "horizon_expired")
                if reason not in ("sl5_deep", "horizon_expired"):
                    reason = "horizon_expired"
                result = {
                    "h_price": float(a_price), "h_exit_date": day, "h_exit_time": current_time,
                    "h_reason": "original_" + reason, "h_signal_time": None,
                    "h_price_source": "actual_baseline_same_day",
                    "h_same_day_baseline_assumption": int(float(rec.get("actual_exit_legs") or 1)) > 1,
                }
                break
            attack_state = state_by_time.get(current_time)
            ev = evaluate_as1_bar(bar, state, attack_state, entry_price, held, clock, rule=rule)
            if attack_state is not None:
                state = {"armed": attack_state.get("armed"),
                         "running_high": attack_state.get("H_t")}
            trace = {
                "code": code, "entry_date": entry_date, "held_trading_day": held,
                "bar_time": current_time, "signal_time": current_time,
                "execution": "none", "status": ev["status"], "armed": ev["armed"],
                "rules": "|".join(ev["rules"]),
                **{k: ev.get(k) for k in (
                    "H_t", "close", "no_new_high_bars", "attack_score_delta_30m",
                    "hh_hl_state_30m", "attack_score", "h_t_ok",
                    "close_above_entry_ok", "freshness_ok", "score_delta_ok",
                    "structure_ok")},
            }
            traces.append(trace)
            if ev["rules"]:
                pending = {"rule": ev["rules"][0], "bar": bar,
                           "signal_time": current_time, "armed": ev["armed"]}
        if result is not None:
            break
    if result is None:
        return {"status": "open_censored", "reason": "no_exit_within_observed_window",
                "row": None, "traces": traces}
    h_price = float(result["h_price"])
    h_net = h_price / entry_price - 1.0 - float(cost)
    row = {
        "code": code, "entry_date": entry_date, "board": rec.get("board"),
        "entry_price": entry_price, "target_price": target_price,
        "actual_exit_date": actual_exit, "actual_reason": rec.get("actual_reason"),
        "a_price": a_price, "a_net": a_price / entry_price - 1.0 - float(cost),
        **result, "h_net": h_net,
        "impact_weight": 1.0 if result["h_reason"] in RESIDUAL_RULES else 0.0,
        "rule": rule,
    }
    return {"status": "valid", "row": row, "traces": traces}


def impact_net(row, bps, cost=COST):
    px = float(row["h_price"])
    if str(row.get("h_reason")) in RESIDUAL_RULES:
        px *= 1.0 - float(bps) / 10000.0
    return px / float(row["entry_price"]) - 1.0 - float(cost)


def tstat(values):
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if len(vals) < 2:
        return None
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)
    if var <= 0:
        return None
    return mean / math.sqrt(var / len(vals))


def mean(values):
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return sum(vals) / len(vals) if vals else None


def median(values):
    vals = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    if not vals:
        return None
    n = len(vals)
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0


def mean_without_max(values):
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if len(vals) < 2:
        return None
    vals.remove(max(vals))
    return sum(vals) / len(vals)


def mdd_daily(rows, key="h_net"):
    by_day = {}
    for r in rows:
        by_day.setdefault(str(r["actual_exit_date"]), []).append(float(r[key]))
    curve = peak = worst = 0.0
    for day in sorted(by_day):
        curve += 100.0 * (sum(by_day[day]) / len(by_day[day]))
        peak = max(peak, curve)
        worst = max(worst, peak - curve)
    return worst


def metrics_against_p1(rows):
    rows = list(rows)
    if not rows:
        return {"n": 0}
    p1 = [float(r["p1_net"]) for r in rows]
    cand = [float(r["h_net"]) for r in rows]
    deltas = [100.0 * (c - p) for p, c in zip(p1, cand)]
    by_day = {}
    for r, d in zip(rows, deltas):
        by_day.setdefault(str(r["actual_exit_date"]), []).append(d)
    day_means = [sum(v) / len(v) for _, v in sorted(by_day.items())]
    imp10 = [100.0 * (impact_net(r, 10) - float(r["p1_net"])) for r in rows]
    imp20 = [100.0 * (impact_net(r, 20) - float(r["p1_net"])) for r in rows]
    return {
        "n": len(rows),
        "changed_n": sum(1 for r in rows if str(r.get("h_reason")) in RESIDUAL_RULES),
        "changed_exit_days": len({str(r["actual_exit_date"]) for r in rows
                                  if str(r.get("h_reason")) in RESIDUAL_RULES}),
        "changed_entry_dates": len({str(r["entry_date"]) for r in rows
                                    if str(r.get("h_reason")) in RESIDUAL_RULES}),
        "mean_pp": mean(deltas), "median_pp": median(deltas),
        "min_pp": min(deltas) if deltas else None,
        "max_pp": max(deltas) if deltas else None,
        "improved_n": sum(1 for d in deltas if d > 0),
        "worsened_n": sum(1 for d in deltas if d < 0),
        "unchanged_n": sum(1 for d in deltas if d == 0),
        "cluster_days": len(day_means), "cluster_t": tstat(day_means),
        "mean_without_max_pp": mean_without_max(deltas),
        "impact10_mean_pp": mean(imp10), "impact20_mean_pp": mean(imp20),
        "p1_mdd_pp": mdd_daily([{"actual_exit_date": r["actual_exit_date"],
                                  "p1_net": r["p1_net"]} for r in rows], "p1_net"),
        "candidate_mdd_pp": mdd_daily(rows, "h_net"),
    }


def event_gate(metrics):
    changed = int(metrics.get("changed_n") or 0)
    days = int(metrics.get("changed_exit_days") or 0)
    entry_dates = int(metrics.get("changed_entry_dates") or 0)
    return {
        "changed_ge_5": changed >= 5,
        "exit_days_ge_3": days >= 3,
        "entry_dates_ge_2": entry_dates >= 2,
        "pass": changed >= 5 and days >= 3 and entry_dates >= 2,
    }


def decide_status(g0_a_pass, g0_b_pass, g0_c_pass=None, gates=None,
                  factor_nominated=False):
    """任务书第四节/七节状态；A 无因子提名时 B 不得运行。"""
    if not g0_a_pass:
        return "NO_NEW_INFORMATION"
    if not g0_b_pass:
        return "BLOCKED_DATA"
    if not factor_nominated:
        return "DISCOVERY_NEGATIVE"
    if g0_c_pass is False:
        return "INSUFFICIENT_EVENTS"
    if not g0_c_pass:
        return "FAIL_IMPLEMENTATION"
    if not gates:
        return "NOT_ADVANCED_PREREGISTERED_GATE_FAILED"
    required = [k for k in gates if not k.startswith("g0_")]
    if all(bool(gates.get(k)) for k in required):
        return "HISTORICAL_MECHANISM_SUPPORTED"
    return "NOT_ADVANCED_PREREGISTERED_GATE_FAILED"
