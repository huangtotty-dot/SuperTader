"""2026-12-25 正式复盘只读交付校验；不写生产状态或复盘证据。"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATE = "2026-12-25"


def load(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def dec(value) -> Decimal:
    return Decimal(str(value))


def close(actual: Decimal, expected: Decimal, tolerance: str = "0.000000001") -> bool:
    return abs(actual - expected) <= Decimal(tolerance)


checks: list[str] = []
official = load(f"t_io/metrics/equity_daily_{DATE}.json")
pnl = load(f"doc/review/dailyReview/{DATE}/evidence/pnl_attribution.json")
chain = load(f"t_io/validation/eod_research_chain/chain_{DATE}.json")
failed = load(
    f"t_io/validation/eod_research_chain/attempts/{DATE}/20261225T151540_98cc3671.json"
)
gap = load("t_io/validation/gap_pit1_close_readiness_20261217/summary.json")
v6 = load("t_io/validation/osc_heat_age_forward_v6/summary.json")
source_bars = load(f"t_io/validation/osc_heat_age_forward_v6/source_bars/{DATE}.json")
report = (ROOT / f"doc/review/dailyReview/{DATE}_复盘.md").read_text(encoding="utf-8")

assert official["data_status"] == "complete"
assert official["prev_chain_verified"] is True
assert close(dec(official["equity"]) - dec(official["prev_equity"]), Decimal("-7182.3658996721"))
assert close(dec(official["cash"]) + dec(official["market_value"]), dec(official["equity"]))
assert pnl["account"]["book_equals_account"] is True
assert close(dec(pnl["daily_attribution"]["sum_by_code"]), Decimal("-7182.3658996721"))
assert close(dec(pnl["daily_attribution"]["residual"]), Decimal(0))
checks.append("官方净值、权益链、账实与五票贡献闭合")

expected_contributions = {
    "600518": "-3276.00",
    "600328": "-200.00",
    "603159": "-2040.90586156845075",
    "603650": "-1605.459999956656247",
    "001255": "-60.000038146972700",
}
for code, expected in expected_contributions.items():
    assert close(dec(pnl["daily_attribution"]["by_code"][code]), Decimal(expected))
assert close(sum((dec(v) for v in expected_contributions.values()), Decimal(0)), Decimal("-7182.3658996721"))
checks.append("五票独立贡献与官方日变化一致")

cash_rebuilt = (
    dec(pnl["account"]["previous_cash"])
    - dec(pnl["account"]["today_buy_notional_exact"])
    - dec(pnl["account"]["today_buy_fees"])
)
assert close(cash_rebuilt, dec(official["cash"]), "0.00000001")
assert close(dec(pnl["account"]["cash_residual"]), Decimal(0))
assert pnl["roundtrips"] == []
assert len(pnl["open_positions"]) == 5
assert close(
    sum((dec(row["price_float_before_buy_and_future_sell_fees"]) for row in pnl["open_positions"]), Decimal(0)),
    dec(pnl["account"]["open_float_before_buy_and_future_sell_fees"]),
)
checks.append("现金桥闭合，完整平仓零样本与开放仓浮动分列")

assert chain["run_id"] == "20261225T151922_d3cdfeae"
assert chain["status"] == "succeeded" and chain["data_status"] == "ready"
assert chain["inputs_stable"] is True
assert chain["data_revision"] == "e3af1a78c677133537b6f123"
assert failed["status"] == "failed" and failed["data_status"] == "failed"
assert failed["error"] == "inputs_changed_during_run"
assert failed["inputs_stable"] is False
assert failed["input_fingerprint"]["sha256"] != failed["final_input_fingerprint"]["sha256"]
checks.append("EOD 首次失败留痕及稳定输入复跑 ready 均通过")

gap_day = next(row for row in gap["days"] if row.get("date") == DATE)
assert gap_day["selected_entries"] == 6 and gap_day["filled_entries"] == 6
assert gap_day["closed_round_trips_constructed"] == 0
assert gap_day["open_censored_trades"] == 6 and gap_day["not_run_trades"] == 0
assert gap["sample"]["daily_equity_complete_rows"] == 2
assert gap["sample"]["daily_equity_not_run_rows"] == 0
checks.append("GAP 两臂开放删失与日权益行状态通过")

assert v6["coverage"]["missing_1000_or_1005"] == 0
assert v6["source_bars"]["production_cache_modified"] is False
assert source_bars["production_cache_modified"] is False
for code in ("600328", "600518"):
    audit = source_bars["audit"][code]
    assert audit["rows"] == 48 and audit["complete_day"] is True
    assert len(source_bars["rows_by_code"][code]) == 48
checks.append("V6 独立研究补棒完整且生产缓存未修改")

current_dir = ROOT / "t_io/data_control/parallel/current/eod.research"
qualified: list[str] = []
invalid: list[str] = []
for pointer_path in sorted(current_dir.glob("*.json")):
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    comparison_path = (ROOT / pointer["path"]).resolve()
    comparison_path.relative_to(ROOT)
    comparison = json.loads(comparison_path.read_text(encoding="utf-8"))
    if comparison.get("qualified") is True:
        qualified.append(pointer_path.stem)
    else:
        invalid.append(pointer_path.stem)
assert qualified == ["2026-12-24", "2026-12-25"]
assert invalid == []
current_pointer = json.loads((current_dir / f"{DATE}.json").read_text(encoding="utf-8"))
current = json.loads((ROOT / current_pointer["path"]).read_text(encoding="utf-8"))
assert current["disposition"] == "qualified" and current["qualified"] is True
assert current["matches"] == {"gate": True, "input_hash": True, "metrics": True, "signals": True}
parallel_ready = len(qualified) >= 5 and not invalid
assert parallel_ready is False
checks.append("新旧 EOD 今日四维一致，合格日严格为 2/5")

for heading in [f"### A-{i}" for i in range(9)]:
    assert heading in report, heading
for heading in [f"### B-{i}" for i in range(1, 6)] + [f"### C-{i}" for i in range(1, 5)]:
    assert heading in report, heading
for i in range(1, 13):
    assert f"### 10.{i} " in report, f"10.{i}"
for text in (
    "🟡 黄色", "−7,182.37", "−1.5431", "1,092.88", "99.65%",
    "0 笔，无样本", "−12,427.00", "−12,500.35", "2／5",
    "zero-size array to reduction operation fmin which has no identity",
    "不是正式影子 D0 结算", "不能证明该股票自身数据已经恢复",
):
    assert text in report, text
assert "开放仓浮动未包装成已实现收益" in report
assert "总判定：🔴" not in report
checks.append("报告章节、关键金额、黄色判定及研究边界完整")

print(json.dumps({
    "status": "passed",
    "date": DATE,
    "checks": checks,
    "official_day_change": pnl["account"]["official_day_change"],
    "eod": [chain["status"], chain["data_status"]],
    "parallel_qualified_days": qualified,
    "parallel_ready": parallel_ready,
    "report": str((ROOT / f"doc/review/dailyReview/{DATE}_复盘.md").relative_to(ROOT)),
}, ensure_ascii=False, indent=2, allow_nan=False))
