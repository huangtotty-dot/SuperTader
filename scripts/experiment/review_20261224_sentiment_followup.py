"""2026-12-24 综合情绪连续走弱后续只读结算；不写生产状态。"""
from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATE = "2026-12-24"
OUT = ROOT / "doc/review/dailyReview/2026-12-24/evidence/sentiment_followup.json"


def load(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def dec(value):
    return Decimal(str(value))


def convert(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: convert(v) for k, v in value.items()}
    if isinstance(value, list):
        return [convert(v) for v in value]
    return value


composite = load("t_io/index_regime/composite_temp.json")
pnl = load("doc/review/dailyReview/2026-12-24/evidence/pnl_attribution.json")
fills_today = load("t_io/state/weak_strong_book/fills_2026-12-24.json")
buy_000166 = next(row for row in load("t_io/state/weak_strong_book/fills_2026-12-22.json")["buys"] if row["code"] == "000166" and dec(row.get("filled_qty") or 0) > 0)
sell_000166 = next(row for row in load("t_io/state/weak_strong_book/sells_morning_2026-12-23.json")["sells"] if row["code"] == "000166" and dec(row.get("filled_qty") or 0) > 0)
qty = dec(sell_000166["filled_qty"])
net_000166 = (dec(sell_000166["filled_price"]) - dec(buy_000166["filled_price"])) * qty - dec(buy_000166["fee_actual"]) - dec(sell_000166["fee_actual"])
open_rows = {row["code"]: row for row in pnl["open_positions"]}
open_after_buy_fee = {code: dec(row["price_float_after_actual_buy_fee_before_future_sell_fee"]) for code, row in open_rows.items()}
cohort_today = sum((dec(pnl["daily_attribution"]["by_code"][code]) for code in ("600518", "600328")), Decimal(0))
cohort_cumulative = net_000166 + sum(open_after_buy_fee.values(), Decimal(0))
dates = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]
changes = {dates[i]: dec(composite[dates[i]]["comp"]) - dec(composite[dates[i - 1]]["comp"]) for i in range(1, len(dates))}

result = {
    "date": DATE,
    "generated_at": datetime.now().astimezone().isoformat(),
    "composite": {d: composite[d] for d in dates},
    "comp_changes": changes,
    "three_day_change": dec(composite[DATE]["comp"]) - dec(composite["2026-12-21"]["comp"]),
    "today_new_entries": [],
    "today_entry_status": fills_today["summary"]["skip_reason"],
    "decision_file_exists": pnl["prescreen_and_buy_side"]["decision_file_exists"],
    "previous_cohort_today_contribution": {"600518": pnl["daily_attribution"]["by_code"]["600518"], "600328": pnl["daily_attribution"]["by_code"]["600328"], "total": cohort_today},
    "previous_cohort_current_results_one_closed_two_open": {
        "000166_closed_roundtrip_after_fees": net_000166,
        "600518_open_price_float_after_buy_fee_before_future_sell_fee": open_after_buy_fee["600518"],
        "600328_open_price_float_after_buy_fee_before_future_sell_fee": open_after_buy_fee["600328"],
        "mixed_closed_and_open_total_not_a_closed_performance_metric": cohort_cumulative,
    },
    "shadow_interpretation": {
        "new_independent_entry_sample_today": 0,
        "can_claim_new_entries_kept_losing_today": False,
        "can_compare_ice_arm_performance_today": False,
        "ice_arm_issue": "missing_decision",
        "environment_observation": "综合情绪继续下降，但既有仓今日贡献转正；今日零新买源于数据闭锁，不能记作冰点过滤收益或机会成本。",
        "cross_cycle_conclusion_unchanged": "NOT_CONFIRMED_CROSS_CYCLE / CONTINUE_FORWARD_SHADOW / NO_STANDALONE_GATE",
        "production_change_authorized": False,
    },
}
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(convert(result), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
print(json.dumps(convert(result), ensure_ascii=False, indent=2, allow_nan=False))
