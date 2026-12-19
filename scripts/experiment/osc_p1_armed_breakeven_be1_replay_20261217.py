# -*- coding: utf-8 -*-
"""OSC BE1 一次性历史重放：严格相对 P1，不做参数搜索。

只读冻结 42 键、本地分钟与历史卖侧决策；不联网、不改真实交易链。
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
from core import osc_p1_armed_breakeven_be1 as C  # noqa: E402
from scripts.experiment import osc_profit_protection_replay_20261216 as B  # noqa: E402
from scripts.experiment import osc_highpoint_challenger_v1_replay_20261216 as U  # noqa: E402
from scripts.experiment import osc_p1_residual_v3_replay_20261216 as V3  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_p1_armed_breakeven_be1_20261217"
PREREGISTERED = ROOT / "doc" / "research" / "2026-12-17_OSC_BE1_P1浮盈后成本保本退出_预注册.md"
COMMON = V3.OUT / "common_p1.csv"
TIME_SPLIT = "2026-11-24"


def load_frozen_rows():
    with COMMON.open(encoding="utf-8-sig", newline="") as f:
        common = list(csv.DictReader(f))
    keys = {U.key(r) for r in common}
    if len(common) != 42 or len(keys) != 42 or any(r["freshness"] != "fresh" for r in common):
        raise AssertionError("BE1 主样本必须严格为 42 个共同 fresh 键")
    rows = [r for r in V3.load_p1() if U.key(r) in keys]
    if len(rows) != 42 or {U.key(r) for r in rows} != keys:
        raise AssertionError("BE1 无法完整复现冻结 P1 主样本")
    return rows


def replay_be1(rows, calendar, decisions, frames):
    idx = {d: i for i, d in enumerate(calendar)}
    valid, invalid, traces = [], [], []
    for rec in rows:
        code, entry_date, actual_exit = rec["code"], rec["entry_date"], rec["actual_exit_date"]
        by_date = frames[code]
        pop = rec["actual_reason"] == "pop_sell"
        state, result, failure = {"armed": False}, None, None
        for day_i in range(idx[entry_date] + 1, idx[actual_exit] + 1):
            day = calendar[day_i]
            is_pop_day = pop and day == actual_exit
            expected = B.expected_times(pop_day=is_pop_day)
            day_bars = by_date.get(day) or []
            by_time = {r["time"][11:16]: r for r in day_bars}
            missing = [t for t in expected if t not in by_time]
            if missing:
                failure = {"status": "invalid_coverage", "detail": f"{day} 缺5分钟棒 {len(missing)}个"}
                break
            held = day_i - idx[entry_date]
            for j, hhmm in enumerate(expected):
                bar = by_time[hhmm]
                # 前一信号已在上一循环用本棒 open 结算；本棒 P1 始终优先。
                result = V3.target_result(bar, rec, day)
                if result is not None:
                    traces.append({"code": code, "entry_date": entry_date, "signal_time": bar["time"],
                                   "execution": "p1_target_limit", "p1_limit_price": result["h_price"],
                                   "challenger_version": C.VERSION})
                    break
                if j == len(expected) - 1:
                    break  # 14:50／pop 10:00 不形成新 BE1，随后走原规则。
                next_hhmm = expected[j + 1]
                next_bar = by_time[next_hhmm]
                signal = C.evaluate_bar(bar, state, rec["entry_price"], held, hhmm)
                state = {"armed": signal["armed"]}
                trace = {"code": code, "entry_date": entry_date, "board": rec["board"],
                         "signal_time": bar["time"], "next_bar_time": next_bar["time"],
                         "held_trading_day": held, **signal,
                         "rules": "|".join(signal["rules"]), "execution": "none",
                         "challenger_version": C.VERSION}
                if signal["rules"]:
                    if not C.next_bar_sell_feasible(bar, next_bar):
                        trace["execution"] = "locked_sell_skip"
                        traces.append(trace)
                        continue
                    trace["execution"] = "hypothetical_be1_next_open"
                    traces.append(trace)
                    result = {"h_price": float(next_bar["open"]), "h_exit_date": day,
                              "h_exit_time": next_bar["time"][11:16], "h_reason": C.RULE,
                              "h_signal_time": bar["time"], "h_price_source": "tushare_5min_be1_next_open",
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


def identity(rows, p1_map, predicate):
    selected = [r for r in rows if predicate(r)]
    checks = []
    for row in selected:
        expected = V3.as_h_row(p1_map[U.key(row)])
        checks.append(bool(np.isclose(row["h_price"], expected["h_price"])
                           and row["h_exit_date"] == expected["h_exit_date"]
                           and V3.hhmm(row["h_exit_time"]) == V3.hhmm(expected["h_exit_time"])
                           and row["h_reason"] == expected["h_reason"]))
    return {"n": len(selected), "pass": all(checks), "failed_n": checks.count(False)}


def intervention_stats(traces):
    return {
        "armed_events": sum(r.get("status") == "armed_this_bar" for r in traces),
        "be1_exit_events": sum(r.get("execution") == "hypothetical_be1_next_open" for r in traces),
        "locked_sell_skip_events": sum(r.get("execution") == "locked_sell_skip" for r in traces),
    }


def be1_audit(rows, traces):
    signals = {(r["code"], r["entry_date"], r["signal_time"]): r for r in traces
               if r.get("execution") == "hypothetical_be1_next_open"}
    output = []
    for row in rows:
        if row["h_reason"] != C.RULE:
            continue
        signal = signals.get((row["code"], row["entry_date"], row["h_signal_time"]))
        if signal is None:
            raise AssertionError(f"BE1 退出缺信号轨迹: {U.key(row)}")
        if signal["signal_time"] >= signal["next_bar_time"]:
            raise AssertionError(f"BE1 信号与成交时序错误: {U.key(row)}")
        output.append({
            "code": row["code"], "entry_date": row["entry_date"], "board": row["board"],
            "actual_exit_date": row["actual_exit_date"], "actual_reason": row["actual_reason"],
            "armed": signal["armed"], "arm_price": signal["arm_price"],
            "breakeven_floor": signal["breakeven_floor"], "signal_time": row["h_signal_time"],
            "next_bar_time": signal["next_bar_time"], "h_exit_date": row["h_exit_date"],
            "h_exit_time": row["h_exit_time"], "h_price": row["h_price"],
            "h_net": row["h_net"], "h_minus_p1_pp": row["h_minus_p1_pp"],
            "p1_exit_date": row["p1_exit_date"], "p1_exit_time": row["p1_exit_time"],
            "p1_price": row["p1_price"], "p1_reason": row["p1_reason"],
        })
    return output


def mean_without_max(values):
    values = [float(x) for x in values]
    if len(values) < 2:
        return None
    del values[int(np.argmax(values))]
    return float(np.mean(values))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rows = load_frozen_rows()
    calendar = B.load_calendar()
    decisions = B.load_close_decisions()
    frames = {code: B.load_bars(code) for code in sorted({r["code"] for r in rows})}
    raw, invalid, traces = replay_be1(rows, calendar, decisions, frames)
    p1_map = {U.key(r): r for r in rows}
    common = V3.enrich(raw, p1_map)
    if len(common) + len(invalid) != 42:
        raise AssertionError("BE1 有效与无效样本未完整覆盖冻结 42 键")

    identities = {
        "all_non_be1_exits": identity(common, p1_map, lambda r: r["h_reason"] != C.RULE),
        "pop": identity(common, p1_map, lambda r: r["actual_reason"] == "pop_sell"),
        "shared_p1_target": identity(common, p1_map, lambda r: r["h_reason"] == "p1_target_limit"),
    }
    summaries = {
        "p1": V3.summarize([V3.as_h_row(p1_map[U.key(r)]) for r in common], TIME_SPLIT),
        "be1": V3.summarize(common, TIME_SPLIT),
    }
    audit = be1_audit(common, traces)
    interventions = intervention_stats(traces)
    changed_days = len({r["actual_exit_date"] for r in common if r["h_reason"] == C.RULE})
    cmp = summaries["be1"]["groups"]["fresh"]["against_p1"]
    late_nonpop = V3.p1_comparison([r for r in common if r["entry_date"] > TIME_SPLIT
                                    and r["actual_reason"] != "pop_sell"])
    impact20 = summaries["be1"]["impacts"]["20"]["against_p1"]
    without_max = mean_without_max([r["h_minus_p1_pp"] for r in common])
    be1_mdd = summaries["be1"]["groups"]["fresh"]["against_a"].get("candidate_mdd_pp")
    p1_mdd = summaries["p1"]["groups"]["fresh"]["against_a"].get("candidate_mdd_pp")
    gates = {
        "common_fresh_42_and_valid": len(common) == 42 and not invalid,
        "interventions_ge_5_and_days_ge_3": interventions["be1_exit_events"] >= 5 and changed_days >= 3,
        "mean_positive": cmp.get("mean_pp") is not None and cmp["mean_pp"] > 0,
        "median_nonnegative": cmp.get("median_pp") is not None and cmp["median_pp"] >= 0,
        "cluster_t_ge_2": cmp.get("cluster_t") is not None and cmp["cluster_t"] >= 2,
        "worst_delta_ge_minus_2pp": cmp.get("min_pp") is not None and cmp["min_pp"] >= -2.0,
        "impact20_mean_positive": impact20.get("mean_pp") is not None and impact20["mean_pp"] > 0,
        "mdd_not_worse_than_p1_plus_0_5pp": (be1_mdd is not None and p1_mdd is not None
                                               and be1_mdd <= p1_mdd + 0.5),
        "late_nonpop_not_worse": late_nonpop.get("mean_pp") is not None and late_nonpop["mean_pp"] >= 0,
        "without_max_contribution_positive": without_max is not None and without_max > 0,
        "identity_and_causal_audit": all(x["pass"] for x in identities.values()),
    }
    passed = all(gates.values())
    verdict = "historical_mechanism_support_not_independent" if passed else "not_advanced_preregistered_gate_failed"
    generated_at = datetime.now().isoformat(timespec="seconds")
    input_paths = [COMMON, B.OUT / "p1_pairs.csv", PREREGISTERED,
                   ROOT / "core" / "osc_p1_armed_breakeven_be1.py",
                   B.DAILY_DIR / "index_sh000001.json"]
    input_paths += [B.MINS_DIR / f"{code}{B.suffix(code)}_5min.json"
                    for code in sorted({r["code"] for r in rows})]
    input_paths += [p for p in B.BOOK_DIR.glob("sells_close_2026-*.json") if p.stem[-10:] <= B.AS_OF]
    summary = {
        "generated_at": generated_at, "as_of_complete_day": B.AS_OF,
        "main_version": C.VERSION, "parent_version": C.PARENT_VERSION,
        "preregistered": str(PREREGISTERED.relative_to(ROOT)),
        "readiness": "historical_development_only_research",
        "production_change_authorized": False, "verdict": verdict,
        "historical_mechanism_support": passed,
        "independent_test": {"status": "no_independent_settled_samples",
                             "reserved_entry_start": C.RESERVED_ENTRY_START,
                             "historical_run_is_independent": False},
        "sample": {"frozen_common_fresh": 42, "valid": len(common), "invalid": len(invalid),
                   "source": str(COMMON.relative_to(ROOT))},
        "identity": identities, "interventions": interventions,
        "changed_actual_exit_days": changed_days,
        "arms": summaries, "late_nonpop_against_p1": late_nonpop,
        "without_max_contribution_mean_pp": without_max,
        "gates": gates, "config": C.config(), "config_sha256": U.config_hash(C.config()),
        "bias_checks": {
            "lookahead": "PASS：当前完成棒武装或出信号，下一棒open才成交；同棒不 armed+exit",
            "sample_alignment": "PASS：严格冻结42键，主比较BE1−P1，无当前开放账本混入",
            "pop_identity": identities["pop"],
            "unchanged_identity": identities["all_non_be1_exits"],
            "multiple_comparisons": "CONTROLLED：唯一BE1主臂，无参数网格、无事后消融",
            "oracle": "NOT_USED：事后高点未进入任何信号或成交价",
            "test_window": "NONE_FOR_HISTORY：2026-12-18起新入场结算才计入独立样本",
        },
        "input_manifest": {str(p.relative_to(ROOT)): B.sha256(p) for p in input_paths},
    }
    B.write_json(OUT / "summary.json", summary)
    B.write_json(OUT / "config.json", C.config())
    B.write_csv(OUT / "pairs.csv", common)
    B.write_csv(OUT / "signals.csv", traces)
    B.write_csv(OUT / "invalid.csv", invalid)
    B.write_csv(OUT / "be1_exit_audit.csv", audit)
    gate_lines = "\n".join(f"- {'PASS' if value else 'FAIL'} `{name}`" for name, value in gates.items())
    decision = f"""# OSC BE1 一次性历史重放裁决（机器生成）

> **{verdict}**；production_change_authorized=false。历史开发集，不是独立验证或交易指令。

- 冻结共同 fresh：{len(common)}／42；无效：{len(invalid)}。
- BE1 实际改变退出：{interventions['be1_exit_events']} 笔，覆盖真实 A 退出日：{changed_days}。
- BE1−P1：均值 {cmp.get('mean_pp', 0):+.3f}pp，中位 {cmp.get('median_pp', 0):+.3f}pp，最差 {cmp.get('min_pp', 0):+.3f}pp，聚簇 t={cmp.get('cluster_t')}。
- 20bp 后均值 {impact20.get('mean_pp', 0):+.3f}pp；去除最大正贡献后均值 {without_max:+.3f}pp。
- 晚期非 pop−P1：{late_nonpop.get('mean_pp', 0):+.3f}pp；BE1 MDD={be1_mdd:.3f}pp，P1 MDD={p1_mdd:.3f}pp。
- pop／共享 P1 目标／所有非 BE1 退出一致性：{all(x['pass'] for x in identities.values())}。

## 预注册闸门

{gate_lines}

**按预注册不调整 +2%、保本线、时点或增加过滤器；失败即停止该方向。**
"""
    (OUT / "decision.md").write_text(decision, encoding="utf-8")
    print(decision)
    print(f"产物：{OUT}")


if __name__ == "__main__":
    main()
