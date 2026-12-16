# -*- coding: utf-8 -*-
"""OSC V3：纯 P1、非 pop 残差 R2/R3 与独立分批重放。"""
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
from core import osc_p1_residual_v3 as C  # noqa: E402
from core import osc_highpoint_engine as H  # noqa: E402
from scripts.experiment import osc_highpoint_engine_replay_20261216 as V0  # noqa: E402
from scripts.experiment import osc_highpoint_challenger_v1_replay_20261216 as U  # noqa: E402
from scripts.experiment import osc_profit_protection_replay_20261216 as B  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_p1_residual_v3_20261216"
ARMS = ("full", "r2_only", "r3_only")
P1_STRING_FIELDS = set(U.STRING_FIELDS) | {
    "p1_exit_date", "p1_exit_time", "p1_reason", "p1_price_source",
    "p1_same_day_baseline_assumption",
}


def load_p1():
    with (B.OUT / "p1_pairs.csv").open(encoding="utf-8-sig", newline="") as f:
        raw = list(csv.DictReader(f))
    rows = []
    for source in raw:
        row = {}
        for k, value in source.items():
            if k in P1_STRING_FIELDS:
                row[k] = value
            elif value in (None, ""):
                row[k] = None
            else:
                try:
                    value = float(value)
                    row[k] = value if np.isfinite(value) else None
                except (TypeError, ValueError, OverflowError):
                    row[k] = value
        rows.append(row)
    return rows


def hhmm(value):
    text = str(value or "")
    return text[11:16] if len(text) >= 16 else text[:5]


def as_h_row(row):
    reason = "p1_target_limit" if row["p1_reason"] == "target_limit" else "original_" + row["p1_reason"]
    return {**row, "h_price": row["p1_price"], "h_exit_date": row["p1_exit_date"],
            "h_exit_time": row["p1_exit_time"], "h_reason": reason,
            "h_price_source": row["p1_price_source"], "h_net": row["p1_net"],
            "h_delta_pp": row["p1_delta_pp"], "h_minus_p1_pp": 0.0,
            "impact_weight": 0.0}


def partial_row(row):
    item = as_h_row(row)
    if row["p1_reason"] == "target_limit":
        px = C.partial_exit_price(row["p1_price"], row["a_price"])
        item.update(h_price=px, h_exit_date=row["actual_exit_date"], h_exit_time="mixed",
                    h_reason="partial50_target_original", h_price_source="50%p1_limit+50%actual_A",
                    impact_weight=C.PARTIAL_TARGET_WEIGHT,
                    partial_target_leg_price=row["p1_price"], partial_original_leg_price=row["a_price"])
        item["h_net"] = px / row["entry_price"] - 1 - B.COST
        item["h_delta_pp"] = 100 * (item["h_net"] - row["a_net"])
        item["h_minus_p1_pp"] = 100 * (item["h_net"] - row["p1_net"])
    return item


def target_result(bar, rec, day):
    px, tm = B.limit_fill([bar], rec["target_price"])
    if px is None:
        return None
    return {"h_price": px, "h_exit_date": day, "h_exit_time": tm[11:16],
            "h_reason": "p1_target_limit", "h_signal_time": None,
            "h_price_source": "tushare_5min_p1_limit", "h_same_day_baseline_assumption": False}


def replay_residual(rows, calendar, decisions, eod, frames, mode):
    idx = {d: i for i, d in enumerate(calendar)}
    valid, invalid, traces = [], [], []
    for rec in rows:
        code, entry_date, actual_exit = rec["code"], rec["entry_date"], rec["actual_exit_date"]
        records = frames[code].to_dict("records")
        by_time = {r["time"]: (i, r) for i, r in enumerate(records)}
        pop = rec["actual_reason"] == "pop_sell"
        state, result, failure = {}, None, None
        for day_i in range(idx[entry_date] + 1, idx[actual_exit] + 1):
            day = calendar[day_i]
            is_pop_day = pop and day == actual_exit
            expected = B.expected_times(pop_day=is_pop_day)
            missing = [t for t in expected if f"{day} {t}:00" not in by_time]
            if missing:
                failure = {"status": "invalid_coverage", "detail": f"{day} 缺5分钟棒 {len(missing)}个"}
                break
            sector = V0.sector_at(eod, calendar, day, rec["board"])
            held = day_i - idx[entry_date]
            for j, hhmm in enumerate(expected):
                key = f"{day} {hhmm}:00"
                pos, bar = by_time[key]
                # 前棒残差已在上一循环以本棒 open 结算；本棒先检查 P1 目标。
                result = target_result(bar, rec, day)
                if result is not None:
                    traces.append({"code": code, "entry_date": entry_date, "signal_time": key,
                                   "execution": "p1_target_limit", "p1_limit_price": result["h_price"],
                                   "challenger_mode": mode})
                    break
                if j == len(expected) - 1:
                    break  # 14:50/10:00 不再形成新残差信号，随后走原规则。
                next_key = f"{day} {expected[j + 1]}:00"
                _, next_bar = by_time[next_key]
                prev = records[pos - 1] if pos > 0 else None
                early = held == 1 and hhmm < "10:00"
                if not early and (int(bar["history_n"]) < H.DEFAULT_CONFIG["warmup_bars"]
                                  or not np.isfinite(bar["atr14"])):
                    failure = {"status": "insufficient_warmup", "detail": f"{key} 残差指标预热不足"}
                    break
                signal = C.evaluate_residual_bar(bar, prev, state, sector, rec["entry_price"],
                                                 rec["target_pct"], held, hhmm, mode=mode)
                state = {"armed": signal["armed"], "peak_price": signal["peak_price"]}
                trace = {"code": code, "entry_date": entry_date, "signal_time": key,
                         "next_bar_time": next_key, "sector_eod_date": sector.get("as_of"),
                         **{k: v for k, v in signal.items() if k != "rules"},
                         "rules": "|".join(signal["rules"]), "execution": "none",
                         "p1_limit_hit": False}
                if signal["rules"]:
                    if not C.next_bar_sell_feasible(bar, next_bar):
                        trace["execution"] = "locked_sell_skip"
                        traces.append(trace)
                        continue
                    trace["execution"] = "hypothetical_residual_next_open"
                    traces.append(trace)
                    result = {"h_price": float(next_bar["open"]), "h_exit_date": day,
                              "h_exit_time": next_bar["time"][11:16], "h_reason": signal["signal"],
                              "h_signal_time": key, "h_price_source": "tushare_5min_residual_next_open",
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
            invalid.append({**rec, "arm": C.VERSIONS[mode], **failure})
            continue
        if result is None:
            invalid.append({**rec, "arm": C.VERSIONS[mode], "status": "invalid_coverage",
                            "detail": "未形成可结算反事实退出"})
            continue
        h_net = result["h_price"] / rec["entry_price"] - 1 - B.COST
        valid.append({**rec, **result, "h_net": h_net,
                      "h_delta_pp": 100 * (h_net - rec["a_net"]),
                      "impact_weight": 1.0 if str(result["h_reason"]).startswith("EXIT_") else 0.0})
    return valid, invalid, traces


def with_impact(rows, bps):
    out = []
    for row in rows:
        item = dict(row)
        px = row["h_price"] * (1.0 - row.get("impact_weight", 0.0) * bps / 10000.0)
        item["h_net"] = px / row["entry_price"] - 1 - B.COST
        item["h_delta_pp"] = 100 * (item["h_net"] - row["a_net"])
        item["h_minus_p1_pp"] = 100 * (item["h_net"] - row["p1_net"])
        out.append(item)
    return out


def p1_comparison(rows):
    if not rows:
        return {"n": 0}
    deltas = np.asarray([r["h_minus_p1_pp"] for r in rows])
    by_day = {}
    for row in rows:
        by_day.setdefault(row["actual_exit_date"], []).append(row["h_minus_p1_pp"])
    day_means = [float(np.mean(by_day[d])) for d in sorted(by_day)]
    return {"n": len(rows), "mean_pp": float(deltas.mean()), "median_pp": float(np.median(deltas)),
            "min_pp": float(deltas.min()), "max_pp": float(deltas.max()),
            "better_n": int((deltas > 0).sum()), "worse_n": int((deltas < 0).sum()),
            "unchanged_n": int((deltas == 0).sum()), "cluster_days": len(day_means),
            "cluster_t": B.tstat(day_means)}


def enrich(rows, p1_map):
    out = []
    for row in rows:
        p1 = p1_map[U.key(row)]
        out.append({**row, "p1_net": p1["p1_net"],
                    "h_minus_p1_pp": 100 * (row["h_net"] - p1["p1_net"])})
    return out


def summarize(rows, split_date):
    groups = {}
    for name, pred in (("fresh", lambda r: True),
                       ("pop", lambda r: r["actual_reason"] == "pop_sell"),
                       ("nonpop", lambda r: r["actual_reason"] != "pop_sell"),
                       ("consumer", lambda r: r["board"] == "大消费")):
        subset = [r for r in rows if pred(r)]
        groups[name] = {"against_a": B.metrics(subset, "h"), "against_p1": p1_comparison(subset)}
    early = [r for r in rows if split_date and r["entry_date"] <= split_date]
    late = [r for r in rows if split_date and r["entry_date"] > split_date]
    reasons = {reason: {"against_a": B.metrics([r for r in rows if r["h_reason"] == reason], "h"),
                        "against_p1": p1_comparison([r for r in rows if r["h_reason"] == reason])}
               for reason in sorted({r["h_reason"] for r in rows})}
    return {"groups": groups,
            "temporal": {"split_date": split_date,
                         "early": {"against_a": B.metrics(early, "h"), "against_p1": p1_comparison(early)},
                         "late": {"against_a": B.metrics(late, "h"), "against_p1": p1_comparison(late)}},
            "impacts": {str(bps): {"against_a": B.metrics(with_impact(rows, bps), "h"),
                                   "against_p1": p1_comparison(with_impact(rows, bps))}
                        for bps in (0, 10, 20)},
            "by_reason": reasons}


def intervention_stats(traces):
    residual = [r for r in traces if r.get("execution") == "hypothetical_residual_next_open"]
    return {"residual_exit_events": len(residual),
            "residual_r2_events": sum(r.get("signal") == "EXIT_TREND_BREAK" for r in residual),
            "residual_r3_events": sum(r.get("signal") == "EXIT_SECTOR_BREAK" for r in residual),
            "locked_sell_skip_events": sum(r.get("execution") == "locked_sell_skip" for r in traces)}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    calendar = B.load_calendar()
    rows, baseline_invalid, open_rows, book = B.baseline_rows(calendar)
    decisions, eod = B.load_close_decisions(), V0.load_eod(calendar)
    frames = {code: V0.load_bars(code) for code in sorted({r["code"] for r in rows})}
    p1_raw = load_p1()
    p1_map = {U.key(r): r for r in p1_raw}
    raw = {"p1": [as_h_row(r) for r in p1_raw], "partial": [partial_row(r) for r in p1_raw]}
    p1_summary = B.read_json(B.OUT / "summary.json", {}) or {}
    p1_invalid = (p1_summary.get("p1") or {}).get("invalid")
    invalid_counts, traces_by_arm = {"p1": p1_invalid, "partial": p1_invalid}, {}
    for mode in ARMS:
        valid, invalid, traces = replay_residual(rows, calendar, decisions, eod, frames, mode)
        raw[mode], traces_by_arm[mode] = valid, traces
        invalid_counts[mode] = len(invalid)
        B.write_csv(OUT / f"pairs_{mode}.csv", valid)
        B.write_csv(OUT / f"signals_{mode}.csv", traces)
        B.write_csv(OUT / f"invalid_{mode}.csv", baseline_invalid + invalid)

    fresh_sets = [{U.key(r) for r in arm if r["freshness"] == "fresh"} for arm in raw.values()]
    common_keys = set.intersection(*fresh_sets)
    common = {arm: enrich([r for r in values if U.key(r) in common_keys], p1_map)
              for arm, values in raw.items()}
    v0_summary = B.read_json(V0.OUT / "summary.json", {}) or {}
    split_date = (v0_summary.get("temporal_robustness") or {}).get("split_date")
    configs = {mode: C.config_for(mode) for mode in ARMS}
    configs["partial"] = C.partial_config()

    pop_identity, target_identity = {}, {}
    for mode in ARMS:
        pop_rows = [r for r in common[mode] if r["actual_reason"] == "pop_sell"]
        pop_identity[mode] = all(np.isclose(r["h_price"], p1_map[U.key(r)]["p1_price"])
                                 and r["h_exit_date"] == p1_map[U.key(r)]["p1_exit_date"]
                                 and hhmm(r["h_exit_time"]) == hhmm(p1_map[U.key(r)]["p1_exit_time"])
                                 for r in pop_rows)
        target_rows = [r for r in common[mode] if r["h_reason"] == "p1_target_limit"]
        target_identity[mode] = all(np.isclose(r["h_price"], p1_map[U.key(r)]["p1_price"])
                                    and r["h_exit_date"] == p1_map[U.key(r)]["p1_exit_date"]
                                    and hhmm(r["h_exit_time"]) == hhmm(p1_map[U.key(r)]["p1_exit_time"])
                                    for r in target_rows)
    assert all(pop_identity.values()) and all(target_identity.values())
    for row in common["partial"]:
        if row["h_reason"] == "partial50_target_original":
            expected = C.partial_exit_price(row["p1_price"], row["a_price"])
            assert np.isclose(row["h_price"], expected)

    summaries = {}
    for arm in raw:
        summaries[arm] = {"version": ("candidate_37_P1" if arm == "p1" else
                                      C.PARTIAL_VERSION if arm == "partial" else C.VERSIONS[arm]),
                          "valid_raw": len(raw[arm]),
                          "invalid": invalid_counts.get(arm),
                          "common_fresh_n": len(common[arm]),
                          "interventions": intervention_stats(traces_by_arm.get(arm, [])),
                          **summarize(common[arm], split_date)}
    generated_at = datetime.now().isoformat(timespec="seconds")
    summary = {
        "generated_at": generated_at, "as_of_complete_day": V0.AS_OF,
        "main_challenger": "full", "main_version": C.VERSION,
        "preregistered": "doc/research/2026-12-16_OSC高点捕捉引擎_V3_P1残差与分批预注册.md",
        "readiness": "working_draft_research_only", "production_change_authorized": False,
        "independent_test": {"status": "no_new_settled_samples_as_of_preregistration",
                             "reserved_entry_start": "2026-12-16", "historical_run_is_independent": False},
        "baseline": {"structured_closed": len(rows), "invalid": len(baseline_invalid),
                     "open_censored": len(open_rows), "ledger_updated_at": book.get("updated_at")},
        "common_fresh_n": len(common_keys), "pop_p1_identity_pass": pop_identity,
        "shared_target_identity_pass": target_identity, "arms": summaries,
        "configs": configs, "config_sha256": {m: U.config_hash(c) for m, c in configs.items()},
        "bias_checks": {
            "lookahead": "PASS：P1目标优先，当前棒未触目标才形成残差，下一棒open执行",
            "sample_alignment": "PASS：P1/残差/分批共同有效fresh交集，全部逐仓配对P1",
            "pop_identity": "PASS：残差臂真实pop及共享P1目标均与纯P1同价同日同时",
            "partial_accounting": "PASS：50%目标腿+50%原规则腿，非两个全仓收益；未模拟整手和最低佣金",
            "multiple_comparisons": "CONTROLLED：full为残差主臂，r2/r3仅消融，partial独立评价",
            "test_window": "NONE_FOR_HISTORY：保留新入场结算样本，不冒充独立",
        },
        "input_manifest": {str(p.relative_to(ROOT)): B.sha256(p) for p in (
            B.BOOK_DIR / "positions.json", B.SUMMARY_FP, B.DAILY_DIR / "index_sh000001.json",
            ROOT / "core" / "osc_highpoint_engine.py", ROOT / "core" / "osc_p1_residual_v3.py",
            B.OUT / "p1_pairs.csv")},
    }
    B.write_json(OUT / "summary.json", summary)
    B.write_json(OUT / "config.json", configs)
    for arm in raw:
        B.write_csv(OUT / f"common_{arm}.csv", common[arm])
    B.write_csv(OUT / "open_censored.csv", open_rows)
    log = {"run_at": generated_at, "main_version": C.VERSION,
           "config_sha256": summary["config_sha256"], "as_of": V0.AS_OF,
           "common_fresh_n": len(common_keys),
           "arms": {a: {"fresh": summaries[a]["groups"]["fresh"],
                        "late": summaries[a]["temporal"]["late"],
                        "interventions": summaries[a]["interventions"]} for a in raw},
           "verdict": "historical_development_only_no_production_gate"}
    with (OUT / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(B.clean(log), ensure_ascii=False, allow_nan=False) + "\n")

    main_fresh = summaries["full"]["groups"]["fresh"]
    main_late = summaries["full"]["temporal"]["late"]
    partial_fresh = summaries["partial"]["groups"]["fresh"]
    decision = f"""# OSC V3 P1 残差与分批重放（机器生成）

- 共同 fresh {len(common_keys)}；pop/P1目标一致性审计通过。
- C1−P1 均值 {main_fresh['against_p1'].get('mean_pp', 0):+.3f}pp，中位 {main_fresh['against_p1'].get('median_pp', 0):+.3f}pp，最差 {main_fresh['against_p1'].get('min_pp', 0):+.3f}pp。
- C1−A 均值 {main_fresh['against_a'].get('delta_mean_pp', 0):+.3f}pp；晚期 C1−P1 {main_late['against_p1'].get('mean_pp', 0):+.3f}pp。
- S1 分批−P1 均值 {partial_fresh['against_p1'].get('mean_pp', 0):+.3f}pp，最差 {partial_fresh['against_p1'].get('min_pp', 0):+.3f}pp。
- **历史开发集，不接生产，不是交易指令。**
"""
    (OUT / "decision.md").write_text(decision, encoding="utf-8")
    print(decision)
    print(f"产物：{OUT}")


if __name__ == "__main__":
    main()
