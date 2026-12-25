"""2026-12-25 复盘运行链只读审计；不写生产状态，仅输出复盘证据。"""
from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATE = "2026-12-25"
PREV_DATE = "2026-12-24"
OUT = ROOT / "doc/review/dailyReview/2026-12-25/evidence/ops_research_status.json"


def load(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def optional(relative: str):
    fp = ROOT / relative
    if not fp.exists():
        return None
    try:
        return load(relative)
    except Exception as exc:
        return {"_read_error": f"{type(exc).__name__}: {exc}"}


def json_safe(value):
    """研究源中的非有限浮点保留为显式字符串，证据文件本身严格合规。"""
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


def jsonl(relative: str, date_filter: bool = False):
    fp = ROOT / relative
    if not fp.exists():
        return []
    rows = []
    with fp.open("r", encoding="utf-8") as f:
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


def day_row(summary, date=DATE):
    if not isinstance(summary, dict):
        return None
    for row in summary.get("days", []):
        if isinstance(row, dict) and row.get("date") == date:
            return row
    return None


def record_row(summary, date=DATE):
    if not isinstance(summary, dict):
        return None
    for row in summary.get("records", []):
        if isinstance(row, dict) and row.get("date") == date:
            return row
    return None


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
sys_log_fp = ROOT / f"t_io/logs/t_trader_sys_{DATE}.log"
sys_log = sys_log_fp.read_text(encoding="utf-8", errors="replace").splitlines() if sys_log_fp.exists() else []
log_flags = [
    line for line in sys_log
    if any(key in line for key in (
        "EOD 研究数据链失败", "频率限制", "K线预下载子进程失败",
        "spot_em 全部", "spot_em 2次均失败", "概念TOP3计算失败", "死信",
        "skipped_locked", "Traceback", "CRITICAL",
    ))
]

chain_fp = ROOT / f"t_io/validation/eod_research_chain/chain_{DATE}.json"
chain = optional(f"t_io/validation/eod_research_chain/chain_{DATE}.json")
accel = optional("t_io/validation/osc_accel_shadow/summary.json")
accel_today = optional(f"t_io/validation/osc_accel_shadow/marks/{DATE}.json")
accel_record = optional(f"t_io/validation/osc_accel_shadow/records/{DATE}.json")
fund = optional("t_io/validation/osc_fundamental_shadow/summary.json")
fund_today = optional(f"t_io/validation/osc_fundamental_shadow/records/{DATE}.json")
ice = optional("t_io/validation/osc_sentiment_entry_shadow/summary.json")
ice_today = optional(f"t_io/validation/osc_sentiment_entry_shadow/records/{DATE}.json")
gap_entry = optional("t_io/validation/gap_pit1_readiness_20261217/summary.json")
gap_close = optional("t_io/validation/gap_pit1_close_readiness_20261217/summary.json")
v6 = optional("t_io/validation/osc_heat_age_forward_v6/summary.json")
ic = optional("t_io/validation/factor_mining/results/ic_monitor/monitor_status.json")
composite_meta = optional("t_io/index_regime/composite_temp.meta.json")
composite = optional("t_io/index_regime/composite_temp.json") or {}
h_hyp = optional(f"t_io/validation/hypothesis_daily/h_hypothesis_{DATE}.json")
breadth = optional("t_io/cache/breadth_daily.json")
index300 = optional("t_io/cache/daily_kline/index_sh000300.json")
manual_today = optional(f"t_io/state/holdings_daily_{DATE}.json")
manual_prev = optional(f"t_io/state/holdings_daily_{PREV_DATE}.json")
signals = optional("t_io/validation/signal_outcomes.json")
daily_review = optional(f"t_io/validation/daily_review/daily_review_{DATE}.json")
prod_shadow = optional(f"t_io/validation/osc_exit_high/shadow_prod_minus0p5/{DATE}.json")
full_hold_late = optional(f"t_io/validation/osc_full_hold_exit_shadow/late_start/{DATE}.json")
full_hold_summary = optional("t_io/validation/osc_full_hold_exit_shadow/shadow/summary.json")
h6_plan = optional(f"t_io/validation/h6_postpeak_shadow/plans/{DATE}.json")
h6_action = optional(f"t_io/validation/h6_postpeak_shadow/actions/{DATE}.json")

manual_attribution = []
if manual_today and manual_prev:
    prev_rows = {row.get("code"): row for row in manual_prev.get("holdings", []) if row.get("qty", 0) > 0}
    today_rows = {row.get("code"): row for row in manual_today.get("holdings", []) if row.get("qty", 0) > 0}
    for code in sorted(set(prev_rows) | set(today_rows)):
        old, new = prev_rows.get(code), today_rows.get(code)
        old_qty = (old or {}).get("qty", 0)
        new_qty = (new or {}).get("qty", 0)
        old_price = (old or {}).get("price")
        new_price = (new or {}).get("price")
        same_qty = old_qty == new_qty
        manual_attribution.append({
            "code": code, "name": (new or old or {}).get("name"),
            "previous_qty": old_qty, "today_qty": new_qty, "same_qty": same_qty,
            "previous_price": old_price, "today_price": new_price,
            "price_change_times_today_qty": ((new_price - old_price) * new_qty) if same_qty and old_price is not None and new_price is not None else None,
        })

signal_today = []
if signals:
    signal_today = [row for row in signals.get("records", []) if row.get("date") == DATE]

over_3pct = []
if daily_review:
    for code, row in (daily_review.get("sig_stat") or {}).items():
        amplitude = row.get("振幅%")
        if amplitude is not None and amplitude > 3:
            over_3pct.append({
                "code": code, "amplitude_pct": amplitude,
                "buy_signals": row.get("buy_signals"), "sell_signals": row.get("sell_signals"),
            })

recent_comp = {}
for d in ("2026-12-19", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", DATE):
    if d in composite:
        recent_comp[d] = composite[d]

result = {
    "date": DATE,
    "generated_at": datetime.now().astimezone().isoformat(),
    "heartbeat": {
        "rows": len(heartbeat),
        "first": heartbeat[0]["time"] if heartbeat else None,
        "last": heartbeat[-1]["time"] if heartbeat else None,
        "last_positions": heartbeat[-1].get("positions") if heartbeat else None,
        "last_cash": heartbeat[-1].get("cash") if heartbeat else None,
        "last_account_nav_not_official_eod": heartbeat[-1].get("account_nav") if heartbeat else None,
        "top_gaps": gaps_desc[:10], "outside_lunch_gaps_over_120s": outside_lunch_long,
    },
    "notifications": {
        "auto_count": len(auto_push), "auto_sent_count": sum(row.get("sent") is True for row in auto_push),
        "auto_rows": auto_push,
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
        "steps": chain.get("steps") if chain else [],
        "official_equity_exists": (ROOT / f"t_io/metrics/equity_daily_{DATE}.json").exists(),
    },
    "market": {
        "composite_status": composite_meta.get("status") if composite_meta else None,
        "composite_target_status": composite_meta.get("target_status") if composite_meta else None,
        "composite_as_of": composite_meta.get("as_of") if composite_meta else None,
        "composite_target": composite_meta.get("target") if composite_meta else None,
        "composite_rows": recent_comp,
        "h_hypothesis": h_hyp,
        "breadth_today": (breadth.get("series") or {}).get(DATE) if isinstance(breadth, dict) else None,
        "local_sh000300_saved_at": index300.get("saved_at") if index300 else None,
        "local_sh000300_last_date": index300["rows"][-1]["date"] if index300 else None,
    },
    "research": {
        "ic": ic,
        "ic_manual_attempt": {
            "command": "python -m t_io.validation.factor_mining.ic_monitor --date 2026-12-25",
            "status": "failed",
            "panel_loaded_last_date": "2026-12-23",
            "latest_computable_ic_date_reported": "2026-12-15",
            "error_type": "ValueError",
            "error": "zero-size array to reduction operation fmin which has no identity",
            "location": "t_io/validation/factor_mining/ic_layer.py:_group_order -> np.nanmin",
            "interpretation": "今日监控未完成；最后状态文件仍是旧日期，禁止据此调整生产权重",
        },
        "accel": {"today_record": accel_record, "today_marks": accel_today, "summary": accel},
        "fundamental": {"today": fund_today, "summary_record": record_row(fund), "sample": (fund or {}).get("sample"), "issues": (fund or {}).get("issues"), "pending": (fund or {}).get("pending")},
        "sentiment_entry": {"today": ice_today, "summary_record": record_row(ice), "sample": (ice or {}).get("sample"), "arms": (ice or {}).get("arms"), "issues": (ice or {}).get("issues"), "pending": (ice or {}).get("pending")},
        "gap_entry": {"day": day_row(gap_entry), "sample": (gap_entry or {}).get("sample")},
        "gap_close": {"day": day_row(gap_close), "sample": (gap_close or {}).get("sample"), "performance_comparison": (gap_close or {}).get("performance_comparison")},
        "v6": v6,
        "sell_shadow_prod_minus0p5": prod_shadow,
        "full_hold": {"late_start_today": full_hold_late, "natural_summary": full_hold_summary},
        "h6": {"plan": h6_plan, "action": h6_action},
    },
    "manual": {
        "today_summary": (manual_today or {}).get("summary"),
        "previous_summary": (manual_prev or {}).get("summary"),
        "today_effective_holdings": sum(1 for row in (manual_today or {}).get("holdings", []) if row.get("qty", 0) > 0),
        "previous_effective_holdings": sum(1 for row in (manual_prev or {}).get("holdings", []) if row.get("qty", 0) > 0),
        "snapshot_cost_float_change": ((manual_today or {}).get("summary", {}).get("total_pnl", 0) - (manual_prev or {}).get("summary", {}).get("total_pnl", 0)) if manual_today and manual_prev else None,
        "snapshot_change_is_not_official_account_return": True,
        "per_code_snapshot_attribution": manual_attribution,
        "signal_generated_at": (signals or {}).get("generated_at"),
        "signal_verified_samples_t5": (signals or {}).get("signal_verified_samples_t5"),
        "sample_sufficient": (signals or {}).get("sample_sufficient"),
        "signal_summary": ((signals or {}).get("summary") or {}).get("signal"),
        "today_signal_records": len(signal_today),
        "today_verdicts": dict(Counter(row.get("final_verdict") or row.get("verdict") for row in signal_today)),
        "amplitude_over_3pct": over_3pct,
        "daily_review_kpi": (daily_review or {}).get("kpi"),
        "forward_tracker": "no_supported_forward_table_in_checklist",
        "full_scan_and_conversion_funnel": "NA_not_independently_verified",
    },
}

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(json_safe(result), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
print(json.dumps(json_safe({
    "output": str(OUT.relative_to(ROOT)), "heartbeat": result["heartbeat"],
    "notifications": {k: v for k, v in result["notifications"].items() if k != "auto_rows"},
    "backtrace_rows": len(backtrace), "eod_chain": {k: v for k, v in result["eod_chain"].items() if k != "steps"},
    "market": result["market"], "ic_manual_attempt": result["research"]["ic_manual_attempt"],
    "manual": result["manual"],
}), ensure_ascii=False, indent=2, allow_nan=False))
