"""2026-12-21 OSC 日复盘独立对账；只读交易真源，仅写复盘证据。"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "t_io/state/weak_strong_book"
OUT = ROOT / "doc/review/dailyReview/2026-12-21/evidence/pnl_attribution.json"
DATE = "2026-12-21"
PREV_DATE = "2026-12-18"
CODES = ("300097", "300220", "301276", "603839", "300310")


def load(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def dec(value) -> Decimal:
    return Decimal(str(value))


def dump_value(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: dump_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [dump_value(v) for v in value]
    return value


prev_equity = load(ROOT / f"t_io/metrics/equity_daily_{PREV_DATE}.json")
heartbeat = load(ROOT / "t_io/bridge/heartbeat.json")
positions = load(STATE / "positions.json")
morning = load(STATE / f"sells_morning_{DATE}.json")
close = load(STATE / f"sells_close_{DATE}.json")
fills_today = load(STATE / f"fills_{DATE}.json")
prescreen = load(STATE / f"prescreen_{DATE}.json")
board_counts = Counter(row.get("board") for row in prescreen["candidates"].values())
data_status = fills_today["summary"].get("data_status", {})
data_status_compact = {
    k: v for k, v in data_status.items()
    if k not in {"requested", "valid", "ok", "valid_codes", "requested_codes", "attempt_details"}
}

buy_rows = {}
for entry_date in ("2026-12-14", "2026-12-18"):
    for row in load(STATE / f"fills_{entry_date}.json")["buys"]:
        if row.get("code") in CODES and dec(row.get("filled_qty") or 0) > 0:
            buy_rows[row["code"]] = row

sell_rows = {
    row["code"]: row
    for row in morning["sells"] + close["sells"]
    if row.get("code") in CODES and dec(row.get("filled_qty") or 0) > 0
}

previous_closes = {}
cache_boundaries = {}
for code in (*CODES, "603776", "002963"):
    cache = load(ROOT / f"t_io/cache/daily_kline/{code}.json")
    by_date = {row["date"]: row for row in cache["rows"]}
    previous_closes[code] = dec(by_date[PREV_DATE]["close"])
    cache_boundaries[code] = {
        "cache_date": cache.get("date"),
        "saved_at": cache.get("saved_at"),
        "forming": cache.get("forming"),
        "latest_row": cache["rows"][-1],
    }

roundtrips = []
for code in CODES:
    buy = buy_rows[code]
    sell = sell_rows[code]
    qty = dec(sell["filled_qty"])
    assert qty == dec(buy["filled_qty"])
    buy_price = dec(buy["filled_price"])
    sell_price = dec(sell["filled_price"])
    buy_fee = dec(buy["fee_actual"])
    sell_fee = dec(sell["fee_actual"])
    buy_notional = buy_price * qty
    sell_notional = sell_price * qty
    net = sell_notional - sell_fee - buy_notional - buy_fee
    daily = (sell_price - previous_closes[code]) * qty - sell_fee
    roundtrips.append({
        "code": code,
        "board": positions["closed"][code].get("board"),
        "entry_date": buy_rows[code]["fill_confirmed_at"][:10],
        "exit_date": DATE,
        "exit_reason": sell["reason"],
        "qty": qty,
        "buy_price": buy_price,
        "sell_price": sell_price,
        "previous_close": previous_closes[code],
        "buy_notional": buy_notional,
        "sell_notional": sell_notional,
        "buy_fee": buy_fee,
        "sell_fee": sell_fee,
        "roundtrip_net_pnl": net,
        "roundtrip_net_return_on_cash_cost": net / (buy_notional + buy_fee),
        "today_contribution": daily,
    })

cash_before = dec(prev_equity["cash"])
cash_after = dec(heartbeat["cash"])
nav_after = dec(heartbeat["account_nav"])
prev_nav = dec(prev_equity["equity"])
market_value = nav_after - cash_after
sell_cash_net = sum((r["sell_notional"] - r["sell_fee"] for r in roundtrips), Decimal(0))
cash_rebuilt = cash_before + sell_cash_net
day_change = nav_after - prev_nav
sold_today_contribution = sum((r["today_contribution"] for r in roundtrips), Decimal(0))
remaining_today_contribution = day_change - sold_today_contribution
open_cost = sum(
    dec(row.get("entry_price_exact", row["entry_price"])) * dec(row["qty"])
    for row in positions["open"].values()
)
open_float = market_value - open_cost

pop = next(row for row in morning["sells"] if row["code"] == "300310")
pop_entry = dec(pop["entry_price"])
new_threshold = pop_entry * (Decimal(1) + dec(pop["pop_target"]))
old_threshold = pop_entry * Decimal("1.02")  # temp=29.4，旧弱档 +2%。
index_cache = load(ROOT / "t_io/cache/daily_kline/index_sh000300.json")
official_path = ROOT / f"t_io/metrics/equity_daily_{DATE}.json"
official_daily = load(official_path)
official_nav = dec(official_daily["equity"])
official_market_value = dec(official_daily["market_value"])
official_day_change = official_nav - prev_nav
official_sold_contribution = sold_today_contribution
official_remaining_contribution = official_day_change - official_sold_contribution
official_open_float = official_market_value - open_cost

result = {
    "date": DATE,
    "generated_at": datetime.now().astimezone().isoformat(),
    "status": "official_daily_equity_reconciled_with_near_close_snapshot",
    "account": {
        "basis": "official 2026-12-21 daily equity, cross-checked against the 14:56 account snapshot",
        "previous_verified_equity": prev_nav,
        "cash_before": cash_before,
        "cash_after": cash_after,
        "official_equity": official_nav,
        "official_market_value": official_market_value,
        "official_day_change": official_day_change,
        "official_account_return": dec(official_daily["account_ret"]),
        "official_vs_near_close_equity_difference": official_nav - nav_after,
        "market_value_after_implied_by_nav": market_value,
        "equity_after_near_close": nav_after,
        "near_close_day_change": day_change,
        "near_close_account_return": day_change / prev_nav,
        "cash_rebuilt": cash_rebuilt,
        "cash_residual": cash_after - cash_rebuilt,
        "today_sell_fees": sum((r["sell_fee"] for r in roundtrips), Decimal(0)),
        "today_buy_count": len(fills_today.get("buys", [])),
        "official_equity_daily_exists": official_path.exists(),
        "official_data_status": official_daily.get("data_status"),
        "official_prev_chain_verified": official_daily.get("prev_chain_verified"),
        "open_cost_using_book_entry": open_cost,
        "open_float_before_sell_cost": official_open_float,
        "open_float_return": official_open_float / open_cost,
        "near_close_open_float_before_sell_cost": open_float,
        "open_positions": {code: row["qty"] for code, row in positions["open"].items()},
        "heartbeat_positions": heartbeat["positions"],
    },
    "attribution": {
        "roundtrips": roundtrips,
        "roundtrip_total": sum((r["roundtrip_net_pnl"] for r in roundtrips), Decimal(0)),
        "pop_roundtrip_total": sum((r["roundtrip_net_pnl"] for r in roundtrips if r["exit_reason"] == "pop_sell"), Decimal(0)),
        "expired_roundtrip_total": sum((r["roundtrip_net_pnl"] for r in roundtrips if r["exit_reason"] == "horizon_expired"), Decimal(0)),
        "sold_today_contribution": sold_today_contribution,
        "official_remaining_two_positions_today_contribution_by_residual": official_remaining_contribution,
        "official_attribution_residual": official_day_change - official_sold_contribution - official_remaining_contribution,
        "near_close_remaining_two_positions_today_contribution_by_residual": remaining_today_contribution,
        "near_close_attribution_residual": day_change - sold_today_contribution - remaining_today_contribution,
    },
    "prescreen_and_buy_side": {
        "prescreen_ok": prescreen.get("ok"),
        "raw_candidates": prescreen.get("candidates_n"),
        "freshness": prescreen.get("freshness"),
        "board_counts": dict(board_counts.most_common()),
        "buy_note": fills_today.get("note"),
        "picks": fills_today.get("picks"),
        "buys": fills_today.get("buys"),
        "data_status_keys": list(data_status),
        "data_status_compact": data_status_compact,
    },
    "pop_0_5_first_day": {
        "top_level_params": {k: v for k, v in morning.get("params", {}).items() if "pop_target" in k},
        "code": "300310",
        "temp": pop["temp"],
        "entry_price": pop_entry,
        "morning_reference_price": dec(pop["price"]),
        "new_target": dec(pop["pop_target"]),
        "new_threshold": new_threshold,
        "old_weak_target": Decimal("0.02"),
        "old_weak_threshold": old_threshold,
        "new_rule_triggered": dec(pop["price"]) >= new_threshold,
        "old_rule_would_trigger": dec(pop["price"]) >= old_threshold,
        "actual_filled_price": dec(pop["filled_price"]),
        "actual_filled_qty": dec(pop["filled_qty"]),
        "qualified_forward_divergent_closed_samples_today": 1,
        "performance_decision": "observe_only_n_1",
    },
    "benchmark": {
        "index_cache_saved_at": index_cache.get("saved_at"),
        "index_cache_last_row": index_cache["rows"][-1],
        "local_cache_today_available": index_cache["rows"][-1]["date"] >= DATE,
        "official_daily_equity_available": True,
        "benchmark_return": dec(official_daily["benchmark_ret"]),
        "alpha": dec(official_daily["alpha"]),
        "reason": "official daily equity records a complete 2026-12-21 benchmark; the separate local index cache still ends on 2026-12-16 and needs synchronization investigation",
    },
    "cache_boundaries": cache_boundaries,
}

assert abs(cash_after - cash_rebuilt) < Decimal("0.000001")
assert abs(day_change - sold_today_contribution - remaining_today_contribution) < Decimal("0.000001")
assert official_daily["data_status"] == "complete"
assert official_daily["prev_chain_verified"] is True
assert dec(official_daily["prev_equity"]) == prev_nav
assert dec(official_daily["cash"]) == cash_after
assert official_nav == cash_after + official_market_value
assert abs(official_day_change / prev_nav - dec(official_daily["account_ret"])) < Decimal("0.000000000001")
assert abs(official_day_change - official_sold_contribution - official_remaining_contribution) < Decimal("0.000001")
assert official_daily["benchmark_ret"] is not None
assert official_daily["alpha"] is not None
assert set(positions["open"]) == {"603776", "002963"}
assert len(heartbeat["positions"]) == 2

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(dump_value(result), ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(dump_value({
    "output": str(OUT.relative_to(ROOT)),
    "account": result["account"],
    "roundtrip_total": result["attribution"]["roundtrip_total"],
    "sold_today_contribution": sold_today_contribution,
    "official_remaining_two_positions_today_contribution": official_remaining_contribution,
    "near_close_remaining_two_positions_today_contribution": remaining_today_contribution,
    "roundtrips": [{k: r[k] for k in ("code", "exit_reason", "roundtrip_net_pnl", "roundtrip_net_return_on_cash_cost", "today_contribution")} for r in roundtrips],
    "pop": result["pop_0_5_first_day"],
    "prescreen_and_buy_side": result["prescreen_and_buy_side"],
    "benchmark": result["benchmark"],
}), ensure_ascii=False, indent=2))
