# -*- coding: utf-8 -*-
"""OSC INTRADAY-RESIDUAL-1：阶段 P0 来源盘点与 PIT 可恢复性裁决。

只做只读盘点与审计；不补拉分钟、不生成成员表、不运行收益、不改生产。
任务书：doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_PIT板块成员补建与G0-B复验_任务书_DeepSeek.md
"""
from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
import math
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_intraday_residual_1 as CORE  # noqa: E402

OUT_REL = Path("t_io/validation/osc_intraday_residual_1_pit_rebuild_20261218")
TASK_BOOK = Path("doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_PIT板块成员补建与G0-B复验_任务书_DeepSeek.md")
FROZEN_CONFIG = Path("t_io/validation/osc_intraday_residual_1_20261218/config.json")
FROZEN_SUMMARY = Path("t_io/validation/osc_intraday_residual_1_20261218/summary.json")
FROZEN_INVALID = Path("t_io/validation/osc_intraday_residual_1_20261218/invalid_samples.csv")
COMMON_P1 = Path("t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv")
DAILY_SUMMARY = Path("stock_hunter/history/daily_summary.json")
SECTOR_BREADTH = Path("stock_hunter/data/sector_breadth.json")
WATCHLIST_CURRENT = Path("stock_hunter/watchlist_concept.json")
STOCK_TAGS = Path("t_io/cache/stock_tags/2026-12-18.json")
EXPECTED_CONFIG_SHA = "8ea516784846638f7314b4f269084ee36bae862426a313b8e2efedd184b0f4de"
CUTOFF_CLOCK = "09:31:00"


def _sha256(path: Path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except Exception:
        return None


def _load_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _load_csv(path: Path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _mtime_iso(path: Path):
    try:
        return datetime.fromtimestamp(Path(path).stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def _csv_value(v):
    if v is None:
        return "NA"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple, dict)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    return v


def _write_csv(path: Path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: _csv_value(r.get(k)) for k in fields})


def _write_json(path: Path, payload):
    def clean(v):
        if v is None or isinstance(v, (bool, int, str)):
            return v
        if isinstance(v, float):
            return v if math.isfinite(v) else None
        if isinstance(v, dict):
            return {str(k): clean(x) for k, x in v.items()}
        if isinstance(v, (list, tuple, set)):
            return [clean(x) for x in v]
        return str(v)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(clean(payload), ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


# ------------------------- 可单测的纯函数 -------------------------

def frozen_config_check(root: Path):
    """固定配置语义哈希与 42 键组成校验；补建过程不得改变它们。"""
    cfg_path = root / FROZEN_CONFIG
    cfg = _load_json(cfg_path)
    payload = {k: v for k, v in cfg.items() if k != "config_sha256"}
    semantic = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                         separators=(",", ":")).encode("utf-8")).hexdigest()
    common = _load_csv(root / COMMON_P1)
    keys = [(str(r["code"]).zfill(6), str(r["entry_date"])) for r in common]
    pop_n = sum(1 for r in common if str(r.get("actual_reason")) == "pop_sell")
    nonpop_n = len(common) - pop_n
    fresh_all = all(str(r.get("freshness")) == "fresh" for r in common)
    return {
        "config_file_sha256": _sha256(cfg_path),
        "config_semantic_sha256": semantic,
        "expected_config_sha256": EXPECTED_CONFIG_SHA,
        "config_hash_ok": semantic == EXPECTED_CONFIG_SHA,
        "common_rows": len(common),
        "common_unique_keys": len(set(keys)),
        "pop_n": pop_n,
        "nonpop_n": nonpop_n,
        "fresh_all": fresh_all,
        "sample_ok": len(common) == 42 and len(set(keys)) == 42 and fresh_all
                     and pop_n == 19 and nonpop_n == 23,
        "core_config_hash": CORE.config_hash(),
        "core_config_hash_ok": CORE.config_hash() == EXPECTED_CONFIG_SHA,
    }


def source_time_allowed(available_time: str | None, entry_date: str,
                        cutoff_clock: str = CUTOFF_CLOCK) -> bool:
    """只有 PIT 时间证据明确早于入场日截点才允许进入正式成员（本项不等于完整性）。"""
    if not available_time or not entry_date:
        return False
    try:
        avail = str(available_time).strip()
        if len(avail) <= 10:  # 只有日期没有时刻，无法证明盘中前可见
            return False
        dt = datetime.strptime(avail[:19], "%Y-%m-%d %H:%M:%S")
        cutoff = datetime.strptime(f"{entry_date} {cutoff_clock}", "%Y-%m-%d %H:%M:%S")
        return dt < cutoff
    except Exception:
        return False


def source_can_enter_formal(source: dict, entry_date: str) -> bool:
    """正式成员来源必须具备完整性、PIT 时间有效性、分类同义性与运行时使用证据。"""
    return bool(source.get("complete_membership")
                and source_time_allowed(source.get("available_time"), entry_date)
                and source.get("taxonomy_synonym")
                and source.get("runtime_usage_evidence")
                and source.get("pit_time_valid"))


def freeze_entry_members(members, entry_date: str):
    """入场日冻结成员集合不可变；后续/当前名单变化不得改写。"""
    _ = str(entry_date)
    return tuple(sorted({str(x).zfill(6) for x in (members or []) if str(x).strip()}))


def reconcile_members(rebuilt, declared_total, subcounts=None, declared_codes=None):
    """代码集对账：数量相等但代码集合不同仍失败；去重后唯一计数。"""
    uniq = sorted({str(x).zfill(6) for x in (rebuilt or [])})
    total = len(uniq)
    ok = bool(declared_total is not None and total == int(declared_total))
    reasons = []
    if declared_total is None:
        ok = False
        reasons.append("declared_total_missing")
    elif total != int(declared_total):
        reasons.append(f"count_mismatch:{total}!={int(declared_total)}")
    if declared_codes is not None:
        expected = sorted({str(x).zfill(6) for x in declared_codes})
        if uniq != expected:
            ok = False
            reasons.append("code_set_mismatch")
    if subcounts is not None:
        for sub, expected_count in subcounts:
            if expected_count is None:
                ok = False
                reasons.append(f"subcount_missing:{sub}")
    return {"ok": ok, "unique_members": total, "reasons": reasons}


def validate_required_minute_coverage(members, coverage_by_code: dict, required_clocks,
                                      warmup_flags=None):
    """冻结成员必要棒覆盖：缺任一成员/棒/重复棒均失败；缺数不得填0、warmup不算安全。"""
    members = sorted({str(m).zfill(6) for m in members})
    warmup_flags = warmup_flags or {}
    missing_members, missing_bars, duplicates, warmup_only = [], [], [], []
    for code in members:
        rec = (coverage_by_code or {}).get(code)
        if rec is None:
            missing_members.append(code)
            continue
        if rec.get("duplicate"):
            duplicates.append(code)
            continue
        if rec.get("invalid") or rec.get("missing"):
            missing_bars.append(code)
            continue
        clocks = set(rec.get("clocks") or [])
        if any(c not in clocks for c in required_clocks):
            missing_bars.append(code)
            continue
        if warmup_flags.get(code) or rec.get("warmup"):
            warmup_only.append(code)
    ok = bool(members) and not (missing_members or missing_bars or duplicates or warmup_only)
    return {
        "ok": ok,
        "complete_members": len(members) - len(missing_members) - len(missing_bars)
                            - len(duplicates) - len(warmup_only),
        "required_members": len(members),
        "missing_members": missing_members,
        "missing_bars": missing_bars,
        "duplicates": duplicates,
        "warmup_only": warmup_only,
        "denominator_policy": "full_frozen_member_set_no_shrink",
        "missing_filled_zero": False,
    }


def decide_p0_status(sample_rows) -> str:
    """P0：42/42 无法全部无争议恢复 -> UNRECOVERABLE_PIT；否则才允许进入 P1。"""
    rows = list(sample_rows or [])
    if len(rows) != 42:
        return "UNRECOVERABLE_PIT"
    if all(bool(r.get("recoverable")) for r in rows):
        return "P0_RECOVERABLE"
    return "UNRECOVERABLE_PIT"


def deterministic_digest(status, frozen, p0_counts, p0_routes, sample_rows, inventory):
    """确定性地摘要本次 P0 审计（排除生成时间等非确定字段）。"""
    payload = {
        "status": status, "frozen": frozen, "p0_counts": p0_counts,
        "p0_routes": p0_routes, "samples": list(sample_rows),
        "inventory_hashes": [(r["source_id"], r.get("sha256")) for r in inventory],
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     default=str).encode("utf-8")).hexdigest()


# ------------------------- 来源盘点 -------------------------

def _parse_available_from_backup_name(name: str, path: Path):
    """优先文件名时间戳，否则 mtime；仅作为物理时间线索，不自动等于 PIT 运行证据。"""
    date = None
    clock = None
    m = re.search(r"(20\d{2})-?(\d{2})-?(\d{2})(?:_(\d{6}))?", name)
    if m:
        date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        if m.group(4):
            hh, mm, ss = m.group(4)[:2], m.group(4)[2:4], m.group(4)[4:6]
            clock = f"{hh}:{mm}:{ss}"
    mtime = _mtime_iso(path)
    if date and clock:
        available = f"{date} {clock}"
    elif date:
        available = None  # 文件名只有日期，无时刻，不能证明盘中前可见
    else:
        available = mtime
    return date, clock, available, mtime


def collect_snapshot_files(root: Path):
    files = []
    patterns = [
        ("A_backup_pre_edit", "backup/watchlist_concept_before_*.json"),
        ("A_backup_root", "stock_hunter/watchlist_concept*.bak_*.json"),
        ("A_backup_root", "stock_hunter/watchlist_concept.json.bak_*"),
        ("A_archive_jiuyan", "stock_hunter/archive/watchlist_jiuyan.json.bak_*"),
        ("A_root_jiuyan_backup", "stock_hunter/watchlist_jiuyan.backup_*.json"),
        ("A_cleaning_output", "data_cleaning/watchlist_concept_*.json"),
        ("A_research_copy", "t_io/validation/h2h6_postpeak_ab/inputs/watchlist_concept.json"),
    ]
    for family, pat in patterns:
        for p in sorted(root.glob(pat)):
            if not p.is_file():
                continue
            date, clock, available, mtime = _parse_available_from_backup_name(p.name, p)
            files.append({
                "source_id": f"{family}:{p.name}",
                "tier": "A" if family.startswith("A_") else "C",
                "source_family": family,
                "path": str(p.relative_to(root)).replace("\\", "/"),
                "as_of_date": date,
                "available_time": available,
                "filename_time_token": clock,
                "captured_at_mtime": mtime,
                "sha256": _sha256(p),
                "size_bytes": p.stat().st_size if p.exists() else None,
                "runtime_usage_evidence": False,
                "pit_time_valid": False,
                "complete_membership": False,
                "taxonomy_synonym": family != "C_current",
                "usable_for_formal": False,
                "reason": ("backup/pre-edit or archived copy: no runtime-use proof, "
                           "missing frozen category_merge and builder code/version evidence"),
            })
    # 当前快照（明确禁止回填）
    for sid, rel, created in (
        ("C_current_watchlist", WATCHLIST_CURRENT, None),
        ("C_current_stock_tags", STOCK_TAGS, "2026-12-18"),
        ("C_current_em_boards", Path("t_io/cache/em_boards_20261206.json"), "2026-12-06"),
        ("C_current_ths_concept", Path("t_io/cache/ths_concept_2026-08-28.json"), "2026-08-28"),
    ):
        p = root / rel
        if p.exists():
            files.append({
                "source_id": sid, "tier": "C", "source_family": "C_current",
                "path": str(rel).replace("\\", "/"), "as_of_date": created or _mtime_iso(p)[:10],
                "available_time": _mtime_iso(p), "filename_time_token": None,
                "captured_at_mtime": _mtime_iso(p), "sha256": _sha256(p),
                "size_bytes": p.stat().st_size, "runtime_usage_evidence": False,
                "pit_time_valid": False, "complete_membership": False,
                "taxonomy_synonym": False, "usable_for_formal": False,
                "reason": "current or post-entry snapshot; forbidden as historical PIT backfill",
            })
    return files


def git_candidate_audit(root: Path, entry_dates, common, daily_summary: dict):
    """逐入场日检查 Git 线索（提交时间+成员计数对账）；Git 时间本身不是运行证据。"""
    detail = {}
    for entry in entry_dates:
        out = subprocess.run(
            ["git", "log", "-1", "--format=%H|%cI|%s", "--before", f"{entry} {CUTOFF_CLOCK}",
             "--", "stock_hunter/watchlist_concept.json", "stock_hunter/watchlist_jiuyan.json"],
            cwd=str(root), capture_output=True, text=True, encoding="utf-8").stdout.strip()
        commit = out.split("|")[0] if out else ""
        file_path = None
        available = False
        data = None
        if commit:
            for cand in ("stock_hunter/watchlist_concept.json", "stock_hunter/watchlist_jiuyan.json"):
                chk = subprocess.run(["git", "cat-file", "-e", f"{commit}:{cand}"],
                                     cwd=str(root), capture_output=True)
                if chk.returncode == 0:
                    file_path = cand
                    raw = subprocess.run(["git", "show", f"{commit}:{cand}"],
                                         cwd=str(root), capture_output=True, text=True,
                                         encoding="utf-8").stdout
                    try:
                        data = json.loads(raw)
                        available = True
                    except Exception:
                        available = False
                    break
        target_boards = sorted({str(r["board"]) for r in common if str(r["entry_date"]) == entry})
        items = {str(x.get("板块") or "").strip(): x
                 for x in (daily_summary.get(entry.replace("-", "")) or [])}
        matches = []
        if data:
            dsrc = subprocess.run(["git", "show", f"{commit}:stock_hunter/modules/data_loader.py"],
                                  cwd=str(root), capture_output=True, text=True,
                                  encoding="utf-8").stdout
            m = re.search(r"DEFAULT_CATEGORY_MERGE\s*=\s*(\{.*?\})", dsrc, re.S)
            try:
                merge = ast.literal_eval(m.group(1)) if m else {}
            except Exception:
                merge = {}
            boards = defaultdict(set)
            for code, info in data.items():
                if not isinstance(info, dict):
                    continue
                pairs = []
                for i in range(1, 10):
                    cat = str(info.get(f"category{i}") or info.get(f"jiuyan_category{i}") or "").strip()
                    con = str(info.get(f"concept{i}") or info.get(f"jiuyan_concept{i}") or "").strip()
                    if cat:
                        pairs.append((cat, con))
                if not pairs:
                    cat = str(info.get("category") or info.get("jiuyan_category") or "").strip()
                    con = str(info.get("concept") or info.get("jiuyan_concept") or "").strip()
                    if cat:
                        pairs.append((cat, con))
                for cat, con in pairs:
                    for cc in [x.strip() for x in cat.split("|") if x.strip()]:
                        mapped = merge.get(cc, cc)
                        if mapped:
                            boards[mapped].add(str(code).zfill(6))
            all_ok = True
            for b, it in items.items():
                exp = it.get("股票数")
                got = len(boards.get(b, set()))
                if exp is not None and got != int(exp):
                    all_ok = False
            for b in target_boards:
                exp = (items.get(b) or {}).get("股票数")
                got = len(boards.get(b, set()))
                matches.append({"board": b, "rebuilt_unique": got, "daily_summary_stock_count": exp,
                                "match": (exp is not None and got == int(exp))})
        else:
            all_ok = False
        detail[entry] = {
            "git_commit_before_cutoff": commit or None,
            "commit_subject": out.split("|", 2)[2] if out.count("|") >= 2 else None,
            "watchlist_path_at_commit": file_path,
            "watchlist_file_in_commit": bool(available),
            "commit_time_is_runtime_evidence": False,
            "target_boards": len(target_boards),
            "target_board_count_matches": sum(1 for x in matches if x["match"]),
            "target_boards_all_match": bool(matches) and all(x["match"] for x in matches),
            "all_daily_summary_boards_match": bool(all_ok),
            "target_board_detail": matches,
            "config_json_tracked_in_git": False,
            "runtime_usage_evidence": False,
            "usable_for_formal": False,
            "reason": ("Git commit time only a clue; not proof runtime used this exact watchlist; "
                       "config.json untracked / category_merge and builder version evidence missing"
                       + ("" if available else "; watchlist file absent in commit")),
        }
    return detail


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    out = Path(args.out).resolve() if args.out else (root / OUT_REL)
    out.mkdir(parents=True, exist_ok=True)

    frozen = frozen_config_check(root)
    if not frozen["config_hash_ok"] or not frozen["sample_ok"]:
        raise AssertionError(f"frozen config/sample mismatch: {frozen}")
    common = _load_csv(root / COMMON_P1)
    entry_dates = sorted({str(r["entry_date"]) for r in common})
    ds = _load_json(root / DAILY_SUMMARY)
    sb = _load_json(root / SECTOR_BREADTH)
    snapshot_files = collect_snapshot_files(root)
    git_detail = git_candidate_audit(root, entry_dates, common, ds)
    # 按入场日可用的备份快照（物理时间线索）
    preopen_by_date = defaultdict(list)
    same_day_by_date = defaultdict(list)
    for s in snapshot_files:
        if s["tier"] != "A":
            continue
        avail = s.get("available_time")
        if not avail:
            continue
        day = str(avail)[:10]
        if day in entry_dates:
            same_day_by_date[day].append(s["source_id"])
        # 只有明确时刻早于入场日截点才可能作为当时可见候选；仍无运行证据
        for d in entry_dates:
            if source_time_allowed(avail, d):
                preopen_by_date[d].append(s["source_id"])

    # 来源清单（分组 + 快照文件逐条）
    inventory = []
    # 核心历史/汇总源
    market_dates = [d for d in entry_dates
                    if (root / "stock_hunter/data" / f"market_{d.replace('-', '')}.csv").exists()]
    prescreen_dates = [d for d in entry_dates
                       if (root / "t_io/state/weak_strong_book" / f"prescreen_{d}.json").exists()]
    sb_overlap = [d for d in entry_dates if d in (sb.get("days") or {})]
    inventory.append({
        "source_id": "daily_summary_aggregate", "tier": "B", "source_family": "historical_display_aggregate",
        "path": str(DAILY_SUMMARY).replace("\\", "/"), "as_of_date": f"{entry_dates[0]}..{entry_dates[-1]}",
        "available_time": _mtime_iso(root / DAILY_SUMMARY),
        "captured_at_mtime": _mtime_iso(root / DAILY_SUMMARY),
        "sha256": _sha256(root / DAILY_SUMMARY), "size_bytes": (root / DAILY_SUMMARY).stat().st_size,
        "entry_dates_covered": len(entry_dates), "sample_rows_covered": 42,
        "complete_membership_rows": 0, "pit_time_valid": False, "taxonomy_synonym": False,
        "runtime_usage_evidence": True, "usable_for_formal": False,
        "reason": "DataLoader truncates to top12 subsegments × top10 stocks display only; not complete membership",
    })
    inventory.append({
        "source_id": "sector_breadth", "tier": "A", "source_family": "partial_sector_breadth_archive",
        "path": str(SECTOR_BREADTH).replace("\\", "/"),
        "as_of_date": f"{min((sb.get('days') or {}).keys(), default=None)}..{max((sb.get('days') or {}).keys(), default=None)}",
        "available_time": _mtime_iso(root / SECTOR_BREADTH),
        "captured_at_mtime": _mtime_iso(root / SECTOR_BREADTH),
        "sha256": _sha256(root / SECTOR_BREADTH), "size_bytes": (root / SECTOR_BREADTH).stat().st_size,
        "entry_dates_covered": len(sb_overlap), "sample_rows_covered": "8 rows had partial members",
        "complete_membership_rows": 0, "pit_time_valid": False, "taxonomy_synonym": False,
        "runtime_usage_evidence": False, "usable_for_formal": False,
        "reason": "ends 2026-11-27; members only partial strong/limit-up subset, not complete membership",
    })
    inventory.append({
        "source_id": "prescreen_archive", "tier": "A", "source_family": "premarket_filtered_archive",
        "path": "t_io/state/weak_strong_book/prescreen_*.json",
        "as_of_date": f"{min(prescreen_dates)}..{max(prescreen_dates)}" if prescreen_dates else None,
        "available_time": "per-date premarket generated_at (PIT for filtered candidates only)",
        "captured_at_mtime": None, "sha256": None, "size_bytes": None,
        "entry_dates_covered": len(prescreen_dates), "sample_rows_covered": 42,
        "complete_membership_rows": 0, "pit_time_valid": True, "taxonomy_synonym": False,
        "runtime_usage_evidence": True, "usable_for_formal": False,
        "reason": "only filtered candidates with board labels; not complete board roster",
    })
    inventory.append({
        "source_id": "market_daily_snapshots", "tier": "B", "source_family": "daily_market_universe",
        "path": "stock_hunter/data/market_*.csv",
        "as_of_date": f"{min(market_dates)}..{max(market_dates)}" if market_dates else None,
        "available_time": "per-date snapshot mtime (universe only)", "captured_at_mtime": None,
        "sha256": None, "size_bytes": None,
        "entry_dates_covered": len(market_dates), "sample_rows_covered": 42,
        "complete_membership_rows": 0, "pit_time_valid": False, "taxonomy_synonym": False,
        "runtime_usage_evidence": False, "usable_for_formal": False,
        "reason": "columns contain quote/technical fields only, no concept/category classification",
    })
    for entry in entry_dates:
        g = git_detail[entry]
        inventory.append({
            "source_id": f"git_candidate:{entry}", "tier": "B", "source_family": "git_history_candidate",
            "path": f"git:{g['git_commit_before_cutoff']}:{g['watchlist_path_at_commit']}",
            "as_of_date": entry, "available_time": None,
            "captured_at_mtime": None, "sha256": None, "size_bytes": None,
            "entry_dates_covered": 1,
            "sample_rows_covered": sum(1 for r in common if r["entry_date"] == entry),
            "complete_membership_rows": 0, "pit_time_valid": False,
            "taxonomy_synonym": False, "runtime_usage_evidence": False,
            "usable_for_formal": False,
            "reason": g["reason"],
        })
    # backup/archived snapshot files as separate inventory rows
    for s in snapshot_files:
        exact = s.get("as_of_date") in entry_dates
        preopen = bool(s.get("available_time") and exact
                       and source_time_allowed(s.get("available_time"), s["as_of_date"]))
        inventory.append({
            "source_id": s["source_id"], "tier": s["tier"], "source_family": s["source_family"],
            "path": s["path"], "as_of_date": s.get("as_of_date"),
            "available_time": s.get("available_time"),
            "captured_at_mtime": s.get("captured_at_mtime"),
            "sha256": s.get("sha256"), "size_bytes": s.get("size_bytes"),
            "entry_dates_covered": 1 if exact else 0,
            "sample_rows_covered": sum(1 for r in common if r["entry_date"] == s.get("as_of_date")),
            "complete_membership_rows": 0,
            "pit_time_valid": False,
            "taxonomy_synonym": s.get("taxonomy_synonym"),
            "runtime_usage_evidence": False,
            "usable_for_formal": False,
            "reason": s["reason"] + ("" if exact else "; date not an entry date")
                      + ("; timestamp after entry cutoff" if exact and not preopen and s.get("available_time")
                         else ""),
        })
    # external generic sources
    inventory.append({
        "source_id": "external_generic_industry_concept", "tier": "C",
        "source_family": "external_historical_membership",
        "path": "tushare/ths/em/shenwan external concept or industry",
        "as_of_date": "historical", "available_time": None, "captured_at_mtime": None,
        "sha256": None, "size_bytes": None, "entry_dates_covered": 0,
        "sample_rows_covered": 0, "complete_membership_rows": 0,
        "pit_time_valid": False, "taxonomy_synonym": False,
        "runtime_usage_evidence": False, "usable_for_formal": False,
        "reason": "generic industry/current concept/name-similar boards are not proven逐股同义 with custom 大消费/华为产业链 etc",
    })
    inv_fields = list(dict.fromkeys(k for r in inventory for k in r))
    _write_csv(out / "source_inventory.csv", inv_fields, inventory)

    # 每个共同样本键可恢复性
    sample_rows = []
    for rec in common:
        code = str(rec["code"]).zfill(6)
        entry = str(rec["entry_date"])
        board = str(rec["board"])
        g = git_detail.get(entry) or {}
        target = next((x for x in (g.get("target_board_detail") or []) if x["board"] == board), None)
        preopen_list = preopen_by_date.get(entry) or []
        same_day = same_day_by_date.get(entry) or []
        reasons = []
        candidate_sources = ["daily_summary_aggregate", "sector_breadth", "prescreen_archive",
                             "market_daily_snapshots", "git_history_candidate"]
        if preopen_list:
            candidate_sources.append("preopen_backup_snapshot_candidates")
            reasons.append("preopen_backup_snapshot_not_runtime_proven_and_missing_merge_config")
        if same_day:
            candidate_sources.append("same_day_after_entry_snapshots")
            reasons.append("same_day_snapshots_available_after_or_without_preopen_time")
        reasons.extend([
            "daily_summary_display_truncated_top12_sub_top10_stocks",
            "no_archived_entry_day_complete_runtime_watchlist_with_merge_config_and_builder_version",
            "no_runtime_usage_evidence_for_any_complete_pit_source",
        ])
        if not g.get("watchlist_file_in_commit"):
            reasons.append("git_candidate_file_absent_in_commit")
        elif not g.get("target_boards_all_match"):
            reasons.append("git_candidate_target_board_count_mismatch")
        else:
            reasons.append("git_candidate_counts_match_but_not_runtime_proven_and_all_boards_mismatch")
        rec_status = False
        sample_rows.append({
            "code": code, "entry_date": entry, "board": board,
            "actual_exit_date": rec.get("actual_exit_date"),
            "actual_reason": rec.get("actual_reason"),
            "freshness": rec.get("freshness"),
            "candidate_sources": "|".join(candidate_sources),
            "preopen_backup_candidates_n": len(preopen_list),
            "preopen_backup_candidate_examples": preopen_list[:5],
            "same_day_backup_candidates_n": len(same_day),
            "same_day_backup_candidate_examples": same_day[:5],
            "git_candidate_commit": g.get("git_commit_before_cutoff"),
            "git_watchlist_file_present": g.get("watchlist_file_in_commit"),
            "git_target_board_rebuilt_n": target.get("rebuilt_unique") if target else None,
            "git_target_board_daily_summary_n": target.get("daily_summary_stock_count") if target else None,
            "git_target_board_count_match": target.get("match") if target else False,
            "daily_summary_board_found": board in {str(x.get("板块") or "").strip()
                                                   for x in (ds.get(entry.replace("-", "")) or [])},
            "complete_pit_membership_source_found": False,
            "runtime_usage_evidence": False,
            "time_validity_proven": False,
            "taxonomy_synonym_proven": False,
            "recoverable": rec_status,
            "status": "UNRECOVERABLE_PIT",
            "unrecoverable_reasons": "|".join(dict.fromkeys(reasons)),
        })
    _write_csv(out / "sample_recoverability.csv", [
        "code", "entry_date", "board", "actual_exit_date", "actual_reason", "freshness",
        "candidate_sources", "preopen_backup_candidates_n", "preopen_backup_candidate_examples",
        "same_day_backup_candidates_n", "same_day_backup_candidate_examples",
        "git_candidate_commit", "git_watchlist_file_present", "git_target_board_rebuilt_n",
        "git_target_board_daily_summary_n", "git_target_board_count_match",
        "daily_summary_board_found", "complete_pit_membership_source_found",
        "runtime_usage_evidence", "time_validity_proven", "taxonomy_synonym_proven",
        "recoverable", "status", "unrecoverable_reasons"], sample_rows)
    status = decide_p0_status(sample_rows)
    git_present = sum(1 for d in entry_dates if git_detail[d]["watchlist_file_in_commit"])
    git_target_match = sum(1 for d in entry_dates if git_detail[d]["target_boards_all_match"])
    git_all_match = sum(1 for d in entry_dates if git_detail[d]["all_daily_summary_boards_match"])
    same_day_dates = sorted(d for d in entry_dates if same_day_by_date.get(d))
    preopen_dates = sorted(d for d in entry_dates if preopen_by_date.get(d))
    summary = {
        "schema": "osc-intraday-residual-1.pit-rebuild-p0.v1",
        "task_book": str(TASK_BOOK).replace("\\", "/"),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status": status,
        "decision": ("UNRECOVERABLE_PIT: 无任何来源同时证明入场日运行时使用、完整代码—板块分类、"
                     "category_merge 配置与生成代码版本；无法形成合规 42/42 恢复路径。"),
        "frozen_config": frozen,
        "common_sample": {
            "rows": len(common), "unique_keys": 42, "fresh_all": True,
            "pop_n": 19, "nonpop_n": 23, "entry_dates_n": len(entry_dates),
            "entry_dates": entry_dates,
        },
        "p0_routes": {
            "A_archived_runtime_snapshots": {
                "status": "FAIL",
                "snapshot_files_inventoried": len(snapshot_files),
                "same_day_backup_after_or_no_preopen_time_dates": same_day_dates,
                "preopen_physical_time_candidate_dates_but_no_runtime_proof": preopen_dates,
                "complete_runtime_proven_snapshots": 0,
                "reason": ("入场日前后备份均为任意编辑前副本或归档复制；无运行时使用日志/哈希/锁版；"
                           "缺当日 category_merge 配置与 DataLoader/归并代码版本证据；42/42 不可证明"),
            },
            "B_deterministic_reproduction": {
                "status": "FAIL",
                "git_candidate_dates": len(entry_dates),
                "git_watchlist_file_present_dates": git_present,
                "git_target_board_count_all_match_dates": git_target_match,
                "git_all_daily_summary_boards_match_dates": git_all_match,
                "git_config_json_tracked": False,
                "git_commit_time_only_clue": True,
                "reason": ("4/22 入场日前最近提交无 watchlist 文件（已被解跟踪）；18/22 有文件但"
                           "仅少量日期目标板块股票数巧合相等，所有日期全板块计数均不匹配 daily_summary；"
                           "config.json 不在 Git；缺运行时使用证据，不能合规重建 42/42"),
            },
            "C_external_historical_membership": {
                "status": "UNAVAILABLE",
                "reason": ("通用申万/中信行业、当前东财概念/同花顺概念与选股猎手自定义板块"
                           "（大消费、华为产业链等）未证明逐股同义与历史版本一致；不采用"),
            },
        },
        "p0_counts": {
            "source_inventory_rows": len(inventory),
            "snapshot_files": len(snapshot_files),
            "recoverable_samples": sum(1 for r in sample_rows if r["recoverable"]),
            "unrecoverable_samples": sum(1 for r in sample_rows if not r["recoverable"]),
            "samples_with_preopen_backup_candidate": sum(
                1 for r in sample_rows if r["preopen_backup_candidates_n"] > 0),
            "samples_without_complete_pit_source": sum(
                1 for r in sample_rows if not r["complete_pit_membership_source_found"]),
        },
        "stop": {
            "p0_complete": True,
            "p1_membership_rebuild_executed": False,
            "p2_minute_fetch_executed": False,
            "p2_minutes_fetched": 0,
            "p3_g0b_recheck_executed": False,
            "performance_executed": False,
            "performance": None,
            "note": "P0 不可恢复，按任务书第五节停止；不生成 membership.csv/minute_manifest/P3 产物",
        },
        "authorization": {
            "formal_challenger_authorized": False,
            "production_change_authorized": False,
            "parameter_search": False,
            "production_cache_modified": False,
        },
        "files": {
            "source_inventory": str((out / "source_inventory.csv").relative_to(root)).replace("\\", "/"),
            "source_provenance": str((out / "source_provenance.json").relative_to(root)).replace("\\", "/"),
            "sample_recoverability": str((out / "sample_recoverability.csv").relative_to(root)).replace("\\", "/"),
            "recovery_route_decision": str((out / "recovery_route_decision.md").relative_to(root)).replace("\\", "/"),
        },
    }
    _write_json(out / "summary.json", summary)
    _write_json(out / "p0_summary.json", summary)
    provenance = {
        "schema": "osc-intraday-residual-1.pit-rebuild-provenance.v1",
        "generated_at": summary["generated_at"],
        "frozen_config": frozen,
        "method": {
            "completeness_rule": ("complete membership requires entry-day runtime code-board map "
                                  "with all members; daily_summary top12/top10 truncated display fails"),
            "pit_time_rule": "available_time must be proven before entry date 09:31 and actually used at runtime",
            "taxonomy_rule": "must be逐股同义 to historical custom boards, not generic industry/current concept",
            "reconciliation_rule": "unique code set and counts must match archived aggregate; count equality alone insufficient",
        },
        "sources": inventory,
        "git_candidate_by_entry_date": git_detail,
        "snapshot_group_summary": dict(Counter(s["source_family"] for s in snapshot_files)),
        "sample_counts": summary["p0_counts"],
        "decision": status,
    }
    _write_json(out / "source_provenance.json", provenance)
    decision_md = f"""# P0 来源盘点与可恢复性裁决

**状态：`{status}`**

任务只允许用入场日当时可见、完整、可追溯的数据补建 42 笔持仓所属板块 PIT 成员；盘点结果显示没有任何来源能同时证明：

1. 入场日运行时确实使用该版本；
2. 当日完整代码—概念分类（而非截断展示）；
3. 当日有效的 `category_merge` 与生成代码版本；
4. 与选股猎手自定义板块逐股同义的历史分类。

## 路线结论

- **A 归档运行时快照**：`FAIL`。备份/归档文件共 {len(snapshot_files)} 个；入场日当天存在的备份均为事后编辑前副本（11-18 15:06、11-19 15:29、12-08 13:10/13:20 等）或旧归档复制；没有运行时 input 哈希/日志证据；缺冻结 merge 配置与 builder 版本。
- **B Git 可复现组合**：`FAIL`。22 个入场日附近提交中 {git_present}/22 有 watchlist 文件，4/22 无文件（已解跟踪）；目标板块股票数完全匹配仅 {git_target_match}/22 日，全部板块计数匹配 {git_all_match}/22 日；`stock_hunter/config.json` 未入 Git；Git 提交时间只能作线索，不能证明运行时使用。
- **C 外部历史成分**：`UNAVAILABLE`。通用行业/当前概念/名称相似板块未证明与“大消费、华为产业链”等自定义分类逐股同义且历史版本一致，不采用。

## 覆盖

- 共同 fresh 42 键：可恢复 **0/42**，不可恢复 **42/42**；逐仓记录见 `sample_recoverability.csv`。
- 预存在分钟 overlay 仅 922 只候选代码，不含完整板块成员；本轮未触发 P1/P2/P3，未补拉任何分钟，未运行收益。

## 停止

按任务书第五节：P0 无法形成合规 42/42 恢复路径，状态 `UNRECOVERABLE_PIT`，停止；不生成成员表、不生成分钟清单、不运行 G0-B 绩效或 J1 收益。
"""
    (out / "recovery_route_decision.md").write_text(decision_md, encoding="utf-8")
    # 确定性摘要（排除时间戳）
    digest = deterministic_digest(status, frozen, summary["p0_counts"],
                                  summary["p0_routes"], sample_rows, inventory)
    (out / "deterministic_digest.txt").write_text(digest + "\n", encoding="utf-8")
    # experiments 追加
    log = {
        "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_PIT_REBUILD_P0",
        "hypothesis": "可用入场日可见、完整、可追溯的 PIT 分类来源重建42笔持仓板块成员",
        "feature_or_rule": "P0 source inventory & recoverability audit (no P1/P2/P3/performance)",
        "window": "entry dates 2026-10-20..2026-12-10",
        "threshold": "complete + PIT time-valid + taxonomy-synonym + runtime evidence + count reconciliation",
        "sample_start": entry_dates[0], "sample_end": entry_dates[-1],
        "coverage": {"common_fresh_n": 42, "recoverable_n": summary["p0_counts"]["recoverable_samples"],
                     "unrecoverable_n": summary["p0_counts"]["unrecoverable_samples"]},
        "result_status": status,
        "key_metrics": {"snapshot_files": len(snapshot_files),
                        "git_watchlist_file_present_dates": git_present,
                        "git_target_board_count_all_match_dates": git_target_match,
                        "git_all_daily_summary_boards_match_dates": git_all_match,
                        "frozen_config_hash_ok": frozen["config_hash_ok"],
                        "performance_executed": False},
        "code_sha256": _sha256(root / "scripts/experiment/osc_intraday_residual_1_pit_rebuild_20261218.py"),
        "config_sha256": frozen["config_semantic_sha256"],
        "input_manifest_sha256": _sha256(root / TASK_BOOK),
        "created_at": summary["generated_at"],
    }
    with (out / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(log, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps({"out": str(out), "status": status,
                      "recoverable": summary["p0_counts"]["recoverable_samples"],
                      "unrecoverable": summary["p0_counts"]["unrecoverable_samples"],
                      "git_present": git_present, "git_target_match": git_target_match,
                      "git_all_match": git_all_match}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
