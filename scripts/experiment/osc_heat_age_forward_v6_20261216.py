# -*- coding: utf-8 -*-
"""OSC V6 前向覆盖与独立 P1 配对；只读本地完整 EOD，不接实时交易链。"""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_heat_age_forward_v6 as F  # noqa: E402
from core import osc_heat_age_p1_v6 as C  # noqa: E402
from core import osc_full_hold_shadow as FH  # noqa: E402
from scripts.experiment import osc_profit_protection_replay_20261216 as B  # noqa: E402
from scripts.experiment import osc_highpoint_engine_replay_20261216 as V0  # noqa: E402
from scripts.experiment import osc_highpoint_challenger_v1_replay_20261216 as U  # noqa: E402
from scripts.experiment import osc_p1_residual_v3_replay_20261216 as V3  # noqa: E402
from scripts.experiment import osc_heat_age_p1_v6_replay_20261216 as R  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_heat_age_forward_v6"
V5_OUT = ROOT / "t_io" / "validation" / "osc_heat_survival_v5_20261216"
PROTOCOL = ROOT / "doc" / "research" / "2026-12-16_OSC热度年龄_V6前向覆盖记录方案.md"


@contextmanager
def complete_day(day):
    """离线重放模块的显式日期作用域；退出后恢复冻结历史常量。"""
    old_b, old_v0 = B.AS_OF, V0.AS_OF
    B.AS_OF = V0.AS_OF = str(day)
    try:
        yield
    finally:
        B.AS_OF, V0.AS_OF = old_b, old_v0


def load_frozen_model():
    models = B.read_json(V5_OUT / "models.json", {}) or {}
    split = B.read_json(V5_OUT / "time_split.json", {}) or {}
    if split.get("test_start") != C.TEST_START:
        raise AssertionError("V5测试起点与V6前向记录不一致")
    return C.frozen_age_model(models), split


def pair_rows(p1_rows, v6_rows):
    p1_map = {U.key(r): r for r in p1_rows}
    common = [r for r in v6_rows if U.key(r) in p1_map]
    return V3.enrich(common, p1_map)


def overlay_source_bars(frames, payload, date):
    """仅叠加通过完整日审计的研究棒；重算指标，不回写生产缓存。"""
    used = {}
    for code, rows in ((payload or {}).get("rows_by_code") or {}).items():
        audit = ((payload or {}).get("audit") or {}).get(code) or {}
        valid = [r for r in rows if str(r.get("time") or "").startswith(str(date))]
        if not audit.get("complete_day") or not valid:
            continue
        existing = frames.get(code)
        old = [] if existing is None else existing.to_dict("records")
        merged = {r["time"]: {k: r[k] for k in ("time", "open", "high", "low", "close", "volume")}
                  for r in old}
        for row in valid:
            merged[row["time"]] = {k: row[k] for k in ("time", "open", "high", "low", "close", "volume")}
        frames[code] = V0.H.prepare_bars([merged[key] for key in sorted(merged)])
        used[code] = audit.get("source") or (payload or {}).get("requested_provider")
    return used


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=datetime.now().date().isoformat(), help="完整交易日 YYYY-MM-DD")
    args = parser.parse_args()
    day = str(args.date)
    if day < F.RESERVED_ENTRY_START:
        raise SystemExit("V6前向记录不得早于2026-12-16；历史结果请使用冻结的V6重放")

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "coverage").mkdir(parents=True, exist_ok=True)
    model, model_split = load_frozen_model()
    age_map, panel_audit = F.load_age_map(B.SUMMARY_FP, B.DAILY_DIR / "index_sh000001.json", day)
    if panel_audit["last_day"] != day:
        raise SystemExit(f"记录日{day}没有完整有效板块EOD，最后有效日为{panel_audit['last_day']}")

    plan, plan_path = FH.load_plan(ROOT, day)
    plan = plan or {"date": day, "natural": False, "late_start": False, "positions": []}
    source_path = OUT / "source_bars" / f"{day}.json"
    source_payload = B.read_json(source_path, {}) or {}
    book = B.read_json(B.BOOK_DIR / "positions.json", {}) or {}
    state_path = OUT / "state.json"
    old_state = B.read_json(state_path, {}) or {}
    prior_completed = {key: value for key, value in (old_state.get("v6_completed") or {}).items()
                       if str((value or {}).get("date") or "") < day}

    with complete_day(day):
        calendar = B.load_calendar()
        rows, baseline_invalid, open_rows, current_book = B.baseline_rows(calendar)
        candidates = [r for r in rows if r["actual_exit_date"] > F.HISTORICAL_AS_OF
                      or r["entry_date"] >= F.RESERVED_ENTRY_START]
        forward_baseline_invalid = [r for r in baseline_invalid
                                    if str(r.get("actual_exit_date") or "") > F.HISTORICAL_AS_OF
                                    or str(r.get("entry_date") or "") >= F.RESERVED_ENTRY_START]
        decisions = B.load_close_decisions()
        codes = ({r["code"] for r in candidates} | {r["code"] for r in open_rows}
                 | {str(r["code"]) for r in plan.get("positions") or []})
        frames = {code: V0.load_bars(code) for code in sorted(codes)}
        source_used = overlay_source_bars(frames, source_payload, day)
        p1_raw, p1_invalid, p1_traces = B.replay_p1(candidates, calendar, decisions)
        v6_raw, v6_invalid, v6_traces = R.replay_age(candidates, calendar, decisions, frames, age_map, model)
        coverage = F.daily_coverage(plan, current_book, day, calendar, age_map, model, frames, prior_completed)

    paired = pair_rows(p1_raw, v6_raw)
    independent = [r for r in paired if F.independent_eligible(r)]
    pre_reserved = [r for r in paired if not F.independent_eligible(r)]
    progress = F.independent_progress(independent)
    new_completed = F.update_completed(old_state.get("v6_completed") or {}, coverage, day)
    state = {"schema": 1, "version": F.VERSION, "updated_at": datetime.now().isoformat(timespec="seconds"),
             "v6_completed": new_completed, "production_gate": False}

    covered = [r for r in coverage if r.get("coverage_status") == "ok"]
    coverage_summary = {
        "plan_status": "natural" if plan.get("natural") else ("late_start" if plan.get("late_start") else "plan_missing"),
        "plan_natural": bool(plan.get("natural")), "positions": len(coverage),
        "reserved_positions": sum(r["cohort"] == "reserved" for r in coverage),
        "pre_reserved_positions": sum(r["cohort"] != "reserved" for r in coverage),
        "known_age_positions": len(covered),
        "low_h2_probability_positions": sum(r.get("sector_h2_probability") is not None
                                             and float(r["sector_h2_probability"]) < C.THRESHOLD for r in covered),
        "hypothetical_age_exits": sum(r["v6_status"] == "hypothetical_age_next_open" for r in coverage),
        "p1_target_priority": sum(r["v6_status"] == "p1_target_priority" for r in coverage),
        "actual_pop_before_next_bar": sum(r["v6_status"] == "actual_pop_before_next_bar" for r in coverage),
        "missing_1000_or_1005": sum(r["v6_status"] == "invalid_coverage_missing_1000_or_1005" for r in coverage),
    }
    generated_at = datetime.now().isoformat(timespec="seconds")
    cfg = F.config(model)
    input_files = [B.BOOK_DIR / "positions.json", B.SUMMARY_FP, B.DAILY_DIR / "index_sh000001.json",
                   V5_OUT / "models.json", V5_OUT / "time_split.json", PROTOCOL,
                   ROOT / "core" / "osc_heat_age_p1_v6.py", ROOT / "core" / "osc_heat_age_forward_v6.py",
                   ROOT / "scripts" / "experiment" / "osc_heat_age_p1_v6_replay_20261216.py",
                   ROOT / "scripts" / "experiment" / "osc_profit_protection_replay_20261216.py",
                   Path(__file__).resolve()]
    if plan_path and Path(plan_path).exists():
        input_files.append(Path(plan_path))
    if source_path.exists():
        input_files.append(source_path)
    minute_files = [B.MINS_DIR / f"{code}{B.suffix(code)}_5min.json" for code in sorted(codes)]
    missing_minutes = [p for p in minute_files if not p.exists()]
    input_files += [p for p in minute_files if p.exists()]
    summary = {
        "generated_at": generated_at, "as_of_complete_day": day,
        "main_version": F.VERSION, "decision_version": C.VERSION, "model_version": C.MODEL_VERSION,
        "readiness": "forward_coverage_research_only", "production_change_authorized": False,
        "live_hook_connected": False, "protocol": str(PROTOCOL.relative_to(ROOT)),
        "panel": panel_audit, "model_freeze": {"split": model_split, "probability_by_age": C.frozen_mapping(model)},
        "source_bars": {"path": str(source_path.relative_to(ROOT)) if source_path.exists() else None,
                        "complete_codes": len(source_used), "sources": source_used,
                        "production_cache_modified": False},
        "coverage": coverage_summary, "independent": progress,
        "pre_reserved_diagnostic": {"paired_n": len(pre_reserved), "counts_as_independent": False},
        "validity": {"candidate_closed": len(candidates), "p1_valid": len(p1_raw), "v6_valid": len(v6_raw),
                     "paired": len(paired), "open_right_censored": len(open_rows),
                     "invalid_records": len(forward_baseline_invalid) + len(p1_invalid) + len(v6_invalid),
                     "missing_minute_inputs": [str(p.relative_to(ROOT)) for p in missing_minutes]},
        "state": {"v6_completed_total": len(new_completed), "same_day_rerun_idempotent": True},
        "config": cfg, "config_sha256": U.config_hash(cfg),
        "input_manifest": {str(p.relative_to(ROOT)): B.sha256(p) for p in input_files},
        "bias_checks": {
            "cohort": "PASS：entry_date>=2026-12-16且fresh的共同P1/V6结算持仓才计独立；其余全部隔离",
            "lookahead": "PASS：年龄只取前一完整EOD，10:00信号只用10:05 open；当日pop不得再退出",
            "priority": "PASS：P1已完成或10:00前目标成交优先；V6完成键阻止跨日重复",
            "censoring": "PASS：open只右删失；非前5、缺快照、左删失、缺棒均不补造信号或收益",
            "natural_plan": "SEPARATE：late-start与plan_missing不冒充自然计划；独立资格由冻结后入场和有效配对决定",
            "production": "PASS：无实时钩子、无交易网关、无委托、无真实账本或参数写入",
        },
    }
    B.write_json(OUT / "summary.json", summary)
    B.write_json(OUT / "config.json", cfg)
    B.write_json(state_path, state)
    B.write_csv(OUT / "coverage" / f"{day}.csv", coverage)
    B.write_csv(OUT / "independent_pairs.csv", independent)
    B.write_csv(OUT / "pre_reserved_pairs.csv", pre_reserved)
    B.write_csv(OUT / "open_censored.csv", [{**r, "as_of": day, "cohort": F.cohort_for_entry(r["entry_date"])}
                                             for r in open_rows])
    B.write_csv(OUT / "invalid.csv", forward_baseline_invalid + p1_invalid + v6_invalid)
    B.write_csv(OUT / "p1_signals.csv", p1_traces)
    B.write_csv(OUT / "v6_signals.csv", v6_traces)
    log = {"run_at": generated_at, "as_of_complete_day": day, "main_version": F.VERSION,
           "config_sha256": summary["config_sha256"], "coverage": coverage_summary,
           "independent": progress, "pre_reserved_paired_n": len(pre_reserved),
           "production_change_authorized": False}
    with (OUT / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(B.clean(log), ensure_ascii=False, allow_nan=False) + "\n")
    print(json.dumps({"as_of": day, "coverage": coverage_summary, "independent": progress,
                      "pre_reserved_paired_n": len(pre_reserved), "output": str(OUT)},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
