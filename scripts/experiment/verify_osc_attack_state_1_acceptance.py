"""Kimi 独立验收 ATTACK-STATE-1；不得导入被验 core/replay。"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.stats import spearmanr, ttest_1samp

ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / "t_io/validation/osc_attack_state_1_20261218"
REPLAY = ROOT / "t_io/validation/osc_attack_state_1_20261218_kimi_replay"
MINUTES = ROOT / "t_io/validation/osc_entry_quality_repair_20261218/minutes"
OUT = ROOT / "t_io/validation/osc_attack_state_1_acceptance_kimi"
CLOCKS = tuple(
    [f"09:{m:02d}" for m in range(35, 60, 5)]
    + [f"10:{m:02d}" for m in range(0, 60, 5)]
    + [f"11:{m:02d}" for m in range(0, 31, 5)]
    + [f"13:{m:02d}" for m in range(5, 60, 5)]
    + [f"14:{m:02d}" for m in range(0, 51, 5)]
)
FACTORS = {
    "F1_breakout_hold_30m": ("breakout_hold_30m", 1),
    "F2_hh_hl_state_30m": ("hh_hl_state_30m", 1),
    "F3_attack_efficiency_30m": ("attack_efficiency_30m", 1),
    "F4_no_new_high_bars": ("no_new_high_bars", -1),
    "F5_attack_score": ("attack_score", 1),
    "F6_attack_score_delta_30m": ("attack_score_delta_30m", 1),
}
NUMERIC_FIELDS = (
    "entry_reference", "H_t", "close", "breakout_hold_30m", "hh_hl_state_30m",
    "attack_efficiency_30m", "no_new_high_bars", "attack_score", "attack_score_delta_30m",
    "forward_close_return_30m", "forward_high_return_30m", "forward_adverse_from_high_30m",
)


def read_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sha(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def suffix(code: str):
    return "SH" if code.startswith(("5", "6", "9")) else "SZ"


def close_enough(a, b, tolerance=2e-11):
    return math.isclose(float(a), float(b), rel_tol=1e-10, abs_tol=tolerance)


def independent_ic(rows, field):
    if len(rows) < 2:
        return None
    x = [float(r[field]) for r in rows]
    y = [float(r["forward_close_return_30m"]) for r in rows]
    if len(set(x)) < 2 or len(set(y)) < 2:
        return None
    value = float(spearmanr(x, y).statistic)
    return value if math.isfinite(value) else None


def bh_qvalues(pvalues):
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    result = [1.0] * m
    running = 1.0
    for rank0 in range(m - 1, -1, -1):
        index = order[rank0]
        rank = rank0 + 1
        running = min(running, pvalues[index] * m / rank)
        result[index] = min(1.0, running)
    return result


def main():
    checks = {}

    # 配置与输入哈希。
    config = json.loads((ART / "config.json").read_text(encoding="utf-8"))
    cfg = {k: v for k, v in config.items() if k != "config_sha256"}
    raw = json.dumps(cfg, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    cfg_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    assert cfg_hash == config["config_sha256"] == "fe48270f73d9b2c2cf51f9bb6660da9f52f529c62a6f6fa368c6410a6e20887e"
    manifest = json.loads((ART / "input_manifest.json").read_text(encoding="utf-8"))
    file_hashes = 0
    for rel, expected in manifest["files"].items():
        if isinstance(expected, str) and len(expected) == 64 and "/" in rel:
            assert sha(ROOT / rel) == expected, rel
            file_hashes += 1
    assert file_hashes >= 14
    checks["config_and_manifest"] = {"config_hash": True, "file_hashes": file_hashes}

    # 严格候选与覆盖集合。
    candidates = read_csv(ROOT / "t_io/validation/osc_entry_quality_discovery_20261218_repaired/candidate_panel.csv")
    outcomes = read_csv(ROOT / "t_io/validation/osc_entry_quality_discovery_20261218_repaired/outcome_panel.csv")
    coverage_summary = json.loads((ROOT / "t_io/validation/osc_entry_quality_discovery_20261218_repaired/coverage_summary.json").read_text(encoding="utf-8"))
    strict_dates = set(coverage_summary["strict_pit_complete_day_dates"])
    outcome_map = {(r["date"], r["code"]): r for r in outcomes}
    expected_keys = {(r["date"], r["code"]) for r in candidates if r["date"] in strict_dates
                     and outcome_map.get((r["date"], r["code"]), {}).get("outcome_status") == "closed_data_complete"}
    coverage = read_csv(ART / "coverage_by_candidate.csv")
    coverage_keys = {(r["entry_date"], r["code"]) for r in coverage}
    assert len(strict_dates) == 23 and len(expected_keys) == len(coverage_keys) == 513
    assert expected_keys == coverage_keys and len(coverage) == 513
    for row in coverage:
        source = outcome_map[(row["entry_date"], row["code"])]
        assert row["outcome_status"] == "closed_data_complete"
        assert row["outcome_exit_date"] == source["exit_date"]
        assert row["outcome_exit_reason"] == source["exit_reason"]
        candidate = next(r for r in candidates if r["date"] == row["entry_date"] and r["code"] == row["code"])
        assert close_enough(row["reference_price"], candidate["entry_price"])
        assert row["reference_price_source"] == candidate["entry_price_source"]
    valid_paths = [r for r in coverage if r["path_status"] == "valid"]
    invalid_paths = [r for r in coverage if r["path_status"] != "valid"]
    reasons = Counter(r["invalid_reason"] for r in invalid_paths)
    assert len(valid_paths) == 383 and len(invalid_paths) == 130
    assert reasons["insufficient_future_calendar_days_for_D1_D5"] == 127
    assert sum(v for k, v in reasons.items() if k.startswith("missing_bars:")) == 3
    assert len(read_csv(ART / "invalid_samples.csv")) == 130
    checks["candidate_coverage"] = {
        "strict_dates": 23, "candidates": 513, "valid_paths": 383,
        "invalid_paths": 130, "invalid_reasons": dict(reasons),
    }

    # 从统一 overlay 独立重建全部状态事件；不调用被验特征函数。
    submitted_rows = read_csv(ART / "state_events.csv")
    submitted = {}
    for row in submitted_rows:
        key = (row["candidate_code"], row["entry_date"], row["event_time"])
        assert key not in submitted, key
        submitted[key] = row
    assert len(submitted) == 31059

    overlay_cache = {}
    generated = {}
    per_path_events = {}
    for path_row in valid_paths:
        code = path_row["code"]
        entry_date = path_row["entry_date"]
        if code not in overlay_cache:
            overlay_cache[code] = json.loads((MINUTES / f"{code}.{suffix(code)}_5min.json").read_text(encoding="utf-8"))["rows"]
        rows = overlay_cache[code]
        required_days = json.loads(path_row["required_dates"])
        day_maps = {}
        for day in required_days:
            day_rows = [r for r in rows if str(r.get("time", "")).startswith(day)]
            by_clock = {str(r["time"])[11:16]: r for r in day_rows}
            assert len(by_clock) == len(day_rows)
            assert all(clock in by_clock for clock in CLOCKS), (code, entry_date, day)
            day_maps[day] = [by_clock[clock] for clock in CLOCKS]
        flat = []
        for day in required_days:
            for di, bar in enumerate(day_maps[day]):
                flat.append((day, di, bar))
        running_high = None
        last_new_high = None
        armed = False
        running_series = []
        scores = [None] * len(flat)
        path_events = []
        for i, (day, di, bar) in enumerate(flat):
            high = float(bar["high"])
            close = float(bar["close"])
            if running_high is None or high > running_high:
                running_high = high
                last_new_high = i
            running_series.append(running_high)
            if running_high >= float(path_row["reference_price"]) * 1.02:
                armed = True
            if not armed or di < 6:
                continue
            no_new_high = i - last_new_high
            f1 = close / running_series[i - 6] - 1.0
            six = [flat[j][2] for j in range(i - 5, i + 1)]
            hh = max(float(b["high"]) for b in six[3:]) > max(float(b["high"]) for b in six[:3])
            hl = min(float(b["low"]) for b in six[3:]) > min(float(b["low"]) for b in six[:3])
            f2 = int(hh) + int(hl)
            net = close - float(flat[i - 6][2]["close"])
            path = sum(abs(float(flat[j][2]["close"]) - float(flat[j - 1][2]["close"]))
                       for j in range(i - 5, i + 1))
            if path <= 0:
                continue
            f3 = net / path
            score = (max(-1.0, min(1.0, f1 / 0.02)) + f2 / 2.0 + f3 + math.exp(-no_new_high / 6.0)) / 4.0
            scores[i] = score
            if di < 12 or scores[i - 6] is None or di + 6 >= len(CLOCKS):
                continue
            future = [flat[j][2] for j in range(i + 1, i + 7)]
            future_close = float(future[-1]["close"])
            future_high = max(float(b["high"]) for b in future)
            future_low = min(float(b["low"]) for b in future)
            event = {
                "candidate_code": code, "entry_date": entry_date, "event_date": day,
                "event_time": str(bar["time"]), "day_bar_idx": di, "global_bar_idx": i,
                "entry_reference": float(path_row["reference_price"]), "H_t": running_high,
                "close": close, "breakout_hold_30m": f1, "HH": hh, "HL": hl,
                "hh_hl_state_30m": f2, "attack_efficiency_30m": f3,
                "no_new_high_bars": no_new_high,
                "profit_no_progress": close > float(path_row["reference_price"]) and no_new_high >= 6,
                "attack_score": score, "attack_score_delta_30m": score - scores[i - 6],
                "forward_close_return_30m": future_close / close - 1.0,
                "forward_high_return_30m": future_high / close - 1.0,
                "forward_adverse_from_high_30m": 1.0 - future_low / running_high,
                "forward_new_high_30m": future_high > running_high,
            }
            key = (code, entry_date, event["event_time"])
            assert key not in generated, key
            generated[key] = event
            path_events.append(event)
        per_path_events[(code, entry_date)] = len(path_events)

    assert set(generated) == set(submitted), (len(generated), len(submitted), list(set(generated) ^ set(submitted))[:5])
    for key, expected in generated.items():
        actual = submitted[key]
        for field in NUMERIC_FIELDS:
            assert close_enough(actual[field], expected[field]), (key, field, actual[field], expected[field])
        for field in ("HH", "HL", "profit_no_progress", "forward_new_high_30m"):
            assert (actual[field].lower() == "true") == expected[field], (key, field)
        assert int(actual["day_bar_idx"]) == expected["day_bar_idx"]
        assert int(actual["global_bar_idx"]) == expected["global_bar_idx"]
        assert actual["feature_status"] == "valid"
    independent_events = list(generated.values())
    checks["raw_event_rebuild"] = {
        "events_exact_match": len(generated), "paths_with_events": sum(1 for n in per_path_events.values() if n > 0),
        "independent_paths": len({(r["candidate_code"], r["entry_date"]) for r in independent_events}),
        "entry_dates": len({r["entry_date"] for r in independent_events}),
        "event_clusters": len({(r["candidate_code"], r["entry_date"], r["event_date"]) for r in independent_events}),
        "numeric_and_label_fields_checked_per_event": len(NUMERIC_FIELDS) + 4,
    }
    assert checks["raw_event_rebuild"]["paths_with_events"] == 257
    assert checks["raw_event_rebuild"]["entry_dates"] == 18
    assert checks["raw_event_rebuild"]["event_clusters"] == 1138

    # 用独立事件重新计算 pooled、入场日聚簇 IC、t/p、时间块、去最大日及 BH。
    report_summary = {r["factor"]: r for r in read_csv(ART / "factor_summary.csv")}
    daily_submitted = {(r["factor"], r["entry_date"]): r for r in read_csv(ART / "factor_daily_ic.csv")}
    recomputed = {}
    pvalues = []
    for factor, (field, expected_sign) in FACTORS.items():
        pooled = independent_ic(independent_events, field)
        dates = sorted({r["entry_date"] for r in independent_events})
        daily = {date: independent_ic([r for r in independent_events if r["entry_date"] == date], field)
                 for date in dates}
        daily = {date: ic for date, ic in daily.items() if ic is not None}
        ics = list(daily.values())
        mean_ic = float(np.mean(ics))
        median_ic = float(np.median(ics))
        t_value = float(np.mean(ics) / (np.std(ics, ddof=1) / math.sqrt(len(ics))))
        p_value = float(ttest_1samp(ics, 0.0).pvalue)
        pvalues.append(p_value)
        report = report_summary[factor]
        assert close_enough(report["pooled_spearman_ic"], pooled, 1e-9)
        assert close_enough(report["entry_date_mean_ic"], mean_ic, 1e-9)
        assert close_enough(report["entry_date_median_ic"], median_ic, 1e-9)
        assert close_enough(report["cluster_t"], t_value, 1e-8)
        assert close_enough(report["cluster_p_two_sided"], p_value, 1e-9)
        for date, ic in daily.items():
            assert close_enough(daily_submitted[(factor, date)]["spearman_ic"], ic, 1e-9)
        max_date = max(daily, key=lambda date: expected_sign * daily[date])
        remaining = [ic for date, ic in daily.items() if date != max_date]
        excl_mean = float(np.mean(remaining))
        blocks = {}
        for name, start, end in (("E1", "2026-10-19", "2026-11-13"),
                                 ("E2", "2026-11-16", "2026-11-27"),
                                 ("E3", "2026-11-30", "2026-12-17")):
            vals = [ic for date, ic in daily.items() if start <= date <= end]
            blocks[name] = float(np.mean(vals))
            assert close_enough(report[f"block_{name}_mean_ic"], blocks[name], 1e-9)
        late_vals = [ic for date, ic in daily.items() if date > "2026-11-24"]
        late_mean = float(np.mean(late_vals))
        recomputed[factor] = {
            "pooled_ic": pooled, "entry_date_mean_ic": mean_ic, "entry_date_median_ic": median_ic,
            "cluster_t": t_value, "p": p_value, "blocks": blocks, "late_mean_ic": late_mean,
            "excl_max_date": max_date, "excl_max_mean_ic": excl_mean,
            "daily_direction_ok": mean_ic * expected_sign > 0,
            "late_direction_ok": late_mean * expected_sign >= 0,
            "excl_max_direction_ok": excl_mean * expected_sign > 0,
            "block_matches": sum(value * expected_sign > 0 for value in blocks.values()),
            "direction_win_rate": sum(ic * expected_sign > 0 for ic in ics) / len(ics),
        }
        assert close_enough(report["excl_max_entry_date_mean_ic"], excl_mean, 1e-9)
        assert close_enough(report["late_mean_ic"], late_mean, 1e-9)
        assert close_enough(report["direction_win_rate"], recomputed[factor]["direction_win_rate"], 1e-9)
    qvalues = bh_qvalues(pvalues)
    corrected_nominations = []
    for (factor, (_, expected_sign)), qvalue in zip(FACTORS.items(), qvalues):
        item = recomputed[factor]
        item["q"] = qvalue
        assert close_enough(report_summary[factor]["fdr_q_bh"], qvalue, 1e-9)
        # 按正文保守口径：主方向必须看入场日聚簇 IC，而非 pooled 事件 IC。
        conservative_conditions = {
            "daily_direction": item["daily_direction_ok"],
            "fdr": qvalue <= 0.10,
            "blocks": item["block_matches"] >= 2,
            "late": item["late_direction_ok"],
            "excl_max": item["excl_max_direction_ok"],
        }
        item["conservative_conditions_without_old_overlap"] = conservative_conditions
        if all(conservative_conditions.values()):
            corrected_nominations.append(factor)
        assert not item["daily_direction_ok"], (factor, item)
    assert corrected_nominations == []
    checks["independent_statistics"] = recomputed
    checks["corrected_gate"] = {
        "primary_direction_basis": "entry_date_clustered_mean_ic",
        "nominations_before_old_overlap_gate": corrected_nominations,
        "all_six_primary_directions_fail": True,
    }

    # 无提名必须停止，B 阶段绩效不可存在；重放须确定性一致。
    nominations = json.loads((ART / "factor_nominations.json").read_text(encoding="utf-8"))
    summary = json.loads((ART / "summary.json").read_text(encoding="utf-8"))
    replay_summary = json.loads((REPLAY / "summary.json").read_text(encoding="utf-8"))
    assert nominations["factor_nominations"] == [] and nominations["a_stage_status"] == "DISCOVERY_NEGATIVE"
    assert summary["status"] == replay_summary["status"] == "DISCOVERY_NEGATIVE"
    assert summary["b_stage"]["ran"] is False
    assert summary["performance_executed"] is False and summary["performance"] is None
    assert summary["formal_challenger_authorized"] is False and summary["production_change_authorized"] is False
    for name in ("signals.csv", "pairs.csv", "exit_audit.csv", "ablation_pairs.csv"):
        assert read_csv(ART / name) == [], name
    original_digest = (ART / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
    replay_digest = (REPLAY / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
    assert original_digest == "bfdd398f6440b6e773c69764381d77aa50f7b964b06e9d39aafc5455b516dff8"
    # 严格确定性失败单独记录；同时检查重放是否只有数值尾差而非关键结论变化。
    replay_rows = read_csv(REPLAY / "state_events.csv")
    replay_events = {(r["candidate_code"], r["entry_date"], r["event_time"]): r for r in replay_rows}
    assert len(replay_events) == len(replay_rows) == len(submitted)
    assert set(replay_events) == set(submitted)
    max_replay_float_delta = 0.0
    for key, original in submitted.items():
        replay = replay_events[key]
        for field in NUMERIC_FIELDS:
            delta = abs(float(original[field]) - float(replay[field]))
            max_replay_float_delta = max(max_replay_float_delta, delta)
            assert delta <= 1e-10, (key, field, delta)
        for field in ("HH", "HL", "profit_no_progress", "forward_new_high_30m"):
            assert original[field].lower() == replay[field].lower()
    checks["stop_and_replay"] = {
        "nominations": [], "performance_csv_rows": 0, "performance_executed": False,
        "deterministic_digest_original": original_digest,
        "deterministic_digest_replay": replay_digest,
        "deterministic_digest_exact_match": original_digest == replay_digest,
        "state_event_key_set_exact_match": True,
        "state_event_max_abs_float_delta": max_replay_float_delta,
        "numeric_reproduction_within_1e-10": True,
        "production_change_authorized": False,
    }

    result = {
        "verdict": "RETURN_FOR_FIX",
        "substantive_research_verdict": "ACCEPT_DISCOVERY_NEGATIVE",
        "mechanism_verdict": "CURRENT_SIX_DEFINITIONS_NOT_NOMINATED_AS1_NOT_TESTED",
        "fix_findings": [
            "factor_nominations.primary_direction_matches_expected uses pooled IC; conservative entry-date mean IC gives zero nominations for all six even before old-overlap gate",
            "original and independent replay deterministic digests differ although event keys and numeric values reproduce within 1e-10; repeat-run determinism claim and test need correction",
        ],
        "old_indicator_series_independently_rebuilt": False,
        "old_overlap_not_decision_critical": "all six fail clustered primary direction; old-overlap cannot rescue any factor",
        "checks": checks,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "acceptance_summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "verdict": result["verdict"], "events": len(generated), "paths": 257,
        "corrected_nominations": corrected_nominations,
        "daily_direction": {f: recomputed[f]["daily_direction_ok"] for f in FACTORS},
        "qvalues": {f: recomputed[f]["q"] for f in FACTORS},
        "output": str(OUT / "acceptance_summary.json"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
