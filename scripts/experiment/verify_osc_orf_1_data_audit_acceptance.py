# -*- coding: utf-8 -*-
"""Kimi 独立验收 OSC ORF-1 阶段 0；不导入被验实现，不计算任何收益。"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

OPENING = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")
ALL_CLOCKS = tuple(
    [f"09:{m:02d}" for m in range(35, 60, 5)]
    + [f"10:{m:02d}" for m in range(0, 60, 5)]
    + [f"11:{m:02d}" for m in range(0, 31, 5)]
    + [f"13:{m:02d}" for m in range(5, 60, 5)]
    + [f"14:{m:02d}" for m in range(0, 51, 5)]
)
ACTION_CLOCKS = tuple(c for c in ALL_CLOCKS if c <= "14:35")
D1_CLOCKS = tuple(c for c in ACTION_CLOCKS if c >= "10:05")
NEXT_CLOCK = {ALL_CLOCKS[i]: ALL_CLOCKS[i + 1] for i in range(len(ALL_CLOCKS) - 1)}
BLOCKS = (
    ("E1", "2026-10-19", "2026-11-13"),
    ("E2", "2026-11-16", "2026-11-27"),
    ("E3", "2026-11-30", "2026-12-17"),
)
CUTOFF_DATE = "2026-12-17"
EVENT_FIELDS = (
    "event_name", "entry_date", "code", "block", "event_date", "event_time",
    "event_clock", "break_time", "OR_HIGH", "OR_LOW", "entry_ref",
    "close_at_event", "high_at_event", "mfe_to_event", "low_mfe_to_event",
    "next_bar_exists", "next_bar_time", "next_bar_reason", "day_offset",
    "zero_range", "data_status", "source_manifest_sha256",
)
NUMERIC_EVENT_FIELDS = {
    "OR_HIGH", "OR_LOW", "entry_ref", "close_at_event", "high_at_event", "mfe_to_event",
}
BOOL_EVENT_FIELDS = {"low_mfe_to_event", "next_bar_exists", "zero_range"}
INT_EVENT_FIELDS = {"day_offset"}


def read_json(path: Path):
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f)


def read_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sha256(path: Path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def finite(value):
    try:
        x = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def block(date):
    for name, start, end in BLOCKS:
        if start <= date <= end:
            return name
    raise AssertionError(f"候选日期不在冻结分段内: {date}")


def index_rows(rows):
    out = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        stamp = str(row.get("time") or "").strip().replace("T", " ")
        key = stamp[:16] if len(stamp) >= 16 else stamp
        if key:
            out.setdefault(key, []).append(row)
    return out


def valid_bar(index, date, clock):
    key = f"{date} {clock}"
    rows = index.get(key) or []
    if not rows:
        return None, "missing_bar", f"missing:{key}"
    if len(rows) != 1:
        return None, "duplicate_bar", f"duplicate:{key}:n={len(rows)}"
    bar = rows[0]
    values = {}
    for field in ("open", "high", "low", "close"):
        value = finite(bar.get(field))
        if value is None:
            return None, "invalid_bar", f"invalid:{key}:non_finite_or_missing_ohlc"
        if value <= 0:
            return None, "invalid_bar", f"invalid:{key}:ohlc_not_positive"
        values[field] = value
    if values["high"] < values["low"]:
        return None, "invalid_bar", f"invalid:{key}:high_below_low"
    if not values["low"] <= values["open"] <= values["high"]:
        return None, "invalid_bar", f"invalid:{key}:open_outside_high_low"
    if not values["low"] <= values["close"] <= values["high"]:
        return None, "invalid_bar", f"invalid:{key}:close_outside_high_low"
    return values, None, None


def opening_range(date, index):
    bars = []
    found = 0
    problems = []
    for clock in OPENING:
        rows = index.get(f"{date} {clock}") or []
        found += int(bool(rows))
        bar, error, detail = valid_bar(index, date, clock)
        if error:
            problems.append((clock, error, detail))
        else:
            bars.append(bar)
    if problems or len(bars) != 6:
        return {"complete": False, "found": found, "valid": len(bars)}
    high = max(x["high"] for x in bars)
    low = min(x["low"] for x in bars)
    entry_ref = bars[-1]["close"]
    return {
        "complete": True, "found": found, "valid": len(bars),
        "OR_HIGH": high, "OR_LOW": low, "entry_ref": entry_ref,
        "zero_range": high == low,
    }


def simulate(date, code, index, calendar, overlay_sha):
    opening = opening_range(date, index)
    if not opening["complete"]:
        return opening, "insufficient_opening_range", None, [{
            "entry_date": date, "code": code, "block": block(date),
            "sample_type": "opening_range", "phase": "opening_range",
            "time": date, "reason": "opening_range_incomplete",
            "status": "insufficient_opening_range", "source_manifest_sha256": overlay_sha,
        }]
    pos = calendar.index(date)
    days = calendar[pos + 1:pos + 6]
    if not days:
        return opening, "open_censored", None, [{
            "entry_date": date, "code": code, "block": block(date),
            "sample_type": "open_censored", "phase": "horizon_censoring",
            "time": date, "reason": "future_trading_day_after_simulation_time",
            "status": "open_censored", "source_manifest_sha256": overlay_sha,
        }]
    invalid = []
    max_high = None
    broken = False
    break_time = None
    event = None
    for clock in OPENING:
        bar, error, detail = valid_bar(index, days[0], clock)
        if error:
            reason = f"d1_pre_mfe_{error}:{detail}"
            invalid.append({
                "entry_date": date, "code": code, "block": block(date),
                "sample_type": error, "phase": "observation_path",
                "time": f"{days[0]} {clock}", "reason": reason,
                "status": "insufficient_after_gap", "source_manifest_sha256": overlay_sha,
            })
            return opening, "insufficient_after_gap", None, invalid
        max_high = bar["high"] if max_high is None else max(max_high, bar["high"])
    for offset, day in enumerate(days, 1):
        for clock in (D1_CLOCKS if offset == 1 else ACTION_CLOCKS):
            bar, error, detail = valid_bar(index, day, clock)
            stamp = f"{day} {clock}"
            if error:
                invalid.append({
                    "entry_date": date, "code": code, "block": block(date),
                    "sample_type": error, "phase": "observation_path",
                    "time": stamp, "reason": f"{error}:{detail}",
                    "status": "insufficient_after_gap", "source_manifest_sha256": overlay_sha,
                })
                return opening, "insufficient_after_gap", None, invalid
            max_high = bar["high"] if max_high is None else max(max_high, bar["high"])
            if not broken:
                if bar["close"] < opening["OR_LOW"]:
                    broken = True
                    break_time = stamp
                continue
            if bar["high"] < opening["OR_LOW"]:
                continue
            if bar["close"] < opening["OR_LOW"]:
                next_clock = NEXT_CLOCK.get(clock)
                next_exists = False
                next_time = ""
                next_reason = "next_bar_clock_unavailable"
                if next_clock and next_clock <= "14:50":
                    next_time = f"{day} {next_clock}"
                    _next, next_error, next_detail = valid_bar(index, day, next_clock)
                    next_exists = next_error is None
                    next_reason = "" if next_exists else next_detail
                event = {
                    "event_name": "ORF_RECLAIM_FAILURE", "entry_date": date, "code": code,
                    "block": block(date), "event_date": day, "event_time": stamp + ":00",
                    "event_clock": clock, "break_time": break_time + ":00",
                    "OR_HIGH": opening["OR_HIGH"], "OR_LOW": opening["OR_LOW"],
                    "entry_ref": opening["entry_ref"], "close_at_event": bar["close"],
                    "high_at_event": bar["high"],
                    "mfe_to_event": max_high / opening["entry_ref"] - 1.0,
                    "low_mfe_to_event": max_high / opening["entry_ref"] - 1.0 < 0.02,
                    "next_bar_exists": next_exists, "next_bar_time": next_time,
                    "next_bar_reason": next_reason, "day_offset": offset,
                    "zero_range": opening["zero_range"], "data_status": "complete",
                    "source_manifest_sha256": overlay_sha,
                }
                if not next_exists:
                    invalid.append({
                        "entry_date": date, "code": code, "block": block(date),
                        "sample_type": "next_bar_missing", "phase": "next_bar_coverage",
                        "time": next_time or stamp, "reason": next_reason or "next_bar_missing",
                        "status": "complete_event", "source_manifest_sha256": overlay_sha,
                    })
                break
            broken = False
            break_time = None
        if event:
            break
    if event:
        return opening, "complete_event", event, invalid
    if len(days) < 5:
        invalid.append({
            "entry_date": date, "code": code, "block": block(date),
            "sample_type": "open_censored", "phase": "horizon_censoring",
            "time": f"{days[-1]} 14:35", "reason": "d1_to_d5_horizon_not_formed_by_simulation_time",
            "status": "open_censored", "source_manifest_sha256": overlay_sha,
        })
        return opening, "open_censored", None, invalid
    return opening, "complete_no_event", None, invalid


def normalize_csv_value(field, value):
    if field in NUMERIC_EVENT_FIELDS:
        number = finite(value)
        assert number is not None, (field, value)
        return number
    if field in BOOL_EVENT_FIELDS:
        assert value in ("true", "false"), (field, value)
        return value == "true"
    if field in INT_EVENT_FIELDS:
        return int(value)
    return value


def compare_events(actual, expected):
    actual_by_key = {(x["entry_date"], x["code"]): x for x in actual}
    expected_by_key = {(x["entry_date"], x["code"]): x for x in expected}
    assert len(actual_by_key) == len(actual), "正式事件键不唯一"
    assert len(expected_by_key) == len(expected), "复算事件键不唯一"
    assert actual_by_key.keys() == expected_by_key.keys(), (
        "事件集合不一致", sorted(actual_by_key.keys() - expected_by_key.keys())[:10],
        sorted(expected_by_key.keys() - actual_by_key.keys())[:10])
    differences = []
    for key in sorted(actual_by_key):
        for field in EVENT_FIELDS:
            got = normalize_csv_value(field, actual_by_key[key].get(field, ""))
            want = expected_by_key[key][field]
            if field in NUMERIC_EVENT_FIELDS:
                ok = math.isclose(got, want, rel_tol=1e-11, abs_tol=5e-12)
            else:
                ok = got == want
            if not ok:
                differences.append({"key": key, "field": field, "actual": got, "expected": want})
    assert not differences, f"事件字段不一致: {differences[:10]}"
    return {"events_compared": len(actual), "field_comparisons": len(actual) * len(EVENT_FIELDS)}


def compare_opening(actual, recomputed):
    actual_by_key = {(x["entry_date"], x["code"]): x for x in actual}
    assert actual_by_key.keys() == recomputed.keys(), "开盘区间候选集合不一致"
    comparisons = 0
    for key, got in actual_by_key.items():
        want = recomputed[key]
        assert (got["range_status"] == "complete") == want["complete"], key
        assert int(got["bars_found"]) == want["found"], key
        assert int(got["bars_valid"]) == want["valid"], key
        comparisons += 3
        if want["complete"]:
            for csv_field, raw_field in (("OR_HIGH", "OR_HIGH"), ("OR_LOW", "OR_LOW"),
                                         ("entry_ref_10am_close", "entry_ref")):
                assert math.isclose(float(got[csv_field]), want[raw_field],
                                    rel_tol=1e-12, abs_tol=1e-12), (key, csv_field)
                comparisons += 1
            assert (got["zero_range"] == "true") == want["zero_range"], key
            comparisons += 1
    return {"opening_ranges_compared": len(actual), "field_comparisons": comparisons}


def recursive_keys(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield str(key)
            yield from recursive_keys(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from recursive_keys(value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    root_default = Path(__file__).resolve().parents[2]
    parser.add_argument("--root", default=str(root_default))
    parser.add_argument("--official", default=None)
    parser.add_argument("--replay", default=None)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    official = Path(args.official) if args.official else root / "t_io/validation/osc_orf_1_data_audit_20261218"
    replay = Path(args.replay) if args.replay else root / "t_io/validation/osc_orf_1_data_audit_kimi_replay_20261218"
    out = Path(args.out) if args.out else root / "t_io/validation/osc_orf_1_data_audit_kimi/acceptance_summary.json"
    if out.exists():
        raise FileExistsError(f"拒绝覆盖既有验收结果: {out}")

    repaired = root / "t_io/validation/osc_entry_quality_discovery_20261218_repaired"
    hist = root / "t_io/validation/osc_hist_replay1/hist1_20261218_005"
    overlay_dir = root / "t_io/validation/osc_entry_quality_repair_20261218"
    strict_dates = read_json(repaired / "coverage_summary.json")["strict_pit_complete_day_dates"]
    assert len(strict_dates) == 23 and strict_dates == sorted(set(strict_dates))
    all_candidates = read_csv(repaired / "candidate_panel.csv")
    candidates = sorted((x for x in all_candidates if x["date"] in set(strict_dates)),
                        key=lambda x: (x["date"], x["code"]))
    assert len(candidates) == 513
    assert len({(x["date"], x["code"]) for x in candidates}) == 513
    assert {x["date"] for x in candidates} == set(strict_dates)
    calendar = sorted({x["date"] for x in read_csv(hist / "calendar_inventory.csv")
                       if x["date"] <= CUTOFF_DATE})
    assert len(calendar) == 44 and set(strict_dates) <= set(calendar)

    repair_manifest = read_json(overlay_dir / "repair_manifest.json")
    overlay_sha = sha256(overlay_dir / "repair_manifest.json")
    assert overlay_sha == "0bbf474c49580383a4341b1dba409121c6b529878939ef2dca72c7fcc172416c"
    entries = repair_manifest["entries"]
    code_indexes = {}
    for code in sorted({x["code"] for x in candidates}):
        entry = entries[code]
        payload_path = root / entry["overlay_relpath"]
        payload = read_json(payload_path)
        assert payload["raw_sha256"] == entry["raw_sha256"]
        code_indexes[code] = index_rows(payload["rows"])
    assert len(code_indexes) == 455

    recomputed_opening = {}
    recomputed_events = []
    recomputed_invalid = []
    status_counts = Counter()
    for candidate in candidates:
        date, code = candidate["date"], candidate["code"]
        opening, status, event, invalid = simulate(
            date, code, code_indexes[code], calendar, overlay_sha)
        recomputed_opening[(date, code)] = opening
        status_counts[status] += 1
        recomputed_invalid.extend(invalid)
        if event:
            recomputed_events.append(event)
    assert dict(sorted(status_counts.items())) == {
        "complete_event": 174, "complete_no_event": 277,
        "insufficient_after_gap": 1, "open_censored": 61,
    }, status_counts
    assert len(recomputed_invalid) == 62
    assert Counter(x["sample_type"] for x in recomputed_invalid) == {
        "missing_bar": 1, "open_censored": 61,
    }

    official_events = read_csv(official / "orf_events.csv")
    official_opening = read_csv(official / "opening_range_coverage.csv")
    official_invalid = read_csv(official / "invalid_samples.csv")
    event_check = compare_events(official_events, recomputed_events)
    opening_check = compare_opening(official_opening, recomputed_opening)
    invalid_key = lambda x: (x["entry_date"], x["code"], x["sample_type"], x["time"], x["reason"])
    assert sorted(map(invalid_key, official_invalid)) == sorted(map(invalid_key, recomputed_invalid)), "无效／删失样本不一致"

    low_events = [x for x in recomputed_events if x["low_mfe_to_event"]]
    by_block = {}
    for name in ("E1", "E2", "E3"):
        rows = [x for x in recomputed_events if x["block"] == name]
        low = [x for x in rows if x["low_mfe_to_event"]]
        by_block[name] = {
            "events_n": len(rows), "event_entry_dates_n": len({x["entry_date"] for x in rows}),
            "low_mfe_events_n": len(low),
            "low_mfe_event_entry_dates_n": len({x["entry_date"] for x in low}),
        }
    assert by_block["E1"]["events_n"] == 63 and by_block["E1"]["event_entry_dates_n"] == 8
    assert by_block["E2"]["events_n"] == 14 and by_block["E2"]["event_entry_dates_n"] == 3
    assert by_block["E3"]["events_n"] == 97 and by_block["E3"]["event_entry_dates_n"] == 5
    assert len(low_events) == 126 and len({x["entry_date"] for x in low_events}) == 11
    assert all(x["next_bar_exists"] for x in recomputed_events)
    assert all(x["event_time"] <= "2026-12-17 23:59:59" for x in recomputed_events)

    manifest = read_json(official / "input_manifest.json")
    inputs = manifest["inputs"]
    assert manifest["input_files_count"] == len(inputs) == 553
    prohibited_tokens = ("outcome", "forward_return", "paired", "pairs", "trades", "equity", "mdd")
    prohibited_paths = [x["path"] for x in inputs
                        if any(token in Path(x["path"]).name.lower()
                               for token in prohibited_tokens)]
    assert not prohibited_paths, prohibited_paths
    assert manifest["prohibited_inputs_used"] == []
    summary = read_json(official / "summary.json")
    config = read_json(official / "config.json")
    assert summary["performance_executed"] is False and summary["performance"] is None
    assert summary["phase_a_authorized"] is False and summary["phase_b_authorized"] is False
    assert config["flags"]["performance_executed"] is False
    assert config["flags"]["performance"] is None
    assert config["flags"]["phase_a_authorized"] is False
    assert config["flags"]["phase_b_authorized"] is False
    banned_keys = {"net_return", "mean_delta", "paired_t", "MDD", "pop_return",
                   "forward_close_return_30m", "returns", "trades", "equity"}
    for artifact in official.iterdir():
        if artifact.suffix == ".json":
            bad = sorted(set(recursive_keys(read_json(artifact))) & banned_keys)
            assert not bad, (artifact.name, bad)

    official_hashes = {x.name: sha256(x) for x in official.iterdir() if x.is_file()}
    replay_hashes = {x.name: sha256(x) for x in replay.iterdir() if x.is_file()}
    assert official_hashes == replay_hashes, "正式现场与 Kimi 全新重放逐文件哈希不一致"
    replay_summary = read_json(replay / "summary.json")
    assert summary["deterministic_digest"] == replay_summary["deterministic_digest"]
    assert summary["deterministic_digest"] == "3d785c191f6916abb85bea6a98bf02ad3c657605f5c4ea2fec266e80bf9d22f8"

    result = {
        "schema": "osc-orf-1-kimi-independent-acceptance.v1",
        "verdict": "ACCEPT_READY_FOR_KIMI_PHASE_A_REVIEW",
        "scope": "phase_0_data_integrity_causality_state_machine_and_event_coverage_only",
        "performance_evaluated": False,
        "phase_a_executed": False,
        "phase_b_executed": False,
        "production_modified": False,
        "independent_recompute": {
            "strict_pit_dates_n": len(strict_dates), "candidates_n": len(candidates),
            "overlay_codes_n": len(code_indexes), "opening_ranges_complete_n": sum(
                1 for x in recomputed_opening.values() if x["complete"]),
            "status_counts": dict(sorted(status_counts.items())),
            "events_n": len(recomputed_events), "low_mfe_events_n": len(low_events),
            "low_mfe_entry_dates_n": len({x["entry_date"] for x in low_events}),
            "event_entry_dates_n": len({x["entry_date"] for x in recomputed_events}),
            "by_block": by_block, "invalid_samples_n": len(recomputed_invalid),
            "next_bar_exists_n": sum(x["next_bar_exists"] for x in recomputed_events),
            **event_check, **opening_check,
        },
        "input_audit": {"input_files_n": len(inputs), "prohibited_input_paths": prohibited_paths},
        "fresh_replay": {
            "files_compared_n": len(official_hashes),
            "all_file_sha256_identical": True,
            "deterministic_digest": summary["deterministic_digest"],
        },
        "warnings": [
            "E2 全候选事件仅 14 条／3 个 entry_date，低 MFE 子组覆盖更集中；阶段 A 必须单列 E2/E3，不得只报合并验证段。",
            "entry_ref 使用统一 overlay 10:00 close，与 archived entry_price 存在已披露差异；真实持仓 B 阶段须重新配对实际入场价。",
            "本裁决只接受阶段 0 数据与覆盖，不证明 ORF 有收益价值，不自动执行或授权阶段 A/B。",
        ],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    print(json.dumps({"out": str(out), "verdict": result["verdict"],
                      "events": len(recomputed_events), "replay_files": len(official_hashes)},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
