# -*- coding: utf-8 -*-
"""OSC GAP-PIT-1：闭合数据 readiness 与逐日组合权益纯函数。

零 IO、零网络、零订单。这里只审计反事实退出所需数据并勾稽现金和持仓市值，
不计算两臂收益、MDD 或晋级结论，也不授权任何生产变更。
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from decimal import Decimal

SCHEMA = "osc-gap-pit1-close-readiness.v1"
E1_CLOCKS = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")
DAY_CLOCKS = E1_CLOCKS + tuple(
    [f"10:{minute:02d}" for minute in range(5, 60, 5)]
    + ["11:00"] + [f"11:{minute:02d}" for minute in range(5, 31, 5)]
    + [f"13:{minute:02d}" for minute in range(5, 60, 5)]
    + [f"14:{minute:02d}" for minute in range(0, 51, 5)]
)
FEE_SELL = Decimal("0.0005954")
DEEP_DEV20 = -0.07


_SAVED_AT_SUFFIX_WHITELIST = frozenset({"eod_verified", "today_bar_repair"})
_SAVED_AT_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)(?:\s+(.*))?$")


def parse_saved_at(value):
    """解析 saved_at，返回 (datetime|None, source_tag|None)。

    只接受标准时间＋白名单来源后缀（可多个，如 today_bar_repair eod_verified）；
    不做无条件截断，任意垃圾后缀/非法时间 fail-closed。
    """
    if isinstance(value, datetime):
        return value, None
    if not isinstance(value, str):
        return None, None
    text = value.strip()
    m = _SAVED_AT_RE.match(text)
    if not m:
        return None, None
    time_part, tail = m.group(1), (m.group(2) or "").strip()
    tags = tail.split() if tail else []
    if any(tag not in _SAVED_AT_SUFFIX_WHITELIST for tag in tags):
        return None, None
    try:
        dt = datetime.fromisoformat(time_part.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None, None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt, ("+".join(tags) if tags else None)


def _dt(value):
    dt, _tag = parse_saved_at(value)
    return dt


def _dec(value):
    try:
        number = Decimal(str(value))
    except Exception:
        return None
    return number if number.is_finite() else None


def _float(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def bar_problem(bar) -> str | None:
    """5 分钟缓存没有 amount；只要求 OHLC 合法及 volume>0。"""
    if not isinstance(bar, dict):
        return "missing_5min_bar"
    try:
        values = {key: float(bar[key]) for key in ("open", "high", "low", "close", "volume")}
    except (KeyError, TypeError, ValueError, OverflowError):
        return "invalid_5min_bar_schema"
    if not all(math.isfinite(value) for value in values.values()):
        return "non_finite_5min_bar"
    if min(values[key] for key in ("open", "high", "low", "close")) <= 0:
        return "ohlc_not_positive"
    if values["volume"] <= 0:
        return "volume_not_positive"
    if (values["high"] < values["low"]
            or not values["low"] <= values["open"] <= values["high"]
            or not values["low"] <= values["close"] <= values["high"]):
        return "high_low_invalid"
    return None


def _future_status(required_at: datetime, as_of) -> dict | None:
    cutoff = _dt(as_of)
    if cutoff is None:
        return {"status": "not_run/insufficient_data", "reasons": ["invalid_as_of"]}
    if cutoff < required_at:
        return {"status": "open_censored", "reasons": [
            "required_time_after_as_of:" + required_at.isoformat(sep=" ")]}
    return None


def audit_minute_cache(payload, date: str, required_clocks, as_of) -> dict:
    """核对必要棒、OHLCV、重复时点与 saved_at，不读取所需窗口之后的价格。"""
    clocks = tuple(required_clocks)
    expected = [f"{date} {clock}:00" for clock in clocks]
    out = {"status": "complete", "date": str(date), "required_times": expected,
           "bars": [], "bar": None, "reasons": [],
           "saved_at": payload.get("saved_at") if isinstance(payload, dict) else None,
           "saved_at_parsed": None, "saved_at_source_tag": None,
           "saved_at_parse_status": "missing"}
    if not expected:
        out.update(status="not_run/insufficient_data", reasons=["empty_required_bar_set"])
        return out
    required_at = _dt(expected[-1])
    future = _future_status(required_at, as_of)
    if future:
        out.update(future)
        return out
    if not isinstance(payload, dict):
        out.update(status="not_run/insufficient_data", reasons=["minute_cache_not_mapping"])
        return out
    saved_at, source_tag = parse_saved_at(payload.get("saved_at"))
    out["saved_at_source_tag"] = source_tag
    if saved_at is None:
        out["saved_at_parse_status"] = "invalid_or_unknown_suffix"
        out.update(status="not_run/insufficient_data", reasons=["minute_saved_at_missing_or_invalid"])
        return out
    out["saved_at_parsed"] = saved_at.isoformat(sep=" ", timespec="seconds")
    out["saved_at_parse_status"] = "parsed"
    if saved_at < required_at:
        out.update(status="not_run/insufficient_data",
                   reasons=["minute_saved_at_before_required_bar"])
        return out
    rows = payload.get("rows")
    if not isinstance(rows, list):
        out.update(status="not_run/insufficient_data", reasons=["minute_rows_not_list"])
        return out
    by_time = {}
    duplicates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        stamp = str(row.get("time") or "")
        if stamp not in expected:
            continue
        if stamp in by_time:
            duplicates.append(stamp)
        else:
            by_time[stamp] = row
    if duplicates:
        out.update(status="not_run/insufficient_data",
                   reasons=["duplicate_required_bars:" + "|".join(sorted(duplicates))])
        return out
    problems = []
    bars = []
    for stamp in expected:
        problem = bar_problem(by_time.get(stamp))
        if problem:
            problems.append(stamp + ":" + problem)
        else:
            bars.append(by_time[stamp])
    if problems:
        out.update(status="not_run/insufficient_data", reasons=problems)
        return out
    out["bars"] = bars
    out["bar"] = {
        "time": expected[-1],
        "open": _float(bars[0]["open"]),
        "high": max(_float(row["high"]) for row in bars),
        "low": min(_float(row["low"]) for row in bars),
        "close": _float(bars[-1]["close"]),
        "volume": sum(_float(row["volume"]) for row in bars),
    }
    return out


def audit_eod_cache(payload, date: str, as_of) -> dict:
    """EOD 必须形成且经验证；保存时点不得早于当日 15:00。"""
    out = {"status": "complete", "date": str(date), "close": None, "reasons": [],
           "saved_at": payload.get("saved_at") if isinstance(payload, dict) else None,
           "saved_at_parsed": None, "saved_at_source_tag": None,
           "saved_at_parse_status": "missing"}
    required_at = _dt(f"{date} 15:00:00")
    future = _future_status(required_at, as_of)
    if future:
        out.update(future)
        return out
    if not isinstance(payload, dict):
        out.update(status="not_run/insufficient_data", reasons=["daily_cache_not_mapping"])
        return out
    saved_at, source_tag = parse_saved_at(payload.get("saved_at"))
    out["saved_at_source_tag"] = source_tag
    if saved_at is None:
        out["saved_at_parse_status"] = "invalid_or_unknown_suffix"
        out.update(status="not_run/insufficient_data",
                   reasons=["daily_saved_at_missing_or_before_1500"])
        return out
    out["saved_at_parsed"] = saved_at.isoformat(sep=" ", timespec="seconds")
    out["saved_at_parse_status"] = "parsed"
    if saved_at < required_at:
        out.update(status="not_run/insufficient_data",
                   reasons=["daily_saved_at_missing_or_before_1500"])
        return out
    verified_at = payload.get("eod_verified_at")
    if verified_at is not None and (_dt(verified_at) is None or _dt(verified_at) < required_at):
        out.update(status="not_run/insufficient_data", reasons=["eod_verified_at_before_1500"])
        return out
    if str(date) not in {str(x) for x in (payload.get("eod_verified") or [])}:
        out.update(status="not_run/insufficient_data", reasons=["eod_not_verified"])
        return out
    if str(date) in {str(x) for x in (payload.get("forming") or [])}:
        out.update(status="not_run/insufficient_data", reasons=["eod_still_forming"])
        return out
    rows = [row for row in (payload.get("rows") or [])
            if isinstance(row, dict) and str(row.get("date") or "") == str(date)]
    if len(rows) != 1:
        out.update(status="not_run/insufficient_data",
                   reasons=["eod_row_missing_or_duplicate"])
        return out
    close = _float(rows[0].get("close"))
    if close is None or close <= 0:
        out.update(status="not_run/insufficient_data", reasons=["eod_close_invalid"])
        return out
    out["close"] = close
    return out


def layered_exit_params(temp) -> tuple[float, int, float, bool]:
    try:
        value = float(temp) if temp is not None else None
    except (TypeError, ValueError, OverflowError):
        value = None
    if value is not None and value <= 40:
        return 0.02, 3, 0.03, True
    if value is not None and value > 60:
        return 0.05, 5, 0.05, False
    return 0.03, 5, 0.05, False


def d1_pop_decision(entry_price: float, e1_bar: dict | None, temp=None) -> dict:
    pop, _, _, _ = layered_exit_params(temp)
    if e1_bar is None or bar_problem(e1_bar):
        return {"reason": "censored", "exit_price": None, "pop_target": pop}
    if _dec(e1_bar["high"]) >= _dec(entry_price) * (Decimal(1) + _dec(pop)):
        return {"reason": "pop_sell", "exit_price": _float(e1_bar["close"]),
                "trigger_high": _float(e1_bar["high"]), "pop_target": pop}
    return {"reason": "hold", "exit_price": None, "pop_target": pop}


def close_exit_decision(entry_date: str, today: str, entry_price: float,
                        current_price, days_held: int, dev20, temp=None) -> dict:
    """T+1 优先，随后先到期、再深超跌／弱势普适止损。"""
    _, hold_days, stop_pct, universal = layered_exit_params(temp)
    deep = dev20 is not None and _float(dev20) is not None and float(dev20) < DEEP_DEV20
    price = _float(current_price)
    if str(entry_date) == str(today):
        return {"reason": "t1_same_day", "exit_price": None}
    if price is None or price <= 0:
        return {"reason": "no_price", "exit_price": None}
    if int(days_held) >= hold_days:
        return {"reason": "horizon_expired", "exit_price": price}
    if (universal or deep) and price < float(entry_price) * (1 - stop_pct):
        return {"reason": "sl5_deep", "exit_price": price}
    return {"reason": "hold", "exit_price": None}


def _problem_observation(date, audit, required_data):
    return {"date": str(date), "status": audit["status"], "action": "unknown",
            "eod_close": None, "cash_proceeds": None, "exit_reason": None,
            "required_data": list(required_data), "reasons": list(audit.get("reasons") or [])}


def _exit_values(qty: int, price: float) -> tuple[float, float, float]:
    notional = _dec(qty) * _dec(price)
    fee = notional * FEE_SELL
    proceeds = notional - fee
    return float(notional), float(fee), float(proceeds)


def audit_trade(trade: dict, minute_cache: dict, daily_cache: dict,
                trading_days: list[str], as_of) -> dict:
    """逐日构造退出观察；闭合仅指数据齐全，不产生绩效结论。"""
    out = dict(trade)
    out.update({"round_trip_status": "open_censored", "exit_date": None,
                "exit_reason": None, "exit_price": None, "sell_notional": None,
                "sell_fee": None, "cash_proceeds": None, "net_pnl": None,
                "net_return_pct": None, "performance_status": "not_run/readiness_only",
                "observations": [], "reasons": []})
    cutoff = _dt(as_of)
    entry_date = str(trade.get("entry_date") or "")
    qty = int(trade.get("qty") or 0)
    entry_price = _float(trade.get("entry_price"))
    if cutoff is None or qty <= 0 or entry_price is None or entry_price <= 0:
        out.update(round_trip_status="not_run/insufficient_data",
                   reasons=["invalid_trade_or_as_of"])
        return out
    calendar = sorted({str(day)[:10] for day in (trading_days or [])})
    if entry_date not in calendar:
        out.update(round_trip_status="not_run/insufficient_data",
                   reasons=["entry_date_missing_from_trading_calendar"])
        return out
    dates = [day for day in calendar if entry_date <= day <= cutoff.date().isoformat()]
    calendar_set = set(calendar)
    for day in dates:
        if day == entry_date:
            eod = audit_eod_cache(daily_cache, day, cutoff)
            if eod["status"] != "complete":
                out["observations"].append(_problem_observation(day, eod, ["eod"]))
                out.update(round_trip_status=eod["status"], reasons=eod["reasons"])
                return out
            out["observations"].append({
                "date": day, "status": "complete", "action": "hold", "days_held": 0,
                "eod_close": eod["close"], "cash_proceeds": 0.0, "exit_reason": None,
                "required_data": ["eod"], "reasons": []})
            continue

        days_held = sum(1 for other in calendar_set if entry_date < other <= day)
        if days_held == 1:
            e1 = audit_minute_cache(minute_cache, day, E1_CLOCKS, cutoff)
            if e1["status"] != "complete":
                out["observations"].append(_problem_observation(day, e1, ["d1_e1_5min"]))
                out.update(round_trip_status=e1["status"], reasons=e1["reasons"])
                return out
            pop = d1_pop_decision(entry_price, e1["bar"], trade.get("temp"))
            if pop["reason"] == "pop_sell":
                price = pop["exit_price"]
                notional, fee, proceeds = _exit_values(qty, price)
                out.update(round_trip_status="closed_data_complete", exit_date=day,
                           exit_reason="pop_sell", exit_price=price,
                           sell_notional=notional, sell_fee=fee, cash_proceeds=proceeds)
                out["observations"].append({
                    "date": day, "status": "complete", "action": "exit", "days_held": days_held,
                    "eod_close": None, "cash_proceeds": proceeds, "exit_reason": "pop_sell",
                    "exit_price": price, "trigger_high": pop["trigger_high"],
                    "required_data": ["d1_e1_5min"], "reasons": []})
                return out

        full = audit_minute_cache(minute_cache, day, DAY_CLOCKS, cutoff)
        if full["status"] != "complete":
            out["observations"].append(_problem_observation(day, full, ["full_day_5min_0950"]))
            out.update(round_trip_status=full["status"], reasons=full["reasons"])
            return out
        price_1450 = full["bar"]["close"]
        decision = close_exit_decision(entry_date, day, entry_price, price_1450,
                                       days_held, trade.get("dev20"), trade.get("temp"))
        if decision["reason"] not in ("hold", "t1_same_day", "no_price"):
            price = decision["exit_price"]
            notional, fee, proceeds = _exit_values(qty, price)
            out.update(round_trip_status="closed_data_complete", exit_date=day,
                       exit_reason=decision["reason"], exit_price=price,
                       sell_notional=notional, sell_fee=fee, cash_proceeds=proceeds)
            out["observations"].append({
                "date": day, "status": "complete", "action": "exit", "days_held": days_held,
                "eod_close": None, "cash_proceeds": proceeds, "exit_reason": decision["reason"],
                "exit_price": price, "required_data": ["full_day_5min_0950"], "reasons": []})
            return out
        eod = audit_eod_cache(daily_cache, day, cutoff)
        if eod["status"] != "complete":
            out["observations"].append(_problem_observation(day, eod, ["full_day_5min_0950", "eod"]))
            out.update(round_trip_status=eod["status"], reasons=eod["reasons"])
            return out
        out["observations"].append({
            "date": day, "status": "complete", "action": "hold", "days_held": days_held,
            "eod_close": eod["close"], "cash_proceeds": 0.0, "exit_reason": None,
            "required_data": ["full_day_5min_0950", "eod"], "reasons": []})

    if calendar and cutoff.date().isoformat() > calendar[-1]:
        out.update(round_trip_status="not_run/insufficient_data",
                   reasons=["trading_calendar_ends_before_as_of"])
    else:
        out["reasons"] = ["no_exit_observed_by_as_of"]
    return out


def build_daily_equity(entry_date: str, starting_cash: float, entries: list[dict],
                       audits: list[dict], trading_days: list[str], as_of) -> list[dict]:
    """严格 equity=cash+Σ(qty×EOD close)；任何未知状态都 fail-closed。"""
    cutoff = _dt(as_of)
    if cutoff is None:
        return []
    cash = _dec(starting_cash)
    if cash is None or cash < 0:
        return []
    by_code = {str(row.get("code")): row for row in entries if int(row.get("qty") or 0) > 0}
    for row in by_code.values():
        cash -= _dec(row["buy_notional"]) + _dec(row.get("entry_fee") or 0)
    audit_by_code = {str(row.get("code")): row for row in audits}
    observations = {
        code: {str(obs["date"]): obs for obs in (audit_by_code.get(code, {}).get("observations") or [])}
        for code in by_code
    }
    dates = [day for day in sorted({str(x)[:10] for x in (trading_days or [])})
             if str(entry_date) <= day <= cutoff.date().isoformat()]
    rows = []
    for day in dates:
        status = "complete"
        reasons = []
        market_value = Decimal(0)
        open_positions = 0
        for code, entry in by_code.items():
            audit = audit_by_code.get(code) or {}
            if audit.get("exit_date") and str(audit["exit_date"]) < day:
                continue
            obs = observations.get(code, {}).get(day)
            if obs is None:
                status = "not_run/insufficient_data"
                reasons.append(code + ":missing_daily_observation")
                continue
            if obs["status"] == "not_run/insufficient_data":
                status = "not_run/insufficient_data"
                reasons.extend(code + ":" + reason for reason in obs.get("reasons") or [])
                continue
            if obs["status"] == "open_censored" and status == "complete":
                status = "open_censored"
            if obs["status"] == "open_censored":
                reasons.extend(code + ":" + reason for reason in obs.get("reasons") or [])
                continue
            if obs.get("action") == "exit":
                cash += _dec(obs["cash_proceeds"])
                continue
            close = _dec(obs.get("eod_close"))
            if close is None or close <= 0:
                status = "not_run/insufficient_data"
                reasons.append(code + ":missing_or_invalid_eod_close")
                continue
            open_positions += 1
            market_value += _dec(entry["qty"]) * close
        if status == "not_run/insufficient_data":
            cash_out = market_out = total = None
        elif status == "open_censored":
            cash_out, market_out, total = float(cash), None, None
        else:
            cash_out, market_out = float(cash), float(market_value)
            total = float(cash + market_value)
        rows.append({"entry_date": str(entry_date), "date": day, "status": status,
                     "cash": cash_out, "market_value": market_out, "total_equity": total,
                     "open_positions": open_positions, "reasons": reasons})
    return rows
