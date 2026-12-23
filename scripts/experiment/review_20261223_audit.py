"""2026-12-23 OSC 日复盘独立对账；只读交易真源，仅写复盘证据。"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "t_io/state/weak_strong_book"
OUT = ROOT / "doc/review/dailyReview/2026-12-23/evidence/pnl_attribution.json"
DATE = "2026-12-23"
PREV_DATE = "2026-12-22"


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

buy_rows = {row["code"]: row for row in fills["buys"] if dec(row.get("filled_qty") or 0) > 0}
sell_rows = {
    row["code"]: row
    for row in morning["sells"] + close_sells["sells"]
    if dec(row.get("filled_qty") or 0) > 0
}
assert set(buy_rows) == {"600328"}
assert set(sell_rows) == {"000166"}

entry_fills = {}
for code, sell in sell_rows.items():
    entry_date = sell["entry_date"]
    entry_fills[code] = {
        row["code"]: row
        for row in load(STATE / f"fills_{entry_date}.json")["buys"]
        if row.get("code") == code and dec(row.get("filled_qty") or 0) > 0
    }[code]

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

# 新买仓按 EOD－真实买价并扣买费；老仓按昨收重估；卖出按真实卖价－昨收并扣卖费。
daily_contribution = {}
for code, row in buy_rows.items():
    qty = dec(row["filled_qty"])
    daily_contribution[code] = (
        (eod_close[code] - dec(row["filled_price"])) * qty - dec(row["fee_actual"])
    )
for code, row in sell_rows.items():
    qty = dec(row["filled_qty"])
    daily_contribution[code] = (
        (dec(row["filled_price"]) - previous_close[code]) * qty - dec(row["fee_actual"])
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
    buy_fee = dec(buy["fee_actual"])
    sell_fee = dec(sell["fee_actual"])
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
        "new_pop_divergence": (
            dec(sell.get("pop_target")) == dec("-0.005")
            and dec(sell["price"]) >= dec(sell["entry_price"]) * dec("0.995")
            and dec(sell["price"]) < dec(sell["entry_price"]) * dec("1.03")
        ),
        "old_rule_counterfactual_status": "open_until_old_rule_exit_is_observed",
    })

open_rows = []
for code, row in positions["open"].items():
    qty = dec(row["qty"])
    entry_price = dec(buy_rows[code]["filled_price"]) if code in buy_rows else dec(row.get("entry_price_exact", row["entry_price"]))
    buy_fee = dec(buy_rows[code]["fee_actual"]) if code in buy_rows else dec(row.get("buy_fee") or 0)
    price_float = (eod_close[code] - entry_price) * qty
    open_rows.append({
        "code": code,
        "qty": qty,
        "entry_date": row["entry_date"],
        "entry_price_exact": entry_price,
        "eod_close": eod_close[code],
        "market_value": eod_close[code] * qty,
        "price_float_before_buy_and_future_sell_fees": price_float,
        "actual_buy_fee": buy_fee,
        "price_float_after_actual_buy_fee_before_future_sell_fee": price_float - buy_fee,
    })

prev_nav = dec(prev_equity["equity"])
prev_cash = dec(prev_equity["cash"])
official_nav = dec(official["equity"])
official_cash = dec(official["cash"])
official_mv = dec(official["market_value"])
day_change = official_nav - prev_nav
buy_notional_total = sum((dec(row["filled_price"]) * dec(row["filled_qty"]) for row in buy_rows.values()), Decimal(0))
buy_fees = sum((dec(row["fee_actual"]) for row in buy_rows.values()), Decimal(0))
sell_fees = sum((dec(row["fee_actual"]) for row in sell_rows.values()), Decimal(0))
sell_cash_net = sum((dec(row["filled_price"]) * dec(row["filled_qty"]) - dec(row["fee_actual"]) for row in sell_rows.values()), Decimal(0))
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
        "summary": fills["summary"],
        "gate_requested_count": gate["data_status"]["requested_count"],
        "gate_valid_count": gate["data_status"]["valid_count"],
        "gate_invalid_count": len(gate["data_status"]["invalid"]),
        "gate_isolated_count": gate["data_status"]["isolated_count"],
        "gate_disposition": gate["data_status"]["disposition"],
        "gate_coverage_complete": gate["coverage"]["complete"],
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
assert official_nav == official_cash + official_mv
assert abs(official_cash - cash_rebuilt) < Decimal("0.000001")
assert abs(day_change - sum(daily_contribution.values(), Decimal(0))) < Decimal("0.000001")
assert abs(official_mv - sum((row["market_value"] for row in open_rows), Decimal(0))) < Decimal("0.000001")
assert book_positions == heartbeat_positions
assert {row["code"] for row in fills["picks"]} == set(buy_rows)
assert fills["summary"]["rejected_count"] == 0
assert fills["summary"]["deferred_count"] == 0
assert close_sells["summary"]["open_confirmed"] == 3
assert close_sells["summary"]["book_open_current_total"] == 3
assert all(dec(row["filled_price"]) * dec(row["filled_qty"]) <= dec(fills["params"]["single_budget"]) for row in buy_rows.values())
assert buy_notional_total <= dec(fills["params"]["daily_budget"])
assert all(dec(row["filled_price"]) * dec(row["filled_qty"]) <= dec(fills["summary"]["cash_available"]) * dec(fills["params"]["cash_headroom"]) for row in buy_rows.values())
assert gate["coverage"]["complete"] is True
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
