# -*- coding: utf-8 -*-
"""OSC V4：复现 V3 仅R3路径，并增加严格事后误杀审计。"""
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
from core import osc_sector_residual_v4 as C  # noqa: E402
from scripts.experiment import osc_highpoint_engine_replay_20261216 as V0  # noqa: E402
from scripts.experiment import osc_highpoint_challenger_v1_replay_20261216 as U  # noqa: E402
from scripts.experiment import osc_profit_protection_replay_20261216 as B  # noqa: E402
from scripts.experiment import osc_p1_residual_v3_replay_20261216 as V3  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_sector_residual_v4_20261216"
PREREGISTERED = "doc/research/2026-12-16_OSC高点捕捉引擎_V4_R3单因子与误杀审计预注册.md"


def timestamp(day, value):
    return f"{day} {V3.hhmm(value)}:00"


def frozen_common_r3():
    with (V3.OUT / "common_r3_only.csv").open(encoding="utf-8-sig", newline="") as f:
        return {U.key(r): r for r in csv.DictReader(f)}


def assert_reproduction(rows):
    expected = frozen_common_r3()
    actual = {U.key(r): r for r in rows}
    assert set(actual) == set(expected), "V4共同fresh键集合与V3不一致"
    for key, row in actual.items():
        old = expected[key]
        assert row["h_exit_date"] == old["h_exit_date"]
        assert V3.hhmm(row["h_exit_time"]) == V3.hhmm(old["h_exit_time"])
        assert row["h_reason"] == old["h_reason"]
        for field in ("h_price", "h_net", "h_delta_pp", "h_minus_p1_pp"):
            assert np.isclose(float(row[field]), float(old[field])), f"V4复现差异: {key} {field}"
    return {"pass": True, "n": len(rows), "source": str(V3.OUT / "common_r3_only.csv")}


def sector_reentry(eod, calendar, as_of, board):
    if as_of not in calendar:
        return {"sector_recovery_observed_eod_n": 0, "sector_reentry_top5_within_2_eod": None,
                "sector_reentry_date": None}
    idx = calendar.index(as_of)
    observed = []
    for day in calendar[idx + 1:idx + 3]:
        item = (eod.get(day) or {}).get(board)
        if item:
            observed.append((day, int(item.get("排名") or 9999)))
    reentry = next(((day, rank) for day, rank in observed if rank <= 5), None)
    return {"sector_recovery_observed_eod_n": len(observed),
            "sector_reentry_top5_within_2_eod": (reentry is not None) if observed else None,
            "sector_reentry_date": reentry[0] if reentry else None}


def build_audit(rows, p1_map, traces, frames, eod, calendar):
    signal_map = {(r["code"], r["entry_date"], r.get("signal_time")): r for r in traces
                  if r.get("execution") == "hypothetical_residual_next_open"}
    out = []
    for row in rows:
        if row["h_reason"] != "EXIT_SECTOR_BREAK":
            continue
        signal_key = (row["code"], row["entry_date"], row["h_signal_time"])
        signal = signal_map.get(signal_key)
        assert signal is not None, f"R3退出缺逐棒信号: {signal_key}"
        trigger = C.sector_trigger_type(signal)
        assert trigger != "unclassified", f"R3触发类型无法解释: {signal_key}"
        execution_time = timestamp(row["h_exit_date"], row["h_exit_time"])
        original_end = timestamp(row["actual_exit_date"],
                                 B.expected_times(pop_day=row["actual_reason"] == "pop_sell")[-1])
        records = frames[row["code"]].to_dict("records")
        path = C.path_audit(records, execution_time, original_end,
                            row["h_price"], row["target_price"], tick=B.TICK)
        p1 = p1_map[U.key(row)]
        p1_time = timestamp(p1["p1_exit_date"], p1["p1_exit_time"])
        target_forgone = p1["p1_reason"] == "target_limit" and p1_time > execution_time
        recovery = sector_reentry(eod, calendar, signal.get("sector_eod_date"), row["board"])
        opportunity_loss = row["h_minus_p1_pp"] < 0
        false_positive_proxy = bool(opportunity_loss and
                                    (path["post_exit_close_recovery"] is True or target_forgone))
        out.append({
            **row, "v4_version": C.VERSION, "sector_trigger_type": trigger,
            "sector_eod_date": signal.get("sector_eod_date"),
            "sector_rank_prev2": signal.get("sector_rank_prev2"),
            "sector_rank_prev1": signal.get("sector_rank_prev1"),
            "sector_rank_delta": signal.get("sector_rank_delta"),
            "ema_weak": float(signal["ema8"]) < float(signal["ema21"]),
            "macd_fall": float(signal["macd_delta"]) < 0,
            "p1_exit_date": p1["p1_exit_date"], "p1_exit_time": p1["p1_exit_time"],
            "p1_price": p1["p1_price"], "p1_reason": p1["p1_reason"],
            "p1_target_forgone": target_forgone,
            "paired_opportunity_loss": opportunity_loss,
            "false_positive_proxy": false_positive_proxy,
            **path, **recovery,
        })
    return out


def audit_summary(rows):
    by_trigger = {name: V3.p1_comparison([r for r in rows if r["sector_trigger_type"] == name])
                  for name in ("dropout_top5", "deep_rank_worsening")}
    return {
        "n": len(rows), "fresh_n": sum(r["freshness"] == "fresh" for r in rows),
        "actual_exit_days": len({r["actual_exit_date"] for r in rows}),
        "dropout_top5_n": sum(r["sector_trigger_type"] == "dropout_top5" for r in rows),
        "deep_rank_worsening_n": sum(r["sector_trigger_type"] == "deep_rank_worsening" for r in rows),
        "paired_benefit_n": sum(r["h_minus_p1_pp"] > 0 for r in rows),
        "paired_opportunity_loss_n": sum(r["paired_opportunity_loss"] for r in rows),
        "p1_target_forgone_n": sum(r["p1_target_forgone"] for r in rows),
        "post_exit_close_recovery_n": sum(r["post_exit_close_recovery"] is True for r in rows),
        "post_exit_close_recovery_unknown_n": sum(r["post_exit_close_recovery"] is None for r in rows),
        "post_exit_target_hit_n": sum(r["post_exit_target_hit"] for r in rows),
        "sector_reentry_top5_within_2_eod_n": sum(
            r["sector_reentry_top5_within_2_eod"] is True for r in rows),
        "sector_reentry_unknown_n": sum(r["sector_reentry_top5_within_2_eod"] is None for r in rows),
        "false_positive_proxy_n": sum(r["false_positive_proxy"] for r in rows),
        "against_p1": V3.p1_comparison(rows), "by_trigger": by_trigger,
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    calendar = B.load_calendar()
    rows, baseline_invalid, open_rows, book = B.baseline_rows(calendar)
    decisions, eod = B.load_close_decisions(), V0.load_eod(calendar)
    frames = {code: V0.load_bars(code) for code in sorted({r["code"] for r in rows})}
    p1_raw = V3.load_p1()
    p1_map = {U.key(r): r for r in p1_raw}
    r3_raw, invalid, traces = V3.replay_residual(rows, calendar, decisions, eod, frames, "r3_only")
    paired_raw_keys = set(p1_map) & {U.key(r) for r in r3_raw}
    fresh_sets = [{U.key(r) for r in p1_raw if r["freshness"] == "fresh"},
                  {U.key(r) for r in r3_raw if r["freshness"] == "fresh"}]
    common_keys = set.intersection(*fresh_sets)
    common = {
        "p1": V3.enrich([V3.as_h_row(p1_map[key]) for key in sorted(common_keys)], p1_map),
        "r3": V3.enrich([r for r in r3_raw if U.key(r) in common_keys], p1_map),
    }
    raw_r3_paired = V3.enrich([r for r in r3_raw if U.key(r) in paired_raw_keys], p1_map)
    pop_rows = [r for r in common["r3"] if r["actual_reason"] == "pop_sell"]
    target_rows = [r for r in common["r3"] if r["h_reason"] == "p1_target_limit"]
    identity = {}
    for name, subset in (("pop", pop_rows), ("shared_target", target_rows)):
        identity[name] = all(np.isclose(r["h_price"], p1_map[U.key(r)]["p1_price"])
                             and r["h_exit_date"] == p1_map[U.key(r)]["p1_exit_date"]
                             and V3.hhmm(r["h_exit_time"]) == V3.hhmm(p1_map[U.key(r)]["p1_exit_time"])
                             for r in subset)
    assert all(identity.values()), "V4 pop或共享P1目标同价同日同时审计失败"
    reproduction = assert_reproduction(common["r3"])
    split_date = (B.read_json(V0.OUT / "summary.json", {}) or {}).get("temporal_robustness", {}).get("split_date")
    summaries = {arm: V3.summarize(values, split_date) for arm, values in common.items()}
    audit = build_audit(raw_r3_paired, p1_map, traces, frames, eod, calendar)
    common_audit = [r for r in audit if U.key(r) in common_keys]
    audit_summaries = {"common_fresh": audit_summary(common_audit),
                       "raw_paired_coverage": audit_summary(audit)}

    main = summaries["r3"]["groups"]["fresh"]
    cmp = main["against_p1"]
    late = summaries["r3"]["temporal"]["late"]["against_p1"]
    consumer = summaries["r3"]["groups"]["consumer"]["against_p1"]
    impact20 = summaries["r3"]["impacts"]["20"]["against_p1"]
    p1_mdd = summaries["p1"]["groups"]["fresh"]["against_a"]["candidate_mdd_pp"]
    r3_mdd = main["against_a"]["candidate_mdd_pp"]
    changed_days = len({r["actual_exit_date"] for r in common_audit})
    gates = {
        "changed_sample_at_least_10": len(common_audit) >= 10,
        "changed_exit_days_at_least_5": changed_days >= 5,
        "mean_positive": cmp.get("mean_pp") is not None and cmp["mean_pp"] > 0,
        "median_nonnegative": cmp.get("median_pp") is not None and cmp["median_pp"] >= 0,
        "cluster_t_at_least_2": cmp.get("cluster_t") is not None and cmp["cluster_t"] >= 2,
        "worst_tail_at_least_minus_2pp": cmp.get("min_pp") is not None and cmp["min_pp"] >= -2,
        "late_not_worse": late.get("mean_pp") is not None and late["mean_pp"] >= 0,
        "consumer_not_worse": consumer.get("mean_pp") is not None and consumer["mean_pp"] >= 0,
        "impact20_mean_positive": impact20.get("mean_pp") is not None and impact20["mean_pp"] > 0,
        "mdd_not_higher_than_p1": r3_mdd <= p1_mdd,
        "identity": all(identity.values()), "v3_reproduction": reproduction["pass"],
    }
    history_support = all(gates.values())
    verdict = "historical_mechanism_supported_research_only" if history_support else "not_advanced_insufficient_mechanism_evidence"
    generated_at = datetime.now().isoformat(timespec="seconds")
    config = C.config()
    summary = {
        "generated_at": generated_at, "as_of_complete_day": V0.AS_OF,
        "main_version": C.VERSION, "parent_version": C.PARENT_VERSION,
        "preregistered": PREREGISTERED, "readiness": "working_draft_research_only",
        "production_change_authorized": False, "verdict": verdict,
        "history_mechanism_support": history_support, "gates": gates,
        "decision_rule_unchanged_from_v3_r3_only": True,
        "baseline": {"structured_closed": len(rows), "invalid": len(baseline_invalid),
                     "open_censored": len(open_rows), "ledger_updated_at": book.get("updated_at")},
        "validity": {"p1_valid": len(p1_raw), "r3_valid": len(r3_raw), "r3_invalid": len(invalid),
                     "raw_paired": len(paired_raw_keys), "common_fresh": len(common_keys),
                     "r3_signal_exit_valid_raw": sum(r["h_reason"] == "EXIT_SECTOR_BREAK" for r in r3_raw),
                     "r3_signal_exit_raw_paired": len(audit),
                     "r3_signal_exit_without_p1_pair": (
                         sum(r["h_reason"] == "EXIT_SECTOR_BREAK" for r in r3_raw) - len(audit))},
        "identity": identity, "v3_reproduction": reproduction,
        "arms": summaries, "r3_exit_audit": audit_summaries,
        "independent_test": {"reserved_entry_start": "2026-12-16",
                             "historical_run_is_independent": False,
                             "status": "insufficient_new_settled_samples"},
        "config": config, "config_sha256": U.config_hash(config),
        "bias_checks": {
            "lookahead": "PASS：决策完全继承V3；恢复、未来目标和板块再入前5只作事后标签",
            "sample_alignment": "PASS：P1/R3共同有效fresh交集，原始样本只作覆盖参照",
            "reproduction": "PASS：逐仓退出价、日、时、原因和收益与V3冻结CSV一致",
            "future_window": "PASS：价格恢复严格排除执行棒，截止真实A原退出时点；空窗口为未知",
            "multiple_comparisons": "CONTROLLED：只有R3主假设，板块触发类型为诊断分层而非新臂",
        },
        "input_manifest": {str(p.relative_to(ROOT)): B.sha256(p) for p in (
            B.BOOK_DIR / "positions.json", B.SUMMARY_FP, B.DAILY_DIR / "index_sh000001.json",
            ROOT / "core" / "osc_highpoint_engine.py", ROOT / "core" / "osc_p1_residual_v3.py",
            ROOT / "core" / "osc_sector_residual_v4.py", B.OUT / "p1_pairs.csv",
            V3.OUT / "common_r3_only.csv")},
    }
    B.write_json(OUT / "summary.json", summary)
    B.write_json(OUT / "config.json", config)
    for arm, values in common.items():
        B.write_csv(OUT / f"common_{arm}.csv", values)
    B.write_csv(OUT / "pairs_r3.csv", r3_raw)
    B.write_csv(OUT / "signals_r3.csv", traces)
    B.write_csv(OUT / "invalid_r3.csv", baseline_invalid + invalid)
    B.write_csv(OUT / "r3_exit_audit.csv", audit)
    B.write_csv(OUT / "open_censored.csv", open_rows)
    log = {"run_at": generated_at, "main_version": C.VERSION,
           "config_sha256": summary["config_sha256"], "common_fresh_n": len(common_keys),
           "main_against_p1": cmp, "late_against_p1": late, "consumer_against_p1": consumer,
           "r3_exit_audit": audit_summaries, "gates": gates, "verdict": verdict,
           "decision_rule_unchanged_from_v3_r3_only": True,
           "historical_run_is_independent": False, "production_change_authorized": False}
    with (OUT / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(B.clean(log), ensure_ascii=False, allow_nan=False) + "\n")
    decision = f"""# OSC V4 R3 单因子与误杀审计（机器生成）

- 共同 fresh {len(common_keys)}；V3逐仓复现、pop与共享P1目标同价同日同时审计通过。
- R3−P1 均值 {cmp.get('mean_pp', 0):+.3f}pp，中位 {cmp.get('median_pp', 0):+.3f}pp，最差 {cmp.get('min_pp', 0):+.3f}pp，聚簇t={cmp.get('cluster_t')}。
- 共同fresh R3改变退出 {len(common_audit)}笔／{changed_days}个A退出日；改善 {audit_summaries['common_fresh']['paired_benefit_n']}，机会损失 {audit_summaries['common_fresh']['paired_opportunity_loss_n']}，误杀代理 {audit_summaries['common_fresh']['false_positive_proxy_n']}。
- 晚期 R3−P1 {late.get('mean_pp', 0):+.3f}pp；20bp后 {impact20.get('mean_pp', 0):+.3f}pp；MDD R3/P1 {r3_mdd:.3f}/{p1_mdd:.3f}pp。
- 裁决：{verdict}。历史开发集机制复核，不是独立验证，不接生产。
"""
    (OUT / "decision.md").write_text(decision, encoding="utf-8")
    print(decision)
    print(f"产物：{OUT}")


if __name__ == "__main__":
    main()
