# -*- coding: utf-8 -*-
"""OSC V1 预注册 challenger 与消融重放；只写独立 validation，不下单。"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_highpoint_challenger_v1 as C  # noqa: E402
from core import osc_highpoint_engine as H  # noqa: E402
from scripts.experiment import osc_highpoint_engine_replay_20261216 as V0  # noqa: E402
from scripts.experiment import osc_profit_protection_replay_20261216 as B  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_highpoint_challenger_v1_20261216"
ARMS = ("veto_only", "combined", "pop_window_only")
STRING_FIELDS = {
    "code", "entry_date", "actual_exit_date", "actual_reason", "board", "freshness",
    "h_exit_date", "h_exit_time", "h_reason", "h_signal_time", "h_price_source",
    "oracle_time", "h_same_day_baseline_assumption",
}


def key(row):
    return row["code"], row["entry_date"]


def load_frozen_v0():
    path = V0.OUT / "pairs.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        raw = list(csv.DictReader(f))
    rows = []
    for source in raw:
        row = {}
        for k, value in source.items():
            if k in STRING_FIELDS:
                row[k] = value
            elif value in (None, ""):
                row[k] = None
            else:
                try:
                    number = float(value)
                    row[k] = number if np.isfinite(number) else None
                except (TypeError, ValueError, OverflowError):
                    row[k] = value
        rows.append(row)
    return rows


def evaluator_for(mode):
    def evaluate(bar, prev, state, sector, rec, held, hhmm):
        return C.evaluate_bar(bar, prev, state, sector, rec["entry_price"],
                              rec["target_pct"], held, hhmm, mode=mode)
    return evaluate


def matched_v0_comparison(rows, frozen_v0):
    parent = {key(r): r for r in frozen_v0 if r["freshness"] == "fresh"}
    paired = []
    for row in rows:
        other = parent.get(key(row))
        if other is None:
            continue
        delta = 100 * (row["h_net"] - other["h_net"])
        paired.append({"code": row["code"], "entry_date": row["entry_date"],
                       "actual_exit_date": row["actual_exit_date"], "board": row["board"],
                       "h_reason": row["h_reason"], "v0_reason": other["h_reason"],
                       "h_net": row["h_net"], "v0_net": other["h_net"],
                       "h_minus_v0_pp": delta})
    if not paired:
        return paired, {"n": 0}
    deltas = np.asarray([r["h_minus_v0_pp"] for r in paired])
    by_day = {}
    for row in paired:
        by_day.setdefault(row["actual_exit_date"], []).append(row["h_minus_v0_pp"])
    day_means = [float(np.mean(by_day[d])) for d in sorted(by_day)]
    return paired, {
        "n": len(paired),
        "candidate_mean_net_pct": float(np.mean([r["h_net"] for r in paired]) * 100),
        "v0_mean_net_pct": float(np.mean([r["v0_net"] for r in paired]) * 100),
        "h_minus_v0_mean_pp": float(deltas.mean()),
        "h_minus_v0_median_pp": float(np.median(deltas)),
        "h_minus_v0_min_pp": float(deltas.min()),
        "h_better_n": int((deltas > 0).sum()), "h_worse_n": int((deltas < 0).sum()),
        "unchanged_n": int((deltas == 0).sum()),
        "cluster_days": len(day_means), "cluster_t": B.tstat(day_means),
    }


def config_hash(config):
    text = json.dumps(config, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def intervention_stats(traces):
    veto = [r for r in traces if str(r.get("trend_veto_applied")) == "True"]
    pop = [r for r in traces if str(r.get("pop_filter_applied")) == "True"]
    def affected(rows, rule):
        return sum(rule in str(r.get("v0_rules") or "").split("|") for r in rows)
    return {
        "trend_veto_events": len(veto),
        "trend_veto_positions": len({key(r) for r in veto}),
        "trend_veto_r2_events": affected(veto, "EXIT_TREND_BREAK"),
        "trend_veto_r4_events": affected(veto, "EXIT_TARGET_STALL"),
        "pop_filter_events": len(pop),
        "pop_filter_positions": len({key(r) for r in pop}),
        "pop_filter_r2_events": affected(pop, "EXIT_TREND_BREAK"),
        "pop_filter_r4_events": affected(pop, "EXIT_TARGET_STALL"),
        "locked_sell_skip_events": sum(r.get("execution") == "locked_sell_skip" for r in traces),
    }


def summarize_arm(rows, common, split_date):
    fresh = [r for r in common if r["freshness"] == "fresh"]
    groups = {}
    for name, pred in (
        ("all_common", lambda r: True), ("fresh", lambda r: r["freshness"] == "fresh"),
        ("nonfresh", lambda r: r["freshness"] != "fresh"),
        ("pop", lambda r: r["actual_reason"] == "pop_sell"),
        ("nonpop", lambda r: r["actual_reason"] != "pop_sell"),
        ("consumer", lambda r: r["board"] == "大消费"),
    ):
        groups[name] = V0.metrics([r for r in common if pred(r)])
    early = [r for r in fresh if split_date and r["entry_date"] <= split_date]
    late = [r for r in fresh if split_date and r["entry_date"] > split_date]
    reasons = {}
    for reason in sorted({r["h_reason"] for r in fresh}):
        reasons[reason] = V0.metrics([r for r in fresh if r["h_reason"] == reason])
    return groups, {
        "method": "固定V0切点，仅共同有效fresh；不是未见样本外",
        "split_date": split_date, "early": V0.metrics(early), "late": V0.metrics(late),
    }, {str(bps): V0.metrics(V0.with_impact(fresh, bps)) for bps in (0, 10, 20)}, reasons


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    calendar = B.load_calendar()
    rows, baseline_invalid, open_rows, book = B.baseline_rows(calendar)
    decisions = B.load_close_decisions()
    eod = V0.load_eod(calendar)
    frozen_v0 = load_frozen_v0()
    frozen_summary = B.read_json(V0.OUT / "summary.json", {}) or {}
    split_date = (frozen_summary.get("temporal_robustness") or {}).get("split_date")

    raw = {"v0": frozen_v0}
    invalid_counts, signal_counts, traces_by_arm = {}, {}, {}
    for mode in ARMS:
        valid, invalid, traces = V0.replay(rows, calendar, decisions, eod,
                                           evaluator=evaluator_for(mode))
        raw[mode] = valid
        traces_by_arm[mode] = traces
        invalid_counts[mode] = len(invalid)
        signal_counts[mode] = sum(str(r["h_reason"]).startswith("EXIT_") for r in valid)
        B.write_csv(OUT / f"pairs_{mode}.csv", valid)
        B.write_csv(OUT / f"signals_{mode}.csv", traces)
        B.write_csv(OUT / f"invalid_{mode}.csv", baseline_invalid + invalid)

    fresh_sets = [{key(r) for r in arm if r["freshness"] == "fresh"} for arm in raw.values()]
    common_keys = set.intersection(*fresh_sets)
    common = {arm: [r for r in values if key(r) in common_keys]
              for arm, values in raw.items()}
    configs = {mode: C.config_for(mode) for mode in ARMS}
    summaries, paired_v0_files = {}, {}
    for arm in raw:
        if arm == "v0":
            groups, temporal, impacts, reasons = summarize_arm(raw[arm], common[arm], split_date)
            p1_rows, p1_comparison = [], {"status": "see_frozen_v0_summary"}
            v0_comparison = {"status": "parent_arm"}
        else:
            groups, temporal, impacts, reasons = summarize_arm(raw[arm], common[arm], split_date)
            p1_rows, p1_comparison = V0.matched_p1_comparison(common[arm])
            v0_rows, v0_comparison = matched_v0_comparison(common[arm], frozen_v0)
            paired_v0_files[arm] = v0_rows
            B.write_csv(OUT / f"matched_v0_{arm}.csv", v0_rows)
            B.write_csv(OUT / f"matched_p1_{arm}.csv", p1_rows)
        summaries[arm] = {
            "version": H.VERSION if arm == "v0" else C.VERSIONS[arm],
            "valid_raw": len(raw[arm]),
            "invalid": (len((frozen_summary.get("invalid_samples") or []))
                        if arm == "v0" and isinstance(frozen_summary.get("invalid_samples"), list)
                        else (frozen_summary.get("invalid") if arm == "v0" else invalid_counts[arm])),
            "signal_exit_raw": (frozen_summary.get("signal_exit_n") if arm == "v0"
                                else signal_counts[arm]),
            "common_fresh_n": sum(r["freshness"] == "fresh" for r in common[arm]),
            "interventions": intervention_stats(traces_by_arm.get(arm, [])),
            "groups": groups, "temporal_robustness": temporal,
            "impact_robustness_fresh": impacts, "by_exit_reason_fresh": reasons,
            "matched_p1_fresh": p1_comparison, "matched_v0_fresh": v0_comparison,
        }

    generated_at = datetime.now().isoformat(timespec="seconds")
    summary = {
        "generated_at": generated_at, "as_of_complete_day": V0.AS_OF,
        "main_challenger": "combined", "main_version": C.VERSION,
        "preregistered": "doc/research/2026-12-16_OSC高点捕捉引擎_V1挑战者预注册.md",
        "readiness": "working_draft_research_only", "production_change_authorized": False,
        "independent_test": {
            "status": "no_new_settled_samples_as_of_preregistration",
            "reserved_entry_start": "2026-12-16", "historical_run_is_independent": False,
        },
        "baseline": {"structured_closed": len(rows), "invalid": len(baseline_invalid),
                     "open_censored": len(open_rows), "ledger_updated_at": book.get("updated_at")},
        "common_fresh_n": len(common_keys), "arms": summaries,
        "configs": configs, "config_sha256": {m: config_hash(c) for m, c in configs.items()},
        "bias_checks": {
            "lookahead": "PASS：不使用事后pop标签切换；按持有交易日与当时时间分引擎；板块仅前一EOD",
            "sample_alignment": "PASS：四臂只比较共同有效fresh；V0/P1均逐持仓配对",
            "feasibility": "PARTIAL：下一棒open及一字下跌过滤；不能证明排队、部分成交与真实滑点",
            "multiple_comparisons": "CONTROLLED：combined为唯一主臂，其余仅为预注册消融，不择优替换",
            "test_window": "NONE_FOR_HISTORY：本轮历史为开发集；2026-12-16起新入场结算样本保留",
        },
        "input_manifest": {str(p.relative_to(ROOT)): B.sha256(p) for p in (
            B.BOOK_DIR / "positions.json", B.SUMMARY_FP,
            B.DAILY_DIR / "index_sh000001.json", ROOT / "core" / "osc_highpoint_engine.py",
            ROOT / "core" / "osc_highpoint_challenger_v1.py", V0.OUT / "pairs.csv",
            B.OUT / "p1_pairs.csv")},
    }
    B.write_json(OUT / "summary.json", summary)
    B.write_json(OUT / "config.json", configs)
    B.write_csv(OUT / "open_censored.csv", open_rows)

    log = {"run_at": generated_at, "main_version": C.VERSION,
           "config_sha256": summary["config_sha256"], "as_of": V0.AS_OF,
           "common_fresh_n": len(common_keys),
           "arms": {a: {"fresh": summaries[a]["groups"]["fresh"],
                        "late": summaries[a]["temporal_robustness"]["late"],
                        "matched_v0": summaries[a]["matched_v0_fresh"],
                        "matched_p1": summaries[a]["matched_p1_fresh"]} for a in ARMS},
           "verdict": "historical_development_only_no_production_gate"}
    with (OUT / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(B.clean(log), ensure_ascii=False, allow_nan=False) + "\n")

    main_fresh = summaries["combined"]["groups"]["fresh"]
    main_late = summaries["combined"]["temporal_robustness"]["late"]
    main_v0 = summaries["combined"]["matched_v0_fresh"]
    main_p1 = summaries["combined"]["matched_p1_fresh"]
    decision = f"""# OSC V1 challenger 重放（机器生成）

- 四臂共同 fresh {len(common_keys)}；本轮为历史开发集，不是独立样本外。
- C2−A 均值 {main_fresh.get('delta_mean_pp', 0):+.3f}pp，中位 {main_fresh.get('delta_median_pp', 0):+.3f}pp，最差 {main_fresh.get('delta_min_pp', 0):+.3f}pp。
- C2−V0 均值 {main_v0.get('h_minus_v0_mean_pp', 0):+.3f}pp；C2−P1 均值 {main_p1.get('h_minus_p1_mean_pp', 0):+.3f}pp。
- C2 晚期相对 A {main_late.get('delta_mean_pp', 0):+.3f}pp。
- C1/C3 消融、大消费、原因分层和冲击结果见 summary.json。**不接生产，不是交易指令。**
"""
    (OUT / "decision.md").write_text(decision, encoding="utf-8")
    for arm, values in common.items():
        assert all(np.isclose(r["h_delta_pp"], 100 * (r["h_net"] - r["a_net"])) for r in values)
        assert all(key(r) in common_keys for r in values)
    print(decision)
    print(f"产物：{OUT}")


if __name__ == "__main__":
    main()
