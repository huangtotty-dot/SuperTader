# -*- coding: utf-8 -*-
"""OSC COHORT-RESIDUAL-1：同期候选组退潮 × 个股冲高回撤（纯函数研究模块）。

不使用行业/概念板块成员，不使用 EOD 排名或当前 watchlist。
任务书：doc/research/2026-12-18_OSC_COHORT-RESIDUAL-1_同期候选组退潮_任务书_DeepSeek.md
"""
from __future__ import annotations

import hashlib
import json
import math

VERSION = "osc-cohort-residual-1"
SCHEMA = "osc-cohort-residual-1.v1"
COST = 0.0006908
TICK = 0.01
ARM_RETURN = 0.02
GIVEBACK_MIN = 0.01
COHORT_SHARE_MIN = 0.60
COHORT_DELTA_MAX = -0.20
COHORT_MEDIAN_MAX = 0.0
MIN_PEERS = 4
C1_RULE = "EXIT_COHORT_RESIDUAL"
D_COHORT_RULE = "D_COHORT"
D_STOCK_RULE = "D_STOCK"
RESIDUAL_RULES = (C1_RULE, D_COHORT_RULE, D_STOCK_RULE)
SHARED_EXIT_REASONS = ("p1_target_limit", "original_pop_sell",
                       "original_sl5_deep", "original_horizon_expired")
TIME_SPLIT = "2026-11-24"
BLOCKS = (("E1", "2026-10-19", "2026-11-13"),
          ("E2", "2026-11-16", "2026-11-27"),
          ("E3", "2026-11-30", "2026-12-17"))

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
        "stock_giveback_min": GIVEBACK_MIN,
        "cohort_below_entry_share_min": COHORT_SHARE_MIN,
        "cohort_delta_30m_max": COHORT_DELTA_MAX,
        "cohort_median_return_below": COHORT_MEDIAN_MAX,
        "delta_lookback_bars": 6,
        "peer_entry_reference": "entry_day_frozen_decision_entry_price",
        "peer_min_count": MIN_PEERS,
        "peer_set_rule": "same_entry_date_full_reason_ok_pool_minus_held_self",
        "cohort_source": "archived_qualified_pool_reason_ok_and_decision_archive",
        "sector_membership_used": False,
        "eod_rank_used": False,
        "current_watchlist_used": False,
        "signal_bar_and_execution": "signal_on_completed_bar_next_bar_open",
        "early_pop_window": "held_trading_day==1 and signal_hhmm<=10:00",
        "armed_same_bar_signal_allowed": True,
        "p1_target_priority": True,
        "p1_limit_trigger": "high>=target+tick_0.01",
        "single_exit_only": True,
        "locked_sell_rule": "one_price_bar_open_below_signal_close_skips_and_retries",
        "ablations": {"D-COHORT": "armed + cohort conditions 3 only",
                      "D-STOCK": "armed + stock giveback condition only"},
        "forbidden_fields": ["RSI", "MACD", "EMA", "ATR", "upper_shadow", "volume_score",
                             "EOD_rank", "heat_age", "survival_probability", "ML",
                             "industry_or_concept_membership"],
        "time_split": TIME_SPLIT,
        "blocks": [list(x) for x in BLOCKS],
        "historical_primary_sample": "candidate_37_common_p1_42_fresh",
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


def split_peers(cohort_codes, held_code):
    """冻结 cohort 去重并剔除持仓股自身；自身不得进入 peer 分母。"""
    held = str(held_code).zfill(6)
    cohort = tuple(sorted({str(c).zfill(6) for c in (cohort_codes or []) if str(c).strip()}))
    peers = tuple(c for c in cohort if c != held)
    return cohort, peers


def cohort_legal(peer_count, min_peers=MIN_PEERS):
    return int(peer_count or 0) >= int(min_peers)


def freeze_cohort(cohort_codes, entry_date: str):
    """入场日冻结 cohort；后续候选池变化不得改写。"""
    _ = str(entry_date)
    return tuple(sorted({str(c).zfill(6) for c in (cohort_codes or []) if str(c).strip()}))


def cohort_intraday_features(peer_bars: dict, peer_references: dict,
                             current_time: str, peers, held_code: str | None = None):
    """冻结 peer 的同期候选组指标（因果，只用当前已完成棒及此前数据）。

    任一 peer 缺必要棒（09:35..当前全部时钟）/重复/非法 -> invalid，不缩分母；
    六根棒前不足 -> warmup，不当作 0/安全。
    """
    peers = tuple(dict.fromkeys(str(p).zfill(6) for p in (peers or [])))
    out = {
        "time": str(current_time), "status": "invalid", "reason": None,
        "peer_count": len(peers), "below_count": None,
        "cohort_below_entry_share": None, "cohort_delta_30m": None,
        "cohort_median_return": None,
    }
    if not peers:
        out["reason"] = "empty_peer_set"
        return out
    if held_code is not None and str(held_code).zfill(6) in peers:
        out["reason"] = "self_in_peer_set_forbidden"
        return out
    try:
        day = str(current_time)[:10]
        clock = str(current_time)[11:16]
    except Exception:
        out["reason"] = "invalid_current_time"
        return out
    if clock not in ALL_DAY_CLOCKS:
        out["reason"] = "current_time_not_on_5min_grid"
        return out
    cur_idx = ALL_DAY_CLOCKS.index(clock)
    needed = list(ALL_DAY_CLOCKS[:cur_idx + 1])
    cutoff = f"{day} {clock}:00"
    closes = {}
    refs = {}
    for code in peers:
        ref = _finite((peer_references or {}).get(code))
        if ref is None or ref <= 0:
            out["reason"] = f"missing_or_invalid_peer_reference:{code}"
            return out
        refs[code] = ref
        rows = (peer_bars or {}).get(code) or []
        rows_upto = [r for r in rows if str(r.get("time") or "") <= cutoff]
        by_clock, duplicates, invalid = _day_bars_map(rows_upto, day)
        if duplicates:
            out["reason"] = f"duplicate_peer_bar:{code}:{sorted(duplicates)[0]}"
            return out
        if invalid:
            out["reason"] = f"invalid_peer_bar:{code}:{sorted(invalid)[0]}"
            return out
        missing = [c for c in needed if c not in by_clock]
        if missing:
            out["reason"] = f"missing_peer_bar:{code}:{day} {missing[0]}:00"
            return out
        closes[code] = [float(by_clock[c]["close"]) for c in needed]

    def _share_and_returns(idx):
        below = 0
        rets = []
        for code in peers:
            cur = closes[code][idx]
            ref = refs[code]
            if cur < ref:
                below += 1
            rets.append(cur / ref - 1.0)
        rets_sorted = sorted(rets)
        n = len(rets_sorted)
        med = rets_sorted[n // 2] if n % 2 else (rets_sorted[n // 2 - 1] + rets_sorted[n // 2]) / 2.0
        return below / len(peers), below, med

    share_now, below_now, median_ret = _share_and_returns(cur_idx)
    out.update({
        "cohort_below_entry_share": share_now,
        "below_count": below_now,
        "cohort_median_return": median_ret,
    })
    if cur_idx < 6:
        out["status"] = "warmup"
        out["reason"] = "insufficient_bars_for_30m_delta"
        return out
    share_prev, _, _ = _share_and_returns(cur_idx - 6)
    out["cohort_delta_30m"] = share_now - share_prev
    out["status"] = "valid"
    out["reason"] = None
    return out


def cohort_conditions_ok(cohort) -> bool:
    if not isinstance(cohort, dict) or cohort.get("status") != "valid":
        return False
    share = _finite(cohort.get("cohort_below_entry_share"))
    delta = _finite(cohort.get("cohort_delta_30m"))
    med = _finite(cohort.get("cohort_median_return"))
    return (share is not None and share >= COHORT_SHARE_MIN
            and delta is not None and delta <= COHORT_DELTA_MAX + 1e-15
            and med is not None and med < COHORT_MEDIAN_MAX)


def update_armed_state(state, bar, entry_price):
    prev_high = _finite((state or {}).get("running_high"))
    high = _finite(bar.get("high")) if isinstance(bar, dict) else None
    if high is None:
        return {"armed": bool((state or {}).get("armed")), "running_high": prev_high}
    running_high = high if prev_high is None else max(prev_high, high)
    armed = bool((state or {}).get("armed")) or running_high >= float(entry_price) * (1.0 + ARM_RETURN)
    return {"armed": armed, "running_high": running_high}


def evaluate_c1_bar(bar, state, cohort, entry_price, held_trading_day, signal_hhmm,
                    rule="C1"):
    entry = float(entry_price)
    new_state = update_armed_state(state, bar, entry)
    armed = bool(new_state["armed"])
    running_high = new_state["running_high"]
    close = _finite(bar.get("close")) if isinstance(bar, dict) else None
    early = int(held_trading_day) == 1 and str(signal_hhmm) <= "10:00"
    out = {
        "signal": "HOLD", "rules": [], "armed": armed,
        "status": "early_pop_window" if early else "evaluated",
        "running_high_since_D1": running_high,
        "stock_giveback": None, "stock_close": close,
        "stock_giveback_ok": False,
        "cohort_status": (cohort or {}).get("status") if isinstance(cohort, dict) else None,
        "cohort_below_entry_share": (cohort or {}).get("cohort_below_entry_share") if isinstance(cohort, dict) else None,
        "cohort_delta_30m": (cohort or {}).get("cohort_delta_30m") if isinstance(cohort, dict) else None,
        "cohort_median_return": (cohort or {}).get("cohort_median_return") if isinstance(cohort, dict) else None,
        "cohort_conditions_ok": False, "rule": rule,
    }
    if close is None or running_high is None or running_high <= 0:
        out["status"] = "invalid_bar"
        return out
    giveback = 1.0 - close / running_high
    giveback_ok = giveback >= GIVEBACK_MIN - 1e-15
    cohort_ok = cohort_conditions_ok(cohort)
    out.update({"stock_giveback": giveback, "stock_giveback_ok": bool(giveback_ok),
                "cohort_conditions_ok": bool(cohort_ok)})
    if early or rule == "P1":
        return out
    if rule == "C1":
        triggered = armed and giveback_ok and cohort_ok
    elif rule == "D_COHORT":
        triggered = armed and cohort_ok
    elif rule == "D_STOCK":
        triggered = armed and giveback_ok
    else:
        raise ValueError("unknown cohort residual rule: %s" % rule)
    if triggered:
        name = {"C1": C1_RULE, "D_COHORT": D_COHORT_RULE, "D_STOCK": D_STOCK_RULE}[rule]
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


def replay_position(rec: dict, calendar, bars_by_date, cohort_feature_fn=None,
                    rule="C1", cost=COST):
    """单持仓逐棒重放（纯函数）；顺序同 P1/C1：前棒信号next open→P1目标→C1→兜底。"""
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
    target_price = _finite(rec.get("target_price"))
    if target_price is None:
        tp = _finite(rec.get("target_pct"))
        if tp is None:
            tp = 0.03
        target_price = entry_price * (1.0 + tp)
    pop = str(rec.get("actual_reason") or "") == "pop_sell"
    state = {"armed": False, "running_high": None}
    pending = None
    traces = []
    result = None
    for pos, day in enumerate(days, 1):
        expected = expected_clocks(pop_day=(pop and day == actual_exit))
        rows = (bars_by_date.get(day) or []) if isinstance(bars_by_date, dict) else []
        by_clock, duplicates, invalid = _day_bars_map(rows, day)
        if duplicates:
            return {"status": "invalid_coverage", "reason": f"duplicate_bar:{day}:{duplicates[0]}",
                    "row": None, "traces": traces}
        if invalid:
            return {"status": "invalid_coverage", "reason": f"invalid_bar:{day}:{invalid[0]}",
                    "row": None, "traces": traces}
        missing = [c for c in expected if c not in by_clock]
        if missing:
            return {"status": "invalid_coverage", "reason": f"missing_bar:{day}:{missing[0]}",
                    "row": None, "traces": traces}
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
            cohort = cohort_feature_fn(day, clock) if callable(cohort_feature_fn) else None
            ev = evaluate_c1_bar(bar, state, cohort, entry_price, held, clock, rule=rule)
            state = {"armed": ev["armed"], "running_high": ev["running_high_since_D1"]}
            trace = {
                "code": code, "entry_date": entry_date, "held_trading_day": held,
                "bar_time": current_time, "signal_time": current_time,
                "execution": "none", "status": ev["status"], "armed": ev["armed"],
                "rules": "|".join(ev["rules"]),
                **{k: ev.get(k) for k in (
                    "stock_giveback", "stock_close", "stock_giveback_ok",
                    "cohort_status", "cohort_below_entry_share", "cohort_delta_30m",
                    "cohort_median_return", "cohort_conditions_ok",
                    "running_high_since_D1")},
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


def trade_net(exit_price, entry_price, cost=COST):
    return float(exit_price) / float(entry_price) - 1.0 - float(cost)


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
    from collections import defaultdict
    by_day = defaultdict(list)
    for r in rows:
        by_day[str(r["actual_exit_date"])].append(float(r[key]))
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
        "changed_cohort_dates": len({str(r["entry_date"]) for r in rows
                                     if str(r.get("h_reason")) in RESIDUAL_RULES}),
        "p1_mean_net_pct": mean([100.0 * x for x in p1]),
        "candidate_mean_net_pct": mean([100.0 * x for x in cand]),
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


def decide_status(g0_a_pass, g0_b_pass, g0_c_pass=None, gates=None):
    """任务书三道前置闸与第七节唯一状态。"""
    if not g0_a_pass:
        return "NO_NEW_INFORMATION"
    if not g0_b_pass:
        return "BLOCKED_DATA"
    if not g0_c_pass:
        return "INSUFFICIENT_EVENTS"
    if not gates:
        return "NOT_ADVANCED_PREREGISTERED_GATE_FAILED"
    required = [k for k in gates.keys() if k not in ("g0_a_pass", "g0_b_pass", "g0_c_pass")]
    if all(bool(gates.get(k)) for k in required):
        return "HISTORICAL_MECHANISM_SUPPORTED"
    return "NOT_ADVANCED_PREREGISTERED_GATE_FAILED"
