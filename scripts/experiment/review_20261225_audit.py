"""2026-12-25 OSC 日复盘独立对账；只读交易真源，仅写复盘证据。"""
from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "t_io/state/weak_strong_book"
EVIDENCE = ROOT / "doc/review/dailyReview/2026-12-25/evidence"
DATE = "2026-12-25"
PREV_DATE = "2026-12-24"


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


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(dump_value(value), ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )


def code_state(container, code: str):
    if isinstance(container, dict):
        return container.get(code)
    if isinstance(container, list):
        for row in container:
            if row == code or (isinstance(row, dict) and row.get("code") == code):
                return row
    return None


prev_equity = load(ROOT / f"t_io/metrics/equity_daily_{PREV_DATE}.json")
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
decision = load(decision_fp)
index_cache = load(ROOT / "t_io/cache/daily_kline/index_sh000300.json")

buy_rows = {row["code"]: row for row in fills["buys"] if dec(row.get("filled_qty") or 0) > 0}
sell_rows = {
    row["code"]: row
    for row in morning["sells"] + close_sells["sells"]
    if dec(row.get("filled_qty") or 0) > 0
}
board_counts = Counter(row.get("board") for row in prescreen["candidates"].values())
ds = gate["data_status"]
invalid = ds.get("invalid", [])
blocking_global = ds.get("blocking_global") or []
final_missing = gate["coverage"].get("final_missing") or []
book_positions = {code: dec(row["qty"]) for code, row in positions["open"].items()}
heartbeat_positions = {key.split(".")[-1]: dec(value["qty"]) for key, value in heartbeat["positions"].items()}

buy_side = {
    "date": DATE,
    "generated_at": datetime.now().astimezone().isoformat(),
    "prescreen_ok": prescreen["ok"],
    "raw_candidates": prescreen["candidates_n"],
    "freshness": prescreen["freshness"],
    "board_counts": dict(board_counts.most_common()),
    "decision_file_exists": decision_fp.exists(),
    "decision_generated_at": decision.get("generated_at"),
    "decision_mode": decision.get("mode"),
    "funnel": decision.get("funnel"),
    "reason_counts": decision.get("reason_counts"),
    "decision_picks": decision.get("picks"),
    "fills_note": fills.get("note"),
    "fills_summary": fills["summary"],
    "picks_equal_confirmed_buys": {row["code"] for row in fills["picks"]} == set(buy_rows),
    "gate_schema": gate.get("schema"),
    "gate_captured_at": gate.get("captured_at"),
    "gate_requested_count": ds.get("requested_count"),
    "gate_valid_count": ds.get("valid_count"),
    "gate_invalid_count": len(invalid),
    "gate_invalid": invalid,
    "gate_isolated_count": ds.get("isolated_count"),
    "gate_disposition": ds.get("disposition"),
    "gate_blocking_global": blocking_global,
    "gate_coverage_complete": gate["coverage"].get("complete"),
    "gate_coverage": gate["coverage"],
    "gate_final_missing": final_missing,
    "gate_attempts": ds.get("attempts"),
    "gate_source": ds.get("source"),
    "gate_backup": ds.get("backup"),
    "board_gate_blocked_count": len(gate.get("board_gate", {}).get("blocked", [])),
    "single_budget_limit": dec(fills["params"]["single_budget"]),
    "daily_budget_limit": dec(fills["params"]["daily_budget"]),
    "cash_headroom_limit": dec(fills["params"]["cash_headroom"]),
    "today_buy_notional_exact": sum(
        (dec(row["filled_price"]) * dec(row["filled_qty"]) for row in buy_rows.values()), Decimal(0)
    ),
    "today_buy_fees": sum((actual_fee(row) for row in buy_rows.values()), Decimal(0)),
    "book_positions": book_positions,
    "heartbeat_positions": heartbeat_positions,
    "book_equals_account": book_positions == heartbeat_positions,
    "morning_pop_params": {k: v for k, v in morning["params"].items() if "pop_target" in k},
    "morning_rows": morning["sells"],
    "close_reasons": {row["code"]: row["reason"] for row in close_sells["sells"]},
    "close_summary": close_sells["summary"],
    "code_600807": {
        "in_prescreen_candidates": "600807" in prescreen["candidates"],
        "in_gate_candidates": "600807" in gate.get("candidates", {}),
        "invalid_record": code_state(invalid, "600807"),
        "in_final_missing": "600807" in final_missing,
        "in_blocking_global": any("600807" in str(row) for row in blocking_global),
    },
    "natural_isolation_triggered": bool(invalid or final_missing or blocking_global or ds.get("isolated_count")),
    "ic_data_status": ic.get("data_status"),
    "ic_panel_end": ic.get("panel_end"),
    "ic_expected_panel_end": ic.get("expected_panel_end"),
    "ic_production_weight_change_allowed": ic.get("overall", {}).get("production_weight_change_allowed"),
    "local_sh000300_saved_at": index_cache.get("saved_at"),
    "local_sh000300_last_date": index_cache["rows"][-1]["date"],
    "eod_chain_status": chain.get("status") if chain else "not_generated",
    "eod_chain_data_status": chain.get("data_status") if chain else "not_generated",
}
# set 不可直接 JSON 序列化。
buy_side["picks_equal_confirmed_buys"] = bool(buy_side["picks_equal_confirmed_buys"])
write_json(EVIDENCE / "buy_side.json", buy_side)

official_fp = ROOT / f"t_io/metrics/equity_daily_{DATE}.json"
if not official_fp.exists():
    print(json.dumps(dump_value({
        "status": "waiting_for_official_daily_equity",
        "output": str((EVIDENCE / "buy_side.json").relative_to(ROOT)),
        "buy_side": buy_side,
    }), ensure_ascii=False, indent=2, allow_nan=False))
    sys.exit(0)

official = load(official_fp)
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
price_only_contribution = {}
for code, row in buy_rows.items():
    qty = dec(row["filled_qty"])
    price_only_contribution[code] = (eod_close[code] - dec(row["filled_price"])) * qty
    daily_contribution[code] = price_only_contribution[code] - actual_fee(row)
for code, row in sell_rows.items():
    qty = dec(row["filled_qty"])
    price_only_contribution[code] = (dec(row["filled_price"]) - previous_close[code]) * qty
    daily_contribution[code] = price_only_contribution[code] - actual_fee(row)
for code, row in positions["open"].items():
    if code not in buy_rows:
        price_only_contribution[code] = (eod_close[code] - previous_close[code]) * dec(row["qty"])
        daily_contribution[code] = price_only_contribution[code]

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
        "gross_price_pnl": sell_notional - buy_notional,
        "roundtrip_net_pnl": net,
        "roundtrip_net_return_on_cash_cost": net / (buy_notional + buy_fee),
        "today_contribution": daily_contribution[code],
    })

names = {row["code"]: row.get("name") for row in decision.get("stocks", [])}
open_rows = []
for code, row in positions["open"].items():
    qty = dec(row["qty"])
    buy = entry_fills[code]
    entry_price = dec(buy["filled_price"])
    buy_fee = actual_fee(buy)
    price_float = (eod_close[code] - entry_price) * qty
    open_rows.append({
        "code": code,
        "name": names.get(code),
        "qty": qty,
        "entry_date": row["entry_date"],
        "entry_price_exact": entry_price,
        "eod_close": eod_close[code],
        "previous_close": previous_close[code],
        "today_contribution": daily_contribution[code],
        "market_value": eod_close[code] * qty,
        "price_float_before_buy_and_future_sell_fees": price_float,
        "actual_buy_fee": buy_fee,
        "price_float_after_actual_buy_fee_before_future_sell_fee": price_float - buy_fee,
        "dev20": row.get("dev20"),
        "days_held": row.get("days_held"),
        "t1_sellable_today": row["entry_date"] != DATE,
    })

prev_nav = dec(prev_equity["equity"])
prev_cash = dec(prev_equity["cash"])
official_nav = dec(official["equity"])
official_cash = dec(official["cash"])
official_mv = dec(official["market_value"])
day_change = official_nav - prev_nav
buy_notional_total = buy_side["today_buy_notional_exact"]
buy_fees = buy_side["today_buy_fees"]
sell_fees = sum((actual_fee(row) for row in sell_rows.values()), Decimal(0))
sell_cash_net = sum(
    (dec(row["filled_price"]) * dec(row["filled_qty"]) - actual_fee(row) for row in sell_rows.values()), Decimal(0)
)
cash_rebuilt = prev_cash - buy_notional_total - buy_fees + sell_cash_net
open_float = sum((row["price_float_before_buy_and_future_sell_fees"] for row in open_rows), Decimal(0))
open_float_after_buy_fees = sum(
    (row["price_float_after_actual_buy_fee_before_future_sell_fee"] for row in open_rows), Decimal(0)
)
positive_trading_gross = sum(
    (max(value, Decimal(0)) for code, value in price_only_contribution.items() if code in buy_rows or code in sell_rows),
    Decimal(0),
)
total_fees = buy_fees + sell_fees

result = {
    "date": DATE,
    "generated_at": datetime.now().astimezone().isoformat(),
    "status": "official_daily_equity_reconciled",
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
        "today_total_actual_fees": total_fees,
        "fee_to_positive_trading_gross": (total_fees / positive_trading_gross) if positive_trading_gross > 0 else None,
        "book_positions": book_positions,
        "heartbeat_positions": heartbeat_positions,
        "book_equals_account": book_positions == heartbeat_positions,
        "open_float_before_buy_and_future_sell_fees": open_float,
        "open_float_after_actual_buy_fees_before_future_sell_fee": open_float_after_buy_fees,
        "official_source": official.get("source"),
    },
    "daily_attribution": {
        "by_code": daily_contribution,
        "price_only_by_code": price_only_contribution,
        "sum_by_code": sum(daily_contribution.values(), Decimal(0)),
        "official_day_change": day_change,
        "residual": day_change - sum(daily_contribution.values(), Decimal(0)),
    },
    "roundtrips": roundtrips,
    "roundtrip_total": sum((row["roundtrip_net_pnl"] for row in roundtrips), Decimal(0)),
    "open_positions": open_rows,
    "buy_side": buy_side,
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
assert buy_side["picks_equal_confirmed_buys"]
assert fills["summary"]["rejected_count"] == 0
assert fills["summary"]["deferred_count"] == 0
assert not fills["summary"].get("budget_bound_breaches")
assert all(dec(row["filled_notional"]) <= dec(fills["params"]["single_budget"]) for row in buy_rows.values())
assert buy_notional_total <= dec(fills["params"]["daily_budget"])
assert all(v == -0.005 for k, v in morning["params"].items() if k in ("pop_target_weak", "pop_target_mid", "pop_target_hot"))
assert not blocking_global
assert decision_fp.exists()

OUT = EVIDENCE / "pnl_attribution.json"
write_json(OUT, result)
print(json.dumps(dump_value({
    "output": str(OUT.relative_to(ROOT)),
    "account": result["account"],
    "daily_attribution": result["daily_attribution"],
    "roundtrips": result["roundtrips"],
    "open_positions": open_rows,
    "buy_side": buy_side,
    "research_data_status": result["research_data_status"],
}), ensure_ascii=False, indent=2, allow_nan=False))
