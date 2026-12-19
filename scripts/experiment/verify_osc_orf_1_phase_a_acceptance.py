# -*- coding: utf-8 -*-
"""Kimi 独立验收 OSC_ORF-1 阶段 A。

不导入 core/osc_orf_1.py、core/osc_orf_1_phase_a.py 或被验执行脚本。
直接读取阶段 0 正式 CSV、冻结日历和原始 5 分钟 overlay，重建标签、对照和统计。
只验收 TRAIN；绝不执行 VALIDATION、阶段 B 或生产链。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from scipy.stats import t as student_t

ROOT = Path(__file__).resolve().parents[2]
STAGE0 = ROOT / "t_io/validation/osc_orf_1_data_audit_20261218"
FORMAL = ROOT / "t_io/validation/osc_orf_1_phase_a_20261218"
REPLAY = ROOT / "t_io/validation/osc_orf_1_phase_a_kimi_replay_20261218"
OUT = ROOT / "t_io/validation/osc_orf_1_phase_a_kimi"
HIST = ROOT / "t_io/validation/osc_hist_replay1/hist1_20261218_005"
SIMULATION_TIME = "2026-12-17 23:59:59"
OPENING = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")
CLOCKS = tuple(
    [f"09:{m:02d}" for m in range(35, 60, 5)]
    + [f"10:{m:02d}" for m in range(0, 60, 5)]
    + [f"11:{m:02d}" for m in range(0, 31, 5)]
    + [f"13:{m:02d}" for m in range(5, 60, 5)]
    + [f"14:{m:02d}" for m in range(0, 51, 5)]
)
CLOCK_INDEX = {clock: i for i, clock in enumerate(CLOCKS)}
ACTION = tuple(clock for clock in CLOCKS if clock <= "14:35")
D1_STATE = tuple(clock for clock in ACTION if clock >= "10:05")
TOL = 5e-12


def read_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def as_bool(value):
    return str(value).strip().lower() == "true"


def close_enough(actual, expected, tolerance=TOL):
    if actual is None or expected is None:
        return actual is None and expected is None
    return math.isclose(float(actual), float(expected), rel_tol=0.0, abs_tol=tolerance)


def block_for(date):
    if "2026-10-19" <= date <= "2026-11-13":
        return "E1"
    if "2026-11-16" <= date <= "2026-11-27":
        return "E2"
    if "2026-11-30" <= date <= "2026-12-17":
        return "E3"
    return None


def valid_bar(bar):
    values = {}
    for field in ("open", "high", "low", "close"):
        value = finite((bar or {}).get(field))
        if value is None or value <= 0:
            return None
        values[field] = value
    if values["high"] < values["low"]:
        return None
    if not values["low"] <= values["open"] <= values["high"]:
        return None
    if not values["low"] <= values["close"] <= values["high"]:
        return None
    return values


def unique_valid(by_key, date, clock):
    rows = by_key.get(f"{date} {clock}") or []
    if len(rows) != 1:
        return None
    return valid_bar(rows[0])


class IndependentReconstruction:
    def __init__(self):
        self.events = sorted(read_csv(STAGE0 / "orf_events.csv"),
                             key=lambda row: (row["entry_date"], row["event_time"], row["code"]))
        self.candidates = sorted(read_csv(STAGE0 / "opening_range_coverage.csv"),
                                 key=lambda row: (row["entry_date"], row["code"]))
        self.candidate_by_key = {(row["entry_date"], row["code"]): row for row in self.candidates}
        self.event_by_key = {(row["entry_date"], row["code"]): row for row in self.events}
        self.by_date = defaultdict(list)
        for row in self.candidates:
            self.by_date[row["entry_date"]].append(row)
        self.calendar = sorted({row["date"] for row in read_csv(HIST / "calendar_inventory.csv")
                                if row["date"] <= SIMULATION_TIME[:10]})
        self.bar_cache = {}
        self.pre_cache = {}
        self.labels = {}
        self.mismatches = []

    def bars(self, code):
        if code not in self.bar_cache:
            candidates = [row for row in self.candidates if row["code"] == code]
            if not candidates:
                raise ValueError(f"no overlay relpath for {code}")
            rel = candidates[0]["overlay_relpath"]
            payload = read_json(ROOT / rel)
            by_key = defaultdict(list)
            for row in payload.get("rows") or []:
                key = str(row.get("time") or "").strip().replace("T", " ")[:16]
                if key:
                    by_key[key].append(row)
            self.bar_cache[code] = by_key
        return self.bar_cache[code]

    def label(self, candidate, event_date, event_clock):
        event_time = f"{event_date} {event_clock}:00"
        result = {"label_status": "label_invalid_bar", "label_reason": "",
                  "current_close": None, "forward_close_return_30m": None,
                  "forward_high_return_30m": None, "forward_low_return_30m": None,
                  "forward_close_reclaim_or_low_30m": None, "label_end_time": None}
        if event_time > SIMULATION_TIME:
            result.update(label_status="label_after_simulation_time",
                          label_reason=f"event_time>{SIMULATION_TIME}")
            return result
        by_key = self.bars(candidate["code"])
        current = unique_valid(by_key, event_date, event_clock)
        if current is None:
            result["label_reason"] = "current_bar_missing_duplicate_or_invalid"
            return result
        index = CLOCK_INDEX.get(event_clock)
        if index is None or index + 6 >= len(CLOCKS):
            result.update(label_status="label_insufficient_same_day",
                          label_reason="no_six_same_day_completed_bars_after_t")
            return result
        future_clocks = CLOCKS[index + 1:index + 7]
        end_time = f"{event_date} {future_clocks[-1]}:00"
        result["label_end_time"] = end_time
        if end_time > SIMULATION_TIME:
            result.update(label_status="label_after_simulation_time",
                          label_reason=f"label_end_time>{SIMULATION_TIME}")
            return result
        future = [unique_valid(by_key, event_date, clock) for clock in future_clocks]
        if any(bar is None for bar in future):
            result["label_reason"] = "future_bar_missing_duplicate_or_invalid"
            return result
        close0 = current["close"]
        result.update(
            label_status="label_complete", label_reason="", current_close=close0,
            forward_close_return_30m=future[-1]["close"] / close0 - 1.0,
            forward_high_return_30m=max(bar["high"] for bar in future) / close0 - 1.0,
            forward_low_return_30m=min(bar["low"] for bar in future) / close0 - 1.0,
            forward_close_reclaim_or_low_30m=(
                max(bar["close"] for bar in future) >= float(candidate["OR_LOW"])),
        )
        return result

    def pre1000(self, candidate):
        key = (candidate["entry_date"], candidate["code"])
        if key in self.pre_cache:
            return self.pre_cache[key]
        dates = self.calendar
        try:
            d1 = dates[dates.index(candidate["entry_date"]) + 1]
        except (ValueError, IndexError):
            self.pre_cache[key] = None
            return None
        bars = [unique_valid(self.bars(candidate["code"]), d1, clock) for clock in OPENING]
        if any(bar is None for bar in bars):
            self.pre_cache[key] = None
            return None
        entry_ref = float(candidate.get("entry_ref_10am_close") or candidate["entry_ref"])
        value = max(bar["high"] for bar in bars) / entry_ref - 1.0 >= 0.02
        self.pre_cache[key] = value
        return value

    def mfe(self, candidate, target_date, target_clock):
        dates = self.calendar
        try:
            first = dates.index(candidate["entry_date"])
            last = dates.index(target_date)
        except ValueError:
            return None
        if last <= first or last - first > 5:
            return None
        days = dates[first + 1:last + 1]
        entry_ref = float(candidate.get("entry_ref_10am_close") or candidate["entry_ref"])
        highs = []
        early = [unique_valid(self.bars(candidate["code"]), days[0], clock)
                 for clock in OPENING]
        if any(bar is None for bar in early):
            return None
        highs.extend(bar["high"] for bar in early)
        for offset, day in enumerate(days, 1):
            clocks = D1_STATE if offset == 1 else ACTION
            for clock in clocks:
                if day == target_date and clock > target_clock:
                    break
                bar = unique_valid(self.bars(candidate["code"]), day, clock)
                if bar is None:
                    return None
                highs.append(bar["high"])
            if day == target_date:
                break
        return max(highs) / entry_ref - 1.0 if highs else None

    def build_labels(self):
        formal_rows = read_csv(FORMAL / "orf_event_labels.csv")
        formal_by_key = {(row["entry_date"], row["code"]): row for row in formal_rows}
        if len(formal_rows) != 174 or len(formal_by_key) != 174:
            self.mismatches.append("formal_label_keys_not_174_unique")
        for event in self.events:
            key = (event["entry_date"], event["code"])
            reconstructed = self.label(event, event["event_date"], event["event_clock"])
            self.labels[key] = reconstructed
            formal = formal_by_key.get(key)
            if formal is None:
                self.mismatches.append(f"missing_formal_label:{key}")
                continue
            for field in ("label_status", "label_reason", "label_end_time"):
                expected = reconstructed[field] or None
                actual = formal[field] or None
                if actual != expected:
                    self.mismatches.append(f"label:{key}:{field}:{actual}!={expected}")
            for field in ("current_close", "forward_close_return_30m",
                          "forward_high_return_30m", "forward_low_return_30m"):
                expected = reconstructed[field]
                actual = finite(formal[field]) if formal[field] else None
                if not close_enough(actual, expected):
                    self.mismatches.append(f"label:{key}:{field}:{actual}!={expected}")
            expected = reconstructed["forward_close_reclaim_or_low_30m"]
            actual = as_bool(formal["forward_close_reclaim_or_low_30m"]) if formal[
                "forward_close_reclaim_or_low_30m"] else None
            if actual != expected:
                self.mismatches.append(f"label:{key}:reclaim:{actual}!={expected}")
        return not self.mismatches

    def build_controls(self):
        expected_members = []
        expected_matched = {}
        for event in self.events:
            key = (event["entry_date"], event["code"])
            if block_for(event["entry_date"]) != "E1":
                continue
            label = self.labels[key]
            if label["label_status"] != "label_complete":
                continue
            event_time = event["event_time"]
            event_pre = self.pre1000(event)
            event_mfe = self.mfe(event, event["event_date"], event["event_clock"])
            event_low = event_mfe < 0.02 if event_mfe is not None else None
            controls = []
            for candidate in self.by_date[event["entry_date"]]:
                candidate_key = (candidate["entry_date"], candidate["code"])
                if candidate_key == key:
                    continue
                prior = self.event_by_key.get(candidate_key)
                if prior is not None and prior["event_time"] <= event_time:
                    continue
                control_label = self.label(candidate, event["event_date"], event["event_clock"])
                if control_label["label_status"] != "label_complete":
                    continue
                if self.pre1000(candidate) != event_pre:
                    continue
                control_mfe = self.mfe(candidate, event["event_date"], event["event_clock"])
                if control_mfe is None or (control_mfe < 0.02) != event_low:
                    continue
                controls.append((candidate_key, control_label))
                expected_members.append((event["entry_date"], event["code"], event_time,
                                         candidate["entry_date"], candidate["code"]))
            if controls:
                control_mean = math.fsum(item[1]["forward_close_return_30m"]
                                         for item in controls) / len(controls)
                expected_matched[key] = {
                    "control_n": len(controls), "control_mean": control_mean,
                    "diff": label["forward_close_return_30m"] - control_mean,
                    "low_mfe": as_bool(event["low_mfe_to_event"]),
                    "entry_date": event["entry_date"],
                }

        formal_members_rows = read_csv(FORMAL / "control_members.csv")
        formal_members = [(row["event_entry_date"], row["event_code"], row["event_time"],
                           row["control_entry_date"], row["control_code"])
                          for row in formal_members_rows]
        member_pass = Counter(expected_members) == Counter(formal_members)
        formal_matched_rows = read_csv(FORMAL / "matched_event_controls.csv")
        formal_matched = {(row["entry_date"], row["code"]): row for row in formal_matched_rows
                          if row["matched_status"] == "matched"}
        matched_pass = set(expected_matched) == set(formal_matched)
        value_mismatches = []
        if matched_pass:
            for key, expected in expected_matched.items():
                actual = formal_matched[key]
                comparisons = (
                    (int(actual["control_n"]), expected["control_n"]),
                    (float(actual["control_forward_close_return_30m"]), expected["control_mean"]),
                    (float(actual["orf_minus_control_30m"]), expected["diff"]),
                )
                if int(actual["control_n"]) != expected["control_n"] or not all(
                        close_enough(a, b) for a, b in comparisons[1:]):
                    value_mismatches.append(key)
        coverage = {
            "expected_memberships": len(expected_members),
            "formal_memberships": len(formal_members),
            "expected_matched": len(expected_matched),
            "formal_matched": len(formal_matched),
            "expected_unmatched": 60 - len(expected_matched),
            "unique_controls": len({(row[3], row[4]) for row in expected_members}),
            "max_control_reuse": max(Counter((row[3], row[4])
                                              for row in expected_members).values(), default=0),
            "matched_entry_dates": len({key[0] for key in expected_matched}),
            "member_keys_exact": member_pass,
            "matched_keys_exact": matched_pass,
            "value_mismatches": value_mismatches,
            "pass": bool(member_pass and matched_pass and not value_mismatches
                         and len(expected_members) == 2763 and len(expected_matched) == 57),
        }
        return expected_matched, coverage


def summarize(pairs):
    clean = [(date, float(value)) for date, value in pairs if value is not None]
    by_date = defaultdict(list)
    for date, value in clean:
        by_date[date].append(value)
    days = sorted(by_date)
    day_means = {date: math.fsum(by_date[date]) / len(by_date[date]) for date in days}
    values = [day_means[date] for date in days]
    count = len(days)
    pooled = math.fsum(value for _, value in clean) / len(clean) if clean else None
    cluster = math.fsum(values) / count if count else None
    if count >= 2:
        variance = math.fsum((value - cluster) ** 2 for value in values) / (count - 1)
        sd = math.sqrt(max(0.0, variance))
    else:
        sd = None
    if count >= 2 and sd and sd > 0:
        t_value = cluster / (sd / math.sqrt(count))
        p_negative = float(student_t.cdf(t_value, count - 1))
    else:
        t_value = p_negative = None
    if days:
        most_favorable = min(days, key=lambda date: (day_means[date], date))
        remaining = [day_means[date] for date in days if date != most_favorable]
        leave = math.fsum(remaining) / len(remaining) if remaining else None
    else:
        most_favorable = leave = None
    return {"events_n": len(clean), "entry_dates_n": count, "pooled_mean": pooled,
            "entry_date_cluster_mean": cluster, "day_means_std": sd,
            "cluster_t": t_value, "p_negative": p_negative,
            "most_favorable_entry_date": most_favorable,
            "leave_most_favorable_entry_date_mean": leave}


def compare_stats(reconstructed, formal):
    fields = ("events_n", "entry_dates_n", "pooled_mean", "entry_date_cluster_mean",
              "day_means_std", "cluster_t", "p_negative", "most_favorable_entry_date",
              "leave_most_favorable_entry_date_mean")
    differences = {}
    for field in fields:
        actual = formal.get(field)
        expected = reconstructed.get(field)
        if isinstance(expected, (float, int)) and not isinstance(expected, bool):
            if not close_enough(actual, expected):
                differences[field] = {"formal": actual, "reconstructed": expected}
        elif actual != expected:
            differences[field] = {"formal": actual, "reconstructed": expected}
    return differences


def main():
    reconstruction = IndependentReconstruction()
    labels_pass = reconstruction.build_labels()
    complete = [key for key, label in reconstruction.labels.items()
                if label["label_status"] == "label_complete"]
    label_counts = Counter(label["label_status"] for label in reconstruction.labels.values())
    label_blocks = Counter(block_for(key[0]) for key in complete)
    low_complete = [key for key in complete
                    if as_bool(reconstruction.event_by_key[key]["low_mfe_to_event"])]
    label_coverage = {
        "events": len(reconstruction.labels), "status_counts": dict(label_counts),
        "complete_entry_dates": len({key[0] for key in complete}),
        "complete_by_block": dict(label_blocks),
        "low_mfe_complete": len(low_complete),
        "low_mfe_complete_entry_dates": len({key[0] for key in low_complete}),
        "field_mismatches": reconstruction.mismatches,
        "pass": bool(labels_pass and len(complete) == 165
                     and label_counts.get("label_insufficient_same_day") == 9
                     and label_blocks == Counter({"E1": 60, "E2": 14, "E3": 91})
                     and len(low_complete) == 118),
    }

    matched, control_coverage = reconstruction.build_controls()
    e1_complete = [key for key in complete if block_for(key[0]) == "E1"]
    raw_pairs = [(key[0], reconstruction.labels[key]["forward_close_return_30m"])
                 for key in e1_complete]
    diff_pairs = [(key[0], matched[key]["diff"]) for key in e1_complete if key in matched]
    low_raw_pairs = [(key[0], reconstruction.labels[key]["forward_close_return_30m"])
                     for key in e1_complete
                     if as_bool(reconstruction.event_by_key[key]["low_mfe_to_event"])]
    low_diff_pairs = [(key[0], matched[key]["diff"]) for key in e1_complete if key in matched
                      and as_bool(reconstruction.event_by_key[key]["low_mfe_to_event"])]
    stats = {"raw": summarize(raw_pairs), "diff": summarize(diff_pairs),
             "low_mfe_raw": summarize(low_raw_pairs), "low_mfe_diff": summarize(low_diff_pairs)}
    decision = read_json(FORMAL / "train_decision.json")
    stat_differences = {name: compare_stats(value, decision["stats"].get(name) or {})
                        for name, value in stats.items()}
    stats_pass = not any(stat_differences.values())

    summary = read_json(FORMAL / "summary.json")
    validation = read_json(FORMAL / "validation_confirmation.json")
    manifest = read_json(FORMAL / "input_manifest.json")
    block_rows = read_csv(FORMAL / "block_statistics.csv")
    validation_rows = [row for row in block_rows if row["block"] in ("E2", "E3", "VALIDATION")]
    isolation_pass = all(row.get("computed", "").lower() == "false" for row in validation_rows)
    matched_rows = read_csv(FORMAL / "matched_event_controls.csv")
    for row in matched_rows:
        if block_for(row["entry_date"]) in ("E2", "E3"):
            isolation_pass = isolation_pass and row["processing_status"] == "not_run_validation_stage"
            isolation_pass = isolation_pass and not row["control_n"] and not row["orf_minus_control_30m"]
    forbidden_inputs = ("outcome_panel", "delayed_entry_pairs", "trades.csv",
                        "equity", "paired_cohort", "p1_pairs", "v3")
    bad_inputs = [row["path"] for row in manifest["inputs"]
                  if any(token in row["path"].lower() for token in forbidden_inputs)]
    boundary_pass = bool(
        summary["input_files_count"] == 507 and not bad_inputs
        and manifest.get("prohibited_return_inputs_used") == []
        and summary["performance_executed"] is False and summary["performance"] is None
        and summary["phase_b_authorized"] is False and summary["phase_b_executed"] is False
        and summary["validation_statistics_computed"] is False
        and summary["validation_controls_computed"] is False
        and summary["validation_status"] == "NOT_RUN_TRAIN_NO_NOMINATION"
        and validation["validation_executed"] is False
        and not (FORMAL / "train_freeze.json").exists()
    )

    formal_files = sorted(path.name for path in FORMAL.iterdir() if path.is_file())
    replay_files = sorted(path.name for path in REPLAY.iterdir() if path.is_file())
    file_hashes = {}
    mismatched_files = []
    for name in sorted(set(formal_files) | set(replay_files)):
        left = FORMAL / name
        right = REPLAY / name
        left_hash = sha256(left) if left.exists() else None
        right_hash = sha256(right) if right.exists() else None
        file_hashes[name] = {"formal": left_hash, "replay": right_hash,
                             "same": left_hash == right_hash}
        if left_hash != right_hash:
            mismatched_files.append(name)
    replay_pass = bool(formal_files == replay_files and len(formal_files) == 16
                       and not mismatched_files)
    semantic_names = set(formal_files) - {"decision.md", "deterministic_digest.txt", "summary.json"}
    semantic_replay_pass = all(file_hashes[name]["same"] for name in semantic_names)
    replay = {
        "formal_file_count": len(formal_files), "replay_file_count": len(replay_files),
        "identical_file_count": sum(1 for item in file_hashes.values() if item["same"]),
        "mismatched_files": mismatched_files,
        "formal_digest": summary["deterministic_digest"],
        "replay_digest": read_json(REPLAY / "summary.json")["deterministic_digest"],
        "semantic_tables_and_decision_json_identical": semantic_replay_pass,
        "strict_byte_determinism_pass": replay_pass,
        "file_hashes": file_hashes,
    }

    failed_gates = list(decision.get("failed_gates") or [])
    expected_failed = {
        "raw_entry_date_cluster_mean_lt_0", "raw_pooled_and_cluster_same_sign_negative",
        "raw_p_negative_le_0_10_fdr_m1_q0_10", "diff_pooled_mean_lt_0",
        "diff_entry_date_cluster_mean_lt_0", "diff_pooled_and_cluster_same_sign_negative",
        "raw_leave_most_favorable_negative", "diff_leave_most_favorable_negative",
        "low_mfe_diff_cluster_mean_lt_0",
    }
    negative_decision_pass = bool(
        set(failed_gates) == expected_failed
        and stats["raw"]["pooled_mean"] < 0 < stats["raw"]["entry_date_cluster_mean"]
        and stats["diff"]["pooled_mean"] > 0 and stats["diff"]["entry_date_cluster_mean"] > 0
        and stats["low_mfe_raw"]["entry_date_cluster_mean"] < 0
        and stats["low_mfe_diff"]["entry_date_cluster_mean"] > 0
        and decision["train_status"] == "TRAIN_DISCOVERY_NEGATIVE"
    )

    checks = {
        "independent_labels": label_coverage["pass"],
        "independent_controls": control_coverage["pass"],
        "independent_statistics": stats_pass,
        "validation_isolation": isolation_pass,
        "forbidden_inputs_and_phase_b_boundary": boundary_pass,
        "negative_decision_consistency": negative_decision_pass,
        "strict_double_run_determinism": replay_pass,
    }
    if all(checks.values()):
        verdict = "ACCEPT_TRAIN_DISCOVERY_NEGATIVE"
    elif all(value for name, value in checks.items() if name != "strict_double_run_determinism"):
        verdict = "FAIL_IMPLEMENTATION_DETERMINISM"
    else:
        verdict = "FAIL_IMPLEMENTATION"
    output = {
        "schema": "osc-orf-1-phase-a-kimi-acceptance.v1",
        "verdict": verdict,
        "substantive_train_decision": "TRAIN_DISCOVERY_NEGATIVE" if negative_decision_pass else "UNRESOLVED",
        "checks": checks, "label_coverage": label_coverage,
        "control_coverage": control_coverage, "independent_stats": stats,
        "stat_differences": stat_differences, "replay": replay,
        "isolation_pass": isolation_pass, "boundary_pass": boundary_pass,
        "bad_inputs": bad_inputs, "formal_failed_gates": failed_gates,
        "expected_failed_gates": sorted(expected_failed),
        "validation_executed_by_kimi": False, "phase_b_executed": False,
        "production_modified": False,
        "note": "否定方向与数值复算一致；形式验收仍要求全部 16 个文件逐字节确定。",
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "acceptance_summary.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"verdict": verdict, "checks": checks,
                      "mismatched_files": mismatched_files,
                      "out": str(OUT / "acceptance_summary.json")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
