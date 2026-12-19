"""独立验收 OSC_INTRADAY-RESIDUAL-1 的 BLOCKED_DATA 处置；不导入被验 replay。"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "t_io/validation/osc_intraday_residual_1_20261218"
REPLAY = ROOT / "t_io/validation/osc_intraday_residual_1_20261218_kimi_replay"
COMMON = ROOT / "t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv"
DAILY = ROOT / "stock_hunter/history/daily_summary.json"
OVERLAY = ROOT / "t_io/validation/osc_entry_quality_repair_20261218/minutes"
PERF_FILES = ("signals.csv", "pairs.csv", "exit_audit.csv", "ablation_pairs.csv")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def truth(value) -> bool:
    return value is True or str(value).strip().lower() == "true"


def main() -> int:
    checks = {}

    manifest = read_json(SRC / "input_manifest.json")
    hash_mismatches = []
    for rel, expected in manifest["files"].items():
        if rel in ("config_sha256", "overlay_manifest_sha256", "overlay_minutes_count"):
            continue
        path = ROOT / rel
        actual = sha256(path) if path.is_file() else "MISSING"
        if actual != expected:
            hash_mismatches.append({"file": rel, "expected": expected, "actual": actual})
    checks["input_manifest_hashes_match"] = not hash_mismatches
    checks["summary_input_manifest_hash_match"] = (
        read_json(SRC / "summary.json")["input_manifest_sha256"] == sha256(SRC / "input_manifest.json")
    )

    common = read_csv(COMMON)
    common_keys = {(r["code"], r["entry_date"]) for r in common}
    invalid = read_csv(SRC / "invalid_samples.csv")
    invalid_by_key = {(r["code"], r["entry_date"]): r for r in invalid}
    checks["common_42_unique_fresh"] = (
        len(common) == 42 and len(common_keys) == 42
        and all(r["freshness"] == "fresh" for r in common)
    )
    checks["invalid_keys_exactly_match_common"] = (
        len(invalid) == 42 and set(invalid_by_key) == common_keys
    )

    daily = read_json(DAILY)
    board_found = 0
    member_complete = 0
    subsegment_complete = 0
    listed_union = set()
    row_mismatches = []
    for row in common:
        key = (row["code"], row["entry_date"])
        item = next((x for x in daily.get(row["entry_date"].replace("-", ""), [])
                     if str(x.get("板块") or "").strip() == row["board"]), None)
        found = item is not None
        board_found += int(found)
        total = int(float(item.get("股票数") or 0)) if item else 0
        expected_subs = int(float(item.get("细分数量") or 0)) if item else 0
        subs = item.get("细分明细") or [] if item else []
        codes = []
        listed_rows = 0
        per_sub_counts_match = True
        for sub in subs:
            stocks = sub.get("个股") or []
            listed_rows += len(stocks)
            per_sub_counts_match &= int(float(sub.get("股票数") or 0)) == len(stocks)
            for stock in stocks:
                code = str(stock.get("代码") or "").zfill(6)
                if code:
                    codes.append(code)
        unique = set(codes)
        listed_union.update(unique)
        subs_ok = bool(subs) and len(subs) >= expected_subs and per_sub_counts_match
        complete = bool(found and total > 0 and listed_rows == total
                        and len(codes) == len(unique) == total and subs_ok)
        member_complete += int(complete)
        subsegment_complete += int(subs_ok)
        audit = invalid_by_key[key]
        def audit_int(field):
            value = audit[field]
            return 0 if value in ("", "NA", None) else int(float(value))
        observed = {
            "board_found": truth(audit["board_found"]),
            "member_total": audit_int("member_total"),
            "member_listed_rows": audit_int("member_listed_rows"),
            "member_listed_unique": audit_int("member_listed_unique"),
            "subseg_complete": truth(audit["subseg_complete"]),
            "member_list_complete": truth(audit["member_list_complete"]),
        }
        expected = {
            "board_found": found,
            "member_total": total,
            "member_listed_rows": listed_rows,
            "member_listed_unique": len(unique),
            "subseg_complete": subs_ok,
            "member_list_complete": complete,
        }
        if observed != expected:
            row_mismatches.append({"key": key, "expected": expected, "observed": observed})
    checks["board_found_41_of_42"] = board_found == 41
    checks["complete_pit_membership_0_of_42"] = member_complete == 0
    checks["complete_subsegments_0_of_42"] = subsegment_complete == 0
    checks["membership_rows_match_independent_recalc"] = not row_mismatches
    checks["all_42_rows_blocked"] = all(
        not truth(r["g0_b_row_pass"]) and r["g0_b_status"] == "BLOCKED_DATA" for r in invalid
    )
    # 冻结窗口以入场日完整名单为必要条件；0 个完整入场名单必然推出 0 个完整冻结窗口。
    checks["frozen_window_necessarily_0_of_42"] = member_complete == 0

    overlay_codes = {p.name.split(".", 1)[0] for p in OVERLAY.glob("*_5min.json")}
    checks["partial_member_union_1188"] = len(listed_union) == 1188
    checks["partial_member_overlay_intersection_437"] = len(listed_union & overlay_codes) == 437
    checks["overlay_file_count_922"] = (
        len(list(OVERLAY.glob("*_5min.json"))) == manifest["files"]["overlay_minutes_count"] == 922
    )

    summary = read_json(SRC / "summary.json")
    cov = summary["g0_gate_b"]["coverage_summary"]
    checks["summary_coverage_matches_recalc"] = (
        cov["common_fresh_rows"] == 42 and cov["board_found_rows"] == board_found
        and cov["member_list_complete_rows"] == member_complete
        and cov["window_frozen_membership_rows"] == 0
        and cov["partial_listed_member_union"] == len(listed_union)
        and cov["partial_listed_member_union_in_overlay"] == len(listed_union & overlay_codes)
        and cov["valid_rows"] == 0 and cov["invalid_rows"] == 42
    )
    checks["blocked_before_performance"] = (
        summary["status"] == summary["verdict"] == "BLOCKED_DATA"
        and summary["performance_executed"] is False and summary["performance"] is None
        and summary["g0_gate_b"]["stop_point"] == "G0-B before J1 performance replay"
        and summary["gates"]["performance_gates_evaluated"] is False
    )
    checks["no_authorization"] = (
        summary["formal_challenger_authorized"] is False
        and summary["production_change_authorized"] is False
        and summary["historical_run_is_independent"] is False
    )
    perf_rows = {name: len(read_csv(SRC / name)) for name in PERF_FILES}
    checks["four_performance_csv_have_zero_rows"] = all(n == 0 for n in perf_rows.values())

    config = read_json(SRC / "config.json")
    config_without_hash = {k: v for k, v in config.items() if k != "config_sha256"}
    canonical = json.dumps(config_without_hash, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    config_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    checks["config_hash_match"] = config_hash == config["config_sha256"] == manifest["files"]["config_sha256"]
    frozen_expected = {
        "arm_high_return": 0.02,
        "stock_giveback_min": 0.01,
        "sector_below_vwap_share_min": 0.6,
        "sector_breadth_delta_30m_min": 0.2,
        "sector_median_mom15_below": 0.0,
        "delta_lookback_bars": 6,
        "mom_lookback_bars": 3,
        "roundtrip_cost": 0.0006908,
        "tick": 0.01,
        "parameter_search": False,
        "formal_challenger_authorized": False,
        "production_change_authorized": False,
        "signal_bar_and_execution": "signal_on_completed_bar_next_bar_open",
        "single_exit_only": True,
    }
    checks["frozen_config_matches_task"] = all(config.get(k) == v for k, v in frozen_expected.items())

    novelty = read_csv(SRC / "novelty_audit.csv")
    checks["novelty_definition_only"] = (
        len(novelty) == 4
        and all(truth(r["novelty_pass"]) and truth(r["new_information_present"])
                and not truth(r["rules_identical_to_j1"]) for r in novelty)
        and summary["g0_gate_a"]["status"] == "PASS_DEFINITION_DISTINCT"
    )

    replay_summary = read_json(REPLAY / "summary.json")
    checks["independent_replay_same_digest"] = (
        (SRC / "deterministic_digest.txt").read_text().strip()
        == (REPLAY / "deterministic_digest.txt").read_text().strip()
        == "ebb24c77804c187f2c9a331d0e30080529ad5cd7b20261a2eb44da1b7858d211"
    )
    checks["independent_replay_same_decision"] = (
        replay_summary["status"] == summary["status"]
        and replay_summary["g0_gate_b"]["coverage_summary"] == cov
        and replay_summary["performance_executed"] is False
        and replay_summary["performance"] is None
    )
    checks["independent_replay_empty_perf_identical"] = all(
        (SRC / name).read_bytes() == (REPLAY / name).read_bytes() for name in PERF_FILES
    )

    failed = [name for name, passed in checks.items() if not passed]
    result = {
        "schema": "osc-intraday-residual-1.kimi-independent-acceptance.v1",
        "verdict": "ACCEPT_BLOCKED_DATA" if not failed else "REJECT_REPORT_INTEGRITY",
        "checks": checks,
        "failed_checks": failed,
        "recalculated": {
            "common_fresh": len(common),
            "board_found": board_found,
            "member_list_complete": member_complete,
            "subsegment_complete": subsegment_complete,
            "window_frozen_complete_by_necessary_condition": 0 if member_complete == 0 else None,
            "partial_listed_member_union": len(listed_union),
            "partial_listed_member_union_in_overlay": len(listed_union & overlay_codes),
            "overlay_files": len(overlay_codes),
            "performance_csv_rows": perf_rows,
        },
        "hash_mismatches": hash_mismatches,
        "membership_row_mismatches": row_mismatches,
        "scope_note": "仅接受数据阻断及停止处置；不代表机制有效、正式challenger、生产或实盘放行。",
    }
    out = REPLAY / "kimi_independent_acceptance.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
