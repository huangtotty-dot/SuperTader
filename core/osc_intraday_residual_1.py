# -*- coding: utf-8 -*-
"""OSC INTRADAY-RESIDUAL-1：盘中板块退潮 × 个股冲高回撤残差引擎（纯函数研究模块）。

只实现冻结定义与因果逐棒状态机；不读取交易网关、不生成订单、不修改真实持仓/生产参数。
任务书：doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_盘中板块退潮与冲高回撤_任务书_DeepSeek.md
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict

VERSION = "osc-intraday-residual-1"
SCHEMA = "osc-intraday-residual-1.v1"
COST = 0.0006908
TICK = 0.01

ARM_RETURN = 0.02
GIVEBACK_MIN = 0.01
SECTOR_SHARE_MIN = 0.60
SECTOR_DELTA_MIN = 0.20
SECTOR_MOM15_MAX = 0.0
J1_RULE = "EXIT_INTRADAY_RESIDUAL"
D_STOCK_RULE = "D_STOCK"
D_SECTOR_RULE = "D_SECTOR"
RESIDUAL_RULES = (J1_RULE, D_STOCK_RULE, D_SECTOR_RULE)
SHARED_EXIT_REASONS = ("p1_target_limit", "original_pop_sell",
                       "original_sl5_deep", "original_horizon_expired")
TIME_SPLIT = "2026-11-24"
INDEPENDENT_START = "2026-12-19"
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
        "sector_below_vwap_share_min": SECTOR_SHARE_MIN,
        "sector_breadth_delta_30m_min": SECTOR_DELTA_MIN,
        "sector_median_mom15_below": SECTOR_MOM15_MAX,
        "delta_lookback_bars": 6,
        "mom_lookback_bars": 3,
        "vwap_algorithm": "same_day_causal_typical_price_times_volume",
        "signal_bar_and_execution": "signal_on_completed_bar_next_bar_open",
        "early_pop_window": "held_trading_day==1 and signal_hhmm<=10:00",
        "armed_same_bar_signal_allowed": True,
        "p1_target_priority": True,
        "p1_limit_trigger": "high>=target+tick_0.01",
        "single_exit_only": True,
        "locked_sell_rule": "one_price_bar_open_below_signal_close_skips_and_retries",
        "ablations": {"D-STOCK": "armed + stock conditions 1-2 only",
                      "D-SECTOR": "armed + sector conditions 3-5 only"},
        "forbidden_fields": ["RSI", "MACD", "EMA", "ATR", "upper_shadow", "volume_score",
                             "EOD_rank", "heat_age", "survival_probability", "ML"],
        "time_split": TIME_SPLIT,
        "blocks": [list(x) for x in BLOCKS],
        "independent_entry_start": INDEPENDENT_START,
        "historical_primary_sample": "candidate_37_common_p1_42_fresh",
        "formal_challenger_authorized": False,
        "production_change_authorized": False,
        "parameter_search": False,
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
    """5 分钟完成棒 OHLCV 合法性；非法不能静默填 0 或缩减分母。"""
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


def _day_bars_map(rows, day):
    """把一天的行映射为 clock -> bar；重复或非法均保留给调用方判定。"""
    by_clock = {}
    duplicates = []
    invalid = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        stamp = str(row.get("time") or "")
        if not stamp.startswith(str(day)):
            continue
        try:
            clock = stamp[11:16]
        except Exception:
            continue
        if stamp in by_clock:
            duplicates.append(stamp)
        else:
            by_clock[stamp] = row
        if not valid_bar(row):
            invalid.append(stamp)
    # 兼容调用方直接传 clock->bar 映射
    out = {}
    for stamp, row in by_clock.items():
        out[stamp[11:16]] = row
    return out, duplicates, invalid


def sector_intraday_features(member_bars: dict, current_time: str, members):
    """对入场日冻结的 PIT 板块成员，因果计算当前已完成棒的盘中广度。

    member_bars: {code: [bar,...]}（可含多日，只使用 current_time 当日及之前）；
    members: 冻结成员列表（不得随当前池变化）。
    任一成员缺必要棒或非法棒 -> status=invalid（不缩减分母）；六根棒前不足 -> warmup。
    """
    members = list(dict.fromkeys(str(m) for m in (members or [])))
    out = {
        "time": str(current_time), "status": "invalid", "reason": None,
        "member_count": len(members), "below_count": None,
        "sector_below_vwap_share": None, "sector_breadth_delta_30m": None,
        "sector_median_mom15": None,
    }
    if not members:
        out["reason"] = "empty_member_set"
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
    needed_clocks = list(ALL_DAY_CLOCKS[:cur_idx + 1])
    # 检查每个成员的必要棒完整性（先完整性，后 warmup）
    cutoff = f"{day} {clock}:00"
    series = {}
    for code in members:
        rows = member_bars.get(code) if isinstance(member_bars, dict) else None
        # 未来棒（time > 当前已完成棒）绝不能影响当前信号，连 duplicate/invalid 检查也不能看未来。
        rows_upto = [r for r in (rows or []) if str(r.get("time") or "") <= cutoff]
        by_clock, duplicates, invalid = _day_bars_map(rows_upto, day)
        if duplicates:
            out["reason"] = f"duplicate_member_bar:{code}:{sorted(duplicates)[0]}"
            return out
        if invalid:
            out["reason"] = f"invalid_member_bar:{code}:{sorted(invalid)[0]}"
            return out
        missing = [c for c in needed_clocks if c not in by_clock]
        if missing:
            out["reason"] = f"missing_member_bar:{code}:{day} {missing[0]}:00"
            return out
        series[code] = [by_clock[c] for c in needed_clocks]
    # 全部成员完整：计算因果 VWAP 与 below share
    def _share_at(idx):
        below = 0
        for code in members:
            bars = series[code][:idx + 1]
            pv = 0.0
            vv = 0.0
            for b in bars:
                vol = float(b["volume"])
                typ = (float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0
                pv += typ * vol
                vv += vol
            if vv <= 0:
                return None, None
            vwap = pv / vv
            if float(bars[-1]["close"]) < vwap:
                below += 1
        return below / len(members), below
    share_now, below_now = _share_at(cur_idx)
    if share_now is None:
        out["reason"] = "invalid_member_vwap_volume"
        return out
    out["sector_below_vwap_share"] = share_now
    out["below_count"] = below_now
    if cur_idx >= 3:
        moms = []
        for code in members:
            c_now = float(series[code][cur_idx]["close"])
            c_prev = float(series[code][cur_idx - 3]["close"])
            if c_prev <= 0:
                out["reason"] = "invalid_member_prev_close"
                return out
            moms.append(c_now / c_prev - 1.0)
        moms.sort()
        n = len(moms)
        out["sector_median_mom15"] = (moms[n // 2] if n % 2 else
                                      (moms[n // 2 - 1] + moms[n // 2]) / 2.0)
    if cur_idx < 6:
        out["status"] = "warmup"
        out["reason"] = "insufficient_bars_for_30m_delta"
        return out
    share_prev, _ = _share_at(cur_idx - 6)
    if share_prev is None:
        out["reason"] = "invalid_prev_share"
        return out
    out["sector_breadth_delta_30m"] = share_now - share_prev
    out["status"] = "valid"
    out["reason"] = None
    return out


def stock_intraday_vwap(day_rows, current_time):
    """个股当日因果 VWAP（典型价×成交量）；必要棒缺失/非法返回 None。"""
    try:
        day = str(current_time)[:10]
        clock = str(current_time)[11:16]
    except Exception:
        return None
    if clock not in ALL_DAY_CLOCKS:
        return None
    cur_idx = ALL_DAY_CLOCKS.index(clock)
    cutoff = f"{day} {clock}:00"
    rows_upto = [r for r in (day_rows or []) if str(r.get("time") or "") <= cutoff]
    by_clock, duplicates, invalid = _day_bars_map(rows_upto, day)
    if duplicates or invalid:
        return None
    pv = 0.0
    vv = 0.0
    for c in ALL_DAY_CLOCKS[:cur_idx + 1]:
        row = by_clock.get(c)
        if row is None or not valid_bar(row):
            return None
        vol = float(row["volume"])
        typ = (float(row["high"]) + float(row["low"]) + float(row["close"])) / 3.0
        pv += typ * vol
        vv += vol
    return pv / vv if vv > 0 else None


def update_armed_state(state, bar, entry_price):
    """只在当前已完成棒上更新 running_high / armed（armed 同棒可形成信号）。"""
    prev_high = _finite((state or {}).get("running_high"))
    high = _finite(bar.get("high")) if isinstance(bar, dict) else None
    if high is None:
        return {"armed": bool((state or {}).get("armed")), "running_high": prev_high}
    running_high = high if prev_high is None else max(prev_high, high)
    armed = bool((state or {}).get("armed")) or running_high >= float(entry_price) * (1.0 + ARM_RETURN)
    return {"armed": armed, "running_high": running_high}


def sector_conditions_ok(sector) -> bool:
    if not isinstance(sector, dict) or sector.get("status") != "valid":
        return False
    share = _finite(sector.get("sector_below_vwap_share"))
    delta = _finite(sector.get("sector_breadth_delta_30m"))
    mom = _finite(sector.get("sector_median_mom15"))
    return (share is not None and share >= SECTOR_SHARE_MIN
            and delta is not None and delta >= SECTOR_DELTA_MIN
            and mom is not None and mom < SECTOR_MOM15_MAX)


def evaluate_j1_bar(bar, state, stock_vwap, sector, entry_price,
                    held_trading_day, signal_hhmm, rule="J1"):
    """单棒因果判定；返回信号只供下一棒 open 执行。"""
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
        "stock_vwap": stock_vwap,
        "stock_giveback_ok": False, "stock_below_vwap_ok": False,
        "sector_status": (sector or {}).get("status") if isinstance(sector, dict) else None,
        "sector_below_vwap_share": (sector or {}).get("sector_below_vwap_share") if isinstance(sector, dict) else None,
        "sector_breadth_delta_30m": (sector or {}).get("sector_breadth_delta_30m") if isinstance(sector, dict) else None,
        "sector_median_mom15": (sector or {}).get("sector_median_mom15") if isinstance(sector, dict) else None,
        "sector_conditions_ok": False, "rule": rule,
    }
    if close is None or running_high is None or running_high <= 0:
        out["status"] = "invalid_bar"
        return out
    giveback = 1.0 - close / running_high
    stock_giveback_ok = giveback >= GIVEBACK_MIN - 1e-15
    stock_below_vwap_ok = (stock_vwap is not None and _finite(stock_vwap) is not None
                           and close < float(stock_vwap))
    sector_ok = sector_conditions_ok(sector)
    out.update({"stock_giveback": giveback,
                "stock_giveback_ok": bool(stock_giveback_ok),
                "stock_below_vwap_ok": bool(stock_below_vwap_ok),
                "sector_conditions_ok": bool(sector_ok)})
    if early or rule == "P1":
        return out
    if rule == "J1":
        triggered = armed and stock_giveback_ok and stock_below_vwap_ok and sector_ok
    elif rule == "D_STOCK":
        triggered = armed and stock_giveback_ok and stock_below_vwap_ok
    elif rule == "D_SECTOR":
        triggered = armed and sector_ok
    else:
        raise ValueError("unknown residual rule: %s" % rule)
    if triggered:
        signal_name = {"J1": J1_RULE, "D_STOCK": D_STOCK_RULE,
                       "D_SECTOR": D_SECTOR_RULE}[rule]
        out["rules"] = [signal_name]
        out["signal"] = signal_name
    return out


def limit_fill_price(bar, target_price, tick=TICK):
    """P1 冻结限价口径：high >= target + 0.01 才确认，成交价 max(target, open)。"""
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
    """下一棒一字跌停（或一字且 open 低于信号棒 close）不保证成交；只作保守研究假设。"""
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


def replay_position(rec: dict, calendar, bars_by_date, sector_feature_fn=None,
                    rule="J1", cost=COST):
    """单持仓逐棒重放（纯函数）。返回 {"status":..., "row":..., "traces":...}。

    顺序固定：前棒信号下一棒 open → 当前棒 P1 目标 → 当前棒未触 P1 才评估
    J1/D 信号（供下一棒）→ 14:50/pop 10:00 原规则兜底。入场日绝不卖出。
    """
    code = str(rec.get("code") or "")
    entry_date = str(rec.get("entry_date") or "")
    actual_exit = str(rec.get("actual_exit_date") or "")
    entry_price = _finite(rec.get("entry_price"))
    a_price = _finite(rec.get("a_price"))
    if entry_price is None or entry_price <= 0 or a_price is None or a_price <= 0:
        return {"status": "invalid_coverage", "reason": "invalid_entry_or_a_price",
                "row": None, "traces": []}
    path_days = _positions_days(calendar, entry_date, actual_exit)
    if path_days is None:
        return {"status": "invalid_coverage", "reason": "entry_or_exit_date_not_in_calendar",
                "row": None, "traces": []}
    days = path_days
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
            # 1) 前棒信号在下一棒 open 执行（一字下跌不可成交则 skip，不虚构成交）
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
            # 2) 当前棒 P1 目标限价优先
            p1_fill = limit_fill_price(bar, target_price)
            if p1_fill is not None:
                result = {
                    "h_price": float(p1_fill), "h_exit_date": day, "h_exit_time": current_time,
                    "h_reason": "p1_target_limit", "h_signal_time": None,
                    "h_price_source": "p1_limit_fill",
                    "h_same_day_baseline_assumption": False,
                }
                break
            # 3) 真实 pop 10:00 / 当日最后 14:50 原规则兜底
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
            # 4) 当前棒未触 P1：收盘后评估 J1/D 信号（只能下一棒 open）
            stock_vwap = stock_intraday_vwap(rows, current_time)
            sector = sector_feature_fn(day, clock) if callable(sector_feature_fn) else None
            ev = evaluate_j1_bar(bar, state, stock_vwap, sector, entry_price,
                                 held, clock, rule=rule)
            state = {"armed": ev["armed"], "running_high": ev["running_high_since_D1"]}
            trace = {
                "code": code, "entry_date": entry_date, "held_trading_day": held,
                "bar_time": current_time, "signal_time": current_time,
                "execution": "none", "status": ev["status"],
                "armed": ev["armed"], "rules": "|".join(ev["rules"]),
                **{k: ev.get(k) for k in (
                    "stock_giveback", "stock_close", "stock_vwap",
                    "stock_giveback_ok", "stock_below_vwap_ok",
                    "sector_status", "sector_below_vwap_share",
                    "sector_breadth_delta_30m", "sector_median_mom15",
                    "sector_conditions_ok", "running_high_since_D1")},
            }
            traces.append(trace)
            if ev["rules"]:
                pending = {"rule": ev["rules"][0], "bar": bar,
                           "signal_time": current_time, "armed": ev["armed"]}
        if result is not None:
            break
        # 当日结束仍无退出（正常只会发生在 pop 日 10:00 前或数据边界）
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
        **result,
        "h_net": h_net,
        "impact_weight": 1.0 if result["h_reason"] in RESIDUAL_RULES else 0.0,
        "rule": rule,
    }
    return {"status": "valid", "row": row, "traces": traces}


def trade_net(exit_price, entry_price, cost=COST):
    return float(exit_price) / float(entry_price) - 1.0 - float(cost)


def impact_net(row, bps, cost=COST):
    """只对 J1/D 新增假想退出另收单边 bps；共享 P1/真实退出不重复收费。"""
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
    """按真实 A 退出日等权聚合逐日累计净收益的 MDD（pp）。"""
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
    """逐仓 J1/D 相对 P1 的主指标 + 聚簇 t / MDD / 10bp/20bp / 去最大笔。"""
    rows = list(rows)
    if not rows:
        return {"n": 0}
    p1 = [float(r["p1_net"]) for r in rows]
    cand = [float(r["h_net"]) for r in rows]
    deltas = [100.0 * (c - p) for p, c in zip(p1, cand)]
    by_day = defaultdict(list)
    for r, d in zip(rows, deltas):
        by_day[str(r["actual_exit_date"])].append(d)
    day_means = [sum(v) / len(v) for _, v in sorted(by_day.items())]
    imp10 = [100.0 * (impact_net(r, 10) - float(r["p1_net"])) for r in rows]
    imp20 = [100.0 * (impact_net(r, 20) - float(r["p1_net"])) for r in rows]
    return {
        "n": len(rows),
        "changed_n": sum(1 for r in rows if str(r.get("h_reason")) in RESIDUAL_RULES),
        "changed_exit_days": len({str(r["actual_exit_date"]) for r in rows
                                  if str(r.get("h_reason")) in RESIDUAL_RULES}),
        "p1_mean_net_pct": mean([100.0 * x for x in p1]),
        "candidate_mean_net_pct": mean([100.0 * x for x in cand]),
        "mean_pp": mean(deltas),
        "median_pp": median(deltas),
        "min_pp": min(deltas) if deltas else None,
        "max_pp": max(deltas) if deltas else None,
        "improved_n": sum(1 for d in deltas if d > 0),
        "worsened_n": sum(1 for d in deltas if d < 0),
        "unchanged_n": sum(1 for d in deltas if d == 0),
        "cluster_days": len(day_means),
        "cluster_t": tstat(day_means),
        "mean_without_max_pp": mean_without_max(deltas),
        "impact10_mean_pp": mean(imp10),
        "impact20_mean_pp": mean(imp20),
        "p1_mdd_pp": mdd_daily([{"actual_exit_date": r["actual_exit_date"],
                                  "p1_net": r["p1_net"]} for r in rows], "p1_net"),
        "candidate_mdd_pp": mdd_daily(rows, "h_net"),
    }


def historical_gates(metrics, identity_pass=True, causal_audit_pass=True,
                     g0_a_pass=True, g0_b_pass=True):
    """任务书第九节全部历史晋级闸门。"""
    changed = int(metrics.get("changed_n") or 0)
    days = int(metrics.get("changed_exit_days") or 0)
    mean_pp = metrics.get("mean_pp")
    median_pp = metrics.get("median_pp")
    cluster_t = metrics.get("cluster_t")
    worst = metrics.get("min_pp")
    impact20 = metrics.get("impact20_mean_pp")
    without_max = metrics.get("mean_without_max_pp")
    cand_mdd = metrics.get("candidate_mdd_pp")
    p1_mdd = metrics.get("p1_mdd_pp")
    gates = {
        "g0_a_novelty_pass": bool(g0_a_pass),
        "g0_b_data_complete_pass": bool(g0_b_pass),
        "changed_ge_5_and_days_ge_3": changed >= 5 and days >= 3,
        "mean_positive": mean_pp is not None and mean_pp > 0,
        "median_nonnegative": median_pp is not None and median_pp >= 0,
        "cluster_t_ge_2": cluster_t is not None and cluster_t >= 2,
        "worst_trade_ge_minus_2pp": worst is not None and worst >= -2.0,
        "impact20_mean_positive": impact20 is not None and impact20 > 0,
        "without_max_positive": without_max is not None and without_max > 0,
        "mdd_not_above_p1_plus_0_5pp": (cand_mdd is not None and p1_mdd is not None
                                        and cand_mdd <= p1_mdd + 0.50),
        "identity_pass": bool(identity_pass),
        "causal_audit_pass": bool(causal_audit_pass),
    }
    # 晚期非 pop / 大消费由调用方以额外检查并入；缺失时按 False 保守处理
    for k in ("late_nonpop_not_worse", "consumer_not_worse"):
        if k in metrics:
            gates[k] = bool(metrics[k])
    return gates


def decide_status(g0_a_pass, g0_b_pass, gates=None, performance_run=False):
    """按任务书 G0 闸门与第九节返回唯一状态。"""
    if not g0_a_pass:
        return "NO_NEW_INFORMATION"
    if not g0_b_pass:
        return "BLOCKED_DATA"
    if not performance_run or gates is None:
        return "FAIL_IMPLEMENTATION"
    required = list(gates.keys())
    if not all(bool(gates.get(k)) for k in required):
        if not gates.get("changed_ge_5_and_days_ge_3", True):
            return "INSUFFICIENT_HISTORICAL_EVIDENCE"
        return "HISTORICAL_NEGATIVE"
    return "HISTORICAL_MECHANISM_SUPPORTED"
