# -*- coding: utf-8 -*-
"""OSC REPAIR-AUCTION-1：首次浮盈回撤后的修复失败状态机与五个冻结修复因子。

纯函数研究模块：只使用统一 5min OHLCV；不含旧 EMA/MACD/RSI/ATR/VWAP/volume_score
或 ATTACK F1-F6 特征（它们只允许在 old_signal_overlap 审计作对照）。
"""
from __future__ import annotations

import hashlib
import json
import math

VERSION = "osc-repair-auction-1"
SCHEMA = "osc-repair-auction-1.v1"
COST = 0.0006908
TICK = 0.01
ARM_RETURN = 0.02
DRAWDOWN_START = 0.01
LOW_AGE_CONFIRM = 3
LOOKBACK = 6
TRAIN_END = "2026-11-13"
VALIDATION_START = "2026-11-16"
TIME_SPLIT = "2026-11-24"
BLOCKS = (("E1", "2026-10-19", "2026-11-13"),
          ("E2", "2026-11-16", "2026-11-27"),
          ("E3", "2026-11-30", "2026-12-17"))
TRAIN_BLOCKS = (("E1", "2026-10-19", "2026-11-13"),)
VALIDATION_BLOCKS = (("E2", "2026-11-16", "2026-11-27"),
                     ("E3", "2026-11-30", "2026-12-17"))
FACTORS = ("R1_repair_ratio", "R2_up_volume_share", "R3_failed_reclaim_count",
           "R4_new_low_after_confirmation", "R5_repair_score")
RAW_FIELDS = {
    "R1_repair_ratio": "repair_ratio",
    "R2_up_volume_share": "up_volume_share",
    "R3_failed_reclaim_count": "failed_reclaim_count",
    "R4_new_low_after_confirmation": "new_low_after_confirmation",
    "R5_repair_score": "repair_score",
}
EXPECTED_DIRECTION = {
    "R1_repair_ratio": 1,
    "R2_up_volume_share": 1,
    "R3_failed_reclaim_count": -1,
    "R4_new_low_after_confirmation": -1,
    "R5_repair_score": 1,
}
LABELS = ("forward_close_return_30m", "forward_high_return_30m",
          "forward_adverse_from_anchor_30m", "forward_full_repair_30m")
RA1_RULE = "EXIT_REPAIR_AUCTION_RA1"
RESIDUAL_RULES = (RA1_RULE,)
SHARED_EXIT_REASONS = ("p1_target_limit", "original_pop_sell",
                       "original_sl5_deep", "original_horizon_expired")
FDR_Q = 0.10
MIN_TRAIN_ENTRY_DATES = 6
MIN_TRAIN_CONFIRMED_EPISODES = 20
MIN_VALIDATION_ENTRY_DATES = 4
MIN_EVENT_CHANGED = 3
MIN_EVENT_EXIT_DAYS = 2
MIN_EVENT_ENTRY_DATES = 2
HISTORY_START = "2026-12-19"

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
        "drawdown_start_threshold": DRAWDOWN_START,
        "low_age_confirm": LOW_AGE_CONFIRM,
        "lookback_and_label_bars": LOOKBACK,
        "label_horizon_bars": 6,
        "labels": list(LABELS),
        "factors": list(FACTORS),
        "factor_expected_direction": EXPECTED_DIRECTION,
        "repair_score_formula": "mean(clip(repair_ratio,0,1), up_volume_share, exp(-failed_reclaim_count), 0 if new_low_after_confirmation else 1)",
        "ra1_conditions": ["episode_drawdown_started", "close>entry",
                           "bars_since_confirm>=6", "repair_ratio<0.5",
                           "up_volume_share<0.5",
                           "failed_reclaim_count>=1 or new_low_after_confirmation"],
        "ra1_ablations": [],
        "train_end": TRAIN_END,
        "validation_start": VALIDATION_START,
        "train_blocks": [list(x) for x in TRAIN_BLOCKS],
        "validation_blocks": [list(x) for x in VALIDATION_BLOCKS],
        "time_split": TIME_SPLIT,
        "fdr_q": FDR_Q,
        "min_train_entry_dates": MIN_TRAIN_ENTRY_DATES,
        "min_train_confirmed_episodes": MIN_TRAIN_CONFIRMED_EPISODES,
        "min_validation_entry_dates": MIN_VALIDATION_ENTRY_DATES,
        "event_min_changed": MIN_EVENT_CHANGED,
        "event_min_exit_days": MIN_EVENT_EXIT_DAYS,
        "event_min_entry_dates": MIN_EVENT_ENTRY_DATES,
        "early_pop_window": "held_trading_day==1 and signal_hhmm<=10:00",
        "p1_target_priority": True,
        "single_exit_only": True,
        "next_bar_open_only": True,
        "locked_sell_rule": "one_price_bar_open_below_signal_close_skips_and_retries",
        "first_confirmed_episode_only": True,
        "future_labels_same_day_only": True,
        "old_indicators_overlap_audit_only": True,
        "sector_membership_used": False,
        "current_watchlist_used": False,
        "parameter_search": False,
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
    required = tuple(required_clocks or ALL_DAY_CLOCKS)
    res = {"status": "valid", "required_days": list(days), "missing_dates": [],
           "missing_bars_n": 0, "duplicate_bars_n": 0, "invalid_bars_n": 0,
           "missing_1500_tail_n": 0, "reasons": []}
    if not days:
        res.update(status="invalid", reasons=["empty_required_days"])
        return res
    for day in days:
        rows = (bars_by_day or {}).get(day)
        if rows is None:
            res["missing_dates"].append(day)
            res["missing_bars_n"] += len(required)
            continue
        by_clock, dup, inv = _day_bars_map(rows, day)
        if dup:
            res["duplicate_bars_n"] += len(set(dup))
            res["reasons"].append(f"duplicate_bars:{day}:{sorted(set(dup))[0]}")
        if inv:
            res["invalid_bars_n"] += len(inv)
            res["reasons"].append(f"invalid_bars:{day}:{inv[0]}")
        miss = [c for c in required if c not in by_clock]
        res["missing_bars_n"] += len(miss)
        if miss:
            res["reasons"].append(f"missing_bars:{day}:{miss[0]}")
        if "15:00" not in {str(r.get("time"))[11:16] for r in rows or [] if isinstance(r, dict)}:
            res["missing_1500_tail_n"] += 1
    if res["missing_dates"] or res["missing_bars_n"] or res["duplicate_bars_n"] or res["invalid_bars_n"]:
        res["status"] = "invalid"
    return res


def build_repair_series(entry_reference, days, bars_by_day):
    """逐棒首次浮盈回撤修复 episode 状态机（严格因果，仅第一段 episode）。"""
    entry_ref = _finite(entry_reference)
    if entry_ref is None or entry_ref <= 0:
        return {"status": "invalid", "reason": "invalid_entry_reference",
                "bars": [], "episode": None}
    if not days:
        return {"status": "invalid", "reason": "empty_days", "bars": [], "episode": None}
    flat = []
    for day in days:
        rows = (bars_by_day or {}).get(day) or []
        by_clock, dup, inv = _day_bars_map(rows, day)
        if dup:
            return {"status": "invalid", "reason": f"duplicate_bar:{day}:{sorted(set(dup))[0]}",
                    "bars": [], "episode": None}
        if inv:
            return {"status": "invalid", "reason": f"invalid_bar:{day}:{inv[0]}",
                    "bars": [], "episode": None}
        for di, clock in enumerate(ALL_DAY_CLOCKS):
            bar = by_clock.get(clock)
            if bar is None:
                continue
            flat.append({"day": day, "di": di, "clock": clock, "bar": bar,
                         "gi": len(flat)})
    if not flat:
        return {"status": "invalid", "reason": "no_bars", "bars": [], "episode": None}
    states = []
    running_high = None
    armed = False
    episode_started = False
    episode = None
    # episode runtime
    active = False
    confirmed = False
    anchor_high = repair_low = mid_level = None
    provisional_low = None
    low_age = 0
    start_idx = start_time = None
    confirm_idx = confirm_time = None
    failed_reclaim = 0
    prev_reclaim = None
    new_low_after = False
    up_vol = 0.0
    down_vol = 0.0
    end_idx = end_time = end_reason = None
    full_repair = False
    # Need per-bar cumulative directional volume from confirm onward; previous close global
    prev_close_global = None
    for i, item in enumerate(flat):
        bar = item["bar"]
        high = float(bar["high"])
        low = float(bar["low"])
        close = float(bar["close"])
        volume = float(bar["volume"])
        if running_high is None or high > running_high:
            running_high = high
        if not armed and running_high >= entry_ref * (1.0 + ARM_RETURN):
            armed = True
        st = {
            "global_bar_idx": i, "event_date": item["day"], "day_bar_idx": item["di"],
            "event_time": str(bar.get("time") or f"{item['day']} {item['clock']}:00"),
            "close": close, "high": high, "low": low, "H_t": running_high,
            "armed": bool(armed),
            "episode_started": bool(episode_started),
            "repair_confirmed": False, "in_episode": False,
            "anchor_high": None, "provisional_low": None, "low_age": None,
            "repair_low": None, "mid_level": None,
            "repair_confirm_index": None, "repair_confirm_time": None,
            "failed_reclaim_count": None, "reclaim_state": None,
            "new_low_after_confirmation": None,
            "repair_ratio": None, "repair_ratio_clipped": None,
            "up_volume_share": None, "up_volume": None, "down_volume": None,
            "repair_score": None, "feature_status": "warmup",
            "invalid_reason": None, "episode_end_reason": None,
            "bars_since_confirm": None,
        }
        # 1) start first episode (only once; never restart later)
        if (not episode_started and armed and
                close <= running_high * (1.0 - DRAWDOWN_START) + 1e-15):
            episode_started = True
            active = True
            confirmed = False
            anchor_high = running_high
            provisional_low = low
            low_age = 0
            start_idx = i
            start_time = st["event_time"]
            failed_reclaim = 0
            prev_reclaim = None
            new_low_after = False
            up_vol = down_vol = 0.0
            end_idx = end_time = end_reason = None
        elif active:
            if not confirmed:
                # update provisional low / age after start
                if low < provisional_low - 1e-15:
                    provisional_low = low
                    low_age = 0
                else:
                    low_age += 1
                if low_age >= LOW_AGE_CONFIRM:
                    confirmed = True
                    repair_low = provisional_low
                    # anchor_high - repair_low must be >0 for repair ratio; if equal mark invalid later
                    mid_level = (anchor_high + repair_low) / 2.0
                    confirm_idx = i
                    confirm_time = st["event_time"]
                    prev_reclaim = None  # initial state at confirm set below
                    # initialize reclaim state at confirm: no failed count yet
                    prev_reclaim = close >= mid_level
                    # accumulate direction volume for j=confirm_idx using previous global close
                    if prev_close_global is not None:
                        if close > prev_close_global + 1e-15:
                            up_vol += volume
                        elif close < prev_close_global - 1e-15:
                            down_vol += volume
                    # confirmation bar does not retroactively flag new low
                if close >= anchor_high - 1e-15:
                    active = False
                    end_idx = i
                    end_time = st["event_time"]
                    end_reason = "full_repair" if confirmed else "full_repair_before_confirm"
                    full_repair = True
            else:
                # after confirmation: fixed repair_low/mid_level; update counters
                if low < repair_low - 1e-15:
                    new_low_after = True
                reclaim = close >= mid_level
                if prev_reclaim is True and reclaim is False:
                    failed_reclaim += 1
                prev_reclaim = reclaim
                if prev_close_global is not None:
                    if close > prev_close_global + 1e-15:
                        up_vol += volume
                    elif close < prev_close_global - 1e-15:
                        down_vol += volume
                if close >= anchor_high - 1e-15:
                    active = False
                    end_idx = i
                    end_time = st["event_time"]
                    end_reason = "full_repair"
                    full_repair = True
        # 2) compute confirmed features at current bar (only while episode in progress / confirmed)
        if episode_started:
            st["episode_started"] = True
            st["anchor_high"] = anchor_high
            st["provisional_low"] = provisional_low
            st["low_age"] = low_age
            st["repair_confirmed"] = bool(confirmed)
            st["repair_low"] = repair_low if confirmed else None
            st["mid_level"] = mid_level if confirmed else None
            st["repair_confirm_index"] = confirm_idx
            st["repair_confirm_time"] = confirm_time
            if confirmed:
                st["failed_reclaim_count"] = failed_reclaim
                st["reclaim_state"] = prev_reclaim
                st["new_low_after_confirmation"] = bool(new_low_after)
                st["bars_since_confirm"] = i - confirm_idx
                st["up_volume"] = up_vol
                st["down_volume"] = down_vol
                denom = anchor_high - repair_low if anchor_high is not None and repair_low is not None else None
                if denom is not None and denom > 0:
                    rr = (close - repair_low) / denom
                    st["repair_ratio"] = rr
                    st["repair_ratio_clipped"] = max(0.0, min(1.0, rr))
                else:
                    st["invalid_reason"] = "repair_denominator_nonpositive"
                if up_vol + down_vol > 0:
                    st["up_volume_share"] = up_vol / (up_vol + down_vol)
                else:
                    st["invalid_reason"] = (st["invalid_reason"] + "|flat_direction_volume_zero"
                                            if st["invalid_reason"] else "flat_direction_volume_zero")
                s1 = st["repair_ratio_clipped"]
                s2 = st["up_volume_share"]
                s3 = math.exp(-failed_reclaim)
                s4 = 0.0 if new_low_after else 1.0
                if None not in (s1, s2):
                    st["repair_score"] = (s1 + s2 + s3 + s4) / 4.0
                    st["feature_status"] = "valid"
                else:
                    st["feature_status"] = "invalid"
                st["in_episode"] = bool(active or (end_idx == i and end_reason == "full_repair" and False))
                # full_repair bar ends episode and is not treated as an active failure-state event
                if end_idx == i and full_repair:
                    st["in_episode"] = False
                    st["episode_end_reason"] = end_reason
                else:
                    st["in_episode"] = bool(active)
            else:
                if end_idx == i and end_reason:
                    st["episode_end_reason"] = end_reason
        states.append(st)
        prev_close_global = close
    # finalize episode summary
    if episode_started:
        if end_reason is None:
            end_reason = "path_end_censored"
            end_idx = len(flat) - 1
            end_time = states[-1]["event_time"] if states else None
        episode = {
            "episode_started": True, "anchor_high": anchor_high,
            "start_index": start_idx,
            "start_time": start_time,
            "repair_confirmed": bool(confirmed),
            "repair_low": repair_low if confirmed else None,
            "mid_level": mid_level if confirmed else None,
            "repair_confirm_index": confirm_idx,
            "repair_confirm_time": confirm_time,
            "provisional_low": provisional_low,
            "low_age": low_age,
            "end_index": end_idx, "end_time": end_time,
            "end_reason": end_reason,
            "full_repair": bool(full_repair),
            "new_low_after_confirmation": bool(new_low_after),
            "failed_reclaim_count": failed_reclaim if confirmed else None,
            "up_volume": up_vol if confirmed else None,
            "down_volume": down_vol if confirmed else None,
            "up_volume_share": ((up_vol / (up_vol + down_vol))
                                if confirmed and up_vol + down_vol > 0 else None),
            "valid_episode": bool(confirmed),
        }
    else:
        episode = {
            "episode_started": False, "anchor_high": None, "start_index": None,
            "start_time": None, "repair_confirmed": False, "repair_low": None,
            "mid_level": None, "repair_confirm_index": None, "repair_confirm_time": None,
            "provisional_low": None, "low_age": None, "end_index": None,
            "end_time": None, "end_reason": "no_episode_started",
            "full_repair": False, "new_low_after_confirmation": False,
            "failed_reclaim_count": None, "up_volume": None, "down_volume": None,
            "up_volume_share": None, "valid_episode": False,
        }
    return {"status": "valid", "bars": states, "episode": episode}


def build_repair_state_events(entry_reference, days, bars_by_day, code="", entry_date="",
                              actual_exit_date=None, outcome_status="closed_data_complete"):
    series = build_repair_series(entry_reference, days, bars_by_day)
    if series.get("status") != "valid":
        return {"status": series.get("status"), "reason": series.get("reason"),
                "events": [], "episode": series.get("episode"), "series": series}
    bars = series["bars"]
    by_day = {}
    for st in bars:
        by_day.setdefault(st["event_date"], {})[st["day_bar_idx"]] = st
    events = []
    for st in bars:
        if not st.get("repair_confirmed"):
            continue
        if not st.get("in_episode"):
            continue
        if st.get("bars_since_confirm") is None or st["bars_since_confirm"] < LOOKBACK:
            continue
        di = st["day_bar_idx"]
        if di + LOOKBACK >= len(ALL_DAY_CLOCKS):
            continue
        day = st["event_date"]
        fwd = [by_day[day].get(j) for j in range(di + 1, di + LOOKBACK + 1)]
        if any(x is None for x in fwd):
            continue
        close_t = float(st["close"])
        anchor = float(st["anchor_high"])
        fwd_close = float(fwd[-1]["close"])
        fwd_max_high = max(float(x["high"]) for x in fwd)
        fwd_min_low = min(float(x["low"]) for x in fwd)
        event = {
            "candidate_code": str(code).zfill(6) if code else "",
            "entry_date": str(entry_date), "event_date": day, "event_time": st["event_time"],
            "day_bar_idx": di, "global_bar_idx": st["global_bar_idx"],
            "armed": st["armed"], "entry_reference": float(entry_reference),
            "H_t": st["H_t"], "close": close_t,
            "anchor_high": st["anchor_high"], "repair_low": st["repair_low"],
            "mid_level": st["mid_level"],
            "repair_confirm_index": st["repair_confirm_index"],
            "repair_confirm_time": st["repair_confirm_time"],
            "bars_since_confirm": st["bars_since_confirm"],
            "repair_ratio": st["repair_ratio"],
            "repair_ratio_clipped": st["repair_ratio_clipped"],
            "up_volume_share": st["up_volume_share"],
            "up_volume": st["up_volume"], "down_volume": st["down_volume"],
            "failed_reclaim_count": st["failed_reclaim_count"],
            "new_low_after_confirmation": st["new_low_after_confirmation"],
            "repair_score": st["repair_score"],
            "feature_status": st["feature_status"], "invalid_reason": st["invalid_reason"],
            "forward_close_return_30m": fwd_close / close_t - 1.0 if close_t > 0 else None,
            "forward_high_return_30m": fwd_max_high / close_t - 1.0 if close_t > 0 else None,
            "forward_adverse_from_anchor_30m": (1.0 - fwd_min_low / anchor) if anchor > 0 else None,
            "forward_full_repair_30m": bool(fwd_max_high >= anchor),
            "actual_exit_date": actual_exit_date, "outcome_status": outcome_status,
        }
        events.append(event)
    return {"status": "valid", "events": events, "episode": series["episode"],
            "series": series}


def evaluate_ra1_bar(bar, repair_state, entry_price, held_trading_day, signal_hhmm):
    """RA1 单棒状态判定；D+1 10:00前禁用；信号只供下一棒 open 执行。"""
    entry = float(entry_price)
    close = _finite((bar or {}).get("close"))
    early = int(held_trading_day) == 1 and str(signal_hhmm) <= "10:00"
    rs = repair_state if isinstance(repair_state, dict) else {}
    out = {
        "signal": "HOLD", "rules": [], "status": "early_pop_window" if early else "evaluated",
        "close": close, "episode_started": bool(rs.get("episode_started")),
        "repair_confirmed": bool(rs.get("repair_confirmed")),
        "in_episode": bool(rs.get("in_episode")),
        "bars_since_confirm": rs.get("bars_since_confirm"),
        "repair_ratio": rs.get("repair_ratio"),
        "up_volume_share": rs.get("up_volume_share"),
        "failed_reclaim_count": rs.get("failed_reclaim_count"),
        "new_low_after_confirmation": rs.get("new_low_after_confirmation"),
        "repair_score": rs.get("repair_score"),
        "episode_started_ok": False, "close_above_entry_ok": False,
        "since_confirm_ok": False, "repair_ratio_ok": False,
        "up_volume_ok": False, "failure_evidence_ok": False,
    }
    if close is None or entry <= 0:
        out["status"] = "invalid_bar"
        return out
    ep_ok = bool(rs.get("episode_started"))
    close_ok = close > entry
    bsc = _finite(rs.get("bars_since_confirm"))
    since_ok = bool(rs.get("repair_confirmed") and bsc is not None and bsc >= LOOKBACK)
    rr = _finite(rs.get("repair_ratio"))
    ratio_ok = rr is not None and rr < 0.5
    uv = _finite(rs.get("up_volume_share"))
    vol_ok = uv is not None and uv < 0.5
    failed = _finite(rs.get("failed_reclaim_count"))
    evidence_ok = bool((failed is not None and failed >= 1)
                       or rs.get("new_low_after_confirmation") is True)
    out.update({
        "episode_started_ok": ep_ok, "close_above_entry_ok": close_ok,
        "since_confirm_ok": since_ok, "repair_ratio_ok": ratio_ok,
        "up_volume_ok": vol_ok, "failure_evidence_ok": evidence_ok,
    })
    if early:
        return out
    triggered = bool(rs.get("in_episode") and ep_ok and close_ok and since_ok
                     and ratio_ok and vol_ok and evidence_ok)
    if triggered:
        out["rules"] = [RA1_RULE]
        out["signal"] = RA1_RULE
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


def replay_position(rec: dict, calendar, bars_by_date, cost=COST):
    """VALIDATION-B 唯一 RA1 单持仓逐棒重放。"""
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
    pop = str(rec.get("actual_reason") or "") == "pop_sell"
    for day in days:
        expected = expected_clocks(pop_day=(pop and day == actual_exit))
        rows = (bars_by_date or {}).get(day) or []
        by_clock, dup, inv = _day_bars_map(rows, day)
        if dup or inv:
            return {"status": "invalid_coverage",
                    "reason": f"duplicate_or_invalid_bar:{day}", "row": None, "traces": []}
        missing = [c for c in expected if c not in by_clock]
        if missing:
            return {"status": "invalid_coverage", "reason": f"missing_bar:{day}:{missing[0]}",
                    "row": None, "traces": []}
    series = build_repair_series(entry_price, days,
                                 {d: (bars_by_date or {}).get(d) or [] for d in days})
    if series.get("status") != "valid":
        return {"status": "invalid_coverage",
                "reason": "repair_series_invalid:" + str(series.get("reason")),
                "row": None, "traces": []}
    state_by_time = {x["event_time"]: x for x in series["bars"]}
    target_price = _finite(rec.get("target_price"))
    if target_price is None:
        tp = _finite(rec.get("target_pct")) or 0.03
        target_price = entry_price * (1.0 + tp)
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
                        "rules": pending["rule"], "status": "locked_sell_skip",
                        "episode_started": pending.get("episode_started"),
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
                        "next_bar_open": exit_px, "rules": pending["rule"],
                        "status": "executed", "episode_started": pending.get("episode_started"),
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
            repair_state = state_by_time.get(current_time)
            ev = evaluate_ra1_bar(bar, repair_state, entry_price, held, clock)
            trace = {
                "code": code, "entry_date": entry_date, "held_trading_day": held,
                "bar_time": current_time, "signal_time": current_time,
                "execution": "none", "status": ev["status"], "rules": "|".join(ev["rules"]),
                **{k: ev.get(k) for k in (
                    "close", "episode_started", "repair_confirmed", "in_episode",
                    "bars_since_confirm", "repair_ratio", "up_volume_share",
                    "failed_reclaim_count", "new_low_after_confirmation", "repair_score",
                    "episode_started_ok", "close_above_entry_ok", "since_confirm_ok",
                    "repair_ratio_ok", "up_volume_ok", "failure_evidence_ok")},
            }
            traces.append(trace)
            if ev["rules"]:
                pending = {"rule": ev["rules"][0], "bar": bar,
                           "signal_time": current_time,
                           "episode_started": ev["episode_started"]}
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
    ent = int(metrics.get("changed_entry_dates") or 0)
    return {"changed_ge_3": changed >= MIN_EVENT_CHANGED,
            "exit_days_ge_2": days >= MIN_EVENT_EXIT_DAYS,
            "entry_dates_ge_2": ent >= MIN_EVENT_ENTRY_DATES,
            "pass": changed >= MIN_EVENT_CHANGED and days >= MIN_EVENT_EXIT_DAYS
                    and ent >= MIN_EVENT_ENTRY_DATES}


def decide_status(g0_pass, train_nominated, validation_confirmed=None,
                  event_pass=None, gates=None):
    """TRAIN/VALIDATION 阶段状态（按任务书第七~十节）。"""
    if not g0_pass:
        return "BLOCKED_DATA"
    if not train_nominated:
        return "DISCOVERY_NEGATIVE"
    if validation_confirmed is None:
        return "TRAIN_NOMINATED_VALIDATION_NOT_RUN"
    if not validation_confirmed:
        return "VALIDATION_NOT_CONFIRMED"
    if event_pass is False:
        return "INSUFFICIENT_EVENTS"
    if not event_pass:
        return "FAIL_IMPLEMENTATION"
    if not gates:
        return "NOT_ADVANCED_PREREGISTERED_GATE_FAILED"
    required = [k for k in gates if not k.startswith("g0_")]
    if all(bool(gates.get(k)) for k in required):
        return "HISTORICAL_VALIDATION_SUPPORTED"
    return "NOT_ADVANCED_PREREGISTERED_GATE_FAILED"
