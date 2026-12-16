# -*- coding: utf-8 -*-
"""OSC V2 原 pop 优先与 R1/R3 消融重放；只写独立 validation。"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_highpoint_challenger_v2 as C  # noqa: E402
from core import osc_highpoint_engine as H  # noqa: E402
from scripts.experiment import osc_highpoint_engine_replay_20261216 as V0  # noqa: E402
from scripts.experiment import osc_highpoint_challenger_v1_replay_20261216 as U  # noqa: E402
from scripts.experiment import osc_profit_protection_replay_20261216 as B  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_highpoint_challenger_v2_20261216"
ARMS = ("full", "no_r1", "no_r3")


def evaluator_for(mode):
    def evaluate(bar, prev, state, sector, rec, held, hhmm):
        return C.evaluate_bar(bar, prev, state, sector, rec["entry_price"],
                              rec["target_pct"], held, hhmm, mode=mode)
    return evaluate


def intervention_stats(traces):
    early = [r for r in traces if str(r.get("early_filter_applied")) == "True"]
    ablation = [r for r in traces if str(r.get("ablation_filter_applied")) == "True"]
    def count(rows, rule):
        return sum(rule in str(r.get("v0_rules") or "").split("|") for r in rows)
    return {
        "early_filter_events": len(early),
        "early_filter_positions": len({U.key(r) for r in early}),
        "early_r1_events": count(early, "EXIT_CLIMAX_REVERSAL"),
        "early_r2_events": count(early, "EXIT_TREND_BREAK"),
        "early_r3_events": count(early, "EXIT_SECTOR_BREAK"),
        "early_r4_events": count(early, "EXIT_TARGET_STALL"),
        "ablation_filter_events": len(ablation),
        "locked_sell_skip_events": sum(r.get("execution") == "locked_sell_skip" for r in traces),
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    calendar = B.load_calendar()
    rows, baseline_invalid, open_rows, book = B.baseline_rows(calendar)
    decisions, eod = B.load_close_decisions(), V0.load_eod(calendar)
    frozen_v0 = U.load_frozen_v0()
    frozen_summary = B.read_json(V0.OUT / "summary.json", {}) or {}
    split_date = (frozen_summary.get("temporal_robustness") or {}).get("split_date")

    raw = {"v0": frozen_v0}
    invalid_counts, signal_counts, traces_by_arm = {}, {}, {}
    for mode in ARMS:
        valid, invalid, traces = V0.replay(rows, calendar, decisions, eod,
                                           evaluator=evaluator_for(mode))
        raw[mode], traces_by_arm[mode] = valid, traces
        invalid_counts[mode] = len(invalid)
        signal_counts[mode] = sum(str(r["h_reason"]).startswith("EXIT_") for r in valid)
        B.write_csv(OUT / f"pairs_{mode}.csv", valid)
        B.write_csv(OUT / f"signals_{mode}.csv", traces)
        B.write_csv(OUT / f"invalid_{mode}.csv", baseline_invalid + invalid)

    fresh_sets = [{U.key(r) for r in arm if r["freshness"] == "fresh"} for arm in raw.values()]
    common_keys = set.intersection(*fresh_sets)
    common = {arm: [r for r in values if U.key(r) in common_keys]
              for arm, values in raw.items()}
    configs = {mode: C.config_for(mode) for mode in ARMS}
    summaries = {}
    for arm in raw:
        groups, temporal, impacts, reasons = U.summarize_arm(raw[arm], common[arm], split_date)
        if arm == "v0":
            p1_comparison, v0_comparison = {"status": "see_frozen_v0_summary"}, {"status": "parent_arm"}
        else:
            p1_rows, p1_comparison = V0.matched_p1_comparison(common[arm])
            v0_rows, v0_comparison = U.matched_v0_comparison(common[arm], frozen_v0)
            B.write_csv(OUT / f"matched_p1_{arm}.csv", p1_rows)
            B.write_csv(OUT / f"matched_v0_{arm}.csv", v0_rows)
        summaries[arm] = {
            "version": H.VERSION if arm == "v0" else C.VERSIONS[arm],
            "valid_raw": len(raw[arm]),
            "invalid": frozen_summary.get("invalid") if arm == "v0" else invalid_counts[arm],
            "signal_exit_raw": frozen_summary.get("signal_exit_n") if arm == "v0" else signal_counts[arm],
            "common_fresh_n": sum(r["freshness"] == "fresh" for r in common[arm]),
            "interventions": intervention_stats(traces_by_arm.get(arm, [])),
            "groups": groups, "temporal_robustness": temporal,
            "impact_robustness_fresh": impacts, "by_exit_reason_fresh": reasons,
            "matched_p1_fresh": p1_comparison, "matched_v0_fresh": v0_comparison,
        }

    pop_identity = {arm: all(abs(r["h_delta_pp"]) < 1e-9 for r in common[arm]
                             if r["actual_reason"] == "pop_sell") for arm in ARMS}
    assert all(pop_identity.values()), "V2 原 pop 样本必须与 A 完全一致"
    generated_at = datetime.now().isoformat(timespec="seconds")
    summary = {
        "generated_at": generated_at, "as_of_complete_day": V0.AS_OF,
        "main_challenger": "full", "main_version": C.VERSION,
        "preregistered": "doc/research/2026-12-16_OSC高点捕捉引擎_V2预注册.md",
        "readiness": "working_draft_research_only", "production_change_authorized": False,
        "independent_test": {"status": "no_new_settled_samples_as_of_preregistration",
                             "reserved_entry_start": "2026-12-16",
                             "historical_run_is_independent": False},
        "baseline": {"structured_closed": len(rows), "invalid": len(baseline_invalid),
                     "open_censored": len(open_rows), "ledger_updated_at": book.get("updated_at")},
        "common_fresh_n": len(common_keys), "pop_identity_pass": pop_identity,
        "arms": summaries, "configs": configs,
        "config_sha256": {m: U.config_hash(c) for m, c in configs.items()},
        "bias_checks": {
            "lookahead": "PASS：只按持有交易日和时间切换，不读取事后pop标签；板块仅前一EOD",
            "sample_alignment": "PASS：V0与三个V2臂使用共同有效fresh，V0/P1逐仓配对",
            "pop_identity": "PASS：三个V2臂的真实pop持仓均与A收益完全一致",
            "multiple_comparisons": "CONTROLLED：full为唯一主臂，no_r1/no_r3仅为预注册消融",
            "feasibility": "PARTIAL：下一棒open和一字下跌过滤，不能证明真实排队或部分成交",
            "test_window": "NONE_FOR_HISTORY：新入场结算样本继续保留，不反复冒充独立",
        },
        "input_manifest": {str(p.relative_to(ROOT)): B.sha256(p) for p in (
            B.BOOK_DIR / "positions.json", B.SUMMARY_FP, B.DAILY_DIR / "index_sh000001.json",
            ROOT / "core" / "osc_highpoint_engine.py", ROOT / "core" / "osc_highpoint_challenger_v2.py",
            V0.OUT / "pairs.csv", B.OUT / "p1_pairs.csv")},
    }
    B.write_json(OUT / "summary.json", summary)
    B.write_json(OUT / "config.json", configs)
    B.write_csv(OUT / "open_censored.csv", open_rows)
    log = {"run_at": generated_at, "main_version": C.VERSION,
           "config_sha256": summary["config_sha256"], "as_of": V0.AS_OF,
           "common_fresh_n": len(common_keys), "pop_identity_pass": pop_identity,
           "arms": {a: {"fresh": summaries[a]["groups"]["fresh"],
                        "late": summaries[a]["temporal_robustness"]["late"],
                        "matched_v0": summaries[a]["matched_v0_fresh"],
                        "matched_p1": summaries[a]["matched_p1_fresh"],
                        "interventions": summaries[a]["interventions"]} for a in ARMS},
           "verdict": "historical_development_only_no_production_gate"}
    with (OUT / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(B.clean(log), ensure_ascii=False, allow_nan=False) + "\n")

    fresh = summaries["full"]["groups"]["fresh"]
    late = summaries["full"]["temporal_robustness"]["late"]
    v0cmp, p1cmp = summaries["full"]["matched_v0_fresh"], summaries["full"]["matched_p1_fresh"]
    decision = f"""# OSC V2 重放（机器生成）

- 共同 fresh {len(common_keys)}；真实 pop 与 A 完全一致审计通过。
- 主臂 C1−A {fresh.get('delta_mean_pp', 0):+.3f}pp，最差 {fresh.get('delta_min_pp', 0):+.3f}pp。
- 主臂 C1−V0 {v0cmp.get('h_minus_v0_mean_pp', 0):+.3f}pp；C1−P1 {p1cmp.get('h_minus_p1_mean_pp', 0):+.3f}pp。
- 主臂晚期相对 A {late.get('delta_mean_pp', 0):+.3f}pp。R1/R3 消融与其余分层见 summary.json。
- **历史开发集，不接生产，不是交易指令。**
"""
    (OUT / "decision.md").write_text(decision, encoding="utf-8")
    print(decision)
    print(f"产物：{OUT}")


if __name__ == "__main__":
    main()
