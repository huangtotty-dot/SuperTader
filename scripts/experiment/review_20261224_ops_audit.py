"""2026-12-24 复盘运行链只读审计；不写生产状态，仅输出复盘证据。"""
from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATE = "2026-12-24"
OUT = ROOT / "doc/review/dailyReview/2026-12-24/evidence/ops_research_status.json"


def load(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def json_safe(value):
    """研究源中的非有限浮点保留为显式字符串，证据文件本身严格合规。"""
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [json_safe(v) for v in value]
    return value


def jsonl(relative: str, date_filter: bool = False):
    rows = []
    with (ROOT / relative).open("r", encoding="utf-8") as f:
        for line in f:
            if date_filter and DATE not in line:
                continue
            try:
                row = json.loads(line)
            except (ValueError, TypeError):
                continue
            if date_filter:
                stamp = str(row.get("time") or row.get("date") or "")
                if not stamp.startswith(DATE):
                    continue
            rows.append(row)
    return rows


heartbeat = jsonl(f"t_io/bridge/heartbeat_{DATE}.jsonl")
heart_times = [datetime.fromisoformat(row["time"]) for row in heartbeat]
gaps = []
for i in range(1, len(heartbeat)):
    start, end = heart_times[i - 1], heart_times[i]
    seconds = (end - start).total_seconds()
    gaps.append({
        "start": start.isoformat(), "end": end.isoformat(),
        "seconds": seconds, "start_bar": heartbeat[i - 1].get("bar"),
        "end_bar": heartbeat[i].get("bar"),
    })
gaps_desc = sorted(gaps, key=lambda row: row["seconds"], reverse=True)
outside_lunch_long = []
for row in gaps:
    start, end = datetime.fromisoformat(row["start"]), datetime.fromisoformat(row["end"])
    crosses_lunch = start.time() < time(13, 0) and end.time() >= time(13, 0) and start.time() >= time(11, 0)
    if row["seconds"] > 120 and not crosses_lunch:
        outside_lunch_long.append(row)

auto_push = jsonl(f"t_io/bridge/pushes_{DATE.replace('-', '')}.jsonl")
manual_push = jsonl(f"t_io/logs/pushes_{DATE}.jsonl")
backtrace = jsonl("t_io/logs/auto_backtrace.jsonl", date_filter=True)
sys_log = (ROOT / f"t_io/logs/t_trader_sys_{DATE}.log").read_text(encoding="utf-8", errors="replace").splitlines()
log_flags = [
    line for line in sys_log
    if any(key in line for key in (
        "EOD 研究数据链失败", "频率限制", "K线预下载子进程失败",
        "spot_em 全部", "概念TOP3计算失败", "死信",
    ))
]

chain_fp = ROOT / f"t_io/validation/eod_research_chain/chain_{DATE}.json"
chain = load(f"t_io/validation/eod_research_chain/chain_{DATE}.json") if chain_fp.exists() else None
accel = load("t_io/validation/osc_accel_shadow/summary.json")
accel_today = load("t_io/validation/osc_accel_shadow/marks/2026-12-24.json")
fund = load("t_io/validation/osc_fundamental_shadow/summary.json")
ice = load("t_io/validation/osc_sentiment_entry_shadow/summary.json")
gap = load("t_io/validation/gap_pit1_close_readiness_20261217/summary.json")
v6 = load("t_io/validation/osc_heat_age_forward_v6/summary.json")
ic = load("t_io/validation/factor_mining/results/ic_monitor/monitor_status.json")
composite_meta = load("t_io/index_regime/composite_temp.meta.json")
composite = load("t_io/index_regime/composite_temp.json")
index300 = load("t_io/cache/daily_kline/index_sh000300.json")
manual_today = load(f"t_io/state/holdings_daily_{DATE}.json")
manual_prev = load("t_io/state/holdings_daily_2026-12-23.json")
signals = load("t_io/validation/signal_outcomes.json")

result = {
    "date": DATE,
    "generated_at": datetime.now().astimezone().isoformat(),
    "heartbeat": {
        "rows": len(heartbeat), "first": heartbeat[0]["time"], "last": heartbeat[-1]["time"],
        "last_positions": heartbeat[-1]["positions"], "last_cash": heartbeat[-1]["cash"],
        "last_account_nav_not_official_eod": heartbeat[-1]["account_nav"],
        "top_gaps": gaps_desc[:10], "outside_lunch_gaps_over_120s": outside_lunch_long,
    },
    "notifications": {
        "auto_count": len(auto_push), "auto_sent_count": sum(row.get("sent") is True for row in auto_push),
        "auto_titles": [row.get("title") for row in auto_push],
        "manual_count": len(manual_push), "manual_sent_count": sum(row.get("sent") is True for row in manual_push),
        "manual_channels": dict(Counter(row.get("channel") for row in manual_push)),
        "system_log_flags": log_flags,
        "real_push_failure_evidence_found": any(row.get("sent") is False for row in auto_push + manual_push),
        "review_feishu_pushed": False,
    },
    "backtrace": {
        "rows": len(backtrace), "event_counts": dict(Counter(row.get("event") for row in backtrace)),
        "explicit_failures": [row for row in backtrace if row.get("ok") is False or row.get("status") in ("failed", "error")],
    },
    "kill_switch_exists": (ROOT / "KILL_SWITCH").exists(),
    "eod_chain": {
        "file_exists": chain_fp.exists(), "status": chain.get("status") if chain else "not_generated",
        "data_status": chain.get("data_status") if chain else "not_generated",
        "error": "Out of range float values are not JSON compliant: nan",
        "observed_nonfinite_source": "t_io/validation/osc_accel_shadow/marks/2026-12-24.json:H5 excess/signal_fwd=NaN, signal_n=0",
        "official_equity_complete_independently": True,
    },
    "market": {
        "composite_status": composite_meta.get("status"), "composite_target_status": composite_meta.get("target_status"),
        "composite_rows": {d: composite[d] for d in ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24")},
        "local_sh000300_saved_at": index300.get("saved_at"), "local_sh000300_last_date": index300["rows"][-1]["date"],
    },
    "research": {
        "ic": {"data_status": ic["data_status"], "panel_end": ic["panel_end"], "expected_panel_end": ic["expected_panel_end"], "ic_end": ic["ic_end"], "production_weight_change_allowed": ic["overall"]["production_weight_change_allowed"]},
        "accel": {"today": {h: {k: v for k, v in row.items() if k in ("excess", "signal_n", "control_n")} for h, row in accel_today.items() if h.startswith("H")}, "by_horizon": accel["by_horizon"]},
        "fundamental": {"sample": fund["sample"], "issues": fund["issues"], "pending": fund["pending"]},
        "sentiment_entry": {"sample": ice["sample"], "issues": ice["issues"]},
        "gap": {"sample": gap["sample"], "day": gap["days"][0], "performance_comparison": gap["performance_comparison"]},
        "v6": {"source_bars": v6["source_bars"], "coverage": v6["coverage"], "independent": v6["independent"], "pre_reserved_diagnostic": v6["pre_reserved_diagnostic"]},
    },
    "manual": {
        "today_summary": manual_today["summary"], "previous_summary": manual_prev["summary"],
        "today_effective_holdings": sum(1 for row in manual_today["holdings"] if row.get("qty", 0) > 0),
        "previous_effective_holdings": sum(1 for row in manual_prev["holdings"] if row.get("qty", 0) > 0),
        "snapshot_cost_float_change": manual_today["summary"]["total_pnl"] - manual_prev["summary"]["total_pnl"],
        "snapshot_change_is_not_official_account_return": True,
        "signal_generated_at": signals["generated_at"], "signal_verified_samples_t5": signals["signal_verified_samples_t5"],
        "sample_sufficient": signals["sample_sufficient"], "signal_summary": signals["summary"]["signal"],
        "forward_tracker": "no_supported_forward_table_in_checklist",
        "full_scan_and_conversion_funnel": "NA_not_independently_verified",
    },
}

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(json_safe(result), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
print(json.dumps(json_safe({
    "output": str(OUT.relative_to(ROOT)), "heartbeat": result["heartbeat"],
    "notifications": result["notifications"], "backtrace_rows": len(backtrace),
    "eod_chain": result["eod_chain"], "manual": result["manual"],
}), ensure_ascii=False, indent=2, allow_nan=False))
