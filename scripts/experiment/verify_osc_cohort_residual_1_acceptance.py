"""Kimi 独立验收 COHORT-RESIDUAL-1；不得导入被验 replay/core。"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / "t_io/validation/osc_cohort_residual_1_20261218"
REPLAY = ROOT / "t_io/validation/osc_cohort_residual_1_20261218_kimi_replay"
POOL = ROOT / "t_io/validation/osc_hist_replay1/hist1_20261218_005/qualified_pool"
MINUTES = ROOT / "t_io/validation/osc_entry_quality_repair_20261218/minutes"
OUT = ROOT / "t_io/validation/osc_cohort_residual_1_acceptance_kimi"
CLOCKS = tuple(
    [f"09:{m:02d}" for m in range(35, 60, 5)]
    + [f"10:{m:02d}" for m in range(0, 60, 5)]
    + [f"11:{m:02d}" for m in range(0, 31, 5)]
    + [f"13:{m:02d}" for m in range(5, 60, 5)]
    + [f"14:{m:02d}" for m in range(0, 51, 5)]
)
REQUIRED = set(CLOCKS) | {"15:00"}


def read_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sha(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def suffix(code: str):
    return "SH" if code.startswith(("5", "6", "9")) else "SZ"


def finite_number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def valid_bar(row):
    vals = [finite_number(row.get(k)) for k in ("open", "high", "low", "close", "volume")]
    if any(v is None for v in vals):
        return False
    o, h, l, c, volume = vals
    return min(o, h, l, c) > 0 and volume > 0 and h >= l and l <= min(o, c) and h >= max(o, c)


def main():
    checks = {}

    # 1. 配置、输入文件和冻结池哈希。
    config = json.loads((ART / "config.json").read_text(encoding="utf-8"))
    config_without_hash = {k: v for k, v in config.items() if k != "config_sha256"}
    config_raw = json.dumps(config_without_hash, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    config_hash = hashlib.sha256(config_raw.encode("utf-8")).hexdigest()
    assert config_hash == config["config_sha256"] == "909f9ff749689280c6e5cae7f0797ffbc21c76e6557647dd546f9eb875e3befd"
    checks["config_hash"] = True

    manifest = json.loads((ART / "input_manifest.json").read_text(encoding="utf-8"))
    checked_files = 0
    for rel, expected in manifest["files"].items():
        if isinstance(expected, str) and len(expected) == 64 and "/" in rel:
            actual = sha(ROOT / rel)
            assert actual == expected, (rel, actual, expected)
            checked_files += 1
    assert checked_files >= 50
    checks["manifest_file_hashes"] = checked_files

    pool_files = sorted(POOL.glob("*.csv"))
    pool_hasher = hashlib.sha256()
    pool_by_date = {}
    pool_pairs = set()
    for path in pool_files:
        pool_hasher.update(path.name.encode("utf-8"))
        pool_hasher.update(sha(path).encode("utf-8"))
        rows = read_csv(path)
        assert len({r["code"] for r in rows}) == len(rows)
        pool_by_date[path.stem] = {r["code"]: r for r in rows}
        pool_pairs.update((path.stem, r["code"]) for r in rows)
    pool_manifest = pool_hasher.hexdigest()
    assert len(pool_files) == 44 and len(pool_pairs) == 1173
    assert pool_manifest == manifest["expected_qualified_pool_manifest_sha256"]
    panel = read_csv(ROOT / "t_io/validation/osc_entry_quality_discovery_20261218_repaired/candidate_panel.csv")
    panel_pairs = {(r["date"], r["code"]) for r in panel}
    assert len(panel) == len(panel_pairs) == 1173 and panel_pairs == pool_pairs
    checks["qualified_pool"] = {"files": 44, "rows": 1173, "panel_exact_match": True}

    # 2. 不依赖 replay，从 qualified pool 重建 42 个持仓的 cohort。
    members = read_csv(ART / "cohort_members.csv")
    coverage = read_csv(ART / "cohort_coverage_by_position.csv")
    common = read_csv(ROOT / "t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv")
    common_keys = {(r["code"], r["entry_date"]) for r in common}
    self_rows = [r for r in members if r["role"] == "self"]
    self_keys = {(r["held_code"], r["entry_date"]) for r in self_rows}
    assert len(members) == 1874 and len(self_rows) == len(self_keys) == len(common_keys) == 42
    assert self_keys == common_keys
    assert len(coverage) == 42 and {(r["held_code"], r["entry_date"]) for r in coverage} == common_keys

    expected_members = {}
    peers_by_position = {}
    for held_code, entry_date in sorted(common_keys):
        pool = pool_by_date[entry_date]
        assert held_code in pool
        expected = set(pool)
        actual = {r["cohort_member_code"] for r in members if r["held_code"] == held_code and r["entry_date"] == entry_date}
        assert actual == expected, (held_code, entry_date, actual ^ expected)
        rows = [r for r in members if r["held_code"] == held_code and r["entry_date"] == entry_date]
        assert len(rows) == len(expected)
        for row in rows:
            code = row["cohort_member_code"]
            assert row["included_in_peer_calc"] == ("false" if code == held_code else "true")
            assert math.isclose(float(row["entry_reference_price"]), float(pool[code]["entry_price"]), rel_tol=0, abs_tol=1e-10)
            assert row["reference_source"] == pool[code]["entry_price_source"]
            assert row["qualified_pool_sha256"] == sha(POOL / f"{entry_date}.csv")
            assert row["raw_decision_reason_ok"] == "true" and row["cohort_frozen"] == "true"
        peers = tuple(sorted(expected - {held_code}))
        peers_by_position[(held_code, entry_date)] = peers
        expected_members[(held_code, entry_date)] = expected
    peer_instances = sum(len(v) for v in peers_by_position.values())
    unique_peers = set().union(*[set(v) for v in peers_by_position.values()])
    small = [key for key, peers in peers_by_position.items() if len(peers) < 4]
    small_dates = sorted({key[1] for key in small})
    assert peer_instances == 1832 and len(unique_peers) == 754
    assert len(small) == 11 and len(small_dates) == 7
    assert sum(1 for r in coverage if int(r["peer_count"]) >= 4) == 31
    checks["cohort_rebuild"] = {
        "positions": 42, "member_rows": len(members), "peer_instances": peer_instances,
        "unique_peers": len(unique_peers), "small_positions": len(small), "small_dates": small_dates,
    }

    # 3. 只加载每只股票需要的日期，独立检查缺棒、非法棒、重复棒和参考价。
    days_needed = defaultdict(set)
    for row in coverage:
        key = (row["held_code"], row["entry_date"])
        for peer in peers_by_position[key]:
            days_needed[peer].add(row["entry_date"])
            days_needed[peer].update(json.loads(row["window_dates"]))
    summaries = {}
    for code, days in sorted(days_needed.items()):
        path = MINUTES / f"{code}.{suffix(code)}_5min.json"
        assert path.exists(), path
        rows = json.loads(path.read_text(encoding="utf-8"))["rows"]
        by_day = {}
        for row in rows:
            stamp = str(row.get("time") or "")
            day = stamp[:10]
            if day not in days:
                continue
            info = by_day.setdefault(day, {"clocks": set(), "close_1000": None, "duplicates": 0, "invalid": 0})
            clock = stamp[11:16]
            if clock in info["clocks"]:
                info["duplicates"] += 1
            info["clocks"].add(clock)
            if not valid_bar(row):
                info["invalid"] += 1
            if clock == "10:00":
                info["close_1000"] = finite_number(row.get("close"))
        summaries[code] = by_day

    independent = {}
    for row in coverage:
        key = (row["held_code"], row["entry_date"])
        entry_date = row["entry_date"]
        totals = Counter()
        for peer in peers_by_position[key]:
            od = summaries.get(peer) or {}
            if not od:
                totals["missing_members"] += 1
            for day in json.loads(row["window_dates"]):
                info = od.get(day)
                if info is None:
                    totals["missing_bars"] += 1
                    continue
                totals["duplicates"] += info["duplicates"]
                totals["invalid"] += info["invalid"]
                missing = REQUIRED - info["clocks"]
                totals["missing_bars"] += len(missing)
                if "15:00" not in info["clocks"]:
                    totals["missing_tail"] += 1
            ref = float(pool_by_date[entry_date][peer]["entry_price"])
            close_1000 = (od.get(entry_date) or {}).get("close_1000")
            if close_1000 is None or close_1000 <= 0 or abs(close_1000 - ref) > max(0.01, 0.001 * abs(ref)):
                totals["reference_conflicts"] += 1
        independent[key] = totals
        assert totals["missing_bars"] == int(row["missing_member_bars_n"]), (key, totals, row)
        assert totals["duplicates"] == int(row["duplicate_member_bars_n"]), (key, totals, row)
        assert totals["invalid"] == int(row["invalid_member_bars_n"]), (key, totals, row)
        assert totals["missing_tail"] == int(row["missing_1500_tail_n"]), (key, totals, row)
        assert totals["reference_conflicts"] == int(row["reference_overlay_10am_conflicts_n"]), (key, totals, row)
        assert totals["missing_members"] == len(json.loads(row["missing_peers"])), (key, totals, row)
    aggregate = Counter()
    for totals in independent.values():
        aggregate.update(totals)
    conflict_positions = sum(1 for v in independent.values() if v["reference_conflicts"] > 0)
    assert aggregate["missing_bars"] == 24
    assert aggregate["duplicates"] == aggregate["invalid"] == aggregate["missing_tail"] == aggregate["missing_members"] == 0
    assert aggregate["reference_conflicts"] == 797 and conflict_positions == 35
    checks["minute_and_reference_rebuild"] = {
        "codes_scanned": len(days_needed), "missing_bars": aggregate["missing_bars"],
        "duplicate_bars": aggregate["duplicates"], "invalid_bars": aggregate["invalid"],
        "missing_1500": aggregate["missing_tail"], "missing_members": aggregate["missing_members"],
        "reference_conflicts": aggregate["reference_conflicts"], "reference_conflict_positions": conflict_positions,
    }

    # 4. 前置失败后必须没有信号或绩效，独立重放只能复现同一阻断。
    summary = json.loads((ART / "summary.json").read_text(encoding="utf-8"))
    replay_summary = json.loads((REPLAY / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == replay_summary["status"] == "BLOCKED_DATA"
    assert summary["performance_executed"] is False and summary["performance"] is None
    assert summary["formal_challenger_authorized"] is False and summary["production_change_authorized"] is False
    assert summary["g0_gate_c"]["status"] == "NOT_RUN_G0B_FAILED"
    for name in ("signals.csv", "pairs.csv", "exit_audit.csv", "ablation_pairs.csv"):
        assert read_csv(ART / name) == [], name
    original_digest = (ART / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
    replay_digest = (REPLAY / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
    assert original_digest == replay_digest == "8f634e67f4027bcd3dfbb88ae05aaa5286bd9416e7d652a30a91c401040821b1"
    assert summary["config_sha256"] == replay_summary["config_sha256"]
    assert summary["core_sha256"] == replay_summary["core_sha256"] == sha(ROOT / "core/osc_cohort_residual_1.py")
    assert summary["code_sha256"] == replay_summary["code_sha256"] == sha(ROOT / "scripts/experiment/osc_cohort_residual_1_replay_20261218.py")
    assert summary["g0_gate_b"]["coverage_summary"]["positions_valid"] == 0
    checks["stop_and_replay"] = {
        "performance_csv_data_rows": 0, "performance_executed": False,
        "g0_c": "NOT_RUN_G0B_FAILED", "digest_exact_match": True,
        "formal_challenger_authorized": False, "production_change_authorized": False,
    }

    # 小 cohort 与缺棒独立存在，裁决不依赖未重算的公司行动标记。
    assert len(small) > 0 and aggregate["missing_bars"] > 0
    result = {
        "verdict": "ACCEPT_BLOCKED_DATA",
        "mechanism_verdict": "NOT_TESTED",
        "corporate_action_jump_independently_recomputed": False,
        "blocking_logic": "small cohorts and missing required bars independently suffice; no relaxation authorized",
        "checks": checks,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "acceptance_summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
