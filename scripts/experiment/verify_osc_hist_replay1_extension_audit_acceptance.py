# -*- coding: utf-8 -*-
"""Kimi 独立验收 OSC HIST-REPLAY-1 扩展预审；不导入被验实现。"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path


EXPECTED_DATES = [
    "2026-10-12", "2026-10-13", "2026-10-14",
    "2026-10-15", "2026-10-16", "2026-12-18",
]
ORIGINAL_DATES = [
    "2026-10-19", "2026-10-23", "2026-10-29", "2026-10-30",
    "2026-11-02", "2026-11-03", "2026-11-10", "2026-11-11",
    "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17",
    "2026-11-19", "2026-11-20", "2026-11-25", "2026-11-30",
    "2026-12-04",
]
REQUIRED_FIELDS = ("low", "close", "vwap", "prev_close", "ma20", "gates")
EXPECTED_FAMILIES = {
    "workspace_archived_prescreen": 45,
    "workspace_archived_decision": 37,
    "workspace_other_engine_trace": 3,
    "workspace_gate_sample_auxiliary": 1,
    "git_history_query": 1,
    "backup_snapshot_scan": 1,
    "owner_external_archive": 1,
}
EXPECTED_EXCLUSION_REASONS = {
    "archive_decision_missing": 5,
    "prescreen_missing": 5,
    "trace_schema_not_archived_osc_decision": 4,
    "gate_sample_not_main_channel_archived_decision": 1,
    "evaluated_stocks_missing_required_fields": 1,
    "ok_rows_missing_required_decision_fields": 1,
    "entry_minute_data_insufficient": 1,
    "exit_open_censored": 1,
}
BANNED_PERFORMANCE_KEYS = {
    "net_return", "mean_delta", "paired_t", "MDD", "mdd", "pop_return",
    "asc_return", "desc_return", "delta_final", "asc_mdd", "desc_mdd",
    "worst_day_delta", "day_deltas", "equity", "cohort_daily_equity",
}


def load_json(path: Path):
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f)


def load_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def aggregate_hash(path: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if not p.is_file():
            continue
        h.update(p.relative_to(path).as_posix().encode("utf-8"))
        h.update(b"\0")
        h.update(sha256_file(p).encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def tree_hashes(path: Path):
    return {
        p.relative_to(path).as_posix(): sha256_file(p)
        for p in sorted(path.rglob("*")) if p.is_file()
    }


def contains_banned_key(value) -> list[str]:
    found = []
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key) in BANNED_PERFORMANCE_KEYS:
                found.append(str(key))
            found.extend(contains_banned_key(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(contains_banned_key(child))
    return found


def minute_10am_available(path: Path, date: str) -> bool:
    if not path.exists():
        return False
    payload = load_json(path)
    rows = payload.get("rows") if isinstance(payload, dict) else []
    if not isinstance(rows, list):
        return False
    return any(
        isinstance(row, dict)
        and str(row.get("time") or "").startswith(date)
        and str(row.get("time") or "")[11:16] == "10:00"
        for row in rows
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument(
        "--official",
        default="t_io/validation/osc_hist_replay1_extension_audit/audit_20261218_001",
    )
    parser.add_argument(
        "--replay",
        default="t_io/validation/osc_hist_replay1_extension_audit_kimi_replay/audit_20261218_kimi",
    )
    parser.add_argument(
        "--out",
        default="t_io/validation/osc_hist_replay1_extension_audit_kimi/acceptance_summary.json",
    )
    args = parser.parse_args()
    root = Path(args.root).resolve()
    official = (root / args.official).resolve()
    replay = (root / args.replay).resolve()
    out = (root / args.out).resolve()

    checks = []

    def check(name: str, actual, expected, detail: str = ""):
        ok = actual == expected
        checks.append({
            "name": name, "ok": ok, "actual": actual,
            "expected": expected, "detail": detail,
        })
        return ok

    summary = load_json(official / "summary.json")
    replay_summary = load_json(replay / "summary.json")
    data = load_json(official / "data_audit_summary.json")
    proposed = load_json(official / "proposed_date_freeze.json")
    recovered = load_json(official / "recovered_source_manifest.json")
    inventory = load_csv(official / "source_inventory.csv")
    date_rows = load_csv(official / "extension_date_audit.csv")
    exclusions = load_csv(official / "exclusions.csv")
    pool = load_csv(official / "qualified_pool" / "2026-12-18.csv")
    by_date = {row["date"]: row for row in date_rows}

    check("阶段A状态", summary.get("status"), "BLOCKED_DATA")
    check("重放状态", replay_summary.get("status"), "BLOCKED_DATA")
    check("正式摘要哈希", summary.get("deterministic_digest"),
          "fc4a46311e798fbc701c4778043b1d7b613090e7a923bf9baf51256166092ce6")
    check("双现场摘要一致", replay_summary.get("deterministic_digest"),
          summary.get("deterministic_digest"))
    official_tree = tree_hashes(official)
    replay_tree = tree_hashes(replay)
    check("双现场文件集合一致", sorted(replay_tree), sorted(official_tree))
    differing_files = sorted(
        rel for rel in official_tree
        if rel not in replay_tree or replay_tree[rel] != official_tree[rel]
    )
    check("双现场逐文件一致", differing_files, [])

    check("来源清单总数", len(inventory), 89)
    check("来源族分布", dict(sorted(Counter(
        row["source_family"] for row in inventory).items())), EXPECTED_FAMILIES)
    check("扩展日期清单", data.get("discovered_extension_dates"), EXPECTED_DATES)
    check("逐日审计行数", len(date_rows), 6)
    check("B0日期", [row["date"] for row in date_rows if row["block"] == "B0"],
          EXPECTED_DATES[:5])
    check("S4日期", [row["date"] for row in date_rows if row["block"] == "S4"],
          ["2026-12-18"])
    check("全部新增日期均未成为候选", [
        row["date"] for row in date_rows
        if row["main_channel_candidate"] == "true" or row["proposed_main_date"] == "true"
    ], [])
    check("B0无archived prescreen或decision", {
        date: {
            "prescreen": (root / "t_io/state/weak_strong_book" / f"prescreen_{date}.json").exists(),
            "decision": (root / "t_io/state/weak_strong_book" / f"decision_{date}.json").exists(),
        } for date in EXPECTED_DATES[:5]
    }, {date: {"prescreen": False, "decision": False} for date in EXPECTED_DATES[:5]})
    check("Git历史未恢复主通道来源", summary["source_scope"]["git_query"]["matches"], 0)
    check("备份扫描未恢复主通道来源",
          data.get("backup_scan_outside_main_decision_matches"), 0)
    check("恢复清单为空", recovered.get("recovered_sources"), [])

    date = "2026-12-18"
    pre = load_json(root / "t_io/state/weak_strong_book" / f"prescreen_{date}.json")
    decision = load_json(root / "t_io/state/weak_strong_book" / f"decision_{date}.json")
    stocks = decision.get("stocks") or []
    ok_rows = [row for row in stocks if isinstance(row, dict) and row.get("reason") == "ok"]
    candidates = pre.get("candidates") if isinstance(pre.get("candidates"), dict) else {}
    check("12月18日盘前候选数", [pre.get("candidates_n"), len(candidates)], [96, 96])
    check("12月18日完整评估集合", len(stocks), 96)
    check("12月18日reason ok数量", len(ok_rows), 15)
    missing = {
        field: sum(1 for row in ok_rows if row.get(field) is None)
        for field in REQUIRED_FIELDS
    }
    check("12月18日ok行六项缺失", missing, {field: 15 for field in REQUIRED_FIELDS})
    row18 = by_date[date]
    check("12月18日漏斗勾稽", row18.get("funnel_reconciled"), "true")
    check("12月18日板块勾稽", row18.get("board_reconciliation_ok"), "true")
    check("12月18日PIT时点", row18.get("pit_timing_ok"), "true")
    check("12月18日字段完整性", row18.get("required_fields_complete"), "false")
    check("12月18日主通道候选", row18.get("main_channel_candidate"), "false")

    codes = sorted(str(row.get("code")) for row in ok_rows)
    overlay = root / "t_io/validation/osc_entry_quality_repair_20261218/minutes"
    production = root / "t_io/cache/tushare_mins"
    overlay_n = 0
    production_n = 0
    for code in codes:
        suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
        filename = f"{code}.{suffix}_5min.json"
        overlay_n += int(minute_10am_available(overlay / filename, date))
        production_n += int(minute_10am_available(production / filename, date))
    gate = load_json(root / "t_io/validation/gate_samples" / f"{date}.json")
    gate_bars = gate.get("bars") if isinstance(gate.get("bars"), dict) else {}
    gate_n = sum(1 for code in codes if code in gate_bars)
    check("12月18日统一overlay十点数据", [overlay_n, len(codes)], [0, 15])
    check("12月18日生产Tushare十点数据", [production_n, len(codes)], [0, 15])
    check("辅助gate样本仅作旁证", [gate_n, len(codes)], [15, 15])
    entry = summary["date_2026_12_18"]["entry_exit"]
    check("12月18日开放右删失", {
        "entry": entry.get("entry_data_status"),
        "exit": entry.get("exit_data_status"),
        "open": entry.get("open_censored"),
        "closed": entry.get("closed_eligible"),
    }, {"entry": "insufficient", "exit": "open_censored",
        "open": True, "closed": False})

    check("排除记录总数", len(exclusions), 19)
    check("排除记录类型", dict(sorted(Counter(
        row["record_type"] for row in exclusions).items())), {"date": 14, "source": 5})
    check("排除原因分布", dict(sorted(Counter(
        row["reason_code"] for row in exclusions).items())), EXPECTED_EXCLUSION_REASONS)
    check("排除仅基于数据质量", sorted(set(
        row["data_quality_only"] for row in exclusions)), ["true"])
    check("拟冻结新增日期为空", proposed.get("proposed_main_dates"), [])
    check("B0冻结日期为空", proposed["extension_time_blocks"]["B0"]["dates"], [])
    check("S4冻结日期为空", proposed["extension_time_blocks"]["S4"]["dates"], [])
    check("原17日保持不变", proposed.get("original_005_dates"), ORIGINAL_DATES)
    check("预计合并日数", proposed.get("expected_merged_days"), 17)
    check("原样本保护标记", proposed.get("originals_preserved"), True)
    check("冻结文件无绩效字段", contains_banned_key(proposed), [])
    check("诊断池行数", len(pool), 15)
    check("诊断池无绩效字段", contains_banned_key(pool), [])

    baseline = summary["baseline_005"]
    actual_code_hashes = {
        rel: sha256_file(root / rel) for rel in baseline["code_hashes"]
    }
    expected_code_hashes = {
        rel: item["expected"] for rel, item in baseline["code_hashes"].items()
    }
    check("005代码哈希独立复核", actual_code_hashes, expected_code_hashes)
    check("原预注册哈希独立复核", sha256_file(root / baseline["prereg"]["path"]),
          baseline["prereg"]["expected"])
    baseline_dir = root / baseline["baseline_dir"]
    check("005现场聚合哈希独立复核", aggregate_hash(baseline_dir),
          "28233ac78f64c4efdb1acaaa3ccedd384df925667a6016a636b7e825ca654ded")
    paired_dates = [row.get("entry_date") or row.get("date")
                    for row in load_csv(baseline_dir / "paired_cohort_returns.csv")]
    check("005原配对日独立复核", paired_dates, ORIGINAL_DATES)
    check("005前后现场一致标记", baseline.get("baseline_dir_unchanged"), True)

    check("未执行绩效计算", {
        "performance_executed": summary.get("performance_executed"),
        "performance": summary.get("performance"),
        "trades_generated": summary.get("trades_generated"),
        "equity_generated": summary.get("equity_generated"),
        "returns_computed": summary.get("returns_computed"),
        "stage_b_authorized": summary.get("stage_b_authorized"),
    }, {
        "performance_executed": False, "performance": None,
        "trades_generated": False, "equity_generated": False,
        "returns_computed": False, "stage_b_authorized": False,
    })
    allowed_files = {
        "summary.json", "deterministic_digest.txt", "decision.md",
        "data_audit_summary.json", "proposed_date_freeze.json",
        "recovered_source_manifest.json", "exclusions.csv",
        "qualified_pool/2026-12-18.csv", "extension_date_audit.csv",
        "source_inventory.csv",
    }
    check("阶段A产物集合", sorted(official_tree), sorted(allowed_files))

    failed = [item["name"] for item in checks if not item["ok"]]
    payload = {
        "schema": "osc-hist-replay1-extension-audit-kimi-acceptance.v1",
        "status": "ACCEPT_BLOCKED_DATA" if not failed else "REJECT_ACCEPTANCE",
        "stage_b_authorized": False,
        "new_dates_frozen": [],
        "economic_conclusion": None,
        "official_dir": official.relative_to(root).as_posix(),
        "replay_dir": replay.relative_to(root).as_posix(),
        "deterministic_digest": summary.get("deterministic_digest"),
        "checks_total": len(checks),
        "checks_passed": len(checks) - len(failed),
        "failed_checks": failed,
        "checks": checks,
        "warnings": [
            "2026-12-18非候选日仍写入qualified_pool/2026-12-18.csv；仅可视为诊断池，不得并入主样本或阶段B。",
            "B0空结果只覆盖任务书允许且已盘点的工作区、Git历史与备份范围，不代表全机器绝对不存在外部档案。",
            "audit_reference_time用于阶段A状态标记，不是阶段B simulation_time；后续即使D+1形成也须重新预审。",
        ],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": payload["status"], "checks_total": len(checks),
        "checks_passed": payload["checks_passed"], "failed_checks": failed,
        "out": str(out),
    }, ensure_ascii=False))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
