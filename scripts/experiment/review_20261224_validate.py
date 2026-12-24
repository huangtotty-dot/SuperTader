"""2026-12-24 正式复盘交付前只读交叉校验。"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "doc/review/dailyReview/2026-12-24/evidence"
REPORT = ROOT / "doc/review/dailyReview/2026-12-24_复盘.md"


def reject_constant(value):
    raise ValueError(f"nonfinite_json_constant:{value}")


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_constant)


pnl = load(BASE / "pnl_attribution.json")
ops = load(BASE / "ops_research_status.json")
sent = load(BASE / "sentiment_followup.json")
report = REPORT.read_text(encoding="utf-8")
account = pnl["account"]
dec = Decimal

assert pnl["date"] == ops["date"] == sent["date"] == "2026-12-24"
assert account["data_status"] == "complete" and account["prev_chain_verified"] is True
assert abs(dec(account["official_equity"]) - dec(account["official_cash"]) - dec(account["official_market_value"])) < dec("0.000001")
assert abs(dec(account["official_day_change"]) - dec("1970.7329385087")) < dec("0.000001")
assert abs(dec(pnl["daily_attribution"]["residual"])) < dec("0.000001")
assert abs(dec(account["cash_residual"])) < dec("0.000001")
assert account["book_equals_account"] is True
assert pnl["roundtrips"][0]["code"] == "002963"
assert abs(dec(pnl["roundtrips"][0]["roundtrip_net_pnl"]) - dec("-304.266992826793195")) < dec("0.000001")
assert abs(dec(account["open_float_before_buy_and_future_sell_fees"]) - dec("-5276.00234317779605")) < dec("0.000001")
assert abs(dec(account["alpha"]) - (dec(account["official_account_return"]) - dec(account["benchmark_return"]))) < dec("1e-15")
assert abs(dec(account["official_account_return"]) * 100 - dec("0.6133135613141327")) < dec("1e-12")
assert abs(dec(account["benchmark_return"]) * 100 - dec("0.0012724427082666523")) < dec("1e-12")
assert abs(dec(account["alpha"]) * 100 - dec("0.6120411186058661")) < dec("1e-12")

weights = {row["code"]: dec(row["market_value"]) / dec(account["official_equity"]) * 100 for row in pnl["open_positions"]}
assert round(weights["600328"], 2) == dec("30.31")
assert round(weights["600518"], 2) == dec("29.89")

buy = pnl["prescreen_and_buy_side"]
assert buy["raw_candidates"] == 765 and buy["board_gate_blocked_count"] == 504
assert buy["gate_requested_count"] == 261 and buy["gate_valid_count"] == 260
assert buy["gate_final_missing"] == ["600807"] and buy["gate_attempts"] == 3
assert buy["gate_disposition"] == "block" and buy["decision_file_exists"] is False

assert ops["notifications"]["auto_count"] == ops["notifications"]["auto_sent_count"] == 3
assert ops["notifications"]["manual_count"] == ops["notifications"]["manual_sent_count"] == 78
assert ops["notifications"]["real_push_failure_evidence_found"] is False
assert ops["heartbeat"]["rows"] == 4243 and ops["heartbeat"]["outside_lunch_gaps_over_120s"] == []
assert ops["backtrace"]["rows"] == 32
assert len(ops["backtrace"]["explicit_failures"]) == 1
assert ops["backtrace"]["explicit_failures"][0]["status"] == "probe_missing"
assert ops["backtrace"]["event_counts"].get("osc_exit_shadow_refresh", 0) >= 1
assert ops["kill_switch_exists"] is False
assert ops["eod_chain"]["file_exists"] is False
assert ops["market"]["local_sh000300_last_date"] == "2026-12-24"
assert ops["research"]["ic"]["data_status"] == "stale_panel"
assert ops["research"]["ic"]["panel_end"] == "2026-12-22"
assert ops["research"]["v6"]["independent"]["paired_fresh_n"] == 3
assert ops["research"]["v6"]["independent"]["performance_verdict_allowed"] is False

assert sent["three_day_change"] == "-17.3"
assert sent["composite"]["2026-12-23"]["comp"] == 28.9
assert sent["composite"]["2026-12-24"]["comp"] == 22.5
assert sent["today_new_entries"] == [] and sent["today_entry_status"] == "data_incomplete"
assert sent["previous_cohort_today_contribution"]["total"] == "1838.00"
assert sent["shadow_interpretation"]["can_claim_new_entries_kept_losing_today"] is False

ice = load(ROOT / "t_io/validation/osc_sentiment_entry_shadow/records/2026-12-24.json")
assert ice["sentiment"]["comp"]["D-1"] == 28.9
assert ice["status"] == "missing_decision"
# 当前记录是修复后的输入缺失原因；报告中的 outside_comp30 是修复前故障事实。
assert ice["arms"]["gap_cap5"]["reason"] == ice["arms"]["dev3"]["reason"] == "decision_file_missing"

required = [
    "# 2026-12-24 每日完整复盘", "V3.31", "**今天 auto 模拟账户赚 1,970.73 元",
    "**−304.27 元（约 −6.5406%）**", "**−5,276.00 元**", "**+0.6120 个百分点**",
    "**600807 济高发展**", "**总判定：🔴。**", "39.8→33.3→28.9→22.5",
    "**+1,838.00 元**", "outside_comp30", "NOT_CONFIRMED_CROSS_CYCLE",
    "30.31%", "29.89%", "没有推送复盘简报",
    "### 8. 今天发现了哪些有价值的优化点？",
    "**有，而且最有价值的优化是提高数据可用性和防错能力，不是根据今日盈亏新增买卖阈值。**",
    "真实 5 个有效交易日及正式故障演练尚未积累",
    "不能新增独立情绪过滤器、调整阈值或宣称已经改善绩效",
]
for text in required:
    assert text in report, text
for link in (
    "doc/research/2026-12-23_OSC综合情绪连续走弱_浅超跌小缺口_预注册影子方案.md",
    "doc/research/2026-12-23_OSC综合情绪连续走弱_历史周期回顾.md",
):
    assert (ROOT / link).exists(), link

print(json.dumps({
    "status": "PASS", "report": str(REPORT.relative_to(ROOT)), "report_bytes": REPORT.stat().st_size,
    "evidence_files_strict_json": 3, "official_day_change": account["official_day_change"],
    "account_return_pct": str(dec(account["official_account_return"]) * 100),
    "alpha_pp": str(dec(account["alpha"]) * 100),
    "single_position_pct": {k: str(v) for k, v in weights.items()},
    "checks": "account/cash/attribution/trading gate/notifications/heartbeat/research/sentiment/report links",
}, ensure_ascii=False, indent=2))
