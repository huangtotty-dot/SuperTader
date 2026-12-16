"""归档 2026-12-16 复盘证据；只复制，不修改来源。"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "doc/review/dailyReview/2026-12-16/evidence"
DATE = "2026-12-16"

FILES = {
    "t_io/state/weak_strong_book/positions.json": "positions.json",
    "t_io/state/weak_strong_book/fills_2026-12-16.json": "2026-12-16_fills.json",
    "t_io/state/weak_strong_book/exec_report_2026-12-16.json": "2026-12-16_exec_report.json",
    "t_io/state/weak_strong_book/sells_morning_2026-12-16.json": "2026-12-16_sells_morning.json",
    "t_io/state/weak_strong_book/sells_close_2026-12-16.json": "2026-12-16_sells_close.json",
    "t_io/state/weak_strong_book/prescreen_2026-12-16.json": "2026-12-16_prescreen.json",
    "t_io/state/weak_strong_book/preplace_probe_2026-12-16.json": "2026-12-16_preplace_probe.json",
    "t_io/state/weak_strong_book/day_state_2026-12-16.json": "2026-12-16_day_state.json",
    "t_io/state/weak_strong_book/decision_regime_2026-12-16.jsonl": "2026-12-16_decision_regime.jsonl",
    "t_io/metrics/equity_daily_2026-12-16.json": "2026-12-16_equity_daily.json",
    "t_io/validation/eod_research_chain/chain_2026-12-16.json": "2026-12-16_eod_chain.json",
    "t_io/validation/hypothesis_daily/h_hypothesis_2026-12-16.json": "2026-12-16_h_hypothesis.json",
    "t_io/validation/hypothesis_daily/h_hypothesis_2026-12-16.log": "2026-12-16_h_hypothesis.log",
    "t_io/index_regime/breadth_2026-12-16.json": "2026-12-16_breadth.json",
    "t_io/index_regime/composite_temp.meta.json": "composite_temp.meta.json",
    "t_io/validation/osc_exit_high/shadow/2026-12-16.json": "2026-12-16_osc_exit_shadow.json",
    "t_io/validation/osc_exit_high/shadow/shadow_summary.json": "osc_exit_shadow_summary.json",
    "t_io/validation/osc_full_hold_exit_shadow/late_start/2026-12-16.json": "2026-12-16_full_hold_late_start.json",
    "t_io/validation/osc_full_hold_exit_shadow/shadow/summary.json": "full_hold_shadow_summary.json",
    "t_io/validation/osc_profit_protection_replay_20261216/summary.json": "candidate37_replay_summary.json",
    "t_io/validation/osc_profit_protection_20261216/summary.json": "candidate37_initial_summary.json",
    "t_io/validation/osc_heat_age_forward_v6/summary.json": "v6_forward_summary.json",
    "t_io/validation/osc_heat_age_forward_v6/config.json": "v6_forward_config.json",
    "t_io/validation/osc_accel_shadow/summary.json": "osc_accel_shadow_summary.json",
    "t_io/validation/factor_mining/results/ic_monitor/monitor_status.json": "ic_monitor_status.json",
    "t_io/validation/daily_review/daily_review_2026-12-16.json": "2026-12-16_legacy_daily_review.json",
    "t_io/validation/daily_review/kpi_2026-12-16.json": "2026-12-16_kpi.json",
    "t_io/validation/signal_outcomes_summary.md": "signal_outcomes_summary.md",
    "t_io/state/holdings_daily_2026-12-16.json": "2026-12-16_manual_holdings_1439.json",
    "t_io/state/freshness_patrol_2026-12-16.json": "2026-12-16_freshness_patrol.json",
    "t_io/bridge/events_20261216.jsonl": "2026-12-16_auto_events.jsonl",
    "t_io/bridge/pushes_20261216.jsonl": "2026-12-16_auto_pushes.jsonl",
}

JSONL_FILTERS = {
    "t_io/logs/auto_backtrace.jsonl": "2026-12-16_auto_backtrace.jsonl",
    "t_io/logs/t_trader_sys_2026-12-16.log": "2026-12-16_system_log_day_lines.log",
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

    heartbeat = ROOT / "t_io/bridge/heartbeat_2026-12-16.jsonl"
    if heartbeat.is_file():
        lines = [line for line in heartbeat.read_text(encoding="utf-8").splitlines() if line.strip()]
        target = OUT / "2026-12-16_auto_heartbeat_tail.json"
        target.write_text(lines[-1] + "\n", encoding="utf-8")
        copied.append({"source": str(heartbeat.relative_to(ROOT)) + " [last line]", "target": target.name, "sha256": sha256(target)})
    else:
        missing.append("t_io/bridge/heartbeat_2026-12-16.jsonl")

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
        "copied": copied,
        "missing": missing,
        "notes": [
            "盈亏归因 JSON 由 daily_review_pnl_20261216.py 独立生成，不在复制清单内。",
            "auto_backtrace 与系统日志只保留当日行；心跳只保留末行。",
            "manual holdings 为14:39非EOD快照。",
        ],
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"copied": len(copied), "missing": missing, "out": str(OUT)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
