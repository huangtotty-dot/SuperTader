"""2026-12-24 OSC 日复盘独立对账；只读交易真源，仅写复盘证据。"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "t_io/state/weak_strong_book"
OUT = ROOT / "doc/review/dailyReview/2026-12-24/evidence/pnl_attribution.json"
DATE = "2026-12-24"
PREV_DATE = "2026-12-23"


def load(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def dec(value) -> Decimal:
    return Decimal(str(value))


def actual_fee(row: dict) -> Decimal:
    value = row.get("fee_actual")
    if value is None:
        value = row.get("fee", 0)
    return dec(value)


def dump_value(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: dump_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [dump_value(v) for v in value]
    return value


prev_equity = load(ROOT / f"t_io/metrics/equity_daily_{PREV_DATE}.json")
official = load(ROOT / f"t_io/metrics/equity_daily_{DATE}.json")
heartbeat = load(ROOT / "t_io/bridge/heartbeat.json")
positions = load(STATE / "positions.json")
fills = load(STATE / f"fills_{DATE}.json")
morning = load(STATE / f"sells_morning_{DATE}.json")
close_sells = load(STATE / f"sells_close_{DATE}.json")
prescreen = load(STATE / f"prescreen_{DATE}.json")
gate = load(ROOT / f"t_io/validation/gate_samples/{DATE}.json")
ic = load(ROOT / "t_io/validation/factor_mining/results/ic_monitor/monitor_status.json")
chain_fp = ROOT / f"t_io/validation/eod_research_chain/chain_{DATE}.json"
chain = load(chain_fp) if chain_fp.exists() else None
decision_fp = STATE / f"decision_{DATE}.json"

buy_rows = {row["code"]: row for row in fills["buys"] if dec(row.get("filled_qty") or 0) > 0}
sell_rows = {
    row["code"]: row
    for row in morning["sells"] + close_sells["sells"]
    if dec(row.get("filled_qty") or 0) > 0
}
assert not buy_rows
assert set(sell_rows) == {"002963"}
assert set(positions["open"]) == {"600518", "600328"}

# 所有卖出与开放仓均回查原始买入成交，兼容 fee_actual 与旧版 fee 字段。
entry_fills = {}
for code in set(sell_rows) | set(positions["open"]):
    source = sell_rows.get(code) or positions["open"][code]
    entry_date = source["entry_date"]
    matches = [
        row for row in load(STATE / f"fills_{entry_date}.json")["buys"]
        if row.get("code") == code and dec(row.get("filled_qty") or 0) > 0
    ]
    assert len(matches) == 1, (code, entry_date, len(matches))
    entry_fills[code] = matches[0]

codes = sorted(set(positions["open"]) | set(sell_rows))
cache_rows = {}
previous_close = {}
eod_close = {}
for code in codes:
    cache = load(ROOT / f"t_io/cache/daily_kline/{code}.json")
    by_date = {row["date"]: row for row in cache["rows"]}
    previous_close[code] = dec(by_date[PREV_DATE]["close"])
    eod_close[code] = dec(by_date[DATE]["close"])
    cache_rows[code] = {
        "saved_at": cache.get("saved_at"),
        "previous_close": previous_close[code],
        "eod_close": eod_close[code],
        "eod_row": by_date[DATE],
    }

# 新买按 EOD－真实买价并扣买费；老仓按昨收重估；卖出按真实卖价－昨收并扣卖费。
daily_contribution = {}
for code, row in buy_rows.items():
    qty = dec(row["filled_qty"])
    daily_contribution[code] = (
        (eod_close[code] - dec(row["filled_price"])) * qty - actual_fee(row)
    )
for code, row in sell_rows.items():
    qty = dec(row["filled_qty"])
    daily_contribution[code] = (
        (dec(row["filled_price"]) - previous_close[code]) * qty - actual_fee(row)
    )
for code, row in positions["open"].items():
    if code not in buy_rows:
        daily_contribution[code] = (
            eod_close[code] - previous_close[code]
        ) * dec(row["qty"])

roundtrips = []
for code, sell in sell_rows.items():
    buy = entry_fills[code]
    qty = dec(sell["filled_qty"])
    assert qty == dec(buy["filled_qty"])
    buy_notional = dec(buy["filled_price"]) * qty
    sell_notional = dec(sell["filled_price"]) * qty
    buy_fee = actual_fee(buy)
    sell_fee = actual_fee(sell)
    net = sell_notional - sell_fee - buy_notional - buy_fee
    roundtrips.append({
        "code": code,
        "entry_date": sell["entry_date"],
        "exit_date": DATE,
        "exit_reason": sell["reason"],
        "qty": qty,
        "buy_price": dec(buy["filled_price"]),
        "sell_price": dec(sell["filled_price"]),
        "previous_close": previous_close[code],
        "buy_notional": buy_notional,
        "sell_notional": sell_notional,
        "buy_fee": buy_fee,
        "sell_fee": sell_fee,
        "buy_fee_field": "fee_actual" if buy.get("fee_actual") is not None else "fee",
        "gross_price_pnl": sell_notional - buy_notional,
        "roundtrip_net_pnl": net,
        "roundtrip_net_return_on_cash_cost": net / (buy_notional + buy_fee),
        "today_contribution": daily_contribution[code],
    })

open_rows = []
for code, row in positions["open"].items():
    qty = dec(row["qty"])
    buy = entry_fills[code]
    entry_price = dec(buy["filled_price"])
    buy_fee = actual_fee(buy)
    price_float = (eod_close[code] - entry_price) * qty
    open_rows.append({
        "code": code,
        "qty": qty,
        "entry_date": row["entry_date"],
        "entry_price_exact": entry_price,
        "eod_close": eod_close[code],
        "previous_close": previous_close[code],
        "today_contribution": daily_contribution[code],
        "market_value": eod_close[code] * qty,
        "price_float_before_buy_and_future_sell_fees": price_float,
        "actual_buy_fee": buy_fee,
        "buy_fee_field": "fee_actual" if buy.get("fee_actual") is not None else "fee",
        "price_float_after_actual_buy_fee_before_future_sell_fee": price_float - buy_fee,
    })

prev_nav = dec(prev_equity["equity"])
prev_cash = dec(prev_equity["cash"])
official_nav = dec(official["equity"])
official_cash = dec(official["cash"])
official_mv = dec(official["market_value"])
day_change = official_nav - prev_nav
buy_notional_total = sum((dec(row["filled_price"]) * dec(row["filled_qty"]) for row in buy_rows.values()), Decimal(0))
buy_fees = sum((actual_fee(row) for row in buy_rows.values()), Decimal(0))
sell_fees = sum((actual_fee(row) for row in sell_rows.values()), Decimal(0))
sell_cash_net = sum((dec(row["filled_price"]) * dec(row["filled_qty"]) - actual_fee(row) for row in sell_rows.values()), Decimal(0))
cash_rebuilt = prev_cash - buy_notional_total - buy_fees + sell_cash_net
open_float = sum((row["price_float_before_buy_and_future_sell_fees"] for row in open_rows), Decimal(0))
open_float_after_buy_fees = sum((row["price_float_after_actual_buy_fee_before_future_sell_fee"] for row in open_rows), Decimal(0))
heartbeat_positions = {key.split(".")[-1]: dec(value["qty"]) for key, value in heartbeat["positions"].items()}
book_positions = {code: dec(row["qty"]) for code, row in positions["open"].items()}
board_counts = Counter(row.get("board") for row in prescreen["candidates"].values())
index_cache = load(ROOT / "t_io/cache/daily_kline/index_sh000300.json")

result = {
    "date": DATE,
    "generated_at": datetime.now().astimezone().isoformat(),
    "status": "official_daily_equity_reconciled_with_buy_side_data_block",
    "account": {
        "previous_verified_equity": prev_nav,
        "previous_cash": prev_cash,
        "official_equity": official_nav,
        "official_cash": official_cash,
        "official_market_value": official_mv,
        "official_day_change": day_change,
        "official_account_return": dec(official["account_ret"]),
        "benchmark_return": dec(official["benchmark_ret"]),
        "benchmark_aux_return": dec(official["benchmark_aux_ret"]),
        "alpha": dec(official["alpha"]),
        "data_status": official["data_status"],
        "prev_chain_verified": official["prev_chain_verified"],
        "position_pct": official_mv / official_nav,
        "cash_pct": official_cash / official_nav,
        "cash_rebuilt": cash_rebuilt,
        "cash_residual": official_cash - cash_rebuilt,
        "today_buy_notional_exact": buy_notional_total,
        "today_buy_fees": buy_fees,
        "today_sell_fees": sell_fees,
        "today_total_actual_fees": buy_fees + sell_fees,
        "book_positions": book_positions,
        "heartbeat_positions": heartbeat_positions,
        "book_equals_account": book_positions == heartbeat_positions,
        "open_float_before_buy_and_future_sell_fees": open_float,
        "open_float_after_actual_buy_fees_before_future_sell_fee": open_float_after_buy_fees,
    },
    "daily_attribution": {
        "by_code": daily_contribution,
        "sum_by_code": sum(daily_contribution.values(), Decimal(0)),
        "official_day_change": day_change,
        "residual": day_change - sum(daily_contribution.values(), Decimal(0)),
    },
    "roundtrips": roundtrips,
    "roundtrip_total": sum((row["roundtrip_net_pnl"] for row in roundtrips), Decimal(0)),
    "open_positions": open_rows,
    "prescreen_and_buy_side": {
        "prescreen_ok": prescreen["ok"],
        "raw_candidates": prescreen["candidates_n"],
        "freshness": prescreen["freshness"],
        "board_counts": dict(board_counts.most_common()),
        "picks": fills["picks"],
        "buy_codes": sorted(buy_rows),
        "decision_file_exists": decision_fp.exists(),
        "note": fills.get("note"),
        "summary": fills["summary"],
        "gate_requested_count": gate["data_status"]["requested_count"],
        "gate_valid_count": gate["data_status"]["valid_count"],
        "gate_invalid_count": len(gate["data_status"]["invalid"]),
        "gate_isolated_count": gate["data_status"]["isolated_count"],
        "gate_disposition": gate["data_status"]["disposition"],
        "gate_blocking_global": gate["data_status"]["blocking_global"],
        "gate_coverage_complete": gate["coverage"]["complete"],
        "gate_final_missing": gate["coverage"]["final_missing"],
        "gate_attempts": gate["data_status"]["attempts"],
        "gate_source": gate["data_status"]["source"],
        "gate_backup": gate["data_status"]["backup"],
        "board_gate_blocked_count": len(gate["board_gate"]["blocked"]),
        "single_budget_limit": dec(fills["params"]["single_budget"]),
        "daily_budget_limit": dec(fills["params"]["daily_budget"]),
        "cash_headroom_limit": dec(fills["params"]["cash_headroom"]),
    },
    "morning_and_close": {
        "morning_params": {k: v for k, v in morning["params"].items() if "pop_target" in k},
        "morning_rows": morning["sells"],
        "close_reasons": {row["code"]: row["reason"] for row in close_sells["sells"]},
        "close_summary": close_sells["summary"],
    },
    "research_data_status": {
        "eod_chain_status": chain.get("status") if chain else "not_generated",
        "eod_chain_data_status": chain.get("data_status") if chain else "not_generated",
        "eod_steps": {row["name"]: row["status"] for row in chain["steps"]} if chain else {},
        "ic_data_status": ic["data_status"],
        "ic_panel_end": ic["panel_end"],
        "ic_expected_panel_end": ic["expected_panel_end"],
        "ic_production_weight_change_allowed": ic["overall"]["production_weight_change_allowed"],
        "local_sh000300_saved_at": index_cache.get("saved_at"),
        "local_sh000300_last_date": index_cache["rows"][-1]["date"],
        "official_benchmark_source": official["source"].split(" | ")[1],
    },
    "cache_rows": cache_rows,
}

assert official["data_status"] == "complete"
assert official["prev_chain_verified"] is True
assert dec(official["prev_equity"]) == prev_nav
assert abs(official_nav - official_cash - official_mv) < Decimal("0.000001")
assert abs(official_cash - cash_rebuilt) < Decimal("0.000001")
assert abs(day_change - sum(daily_contribution.values(), Decimal(0))) < Decimal("0.000001")
assert abs(official_mv - sum((row["market_value"] for row in open_rows), Decimal(0))) < Decimal("0.000001")
assert book_positions == heartbeat_positions
assert not fills["picks"] and not fills["buys"]
assert fills["note"] == "data_incomplete"
assert fills["summary"]["skip_reason"] == "data_incomplete"
assert fills["summary"]["rejected_count"] == 0
assert fills["summary"]["deferred_count"] == 0
assert close_sells["summary"]["open_confirmed"] == 2
assert close_sells["summary"]["book_open_current_total"] == 2
assert gate["coverage"]["complete"] is False
assert gate["coverage"]["bar_count"] == 260
assert gate["coverage"]["requested_count"] == 261
assert gate["coverage"]["final_missing"] == ["600807"]
assert gate["data_status"]["blocking_global"] == ["missing_bars:600807"]
assert gate["data_status"]["attempts"] == 3
assert not decision_fp.exists()
assert ic["overall"]["production_weight_change_allowed"] is False

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(dump_value(result), ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(dump_value({
    "output": str(OUT.relative_to(ROOT)),
    "account": result["account"],
    "daily_attribution": result["daily_attribution"],
    "roundtrips": result["roundtrips"],
    "open_positions": open_rows,
    "prescreen_and_buy_side": result["prescreen_and_buy_side"],
    "research_data_status": result["research_data_status"],
}), ensure_ascii=False, indent=2))
