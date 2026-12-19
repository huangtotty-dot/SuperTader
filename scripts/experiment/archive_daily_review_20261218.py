"""归档 2026-12-18 复盘证据；只复制，不修改来源。"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "doc/review/dailyReview/2026-12-18/evidence"
DATE = "2026-12-18"

FILES = {
    "t_io/state/weak_strong_book/positions.json": "positions_current_6_missing_002963.json",
    "t_io/state/weak_strong_book/fills_2026-12-18.json": "2026-12-18_fills.json",
    "t_io/state/weak_strong_book/exec_report_2026-12-18.json": "2026-12-18_exec_report.json",
    "t_io/state/weak_strong_book/sells_morning_2026-12-18.json": "2026-12-18_sells_morning.json",
    "t_io/state/weak_strong_book/sells_close_2026-12-18.json": "2026-12-18_sells_close.json",
    "t_io/state/weak_strong_book/prescreen_2026-12-18.json": "2026-12-18_prescreen.json",
    "t_io/state/weak_strong_book/decision_2026-12-18.json": "2026-12-18_decision.json",
    "t_io/state/weak_strong_book/preplace_probe_2026-12-18.json": "2026-12-18_preplace_probe.json",
    "t_io/state/weak_strong_book/day_state_2026-12-18.json": "2026-12-18_day_state.json",
    "t_io/state/weak_strong_book/decision_regime_2026-12-18.jsonl": "2026-12-18_decision_regime.jsonl",
    "t_io/traces/decision_trace_2026-12-18.jsonl": "2026-12-18_decision_trace.jsonl",
    "t_io/metrics/equity_daily_2026-12-18.json": "2026-12-18_equity_daily.json",
    "t_io/validation/eod_research_chain/chain_2026-12-18.json": "2026-12-18_eod_chain.json",
    "t_io/validation/hypothesis_daily/h_hypothesis_2026-12-18.json": "2026-12-18_h_hypothesis.json",
    "t_io/validation/hypothesis_daily/h_hypothesis_2026-12-18.log": "2026-12-18_h_hypothesis.log",
    "t_io/index_regime/breadth_2026-12-18.json": "2026-12-18_breadth.json",
    "t_io/index_regime/composite_temp.meta.json": "composite_temp.meta.json",
    "t_io/validation/osc_exit_high/shadow/2026-12-18.json": "2026-12-18_osc_exit_shadow.json",
    "t_io/validation/osc_exit_high/shadow/shadow_summary.json": "osc_exit_shadow_summary.json",
    "t_io/validation/osc_full_hold_exit_shadow/late_start/2026-12-18.json": "2026-12-18_full_hold_late_start.json",
    "t_io/validation/osc_full_hold_exit_shadow/shadow/summary.json": "full_hold_shadow_summary.json",
    "t_io/validation/osc_heat_age_forward_v6/summary.json": "v6_forward_summary.json",
    "t_io/validation/osc_heat_age_forward_v6/config.json": "v6_forward_config.json",
    "t_io/validation/osc_heat_age_forward_v6/source_bars/2026-12-18.json": "2026-12-18_v6_source_bars.json",
    "t_io/validation/osc_accel_shadow/summary.json": "osc_accel_shadow_summary.json",
    "t_io/validation/factor_mining/results/ic_monitor/monitor_status.json": "ic_monitor_status.json",
    "t_io/validation/daily_review/daily_review_2026-12-18.json": "2026-12-18_legacy_daily_review.json",
    "t_io/validation/daily_review/kpi_2026-12-18.json": "2026-12-18_kpi.json",
    "t_io/validation/signal_outcomes_summary.md": "signal_outcomes_summary.md",
    "t_io/state/holdings_daily_2026-12-18.json": "2026-12-18_manual_holdings_eod.json",
    "t_io/state/freshness_patrol_2026-12-18.json": "2026-12-18_freshness_patrol.json",
    "t_io/bridge/events_20261218.jsonl": "2026-12-18_auto_events.jsonl",
    "t_io/bridge/pushes_20261218.jsonl": "2026-12-18_auto_pushes.jsonl",
    "t_io/validation/gap_pit1_readiness_20261217/summary.json": "gap_pit1_entry_summary.json",
    "t_io/validation/gap_pit1_readiness_20261217/days.csv": "gap_pit1_entry_days.csv",
    "t_io/validation/gap_pit1_readiness_20261217/decision.md": "gap_pit1_entry_decision.md",
    "t_io/validation/gap_pit1_close_readiness_20261217/summary.json": "gap_pit1_close_summary.json",
    "t_io/validation/gap_pit1_close_readiness_20261217/days.csv": "gap_pit1_close_days.csv",
    "t_io/validation/gap_pit1_close_readiness_20261217/trades.csv": "gap_pit1_close_trades.csv",
    "t_io/validation/gap_pit1_close_readiness_20261217/daily_equity.csv": "gap_pit1_close_daily_equity.csv",
    "t_io/validation/gap_pit1_close_readiness_20261217/decision.md": "gap_pit1_close_decision.md",
    "t_io/validation/osc_orf_1_phase_a_fixed_kimi/acceptance_summary.json": "orf_phase_a_acceptance_summary.json",
    "t_io/logs/daily_review_2026-12-18.log": "2026-12-18_legacy_daily_review.log",
    "t_io/logs/sentiment_eod_2026-12-18.log": "2026-12-18_sentiment_eod.log",
    "t_io/logs/chart_prefetch_2026-12-18.log": "2026-12-18_chart_prefetch.log",
}

JSONL_FILTERS = {
    "t_io/logs/auto_backtrace.jsonl": "2026-12-18_auto_backtrace.jsonl",
    "t_io/logs/t_trader_sys_2026-12-18.log": "2026-12-18_system_log_day_lines.log",
    "t_io/state/weak_strong_book/fill_backfill_journal.jsonl": "2026-12-18_fill_backfill_journal.jsonl",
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

    heartbeat = ROOT / "t_io/bridge/heartbeat_2026-12-18.jsonl"
    if heartbeat.is_file():
        lines = [line for line in heartbeat.read_text(encoding="utf-8").splitlines() if line.strip()]
        target = OUT / "2026-12-18_auto_heartbeat_tail.json"
        target.write_text(lines[-1] + "\n", encoding="utf-8")
        copied.append({"source": str(heartbeat.relative_to(ROOT)) + " [last line]", "target": target.name, "sha256": sha256(target)})
    else:
        missing.append("t_io/bridge/heartbeat_2026-12-18.jsonl")

    for source_name, target_name in JSONL_FILTERS.items():
        source = ROOT / source_name
        if not source.is_file():
            missing.append(source_name)
            continue
        lines = [line for line in source.read_text(encoding="utf-8", errors="replace").splitlines() if DATE in line or DATE.replace("-", "") in line]
        target = OUT / target_name
        target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        copied.append({"source": source_name + " [date-filtered]", "target": target_name, "lines": len(lines), "sha256": sha256(target)})

    hunter = ROOT / "stock_hunter/history/daily_summary.json"
    if hunter.is_file():
        payload = json.loads(hunter.read_text(encoding="utf-8-sig"))
        target = OUT / "2026-12-18_hunter_daily_summary.json"
        target.write_text(json.dumps(payload.get("20261218"), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        copied.append({"source": "stock_hunter/history/daily_summary.json [20261218 only]", "target": target.name, "sha256": sha256(target)})
    else:
        missing.append("stock_hunter/history/daily_summary.json")

    manifest = {
        "date": DATE,
        "mode": "copy_only_sources_unchanged",
        "review_version": "red_unmanaged_002963_official_prev_baseline_invalid_gap_parser_defect",
        "copied": copied,
        "missing": missing,
        "notes": [
            "盈亏归因 JSON 由 daily_review_pnl_20261218.py 独立生成，不在复制清单内。",
            "auto_backtrace、系统日志与 fill_backfill_journal 只保留当日行；心跳只保留末行；猎手只保留20261218记录。",
            "当前 positions 为6只且缺002963；账户为7只。002963实际300股，今日早盘与14:50卖侧清单均未覆盖。",
            "今日现金、7仓市值与会计桥接已闭合，残差约2.77e-11元；修正研究日损益为−2264.249354877886元。",
            "equity_daily的当日现金与市值正确，但prev_equity=298033.60061955976沿用昨日错误基线；原始account_ret与alpha无效。",
            "300310实际VWAP仅比执行上限高约1.7166e-7元，触发fill_above_execution_limit并使候补回退停在budget_bound_breach。",
            "15:12今日行修复成功：5397总行、ok38、patched5352、fetch_err0；K线预下载子进程rc=3、skipped=locked，15:27重试仍daily_full requested=5410、got=0、failed=15。", 
            "GAP入场schema 2通过；闭合审计因datetime.fromisoformat不能解析saved_at末尾today_bar_repair/eod_verified而误报。四只样本仅在内存截为19位时间后均EOD complete，未改缓存。",
            "截至归档仍未闭合任何GAP往返；最早D+1为2026-12-21，不得宣称首笔闭合或完整权益。",
            "manual holdings为15:00:25且eod=true；现金来自accounts_config，不用于账户对账。旧KPI缺holdings_2026-12-18.json，K2/K3为输入缺口失真。",
            "EOD chain、sentiment_eod与freshness patrol若未自然落盘则保留在missing，不人工补造。",
        ],
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"copied": len(copied), "missing": missing, "out": str(OUT)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
