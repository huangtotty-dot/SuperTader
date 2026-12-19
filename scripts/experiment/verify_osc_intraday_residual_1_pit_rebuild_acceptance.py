"""独立验收 PIT rebuild P0；不导入被验脚本，不生成收益或生产变更。"""
from __future__ import annotations

import ast
import csv
import hashlib
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "t_io/validation/osc_intraday_residual_1_pit_rebuild_20261218"
REPLAY = ROOT / "t_io/validation/osc_intraday_residual_1_pit_rebuild_20261218_kimi_replay"
COMMON = ROOT / "t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv"
FROZEN_CONFIG = ROOT / "t_io/validation/osc_intraday_residual_1_20261218/config.json"
DAILY = ROOT / "stock_hunter/history/daily_summary.json"


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_csv(path):
    with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def truth(value):
    return value is True or str(value).lower() == "true"


def git(*args, text=True):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True,
                          text=text, encoding="utf-8" if text else None)


def reconstruct_git_boards(commit, watchlist_path):
    raw = git("show", f"{commit}:{watchlist_path}").stdout
    data = json.loads(raw)
    loader = git("show", f"{commit}:stock_hunter/modules/data_loader.py").stdout
    match = re.search(r"DEFAULT_CATEGORY_MERGE\s*=\s*(\{.*?\})", loader, re.S)
    try:
        merge = ast.literal_eval(match.group(1)) if match else {}
    except Exception:
        merge = {}
    boards = defaultdict(set)
    for code, info in data.items():
        if not isinstance(info, dict):
            continue
        pairs = []
        for i in range(1, 10):
            cat = str(info.get(f"category{i}") or info.get(f"jiuyan_category{i}") or "").strip()
            concept = str(info.get(f"concept{i}") or info.get(f"jiuyan_concept{i}") or "").strip()
            if cat:
                pairs.append((cat, concept))
        if not pairs:
            cat = str(info.get("category") or info.get("jiuyan_category") or "").strip()
            concept = str(info.get("concept") or info.get("jiuyan_concept") or "").strip()
            if cat:
                pairs.append((cat, concept))
        for cat, _concept in pairs:
            for part in [x.strip() for x in cat.split("|") if x.strip()]:
                mapped = merge.get(part, part)
                if mapped:
                    boards[mapped].add(str(code).zfill(6))
    return boards


def main():
    checks = {}
    summary = read_json(SRC / "p0_summary.json")
    provenance = read_json(SRC / "source_provenance.json")
    inventory = read_csv(SRC / "source_inventory.csv")
    samples = read_csv(SRC / "sample_recoverability.csv")
    common = read_csv(COMMON)

    keys = {(r["code"], r["entry_date"], r["board"]) for r in common}
    sample_keys = {(r["code"], r["entry_date"], r["board"]) for r in samples}
    checks["common_42_fresh_19pop_23nonpop_22dates"] = (
        len(common) == len(keys) == 42 and all(r["freshness"] == "fresh" for r in common)
        and sum(r["actual_reason"] == "pop_sell" for r in common) == 19
        and len({r["entry_date"] for r in common}) == 22
    )
    checks["sample_42_exact_keys_all_unrecoverable"] = (
        len(samples) == 42 and sample_keys == keys
        and all(r["status"] == "UNRECOVERABLE_PIT" and not truth(r["recoverable"])
                and not truth(r["complete_pit_membership_source_found"]) for r in samples)
    )

    checks["inventory_213_and_provenance_aligned"] = (
        len(inventory) == len(provenance["sources"]) == summary["p0_counts"]["source_inventory_rows"] == 213
        and [r["source_id"] for r in inventory] == [r["source_id"] for r in provenance["sources"]]
    )
    families = Counter(r["source_family"] for r in inventory)
    historical_snapshot_n = sum(n for family, n in families.items() if family.startswith("A_")
                                and family not in ("partial_sector_breadth_archive", "premarket_filtered_archive"))
    current_snapshot_n = families["C_current"]
    checks["snapshot_scope_182_historical_plus_4_current"] = (
        historical_snapshot_n == 182 and current_snapshot_n == 4
        and historical_snapshot_n + current_snapshot_n == summary["p0_counts"]["snapshot_files"] == 186
    )
    checks["no_inventory_source_usable_for_formal"] = all(not truth(r["usable_for_formal"]) for r in inventory)
    snapshot_hash_mismatches = []
    for row in inventory:
        if not (row["source_family"].startswith("A_") or row["source_family"] == "C_current"):
            continue
        path = ROOT / row["path"]
        if not path.is_file() or sha256(path) != row["sha256"]:
            snapshot_hash_mismatches.append(row["source_id"])
    checks["all_186_snapshot_hashes_match"] = not snapshot_hash_mismatches

    cfg = read_json(FROZEN_CONFIG)
    embedded_hash = cfg.pop("config_sha256")
    canonical = json.dumps(cfg, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    semantic_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    checks["frozen_config_semantic_hash_unchanged"] = (
        semantic_hash == embedded_hash == summary["frozen_config"]["config_semantic_sha256"]
        == "8ea516784846638f7314b4f269084ee36bae862426a313b8e2efedd184b0f4de"
    )

    # 独立查询 Git，并重新计算目标板块与全板块计数，不调用被验脚本函数。
    daily = read_json(DAILY)
    git_mismatches = []
    git_present = git_target_all_match = git_all_boards_match = 0
    for entry, detail in provenance["git_candidate_by_entry_date"].items():
        latest = git("log", "-1", "--format=%H|%cI|%s", "--before", f"{entry} 09:31",
                     "--", "stock_hunter/watchlist_concept.json", "stock_hunter/watchlist_jiuyan.json").stdout.strip()
        commit = latest.split("|")[0] if latest else ""
        path = detail["watchlist_path_at_commit"]
        exists = bool(commit and path and git("cat-file", "-e", f"{commit}:{path}").returncode == 0)
        config_tracked = bool(commit and git("cat-file", "-e", f"{commit}:stock_hunter/config.json").returncode == 0)
        git_present += int(exists)
        if commit != (detail["git_commit_before_cutoff"] or "") or exists != detail["watchlist_file_in_commit"] or config_tracked:
            git_mismatches.append({"entry": entry, "stage": "commit_or_file", "commit": commit,
                                   "exists": exists, "config_tracked": config_tracked})
            continue
        if not exists:
            continue
        boards = reconstruct_git_boards(commit, path)
        items = {str(x.get("板块") or "").strip(): x for x in daily.get(entry.replace("-", ""), [])}
        expected_targets = {x["board"]: x for x in detail["target_board_detail"]}
        for board, target in expected_targets.items():
            rebuilt = len(boards.get(board, set()))
            expected_count = (items.get(board) or {}).get("股票数")
            match = expected_count is not None and rebuilt == int(expected_count)
            if rebuilt != target["rebuilt_unique"] or match != target["match"]:
                git_mismatches.append({"entry": entry, "board": board, "rebuilt": rebuilt,
                                       "reported": target["rebuilt_unique"], "match": match})
        target_all = bool(expected_targets) and all(
            (items.get(b) or {}).get("股票数") is not None
            and len(boards.get(b, set())) == int(items[b]["股票数"]) for b in expected_targets
        )
        all_boards = bool(items) and all(
            item.get("股票数") is not None and len(boards.get(board, set())) == int(item["股票数"])
            for board, item in items.items()
        )
        git_target_all_match += int(target_all)
        git_all_boards_match += int(all_boards)
        if target_all != detail["target_boards_all_match"] or all_boards != detail["all_daily_summary_boards_match"]:
            git_mismatches.append({"entry": entry, "stage": "aggregate_flags",
                                   "target_all": target_all, "all_boards": all_boards})
    checks["git_history_and_counts_independently_match"] = not git_mismatches
    checks["git_summary_18_present_2_target_dates_0_all_dates"] = (
        git_present == 18 and git_target_all_match == 2 and git_all_boards_match == 0
    )
    checks["config_untracked_and_no_runtime_proof_in_git_candidates"] = all(
        not d["config_json_tracked_in_git"] and not d["runtime_usage_evidence"]
        and not d["usable_for_formal"] for d in provenance["git_candidate_by_entry_date"].values()
    )

    stop = summary["stop"]
    checks["p0_stop_before_p1_p2_p3_performance"] = (
        summary["status"] == "UNRECOVERABLE_PIT" and stop["p0_complete"] is True
        and stop["p1_membership_rebuild_executed"] is False
        and stop["p2_minute_fetch_executed"] is False and stop["p2_minutes_fetched"] == 0
        and stop["p3_g0b_recheck_executed"] is False
        and stop["performance_executed"] is False and stop["performance"] is None
    )
    forbidden = [
        "membership.csv", "membership_rejections.csv", "minute_manifest.json",
        "minute_failures.csv", "member_minute_coverage.csv", "g0b_recheck_summary.json",
        "signals.csv", "pairs.csv", "exit_audit.csv", "ablation_pairs.csv",
    ]
    checks["no_p1_p2_p3_or_performance_artifacts"] = all(not (SRC / name).exists() for name in forbidden)
    checks["authorization_all_false"] = (
        summary["authorization"]["formal_challenger_authorized"] is False
        and summary["authorization"]["production_change_authorized"] is False
        and summary["authorization"]["parameter_search"] is False
    )
    checks["independent_replay_same_digest"] = (
        (SRC / "deterministic_digest.txt").read_text().strip()
        == (REPLAY / "deterministic_digest.txt").read_text().strip()
        == "3f56ee7d6f95741e72194114051e5662ceef8bb02a2408c60e4e90f4d0ba0f60"
    )
    replay_summary = read_json(REPLAY / "p0_summary.json")
    checks["independent_replay_same_status_and_counts"] = (
        replay_summary["status"] == summary["status"]
        and replay_summary["p0_counts"] == summary["p0_counts"]
        and replay_summary["p0_routes"] == summary["p0_routes"]
    )
    logs = [json.loads(line) for line in (SRC / "experiments.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    checks["single_experiment_log_unrecoverable_no_performance"] = (
        len(logs) == 1 and logs[0]["result_status"] == "UNRECOVERABLE_PIT"
        and logs[0]["key_metrics"]["performance_executed"] is False
    )

    reporting_issues = []
    if historical_snapshot_n == 182 and current_snapshot_n == 4:
        reporting_issues.append("报告将186个快照统称历史/备份/归档；实际为182个历史候选+4个当前禁用快照。")
    misleading = [f"{r['code']}:{r['entry_date']}:{r['board']}" for r in samples
                  if truth(r["git_target_board_count_match"])
                  and "git_candidate_target_board_count_mismatch" in r["unrecoverable_reasons"]]
    if misleading:
        reporting_issues.append("以下样本本板块Git计数匹配，却因同日其他板块不匹配被写入本板块count_mismatch原因：" + ",".join(misleading))
    reporting_issues.append("被验P0脚本将rec_status固定为False；未来新增合规来源时不能原样复用作自动可恢复判定，本次接受基于独立来源与Git复核。")

    failed = [name for name, passed in checks.items() if not passed]
    result = {
        "schema": "osc-intraday-residual-1.pit-rebuild.kimi-acceptance.v1",
        "verdict": "ACCEPT_UNRECOVERABLE_PIT_WITH_LIMITATIONS" if not failed else "REJECT_REPORT_INTEGRITY",
        "checks": checks,
        "failed_checks": failed,
        "independent_git": {"watchlist_present_dates": git_present,
                            "target_boards_all_match_dates": git_target_all_match,
                            "all_daily_boards_match_dates": git_all_boards_match},
        "snapshot_scope": {"historical_candidates": historical_snapshot_n,
                           "current_forbidden": current_snapshot_n, "total": historical_snapshot_n + current_snapshot_n},
        "reporting_issues_not_changing_verdict": reporting_issues,
        "git_mismatches": git_mismatches,
        "snapshot_hash_mismatches": snapshot_hash_mismatches,
        "scope_note": "接受现有可审计来源下的P0不可恢复裁决，不证明机制无效，不授权收益重放、challenger、生产或实盘。",
    }
    out = REPLAY / "kimi_independent_acceptance.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
