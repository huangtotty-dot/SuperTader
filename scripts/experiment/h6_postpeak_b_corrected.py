# -*- coding: utf-8 -*-
"""Stage 25 追加：修正严格 T+1 后的六个 sent_ma B_half/B_full 离线对照。

不读取 Stage 24 旧组合收益，不修改 A2 或 Stage 24 文件。冻结信号、日历与
日线加载复用 A2 的只读 SHA 核验；门控只读 Stage 24 冻结 gate_daily.json。
baseline 与 A2 修正账本在同一输入上独立重跑并做逐项等价校验。

固定会计顺序：D+1 pop -> B 减仓 -> 新买 -> 14:50 到期/止损 -> EOD MTM。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime
import json
import math
from pathlib import Path
import statistics
import sys
import time

# 支持从任意工作目录直接执行本脚本；不改动被复用的 A2 模块。
_BOOT_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(_BOOT_ROOT), str(_BOOT_ROOT / "execution" / "auto")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from scripts.experiment import h2h6_postpeak_a2 as a2
from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK
from oversold_gap_confirm.executor import layered_exit_params

ROOT = a2.ROOT
AS_OF = a2.AS_OF
CAPITAL = a2.CAPITAL
DAILY_BUDGET = a2.DAILY_BUDGET
SINGLE_BUDGET = a2.SINGLE_BUDGET
HEADROOM = a2.HEADROOM
LOT = a2.LOT
DEEP_DEV20 = a2.DEEP_DEV20
LAYERS = a2.LAYERS
STAGE24_DIR = a2.STAGE24_DIR
GATE_PATH = STAGE24_DIR / "gate_daily.json"
OUT_DIR = ROOT / "t_io" / "validation" / "h6_postpeak_b_corrected"
B_ARMS = ("baseline", "B_half", "B_full")
# 固定保留的六个 B_half 候选；不得看结果后增删或换臂。
VARIANTS = (
    {"zone": "all", "variant": "slope5"},
    {"zone": "mid60", "variant": "slope1"},
    {"zone": "mid60", "variant": "strict"},
    {"zone": "mid70", "variant": "slope1"},
    {"zone": "mid70", "variant": "slope5"},
    {"zone": "mid70", "variant": "strict"},
)


def variant_id(spec: dict) -> str:
    return f"sent_ma_{spec['variant']}_{spec['zone']}"


def gate_key(spec: dict) -> str:
    return f"sent_ma|{spec['variant']}"


def zone_ok(value, zone: str) -> bool:
    value = a2.temperature(value)
    if value is None:
        return False
    if zone == "all":
        return True
    if zone == "mid60":
        return 40.0 <= value < 60.0
    if zone == "mid70":
        return 40.0 <= value < 70.0
    raise ValueError(f"未知温区: {zone}")


def lagged_action(calendar: list, states: dict, action_date: str, zone: str) -> dict:
    """T 日只读取冻结日历中 T-1 的 EOD 状态；NA/缺日均不触发。"""
    if action_date not in calendar:
        return {"trigger": False, "source_date": None, "value": None,
                "status": "date_not_in_calendar"}
    i = calendar.index(action_date)
    if i <= 0:
        return {"trigger": False, "source_date": None, "value": None,
                "status": "no_previous_session"}
    source = calendar[i - 1]
    state = dict(states.get(source) or {})
    return {**state, "source_date": source, "zone": zone,
            "trigger": bool(state.get("trigger")) and zone_ok(state.get("value"), zone)}


def simulate_b_portfolio(signals: list, bars: dict, calendar: list, arm: str,
                         states: dict, zone: str, start_date: str, end_date: str = AS_OF,
                         config: a2.LedgerConfig = a2.LedgerConfig()) -> dict:
    """与 A2 同口径的修正账本；B 卖量始终不超过 qty-today_buy_qty。"""
    if arm not in B_ARMS:
        raise ValueError(arm)
    if start_date not in calendar or end_date not in calendar:
        raise ValueError("共同起止日期必须都在冻结日历")
    sim_days = [d for d in calendar if start_date <= d <= end_date]
    if not sim_days or sim_days[0] != start_date or sim_days[-1] != end_date:
        raise ValueError("共同窗口无效")
    cal_pos = {d: i for i, d in enumerate(calendar)}
    day_signals = defaultdict(list)
    for sig in signals:
        day_signals[sig["entry_date"]].append(sig)
    for rows in day_signals.values():
        rows.sort(key=a2.entry_sort_key)

    cash = float(config.capital)
    open_pos = {}
    daily, events, roundtrips, reductions = [], [], [], []
    counts = Counter()
    notional_buy = notional_sell = fee_buy_total = fee_sell_total = 0.0
    triggered_days = set()

    def sell(code, requested_qty, price, day, reason, action=None):
        nonlocal cash, notional_sell, fee_sell_total
        rec = open_pos.get(code)
        px = a2.number(price)
        if rec is None or px is None:
            counts["sell_not_executed"] += 1
            return False
        old_qty = int(rec["qty"])
        today_buy = int(rec["today_buy_qty"])
        sellable = max(0, old_qty - today_buy)
        qty = min(int(requested_qty), sellable)
        if requested_qty > sellable:
            counts["sell_t1_limited"] += 1
            counts["t1_locked_qty"] += int(requested_qty) - sellable
        if qty <= 0:
            counts["sell_t1_fully_locked"] += 1
            return False
        gross = qty * px
        fee = gross * FEE_SELL_STOCK
        allocated_cost = rec["invested_cost"] * qty / old_qty
        pnl = gross - fee - allocated_cost
        cash += gross - fee
        notional_sell += gross
        fee_sell_total += fee
        rec["qty"] -= qty
        rec["invested_cost"] -= allocated_cost
        rec["total_sell_qty"] += qty
        rec["total_sell_gross"] += gross
        rec["total_sell_fee"] += fee
        rec["realized_net_pnl"] += pnl
        event = {
            "date": day, "code": code, "side": "SELL", "qty": qty,
            "requested_qty": int(requested_qty), "price": px, "gross": gross, "fee": fee,
            "reason": reason, "net_pnl_allocated": pnl,
            "position_qty_before": old_qty, "today_buy_qty": today_buy,
            "sellable_qty_before": sellable,
            "remaining_qty": rec["qty"], "remaining_today_buy_qty": rec["today_buy_qty"],
            "position_entry_date": rec["entry_date"],
            "position_entry_price_weighted": rec["entry_price"],
            "prod_temp": rec.get("prod_temp"), "dev20": rec.get("dev20"),
            "source_signal_ids": list(rec["source_signal_ids"]),
        }
        if reason in ("B_half", "B_full"):
            action = action or {}
            event.update({
                "action_date": day, "action_id": f"{arm}|{day}",
                "gate_source_date": action.get("source_date"),
                "gate_trigger": bool(action.get("trigger")),
                "gate_value": action.get("value"), "gate_zone": zone,
                "gate_variant": (action.get("variant") or action.get("gate_variant")),
                "b_rule": reason,
            })
            reductions.append(event)
            counts[f"{reason}_events"] += 1
        events.append(event)
        counts[f"sell_{reason}"] += 1
        if rec["qty"] == 0:
            complete_pnl = (rec["total_sell_gross"] - rec["total_sell_fee"]
                            - rec["total_buy_gross"] - rec["total_buy_fee"])
            roundtrips.append({
                "code": code, "entry_date": rec["entry_date"],
                "last_entry_date": rec["last_entry_date"], "exit_date": day,
                "reason": reason, "holding_sessions": cal_pos[day] - cal_pos[rec["entry_date"]],
                "buy_qty": rec["total_buy_qty"], "sell_qty": rec["total_sell_qty"],
                "buy_gross": rec["total_buy_gross"], "sell_gross": rec["total_sell_gross"],
                "buy_fee": rec["total_buy_fee"], "sell_fee": rec["total_sell_fee"],
                "net_pnl": complete_pnl,
                "average_buy_price": rec["total_buy_gross"] / rec["total_buy_qty"],
                "average_sell_price": rec["total_sell_gross"] / rec["total_sell_qty"],
                "prod_temp": rec.get("prod_temp"), "dev20": rec.get("dev20"),
                "source_signal_ids": list(rec["source_signal_ids"]),
                "execution_signal_ids": list(rec["execution_signal_ids"]),
            })
            open_pos.pop(code, None)
        return True

    for day in sim_days:
        # 昨日买入今日转为可卖；今日买入随后逐笔计入 today_buy_qty。
        for rec in open_pos.values():
            rec["today_buy_qty"] = 0
        action = lagged_action(calendar, states, day, zone)
        if arm in ("B_half", "B_full") and action.get("trigger"):
            triggered_days.add(day)

        # ① D+1 pop，先于 B 减仓与新买。
        for code in sorted(list(open_pos)):
            rec = open_pos.get(code)
            if rec is None:
                continue
            age = cal_pos[day] - cal_pos[rec["entry_date"]]
            bar = (bars.get(code) or {}).get(day)
            if age != 1 or bar is None:
                continue
            pop = layered_exit_params(rec.get("prod_temp"), pop_targets=(0.02, 0.03, 0.05))[0]
            target = rec["entry_price"] * (1.0 + pop)
            if bar["open"] >= target or bar["high"] >= target:
                sell(code, rec["qty"], bar["open"] if bar["open"] >= target else target,
                     day, "pop_sell")

        # ② B 对 T-1 触发日 T 的既有可卖仓减半/全清；此时尚无当日新买。
        if arm in ("B_half", "B_full") and action.get("trigger"):
            counts["B_triggered_days"] += 1
            for code in sorted(list(open_pos)):
                rec = open_pos.get(code)
                if rec is None:
                    continue
                sellable = max(0, int(rec["qty"]) - int(rec["today_buy_qty"]))
                if rec["entry_date"] == day or sellable <= 0:
                    counts["B_t1_locked"] += 1
                    continue
                bar = (bars.get(code) or {}).get(day)
                open_price = a2.number((bar or {}).get("open"))
                if open_price is None:
                    counts["B_no_open_price"] += 1
                    continue
                qty = sellable if arm == "B_full" else (sellable // 2 // config.lot) * config.lot
                if qty < config.lot:
                    counts["B_below_one_lot"] += 1
                    continue
                sell(code, qty, open_price, day, arm, action=action)

        # ③ 新买，费用/现金/日预算/排序与 A2 baseline 完全一致。
        daily_left = float(config.daily_budget)
        day_buy_gross = 0.0
        for sig in day_signals.get(day, []):
            code, px = sig["code"], a2.number(sig["entry_price"])
            counts["engine_candidates"] += 1
            old = open_pos.get(code)
            if old is not None and old["entry_date"] == day:
                counts["buy_duplicate_same_day"] += 1
                events.append({"date": day, "code": code, "side": "BUY_SKIP",
                               "reason": "duplicate_same_day", "qty": 0,
                               "source_signal_id": sig["source_signal_id"]})
                continue
            if px is None or daily_left <= 0:
                reason = "invalid_price" if px is None else "daily_budget_exhausted"
                counts[f"buy_{reason}"] += 1
                events.append({"date": day, "code": code, "side": "BUY_SKIP",
                               "reason": reason, "qty": 0,
                               "source_signal_id": sig["source_signal_id"]})
                continue
            triggered = bool(sig.get("primary_trigger"))
            single_cap = config.single_budget
            cap = a2.buy_cap(False, daily_left, cash, config, "baseline")
            qty = a2.floor_lot(cap, px, config.lot)
            while qty >= config.lot and qty * px * (1.0 + FEE_BUY_STOCK) > cash + 1e-8:
                qty -= config.lot
            if qty < config.lot:
                counts["buy_below_lot_or_cash"] += 1
                events.append({"date": day, "code": code, "side": "BUY_SKIP",
                               "reason": "below_lot_or_cash", "qty": 0, "price": px,
                               "single_cap": single_cap, "cap": cap,
                               "daily_left": daily_left, "cash": cash,
                               "source_signal_id": sig["source_signal_id"]})
                continue
            gross = qty * px
            fee = gross * FEE_BUY_STOCK
            cash -= gross + fee
            if cash < -1e-6:
                raise AssertionError("cash overdraft")
            cash = max(0.0, cash)
            daily_left -= gross
            notional_buy += gross
            fee_buy_total += fee
            day_buy_gross += gross
            counts["executed_entries"] += 1
            if triggered:
                counts["triggered_executed_entries"] += 1
            event = {
                "date": day, "code": code, "side": "BUY", "qty": qty,
                "price": px, "gross": gross, "fee": fee, "reason": "osc_entry",
                "single_cap": single_cap, "cap": cap, "daily_left_after": daily_left,
                "primary_trigger": triggered, "delayed": bool(sig.get("delayed")),
                "delay_sessions": int(sig.get("delay_sessions") or 0),
                "source_signal_id": sig["source_signal_id"],
                "execution_signal_id": sig["execution_signal_id"],
                "original_entry_date": sig["original_entry_date"],
                "original_entry_price": sig["original_entry_price"],
                "prod_temp": sig.get("prod_temp"), "dev20": sig.get("dev20"),
                "gap": sig.get("gap"),
            }
            if old is None:
                rec = {
                    "entry_date": day, "last_entry_date": day,
                    "original_entry_date": sig["original_entry_date"],
                    "entry_price": px, "qty": qty, "today_buy_qty": qty,
                    "dev20": sig.get("dev20"), "prod_temp": sig.get("prod_temp"),
                    "board": sig.get("board"), "invested_cost": gross + fee,
                    "last_price": px, "total_buy_qty": qty,
                    "total_buy_gross": gross, "total_buy_fee": fee,
                    "total_sell_qty": 0, "total_sell_gross": 0.0, "total_sell_fee": 0.0,
                    "realized_net_pnl": 0.0,
                    "source_signal_ids": [sig["source_signal_id"]],
                    "execution_signal_ids": [sig["execution_signal_id"]],
                }
                open_pos[code] = rec
            else:
                new_qty = old["qty"] + qty
                old["entry_price"] = (old["entry_price"] * old["qty"] + px * qty) / new_qty
                old["qty"] = new_qty
                old["today_buy_qty"] += qty
                old["invested_cost"] += gross + fee
                old["last_price"] = px
                old["last_entry_date"] = day
                old["total_buy_qty"] += qty
                old["total_buy_gross"] += gross
                old["total_buy_fee"] += fee
                if sig["source_signal_id"] not in old["source_signal_ids"]:
                    old["source_signal_ids"].append(sig["source_signal_id"])
                if sig["execution_signal_id"] not in old["execution_signal_ids"]:
                    old["execution_signal_ids"].append(sig["execution_signal_id"])
                rec = old
            event["position_qty_after"] = rec["qty"]
            event["today_buy_qty_after"] = rec["today_buy_qty"]
            events.append(event)

        # ④ 14:50 到期/止损；B 剩余仓继续 Tcombo，当日新买仍不可卖。
        for code in sorted(list(open_pos)):
            rec = open_pos.get(code)
            if rec is None:
                continue
            bar = (bars.get(code) or {}).get(day)
            if bar is None:
                counts["exit_bar_missing_keep_open"] += 1
                continue
            age = cal_pos[day] - cal_pos[rec["entry_date"]]
            _pop, hold, stop, universal = layered_exit_params(rec.get("prod_temp"), pop_targets=(0.02, 0.03, 0.05))
            deep = rec.get("dev20") is not None and rec["dev20"] < DEEP_DEV20
            if age >= hold:
                sell(code, rec["qty"], bar["close"], day, "horizon_expired")
            elif (universal or deep) and bar["close"] < rec["entry_price"] * (1.0 - stop):
                sell(code, rec["qty"], bar["close"], day, "sl5_deep")

        # ⑤ EOD MTM。
        market_value = 0.0
        for code, rec in open_pos.items():
            bar = (bars.get(code) or {}).get(day)
            if bar is not None:
                rec["last_price"] = bar["close"]
            else:
                counts["eod_stale_price_marks"] += 1
            market_value += rec["qty"] * rec["last_price"] * (1.0 - FEE_SELL_STOCK)
        equity = cash + market_value
        day_sell_gross = sum(e.get("gross", 0.0) for e in events
                             if e["date"] == day and e["side"] == "SELL")
        daily.append({
            "date": day, "cash": cash, "market_value_net": market_value, "equity": equity,
            "open_positions": len(open_pos),
            "today_buy_qty": sum(int(r["today_buy_qty"]) for r in open_pos.values()),
            "sellable_qty_eod": sum(max(0, int(r["qty"]) - int(r["today_buy_qty"]))
                                      for r in open_pos.values()),
            "daily_buy_gross": day_buy_gross, "daily_sell_gross": day_sell_gross,
            "daily_budget_left_after_buys": daily_left,
            "excluded_events": 0,
            "gate_source_date": action.get("source_date"),
            "gate_trigger": bool(action.get("trigger")),
            "B_reduction_events": sum(e["date"] == day for e in reductions),
        })

    equities = [row["equity"] for row in daily]
    final_equity = equities[-1] if equities else config.capital
    exposures = [(row["market_value_net"] / row["equity"] if row["equity"] > 0 else 0.0)
                 for row in daily]
    tail_positions = [{
        "code": code, "entry_date": rec["entry_date"], "last_entry_date": rec["last_entry_date"],
        "qty": rec["qty"], "today_buy_qty": rec["today_buy_qty"],
        "last_price": rec["last_price"], "prod_temp": rec.get("prod_temp"),
        "dev20": rec.get("dev20"), "source_signal_ids": list(rec["source_signal_ids"]),
        "execution_signal_ids": list(rec["execution_signal_ids"]),
        "censored": True, "censor_date": end_date,
    } for code, rec in sorted(open_pos.items())]
    expired = [r for r in roundtrips if r["reason"] == "horizon_expired"]
    action_dates = sorted({e["action_date"] for e in reductions})
    summary = {
        "arm": arm, "gate_key": None,
        "zone": zone, "window": {"start": start_date, "end": end_date, "sessions": len(sim_days)},
        "initial_capital": config.capital, "final_equity": final_equity,
        "net_pnl": final_equity - config.capital,
        "net_return_pct": (final_equity / config.capital - 1.0) * 100.0,
        "max_drawdown_pct": a2.max_drawdown(equities, config.capital) * 100.0,
        "mean_exposure_pct": statistics.mean(exposures) * 100.0 if exposures else 0.0,
        "max_exposure_pct": max(exposures) * 100.0 if exposures else 0.0,
        "buy_notional": notional_buy, "sell_notional": notional_sell,
        "buy_fees": fee_buy_total, "sell_fees": fee_sell_total,
        "total_fees": fee_buy_total + fee_sell_total,
        "two_sided_half_turnover": (notional_buy + notional_sell) / (2.0 * config.capital),
        "two_sided_half_turnover_pct": ((notional_buy + notional_sell)
                                         / (2.0 * config.capital) * 100.0),
        "original_selected_signals": len(signals),
        "engine_candidates_after_transform": counts["engine_candidates"],
        "excluded_signals": 0, "exclusion_reasons": {},
        "executed_entries": counts["executed_entries"],
        "entry_execution_rate_pct": (100.0 * counts["executed_entries"] / len(signals)
                                     if signals else None),
        "execution_rate_denominator": len(signals),
        "triggered_original_signals": sum(bool(s.get("primary_trigger")) for s in signals),
        "triggered_executed_entries": counts["triggered_executed_entries"],
        "independent_original_entry_days": len({s["original_entry_date"] for s in signals}),
        "actual_buy_days": len({e["date"] for e in events if e["side"] == "BUY"}),
        "complete_roundtrips": len(roundtrips), "tail_censored": len(open_pos),
        "tail_censored_qty": sum(int(r["qty"]) for r in open_pos.values()),
        "pop_count": sum(r["reason"] == "pop_sell" for r in roundtrips),
        "horizon_expired_count": len(expired),
        "horizon_expired_loss_count": sum(r["net_pnl"] < 0 for r in expired),
        "triggered_action_days": len(triggered_days),
        "reduction_events": len(reductions),
        "independent_action_days": len(action_dates),
        "independent_action_day_definition": "arm+action_date去重，且至少一笔实际B减仓事件",
        "independent_action_day_dates": action_dates,
        "reduction_notional": sum(e["gross"] for e in reductions),
        "reduction_fees": sum(e["fee"] for e in reductions),
        "counts": dict(counts),
    }
    return {"summary": summary, "daily": daily, "events": events,
            "roundtrips": roundtrips, "tail_positions": tail_positions,
            "reductions": reductions}


EQUIVALENCE_SUMMARY_KEYS = (
    "initial_capital", "final_equity", "net_pnl", "net_return_pct", "max_drawdown_pct",
    "mean_exposure_pct", "max_exposure_pct", "buy_notional", "sell_notional",
    "buy_fees", "sell_fees", "total_fees", "two_sided_half_turnover",
    "original_selected_signals", "engine_candidates_after_transform", "executed_entries",
    "entry_execution_rate_pct", "execution_rate_denominator", "actual_buy_days",
    "complete_roundtrips", "tail_censored", "tail_censored_qty", "pop_count",
    "horizon_expired_count", "horizon_expired_loss_count",
)


def baseline_equivalence(signals: list, bars: dict, calendar: list,
                         start_date: str, end_date: str = AS_OF) -> tuple[dict, dict]:
    """同输入分别运行新 B baseline 与 A2 baseline，不读取任何已落盘组合收益。"""
    new = simulate_b_portfolio(signals, bars, calendar, "baseline", {}, "all",
                               start_date, end_date)
    reference = a2.simulate_portfolio(signals, bars, calendar, "baseline",
                                      start_date=start_date, end_date=end_date,
                                      original_count=len(signals),
                                      triggered_original_count=sum(
                                          bool(s.get("primary_trigger")) for s in signals))
    issues, max_daily_diff, max_event_fee_diff = [], 0.0, 0.0
    for key in EQUIVALENCE_SUMMARY_KEYS:
        left, right = new["summary"].get(key), reference["summary"].get(key)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            if abs(float(left) - float(right)) > 1e-7:
                issues.append(f"summary:{key}:{left}!={right}")
        elif left != right:
            issues.append(f"summary:{key}:{left}!={right}")
    daily_keys = ("date", "cash", "market_value_net", "equity", "open_positions",
                  "today_buy_qty", "sellable_qty_eod", "daily_buy_gross", "daily_sell_gross",
                  "daily_budget_left_after_buys")
    if len(new["daily"]) != len(reference["daily"]):
        issues.append("daily_length")
    for left, right in zip(new["daily"], reference["daily"]):
        for key in daily_keys:
            lv, rv = left.get(key), right.get(key)
            if isinstance(lv, (int, float)) and isinstance(rv, (int, float)):
                max_daily_diff = max(max_daily_diff, abs(float(lv) - float(rv)))
                if abs(float(lv) - float(rv)) > 1e-7:
                    issues.append(f"daily:{left.get('date')}:{key}")
            elif lv != rv:
                issues.append(f"daily:{left.get('date')}:{key}")
    event_keys = ("date", "code", "side", "qty", "price", "gross", "fee", "reason",
                  "source_signal_id")
    new_core = [{k: e.get(k) for k in event_keys} for e in new["events"]]
    ref_core = [{k: e.get(k) for k in event_keys} for e in reference["events"]]
    if len(new_core) != len(ref_core):
        issues.append("event_length")
    for left, right in zip(new_core, ref_core):
        for key in event_keys:
            lv, rv = left.get(key), right.get(key)
            if key == "fee" and lv is not None and rv is not None:
                max_event_fee_diff = max(max_event_fee_diff, abs(lv - rv))
            if isinstance(lv, (int, float)) and isinstance(rv, (int, float)):
                if abs(float(lv) - float(rv)) > 1e-7:
                    issues.append(f"event:{left.get('date')}:{left.get('code')}:{key}")
            elif lv != rv:
                issues.append(f"event:{left.get('date')}:{left.get('code')}:{key}")
    if len(new["roundtrips"]) != len(reference["roundtrips"]):
        issues.append("roundtrip_length")
    for left, right in zip(new["roundtrips"], reference["roundtrips"]):
        for key in ("code", "entry_date", "exit_date", "reason", "buy_qty", "sell_qty", "net_pnl"):
            lv, rv = left.get(key), right.get(key)
            if isinstance(lv, (int, float)) and isinstance(rv, (int, float)):
                if abs(float(lv) - float(rv)) > 1e-7:
                    issues.append(f"roundtrip:{key}")
            elif lv != rv:
                issues.append(f"roundtrip:{key}")
    return new, {
        "passed": not issues, "issues": issues[:100], "issue_count": len(issues),
        "method": "同一冻结输入分别调用新B baseline与A2 simulate_portfolio；未读取A2/Stage24旧组合产物",
        "summary_fields_checked": len(EQUIVALENCE_SUMMARY_KEYS),
        "daily_rows_compared": len(new["daily"]), "events_compared": len(new["events"]),
        "roundtrips_compared": len(new["roundtrips"]),
        "max_daily_numeric_abs_diff": max_daily_diff,
        "max_event_fee_abs_diff": max_event_fee_diff,
    }


def metric_delta(base: dict, arm: dict) -> dict:
    return {
        "net_pnl_delta": arm["net_pnl"] - base["net_pnl"],
        "net_return_delta_pp": arm["net_return_pct"] - base["net_return_pct"],
        "mdd_delta_pp": arm["max_drawdown_pct"] - base["max_drawdown_pct"],
        "mdd_improvement_pp": base["max_drawdown_pct"] - arm["max_drawdown_pct"],
        "mean_exposure_delta_pp": arm["mean_exposure_pct"] - base["mean_exposure_pct"],
        "turnover_delta": arm["two_sided_half_turnover"] - base["two_sided_half_turnover"],
        "execution_rate_delta_pp": ((arm["entry_execution_rate_pct"] or 0.0)
                                    - (base["entry_execution_rate_pct"] or 0.0)),
        "complete_roundtrips_delta": arm["complete_roundtrips"] - base["complete_roundtrips"],
        "tail_censored_delta": arm["tail_censored"] - base["tail_censored"],
        "net_improved": arm["net_pnl"] > base["net_pnl"] + 1e-8,
        "mdd_not_worse": arm["max_drawdown_pct"] <= base["max_drawdown_pct"] + 1e-8,
    }


def add_variant_metadata(result: dict, spec: dict) -> None:
    result["summary"]["gate_key"] = gate_key(spec)
    result["summary"]["variant"] = spec["variant"]
    result["summary"]["production_gate"] = False
    action_days = result["summary"]["independent_action_days"]
    if result["summary"]["arm"] == "baseline":
        status = "reference_baseline"
    elif result["summary"]["triggered_action_days"] == 0:
        status = "no_evidence_zero_trigger_action_day"
    elif action_days == 0:
        status = "no_evidence_no_actual_reduction"
    else:
        status = "offline_reduction_evidence"
    result["summary"]["evidence_status"] = status


def build_input_manifest(layers: dict, calendar: list, gate_sha: str) -> dict:
    calendar_path = a2.FROZEN_CALENDAR
    code_paths = (
        "scripts/experiment/h6_postpeak_b_corrected.py",
        "scripts/experiment/h2h6_postpeak_a2.py",
        "tests/phase3/test_h6_postpeak_b_corrected.py",
        "core/cost_model.py",
        "execution/auto/oversold_gap_confirm/executor.py",
    )
    return {
        "schema": 1, "as_of": AS_OF, "created_at": datetime.now().isoformat(timespec="seconds"),
        "offline_only": True, "network_access": False, "production_gate": False,
        "variants": [dict(spec, id=variant_id(spec), gate_key=gate_key(spec)) for spec in VARIANTS],
        "gate_daily": {"path": a2.rel_path(GATE_PATH), "bytes": GATE_PATH.stat().st_size,
                       "sha256": gate_sha},
        "calendar": {"path": a2.rel_path(calendar_path), "bytes": calendar_path.stat().st_size,
                     "sha256": a2.sha256(calendar_path), "first": calendar[0], "last": calendar[-1],
                     "valid_rows": len(calendar)},
        "layers": {layer: {"source_files": data["source_files"],
                           "daily_files": data["daily_files"],
                           "daily_policy": "复用A2只读加载器；实际使用日线逐码SHA256核验"}
                   for layer, data in layers.items()},
        "code_versions": {rel: {"path": rel, "bytes": (ROOT / rel).stat().st_size,
                                "sha256": a2.sha256(ROOT / rel)} for rel in code_paths},
        "stage24_portfolio_results_read": False,
        "a2_portfolio_results_read": False,
        "a2_files_modified": False,
        "accounting_order": "D+1 pop → B减仓 → 新买 → 14:50到期/止损 → EOD MTM",
    }


def portfolio_filename(layer: str, spec: dict) -> str:
    return f"portfolio_{layer}_{variant_id(spec)}.json"


def structure_audit(layers: dict, calendar: list, gate_tables: dict) -> dict:
    issues, checks = [], []

    def check(condition: bool, name: str, detail=""):
        checks.append({"name": name, "passed": bool(condition), "detail": detail})
        if not condition:
            issues.append(f"{name}: {detail}")

    summary = a2.read_json(OUT_DIR / "summary.json")
    manifest = a2.read_json(OUT_DIR / "input_manifest.json")
    check(summary.get("production_gate") is False, "summary_production_gate_false")
    check(manifest.get("stage24_portfolio_results_read") is False, "old_stage24_results_not_read")
    check(manifest.get("a2_portfolio_results_read") is False, "a2_results_not_read")
    cal_pos = {day: i for i, day in enumerate(calendar)}
    candidate_recompute = []
    for layer in LAYERS:
        layer_summary = summary["layers"][layer]
        check(layer_summary["baseline_equivalence"]["passed"], f"{layer}_baseline_a2_equivalent")
        expected_ids = [variant_id(spec) for spec in VARIANTS]
        check(list(layer_summary["variants"].keys()) == expected_ids, f"{layer}_exact_six_variants")
        baseline_reference = None
        for spec in VARIANTS:
            vid = variant_id(spec)
            doc = a2.read_json(OUT_DIR / portfolio_filename(layer, spec))
            check(tuple(doc.get("arms") or {}) == B_ARMS, f"{layer}_{vid}_three_arms")
            check(doc.get("production_gate") is False, f"{layer}_{vid}_production_gate_false")
            window = doc["window"]
            expected_days = [d for d in calendar if window["start"] <= d <= window["end"]]
            base = doc["arms"]["baseline"]
            if baseline_reference is None:
                baseline_reference = base
            else:
                check(abs(base["summary"]["net_pnl"] - baseline_reference["summary"]["net_pnl"]) < 1e-7,
                      f"{layer}_{vid}_shared_baseline_recompute")
            common_dates = None
            for arm in B_ARMS:
                result = doc["arms"][arm]
                s = result["summary"]
                dates = [r["date"] for r in result["daily"]]
                if common_dates is None:
                    common_dates = dates
                check(dates == expected_days and dates == common_dates,
                      f"{layer}_{vid}_{arm}_common_window")
                check(all(r["cash"] >= -1e-6 for r in result["daily"]),
                      f"{layer}_{vid}_{arm}_cash_nonnegative")
                check(all(abs(r["equity"] - r["cash"] - r["market_value_net"]) < 1e-6
                          for r in result["daily"]), f"{layer}_{vid}_{arm}_equity_identity")
                buys = [e for e in result["events"] if e["side"] == "BUY"]
                sells = [e for e in result["events"] if e["side"] == "SELL"]
                check(all(e["qty"] % LOT == 0 and abs(e["fee"] - e["gross"] * FEE_BUY_STOCK) < 1e-7
                          for e in buys), f"{layer}_{vid}_{arm}_buy_lot_fee")
                check(all(abs(e["fee"] - e["gross"] * FEE_SELL_STOCK) < 1e-7 for e in sells),
                      f"{layer}_{vid}_{arm}_sell_fee")
                check(all(e["qty"] <= e["sellable_qty_before"]
                          and e["sellable_qty_before"] == e["position_qty_before"] - e["today_buy_qty"]
                          for e in sells), f"{layer}_{vid}_{arm}_strict_t1")
                turnover = ((sum(e["gross"] for e in buys) + sum(e["gross"] for e in sells))
                            / (2 * CAPITAL))
                check(abs(turnover - s["two_sided_half_turnover"]) < 1e-9,
                      f"{layer}_{vid}_{arm}_turnover")
                reductions = result["reductions"]
                action_dates = {e["action_date"] for e in reductions}
                action_ids = {e["action_id"] for e in reductions}
                check(s["reduction_events"] == len(reductions)
                      and s["independent_action_days"] == len(action_dates)
                      and len(action_ids) == len(action_dates)
                      and all(e["action_id"] == f"{arm}|{e['action_date']}" for e in reductions),
                      f"{layer}_{vid}_{arm}_independent_action_day_dedup")
                for event in reductions:
                    day, source = event["action_date"], event["gate_source_date"]
                    check(cal_pos.get(source, -999) == cal_pos.get(day, -999) - 1,
                          f"{layer}_{vid}_{arm}_eod_to_next", f"{source}->{day}")
                    source_state = gate_tables[gate_key(spec)].get(source) or {}
                    check(bool(source_state.get("trigger")) and zone_ok(source_state.get("value"), spec["zone"]),
                          f"{layer}_{vid}_{arm}_frozen_gate_source", f"{source}")
                    if arm == "B_half":
                        expected_qty = (event["sellable_qty_before"] // 2 // LOT) * LOT
                        check(event["qty"] == expected_qty and event["qty"] >= LOT,
                              f"{layer}_{vid}_{arm}_half_lot", f"{day}|{event['code']}")
                    else:
                        check(event["qty"] == event["sellable_qty_before"],
                              f"{layer}_{vid}_{arm}_full_once", f"{day}|{event['code']}")
            half = doc["arms"]["B_half"]["summary"]
            delta = doc["deltas"]["B_half"]
            check(abs(delta["net_pnl_delta"] - (half["net_pnl"] - base["summary"]["net_pnl"])) < 1e-7
                  and abs(delta["mdd_improvement_pp"]
                          - (base["summary"]["max_drawdown_pct"] - half["max_drawdown_pct"])) < 1e-9,
                  f"{layer}_{vid}_delta_recompute")
        for vid, record in layer_summary["variants"].items():
            half = record["arms"]["B_half"]
            delta = record["deltas"]["B_half"]
            if delta["net_improved"] and delta["mdd_not_worse"] and half["independent_action_days"] > 0:
                candidate_recompute.append((layer, vid))
    expected_candidates = []
    for spec in VARIANTS:
        vid = variant_id(spec)
        pairs = [layer for layer, item in candidate_recompute if item == vid]
        if len(pairs) == 2:
            expected_candidates.append(vid)
    check(summary.get("cross_layer_consistent_candidates") == expected_candidates,
          "cross_layer_candidate_recompute", str(expected_candidates))
    input_ok = True
    for layer in LAYERS:
        for code, meta in manifest["layers"][layer]["daily_files"].items():
            path = ROOT / meta["path"]
            if not path.exists() or a2.sha256(path) != meta["actual_sha256"]:
                input_ok = False
                issues.append(f"post_run_input_sha:{layer}:{code}")
    check(input_ok, "post_run_daily_sha_reverified")
    artifacts = ["summary.json", "input_manifest.json"]
    artifacts += [portfolio_filename(layer, spec) for layer in LAYERS for spec in VARIANTS]
    return {
        "schema": 1, "as_of": AS_OF, "passed": not issues, "issues": issues,
        "checks": checks, "check_count": len(checks), "production_gate": False,
        "cross_layer_consistent_candidates": expected_candidates,
        "artifacts": {name: {"path": a2.rel_path(OUT_DIR / name), "bytes": (OUT_DIR / name).stat().st_size,
                             "sha256": a2.sha256(OUT_DIR / name)} for name in artifacts},
        "notes": [
            "所有baseline均由修正账本独立重跑，并与A2同输入运行时账本等价校验",
            "B减仓逐笔满足T-1 EOD→T、严格T+1、减半整手/全清实际余量",
            "独立动作日按arm+action_date去重，不按股票数量重复",
            "跨层一致仅指B_half两层净收益改善且MDD不恶化，并有实际减仓事件；不是生产放行",
        ],
    }


def main() -> dict:
    started = time.time()
    sys.stdout.reconfigure(encoding="utf-8")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    gate_bytes = GATE_PATH.read_bytes()
    gate_sha = a2.sha256_bytes(gate_bytes)
    gate_tables = json.loads(gate_bytes.decode("utf-8"))
    for spec in VARIANTS:
        if gate_key(spec) not in gate_tables:
            raise a2.InputIntegrityError(f"冻结门控缺变体: {gate_key(spec)}")
    calendar_rows, _ = a2.parse_daily_payload(json.loads(a2.FROZEN_CALENDAR.read_bytes().decode("utf-8")))
    calendar = [r["date"] for r in calendar_rows]
    if not calendar or calendar[-1] != AS_OF:
        raise a2.InputIntegrityError("冻结日历未覆盖AS_OF")
    print("[1/3] 复用A2冻结输入加载器，逐码核验SHA；不读取旧组合收益")
    layers = {layer: a2.load_layer(layer, calendar) for layer in LAYERS}
    a2.write_json(OUT_DIR / "input_manifest.json", build_input_manifest(layers, calendar, gate_sha))

    layer_summaries = {}
    for layer in LAYERS:
        data = layers[layer]
        originals, bars, window = data["originals"], data["bars"], data["window"]
        print(f"[2/3] {layer}: 新baseline与A2修正账本独立重跑等价校验")
        baseline, equivalence = baseline_equivalence(
            originals, bars, calendar, window["start"], window["end"])
        if not equivalence["passed"]:
            raise RuntimeError(f"{layer} baseline与A2不等价: {equivalence['issues'][:10]}")
        variant_records = {}
        for spec in VARIANTS:
            vid = variant_id(spec)
            states = gate_tables[gate_key(spec)]
            arm_results = {}
            for arm in B_ARMS:
                result = deepcopy(baseline) if arm == "baseline" else simulate_b_portfolio(
                    originals, bars, calendar, arm, states, spec["zone"],
                    window["start"], window["end"])
                add_variant_metadata(result, spec)
                arm_results[arm] = result
            base_summary = arm_results["baseline"]["summary"]
            deltas = {arm: metric_delta(base_summary, arm_results[arm]["summary"])
                      for arm in ("B_half", "B_full")}
            doc = {
                "schema": 1, "layer": layer, "id": vid, "gate_key": gate_key(spec),
                "variant": spec["variant"], "zone": spec["zone"], "window": window,
                "production_gate": False,
                "accounting_order": "D+1 pop → B减仓 → 新买 → 14:50到期/止损 → EOD MTM",
                "baseline_note": "修正T+1独立重跑；未读取Stage24/A2旧组合收益",
                "baseline_equivalence": equivalence,
                "arms": arm_results, "deltas": deltas,
            }
            a2.write_json(OUT_DIR / portfolio_filename(layer, spec), doc)
            variant_records[vid] = {
                "gate_key": gate_key(spec), "variant": spec["variant"], "zone": spec["zone"],
                "file": portfolio_filename(layer, spec),
                "arms": {arm: arm_results[arm]["summary"] for arm in B_ARMS},
                "deltas": deltas,
            }
            for arm in ("B_half", "B_full"):
                s = arm_results[arm]["summary"]
                print(f"  {vid:26s} {arm:6s} ΔPnL={deltas[arm]['net_pnl_delta']:+.2f} "
                      f"ΔMDD改善={deltas[arm]['mdd_improvement_pp']:+.4f}pp "
                      f"减仓={s['reduction_events']} 动作日={s['independent_action_days']}")
        layer_summaries[layer] = {
            "window": window, "original_signals": len(originals),
            "baseline_equivalence": equivalence,
            "variants": variant_records, "production_gate": False,
        }

    candidates = []
    for spec in VARIANTS:
        vid = variant_id(spec)
        qualified = True
        for layer in LAYERS:
            record = layer_summaries[layer]["variants"][vid]
            half = record["arms"]["B_half"]
            delta = record["deltas"]["B_half"]
            qualified = qualified and delta["net_improved"] and delta["mdd_not_worse"] \
                and half["independent_action_days"] > 0
        if qualified:
            candidates.append(vid)
    summary = {
        "schema": 1, "as_of": AS_OF, "generated_at": datetime.now().isoformat(timespec="seconds"),
        "production_gate": False,
        "production_gate_reason": "修正T+1后的离线B复核；不读取旧收益，不替代全管线与样本外验证",
        "variants": [dict(spec, id=variant_id(spec), gate_key=gate_key(spec)) for spec in VARIANTS],
        "gate_daily_sha256": gate_sha,
        "accounting_order": "D+1 pop → B减仓 → 新买 → 14:50到期/止损 → EOD MTM",
        "strict_t1": "任何卖出qty<=position_qty-today_buy_qty；B先于新买，当日新买不卖",
        "independent_action_day_definition": "arm+action_date去重，且至少一笔实际B减仓；同日多股票只计一天",
        "cross_layer_candidate_rule": "B_half在长期和近期均净收益改善、MDD不恶化，且两层均有实际减仓动作日；B_full仅敏感性",
        "cross_layer_consistent_candidates": candidates,
        "has_cross_layer_consistent_candidate": bool(candidates),
        "layers": layer_summaries,
        "limitations": [
            "长期仍为冻结日线代理；近期卖侧为日线近似，不是长期分钟/VWAP全管线复刻",
            "B_half按当时实际可卖余量向下100股，不足一手skip；B_full只作敏感性",
            "连续触发逐日作用于实际剩余可卖仓；不全清重复，不因股票数重复计动作日",
            "费用沿用core.cost_model，不含5元最低佣金；尾部开放仅计MTM/MDD和尾部删失",
            "零触发或无实际减仓的层标无证据，不得以机械零差冒充有效",
            "production_gate=false；跨层一致也不构成生产放行",
        ],
        "elapsed_seconds": time.time() - started,
    }
    a2.write_json(OUT_DIR / "summary.json", summary)
    print("[3/3] 落盘后执行六变体、T-1、严格T+1、费用、窗口与SHA结构审计")
    audit = structure_audit(layers, calendar, gate_tables)
    a2.write_json(OUT_DIR / "integrity_audit.json", audit)
    if not audit["passed"]:
        raise RuntimeError(f"结构审计失败: {audit['issues'][:10]}")
    print(f"完成，审计 {audit['check_count']} 项通过；跨层一致候选 {candidates}；产物 {OUT_DIR}")
    return summary


if __name__ == "__main__":
    main()
