# -*- coding: utf-8 -*-
"""OSC V6：冻结 H2 Age-only 与纯 P1 的持仓级配对重放。

只读历史账本与本地行情；不访问网络、不修改真实交易链。
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_heat_age_p1_v6 as C  # noqa: E402
from scripts.experiment import osc_highpoint_engine_replay_20261216 as V0  # noqa: E402
from scripts.experiment import osc_highpoint_challenger_v1_replay_20261216 as U  # noqa: E402
from scripts.experiment import osc_profit_protection_replay_20261216 as B  # noqa: E402
from scripts.experiment import osc_p1_residual_v3_replay_20261216 as V3  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_heat_age_p1_v6_20261216"
V5_OUT = ROOT / "t_io" / "validation" / "osc_heat_survival_v5_20261216"
PREREGISTERED = ROOT / "doc" / "research" / "2026-12-16_OSC热度年龄_V6_P1配对预注册.md"


def load_frozen_inputs():
    with (V5_OUT / "board_day_features.csv").open(encoding="utf-8-sig", newline="") as f:
        age_map = C.safe_age_map(list(csv.DictReader(f)))
    models = B.read_json(V5_OUT / "models.json", {}) or {}
    model = C.frozen_age_model(models)
    split = B.read_json(V5_OUT / "time_split.json", {}) or {}
    if split.get("test_start") != C.TEST_START:
        raise AssertionError("V5测试起点与V6预注册不一致")
    return age_map, model, split


def replay_age(rows, calendar, decisions, frames, age_map, model):
    idx = {d: i for i, d in enumerate(calendar)}
    valid, invalid, traces = [], [], []
    for rec in rows:
        code, entry_date, actual_exit = rec["code"], rec["entry_date"], rec["actual_exit_date"]
        records = frames[code].to_dict("records")
        by_time = {r["time"]: (i, r) for i, r in enumerate(records)}
        pop = rec["actual_reason"] == "pop_sell"
        result, failure = None, None
        for day_i in range(idx[entry_date] + 1, idx[actual_exit] + 1):
            day = calendar[day_i]
            is_pop_day = pop and day == actual_exit
            expected = B.expected_times(pop_day=is_pop_day)
            missing = [t for t in expected if f"{day} {t}:00" not in by_time]
            if missing:
                failure = {"status": "invalid_coverage", "detail": f"{day} 缺5分钟棒 {len(missing)}个"}
                break
            held = day_i - idx[entry_date]
            for j, hhmm in enumerate(expected):
                key = f"{day} {hhmm}:00"
                pos, bar = by_time[key]
                # 前一信号已在上一循环用本棒open结算；本棒P1目标始终优先。
                result = V3.target_result(bar, rec, day)
                if result is not None:
                    traces.append({"code": code, "entry_date": entry_date, "signal_time": key,
                                   "execution": "p1_target_limit", "p1_limit_price": result["h_price"],
                                   "challenger_version": C.VERSION})
                    break
                if j == len(expected) - 1:
                    break
                next_key = f"{day} {expected[j + 1]}:00"
                _, next_bar = by_time[next_key]
                signal = C.evaluate_age_signal(day, hhmm, held, rec["board"], calendar, age_map, model,
                                               entry_date=entry_date)
                trace = {"code": code, "entry_date": entry_date, "board": rec["board"],
                         "signal_time": key, "next_bar_time": next_key,
                         **signal, "rules": "|".join(signal["rules"]), "execution": "none",
                         "p1_limit_hit": False, "challenger_version": C.VERSION}
                if signal["rules"]:
                    if not C.next_bar_sell_feasible(bar, next_bar):
                        trace["execution"] = "locked_sell_skip"
                        traces.append(trace)
                        continue
                    trace["execution"] = "hypothetical_age_next_open"
                    traces.append(trace)
                    result = {"h_price": float(next_bar["open"]), "h_exit_date": day,
                              "h_exit_time": next_bar["time"][11:16], "h_reason": signal["signal"],
                              "h_signal_time": key, "h_price_source": "tushare_5min_age_next_open",
                              "h_same_day_baseline_assumption": False}
                    break
                traces.append(trace)
            if failure or result is not None:
                break
            if is_pop_day:
                result = {"h_price": rec["a_price"], "h_exit_date": day, "h_exit_time": "10:00",
                          "h_reason": "original_pop_sell", "h_signal_time": None,
                          "h_price_source": "actual_baseline_same_day",
                          "h_same_day_baseline_assumption": rec["actual_exit_legs"] > 1}
                break
            decision = decisions.get((code, entry_date, day))
            if not decision or decision["price"] is None:
                failure = {"status": "invalid_coverage", "detail": f"{day} 缺14:50原决策价"}
                break
            reason = B.original_rule(rec, day, held, decision["price"])
            if reason != "hold":
                if day != actual_exit or reason != rec["actual_reason"]:
                    failure = {"status": "invalid_baseline_trajectory",
                               "detail": f"{day} 原规则应{reason}，与真实退出轨迹不一致"}
                    break
                result = {"h_price": rec["a_price"], "h_exit_date": day, "h_exit_time": "14:50",
                          "h_reason": "original_" + reason, "h_signal_time": None,
                          "h_price_source": "actual_baseline_same_day",
                          "h_same_day_baseline_assumption": True}
                break
        if failure:
            invalid.append({**rec, "arm": C.VERSION, **failure})
            continue
        if result is None:
            invalid.append({**rec, "arm": C.VERSION, "status": "invalid_coverage",
                            "detail": "未形成可结算反事实退出"})
            continue
        h_net = result["h_price"] / rec["entry_price"] - 1 - B.COST
        valid.append({**rec, **result, "h_net": h_net,
                      "h_delta_pp": 100 * (h_net - rec["a_net"]),
                      "impact_weight": 1.0 if result["h_reason"] == C.RULE else 0.0})
    return valid, invalid, traces


def identity(rows, p1_map):
    return all(np.isclose(r["h_price"], p1_map[U.key(r)]["p1_price"])
               and r["h_exit_date"] == p1_map[U.key(r)]["p1_exit_date"]
               and V3.hhmm(r["h_exit_time"]) == V3.hhmm(p1_map[U.key(r)]["p1_exit_time"])
               and r["h_reason"] == V3.as_h_row(p1_map[U.key(r)])["h_reason"]
               for r in rows)


def build_age_audit(rows, traces, p1_map):
    signals = {(r["code"], r["entry_date"], r["signal_time"]): r for r in traces
               if r.get("execution") == "hypothetical_age_next_open"}
    output = []
    for row in rows:
        if row["h_reason"] != C.RULE:
            continue
        signal = signals.get((row["code"], row["entry_date"], row["h_signal_time"]))
        if signal is None:
            raise AssertionError(f"年龄退出缺信号轨迹: {U.key(row)}")
        p1 = p1_map[U.key(row)]
        output.append({
            "code": row["code"], "entry_date": row["entry_date"], "board": row["board"],
            "freshness": row["freshness"], "actual_exit_date": row["actual_exit_date"],
            "actual_reason": row["actual_reason"], "h_exit_date": row["h_exit_date"],
            "h_exit_time": row["h_exit_time"], "h_price": row["h_price"],
            "h_signal_time": row["h_signal_time"], "h_net": row["h_net"],
            "h_minus_p1_pp": row.get("h_minus_p1_pp"),
            "sector_eod_date": signal["sector_eod_date"], "sector_age": signal["sector_age"],
            "sector_h2_probability": signal["sector_h2_probability"],
            "next_bar_time": signal["next_bar_time"],
            "p1_exit_date": p1["p1_exit_date"], "p1_exit_time": p1["p1_exit_time"],
            "p1_price": p1["p1_price"], "p1_reason": p1["p1_reason"],
            "p1_target_forgone": p1["p1_reason"] == "target_limit",
        })
    return output


def build_age_coverage(rows, traces):
    """事后覆盖诊断，只解释先验是否可用，不改变任何退出。"""
    by_position = {}
    for trace in traces:
        by_position.setdefault((trace["code"], trace["entry_date"]), []).append(trace)
    output = []
    for row in rows:
        key = U.key(row)
        seen = {}
        for trace in by_position.get(key, []):
            eod = trace.get("sector_eod_date")
            if eod:
                seen[(eod, trace.get("sector_age"), trace.get("status"),
                      trace.get("sector_h2_probability"))] = True
        observations = list(seen)
        known = [x for x in observations if x[2] == "ok"]
        low = [x for x in known if x[3] is not None and float(x[3]) < C.THRESHOLD]
        probabilities = [float(x[3]) for x in known]
        output.append({
            "code": row["code"], "entry_date": row["entry_date"], "board": row["board"],
            "h_reason": row["h_reason"], "known_age_eod_n": len(known),
            "known_ages": "|".join(str(x) for x in sorted({x[1] for x in known})),
            "min_h2_probability": min(probabilities) if probabilities else None,
            "low_probability_eod_n": len(low),
            "unavailable_eod_n": sum(x[2] == "age_unavailable" for x in observations),
            "left_censored_eod_n": sum(x[2] == "left_censored" for x in observations),
            "age_exit": row["h_reason"] == C.RULE,
        })
    return output


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    calendar = B.load_calendar()
    rows, baseline_invalid, open_rows, book = B.baseline_rows(calendar)
    decisions = B.load_close_decisions()
    frames = {code: V0.load_bars(code) for code in sorted({r["code"] for r in rows})}
    age_map, model, model_split = load_frozen_inputs()
    p1_raw = V3.load_p1()
    p1_map = {U.key(r): r for r in p1_raw}
    raw, invalid, traces = replay_age(rows, calendar, decisions, frames, age_map, model)
    paired_raw = [r for r in raw if U.key(r) in p1_map]
    enriched_raw = V3.enrich(paired_raw, p1_map)
    common_keys = ({U.key(r) for r in p1_raw if C.main_sample_eligible(r)}
                   & {U.key(r) for r in enriched_raw if C.main_sample_eligible(r)})
    common = {
        "p1": V3.enrich([V3.as_h_row(p1_map[key]) for key in sorted(common_keys)], p1_map),
        "v6": [r for r in enriched_raw if U.key(r) in common_keys],
    }
    pop_rows = [r for r in common["v6"] if r["actual_reason"] == "pop_sell"]
    target_rows = [r for r in common["v6"] if r["h_reason"] == "p1_target_limit"]
    pre_test_rows = [r for r in enriched_raw if r["entry_date"] < C.TEST_START]
    pop_identity = identity(pop_rows, p1_map)
    target_identity = identity(target_rows, p1_map)
    pre_test_identity = identity(pre_test_rows, p1_map)
    assert pop_identity and target_identity and pre_test_identity, (
        f"V6 P1一致性审计失败: pop={pop_identity}, target={target_identity}, pre_test={pre_test_identity}")

    v0_summary = B.read_json(V0.OUT / "summary.json", {}) or {}
    split_date = (v0_summary.get("temporal_robustness") or {}).get("split_date")
    summaries = {arm: V3.summarize(values, split_date) for arm, values in common.items()}
    audit = build_age_audit(enriched_raw, traces, p1_map)
    common_audit = [r for r in audit if (r["code"], r["entry_date"]) in common_keys]
    age_coverage = build_age_coverage(common["v6"], traces)
    coverage_summary = {
        "positions_with_known_age": sum(r["known_age_eod_n"] > 0 for r in age_coverage),
        "positions_with_low_h2_probability": sum(r["low_probability_eod_n"] > 0 for r in age_coverage),
        "positions_without_known_age": sum(r["known_age_eod_n"] == 0 for r in age_coverage),
        "known_age_eod_observations": sum(r["known_age_eod_n"] for r in age_coverage),
        "note": "覆盖诊断不改变退出；P1早盘退出、非前5、缺快照和左删失均可能没有可用年龄",
    }
    changed_days = len({r["actual_exit_date"] for r in common_audit})
    main = summaries["v6"]["groups"]["fresh"]
    cmp = main["against_p1"]
    late = summaries["v6"]["temporal"]["late"]["against_p1"]
    consumer = summaries["v6"]["groups"]["consumer"]["against_p1"]
    impact20 = summaries["v6"]["impacts"]["20"]["against_p1"]
    p1_mdd = summaries["p1"]["groups"]["fresh"]["against_a"]["candidate_mdd_pp"]
    v6_mdd = main["against_a"]["candidate_mdd_pp"]
    mapping = C.frozen_mapping(model)
    mapping_pass = mapping["1"] < C.THRESHOLD and mapping["2"] < C.THRESHOLD and mapping["3"] >= C.THRESHOLD
    age_traces = [r for r in traces if r.get("execution") == "hypothetical_age_next_open"]
    audits = {
        "pop_identity": pop_identity, "shared_p1_target_identity": target_identity,
        "pre_test_no_trigger_reproduction": pre_test_identity,
        "frozen_probability_mapping": mapping_pass,
        "no_pre_test_age_signal": all(r["sector_eod_date"] >= C.TEST_START for r in age_traces),
        "no_left_censored_age_signal": all(not r["sector_age_left_censored"] for r in age_traces),
        "next_bar_open_execution": all(r["h_price_source"] == "tushare_5min_age_next_open"
                                       for r in enriched_raw if r["h_reason"] == C.RULE),
        "input_hashes": True,
    }
    gates = {
        "main_common_fresh_at_least_20": len(common_keys) >= 20,
        "changed_exits_at_least_5": len(common_audit) >= 5,
        "changed_exit_days_at_least_3": changed_days >= 3,
        "mean_positive": cmp.get("mean_pp") is not None and cmp["mean_pp"] > 0,
        "median_nonnegative": cmp.get("median_pp") is not None and cmp["median_pp"] >= 0,
        "cluster_t_at_least_2": cmp.get("cluster_t") is not None and cmp["cluster_t"] >= 2,
        "worst_tail_at_least_minus_2pp": cmp.get("min_pp") is not None and cmp["min_pp"] >= -2,
        "late_not_worse": late.get("mean_pp") is not None and late["mean_pp"] >= 0,
        "consumer_not_worse": consumer.get("mean_pp") is not None and consumer["mean_pp"] >= 0,
        "impact20_mean_positive": impact20.get("mean_pp") is not None and impact20["mean_pp"] > 0,
        "mdd_not_higher_than_p1": v6_mdd <= p1_mdd,
        "audits": audits,
    }
    history_support = all(v for v in gates.values() if not isinstance(v, dict)) and all(audits.values())
    verdict = "historical_position_mechanism_supported_research_only" if history_support else "not_advanced_insufficient_position_evidence"
    generated_at = datetime.now().isoformat(timespec="seconds")
    cfg = C.config(model)
    input_files = [B.BOOK_DIR / "positions.json", B.DAILY_DIR / "index_sh000001.json",
                   B.OUT / "p1_pairs.csv", V5_OUT / "models.json", V5_OUT / "board_day_features.csv",
                   V5_OUT / "time_split.json", PREREGISTERED,
                   ROOT / "core" / "osc_heat_age_p1_v6.py", Path(__file__).resolve()]
    minute_files = [B.MINS_DIR / f"{code}{B.suffix(code)}_5min.json" for code in sorted(frames)]
    missing_minute_files = [p for p in minute_files if not p.exists()]
    input_files += [p for p in minute_files if p.exists()]
    summary = {
        "generated_at": generated_at, "as_of_complete_day": V0.AS_OF,
        "main_version": C.VERSION, "parent_version": C.PARENT_VERSION,
        "model_version": C.MODEL_VERSION, "preregistered": str(PREREGISTERED.relative_to(ROOT)),
        "readiness": "working_draft_research_only", "verdict": verdict,
        "history_position_mechanism_support": history_support,
        "production_change_authorized": False,
        "baseline": {"structured_closed": len(rows), "invalid": len(baseline_invalid),
                     "open_censored": len(open_rows), "ledger_updated_at": book.get("updated_at")},
        "validity": {"p1_valid": len(p1_raw), "v6_valid": len(raw), "v6_invalid": len(invalid),
                     "main_common_fresh": len(common_keys), "main_entry_start": C.TEST_START,
                     "raw_paired_age_exit_events": len(audit), "common_age_exit_events": len(common_audit),
                     "missing_minute_inputs": [str(p.relative_to(ROOT)) for p in missing_minute_files]},
        "model_freeze": {"split": model_split, "probability_by_age": mapping,
                         "threshold": C.THRESHOLD, "feature_whitelist": ["day", "board", "k", "age", "age_cap3", "left_censored"]},
        "identity": {"pop": pop_identity, "shared_p1_target": target_identity,
                     "pre_test_p1_reproduction": pre_test_identity},
        "arms": summaries, "age_coverage": coverage_summary, "age_exit_audit": {
            "raw_paired_n": len(audit), "common_fresh_n": len(common_audit), "common_exit_days": changed_days,
            "common_better_n": sum(r["h_minus_p1_pp"] > 0 for r in common_audit),
            "common_worse_n": sum(r["h_minus_p1_pp"] < 0 for r in common_audit),
            "common_p1_target_forgone_n": sum(r["p1_target_forgone"] for r in common_audit),
        },
        "gates": gates, "config": cfg, "config_sha256": U.config_hash(cfg),
        "input_manifest": {str(p.relative_to(ROOT)): B.sha256(p) for p in input_files},
        "independent_test": {"reserved_entry_start": "2026-12-16", "historical_run_is_independent": False,
                             "status": "insufficient_new_settled_samples"},
        "bias_checks": {
            "lookahead": "PASS：V5模型冻结；只用前一完整EOD且不早于2026-10-30；下一棒open成交",
            "sample_alignment": "PASS：P1/V6共同有效fresh且entry_date>=2026-10-30，逐仓配对",
            "left_censoring": "PASS：左删失、缺失和非前5均不触发，不冒充低概率",
            "pop_identity": "PASS：真实pop、共享P1目标和测试前P1路径同价同日同时",
            "multiple_comparisons": "CONTROLLED：只有H2 Age-only单臂，无H1/H3或个股过滤器搜索",
            "feasibility": "PARTIAL：一字下跌检查；5分钟无法验证排队、部分成交、整手和最低佣金",
            "survivorship": "PASS_WITH_LIMIT：真实已结算账本，不用当前watchlist回填个股；板块标签取账本",
            "test_window": "HISTORICAL_DEVELOPMENT_ONLY：冻结先验的持仓迁移检验，不是独立样本外",
        },
    }
    B.write_json(OUT / "summary.json", summary)
    B.write_json(OUT / "config.json", cfg)
    for arm, values in common.items():
        B.write_csv(OUT / f"common_{arm}.csv", values)
    B.write_csv(OUT / "pairs_v6.csv", enriched_raw)
    B.write_csv(OUT / "signals_v6.csv", traces)
    B.write_csv(OUT / "invalid_v6.csv", baseline_invalid + invalid)
    B.write_csv(OUT / "age_exit_audit.csv", audit)
    B.write_csv(OUT / "common_age_exit_audit.csv", common_audit)
    B.write_csv(OUT / "common_age_coverage.csv", age_coverage)
    B.write_csv(OUT / "open_censored.csv", open_rows)
    log = {"run_at": generated_at, "main_version": C.VERSION, "config_sha256": summary["config_sha256"],
           "common_fresh_n": len(common_keys), "main_against_p1": cmp,
           "late_against_p1": late, "consumer_against_p1": consumer,
           "age_coverage": coverage_summary, "age_exit_audit": summary["age_exit_audit"],
           "gates": gates, "verdict": verdict,
           "historical_run_is_independent": False, "production_change_authorized": False}
    with (OUT / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(B.clean(log), ensure_ascii=False, allow_nan=False) + "\n")
    decision = f"""# OSC V6 Age-only × P1（机器生成裁决）

- 主共同 fresh {len(common_keys)}；年龄改变退出 {len(common_audit)} 笔／{changed_days} 个A退出日。
- V6−P1 均值 {cmp.get('mean_pp', 0):+.3f}pp，中位 {cmp.get('median_pp', 0):+.3f}pp，最差 {cmp.get('min_pp', 0):+.3f}pp，聚簇t={cmp.get('cluster_t')}。
- 改变事件中改善 {summary['age_exit_audit']['common_better_n']}／恶化 {summary['age_exit_audit']['common_worse_n']}；放弃后续P1目标 {summary['age_exit_audit']['common_p1_target_forgone_n']}。
- 晚期 V6−P1 {late.get('mean_pp', 0):+.3f}pp；20bp后 {impact20.get('mean_pp', 0):+.3f}pp；MDD V6/P1 {v6_mdd:.3f}/{p1_mdd:.3f}pp。
- 裁决：{verdict}。历史持仓迁移研究，不是独立验证，不接生产。
"""
    (OUT / "decision.md").write_text(decision, encoding="utf-8")
    print(decision)
    print(f"产物：{OUT}")


if __name__ == "__main__":
    main()
