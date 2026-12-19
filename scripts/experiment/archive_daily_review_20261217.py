"""归档 2026-12-17 复盘证据；只复制，不修改来源。"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "doc/review/dailyReview/2026-12-17/evidence"
DATE = "2026-12-17"

FILES = {
    "t_io/state/weak_strong_book/positions.json": "positions_current_8_missing_002963.json",
    "t_io/state/weak_strong_book/fills_2026-12-17.json": "2026-12-17_fills.json",
    "t_io/state/weak_strong_book/exec_report_2026-12-17.json": "2026-12-17_exec_report.json",
    "t_io/state/weak_strong_book/sells_morning_2026-12-17.json": "2026-12-17_sells_morning.json",
    "t_io/state/weak_strong_book/sells_close_2026-12-17.json": "2026-12-17_sells_close.json",
    "t_io/state/weak_strong_book/prescreen_2026-12-17.json": "2026-12-17_prescreen.json",
    "t_io/state/weak_strong_book/decision_2026-12-17.json": "2026-12-17_decision.json",
    "t_io/state/weak_strong_book/preplace_probe_2026-12-17.json": "2026-12-17_preplace_probe.json",
    "t_io/state/weak_strong_book/day_state_2026-12-17.json": "2026-12-17_day_state.json",
    "t_io/state/weak_strong_book/decision_regime_2026-12-17.jsonl": "2026-12-17_decision_regime.jsonl",
    "t_io/traces/decision_trace_2026-12-17.jsonl": "2026-12-17_decision_trace.jsonl",
    "t_io/metrics/equity_daily_2026-12-17.json": "2026-12-17_equity_daily.json",
    "t_io/validation/eod_research_chain/chain_2026-12-17.json": "2026-12-17_eod_chain.json",
    "t_io/validation/hypothesis_daily/h_hypothesis_2026-12-17.json": "2026-12-17_h_hypothesis.json",
    "t_io/validation/hypothesis_daily/h_hypothesis_2026-12-17.log": "2026-12-17_h_hypothesis.log",
    "t_io/index_regime/breadth_2026-12-17.json": "2026-12-17_breadth.json",
    "t_io/index_regime/composite_temp.meta.json": "composite_temp.meta.json",
    "t_io/validation/osc_exit_high/shadow/2026-12-17.json": "2026-12-17_osc_exit_shadow.json",
    "t_io/validation/osc_exit_high/shadow/shadow_summary.json": "osc_exit_shadow_summary.json",
    "t_io/validation/osc_full_hold_exit_shadow/late_start/2026-12-17.json": "2026-12-17_full_hold_late_start.json",
    "t_io/validation/osc_full_hold_exit_shadow/shadow/summary.json": "full_hold_shadow_summary.json",
    "t_io/validation/osc_heat_age_forward_v6/summary.json": "v6_forward_summary.json",
    "t_io/validation/osc_heat_age_forward_v6/config.json": "v6_forward_config.json",
    "t_io/validation/osc_accel_shadow/summary.json": "osc_accel_shadow_summary.json",
    "t_io/validation/factor_mining/results/ic_monitor/monitor_status.json": "ic_monitor_status.json",
    "t_io/validation/daily_review/daily_review_2026-12-17.json": "2026-12-17_legacy_daily_review.json",
    "t_io/validation/daily_review/kpi_2026-12-17.json": "2026-12-17_kpi.json",
    "t_io/validation/signal_outcomes_summary.md": "signal_outcomes_summary.md",
    "t_io/state/holdings_daily_2026-12-17.json": "2026-12-17_manual_holdings_eod.json",
    "t_io/state/freshness_patrol_2026-12-17.json": "2026-12-17_freshness_patrol.json",
    "t_io/bridge/events_20261217.jsonl": "2026-12-17_auto_events.jsonl",
    "t_io/bridge/pushes_20261217.jsonl": "2026-12-17_auto_pushes.jsonl",
}

JSONL_FILTERS = {
    "t_io/logs/auto_backtrace.jsonl": "2026-12-17_auto_backtrace.jsonl",
    "t_io/logs/t_trader_sys_2026-12-17.log": "2026-12-17_system_log_day_lines.log",
    "t_io/state/weak_strong_book/fill_backfill_journal.jsonl": "2026-12-17_fill_backfill_journal.jsonl",
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    copied, missing = [], []
    for source_name, target_name in FILES.items():
        source = ROOT / source_name
        if not source.is_file():
            missing.append(source_name)
            continue
        target = OUT / target_name
        shutil.copy2(source, target)
        copied.append({"source": source_name, "target": target_name, "sha256": sha256(target)})

    heartbeat = ROOT / "t_io/bridge/heartbeat_2026-12-17.jsonl"
    if heartbeat.is_file():
        lines = [line for line in heartbeat.read_text(encoding="utf-8").splitlines() if line.strip()]
        target = OUT / "2026-12-17_auto_heartbeat_tail.json"
        target.write_text(lines[-1] + "\n", encoding="utf-8")
        copied.append({"source": str(heartbeat.relative_to(ROOT)) + " [last line]", "target": target.name, "sha256": sha256(target)})
    else:
        missing.append("t_io/bridge/heartbeat_2026-12-17.jsonl")

    for source_name, target_name in JSONL_FILTERS.items():
        source = ROOT / source_name
        if not source.is_file():
            missing.append(source_name)
            continue
        lines = [line for line in source.read_text(encoding="utf-8", errors="replace").splitlines() if DATE in line or DATE.replace("-", "") in line]
        target = OUT / target_name
        target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        copied.append({"source": source_name + " [date-filtered]", "target": target_name, "lines": len(lines), "sha256": sha256(target)})

    manifest = {
        "date": DATE,
        "mode": "copy_only_sources_unchanged",
        "review_version": "post_close_reconciliation_failed_regime_na_freshness_pending",
        "copied": copied,
        "missing": missing,
        "notes": [
            "盈亏归因 JSON 由 daily_review_pnl_20261217.py 独立生成，不在复制清单内。",
            "auto_backtrace、系统日志与 fill_backfill_journal 只保留当日行；心跳只保留末行。",
            "当前 positions 为8只且缺002963；sells_close.book_open与账户心跳均为9只，002963实际300股。",
            "equity_daily已自然落盘，但沿用14:58到期前现金；官方日变动与逐票归因残差−32531.807元，对账失败。",
            "14:58心跳现金为002963于15:00 expired之前的快照，不作为最终EOD现金。",
            "manual holdings 为15:00:19且eod=true；现金来自accounts_config，不用于最终账户对账。",
            "EOD chain与hypothesis已自然落盘；regime连续第4日NA（TypeError），freshness patrol缺失保持missing。",
        ],
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"copied": len(copied), "missing": missing, "out": str(OUT)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
