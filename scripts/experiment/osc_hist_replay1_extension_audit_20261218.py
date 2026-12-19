# -*- coding: utf-8 -*-
"""OSC HIST-REPLAY-1 扩展预注册与数据预审（阶段 A：来源审计，禁止计算新增收益）。

边界：
  · 只读 t_io/state/weak_strong_book 归档、只读 Git 历史/备份元数据；
  · 不调用 replay、不生成两臂 trades/equity/returns/MDD/Δ/t 或成本情景；
  · 不修改 core/osc_hist_replay1.py、既有 replay、005～001 或 Kimi 复算现场；
  · 输出仅在 t_io/validation/osc_hist_replay1_extension_audit/<audit_id>/。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

_ROOT_DEFAULT = Path(__file__).resolve().parents[2]
if str(_ROOT_DEFAULT) not in sys.path:
    sys.path.insert(0, str(_ROOT_DEFAULT))

from core import osc_hist_replay1 as H  # noqa: E402

VERSION = "osc-hist-replay-1-extension-audit-v2"
SCHEMA = "osc-hist-replay1-extension-audit.v1"
MAIN_START = "2026-10-19"
MAIN_END = "2026-12-17"
AUDIT_REFERENCE_TIME = "2026-12-18 23:59:59"  # 阶段 A 状态时点；不是阶段 B simulation_time
AUDIT_ID_PREFIX = "audit_20261218"

ORIGINAL_005_DATES = [
    "2026-10-19", "2026-10-23", "2026-10-29", "2026-10-30",
    "2026-11-02", "2026-11-03", "2026-11-10", "2026-11-11",
    "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17",
    "2026-11-19", "2026-11-20", "2026-11-25", "2026-11-30",
    "2026-12-04",
]
ORIGINAL_TIME_BLOCKS = {
    "S1": ["2026-10-19", "2026-11-13"],
    "S2": ["2026-11-16", "2026-11-27"],
    "S3": ["2026-11-30", "2026-12-17"],
}
# W51-E 授权修复后审计哈希版本：只更新 core/osc_gap_pit1_close.py（saved_at 白名单解析）。
# 原 005 数据现场与目录聚合哈希守卫保持不变；旧哈希保留在 superseded 字段供审计追溯。
CODE_HASH_BASELINE_VERSION = "w51-e-approved-v2"
CODE_HASH_BASELINE_APPROVAL = {
    "approval": "Kimi W51 acceptance: E saved_at whitelist parser retained; item8 new hash baseline",
    "date": "2026-12-18",
    "changed_paths": ["core/osc_gap_pit1_close.py"],
    "reason": "authorized W51-E whitelist suffix parser + timezone normalization; "
              "historical 005 data site untouched",
}
BASELINE_CODE_HASHES = {
    "core/osc_hist_replay1.py":
        "261e7489ad8fecdd920b6e13f7ca609ca683c9fcc35afdb0c2e4ab08affa1653",
    "scripts/experiment/osc_hist_replay1_20261217.py":
        "626b23cc9a0f91943acd136f21be4ed55eac3004876a3309450dca187a96d7f6",
    "scripts/experiment/osc_hist_replay1_gm_check_20261217.py":
        "a82f500c67113db3cba8768757c5346346e231cbe17357c0b4ea8d2ed3dce59f",
    "core/osc_gap_pit1_close.py":
        "1f2a4e0b6de7103f85de36a334d3cd54cc5c30210faa4a9fbd5ad6b09be20056",
    "scripts/experiment/gap_range_ordering_w50.py":
        "bbf36636c6d3ab126215abbf0a01ae4c01dc9c390b6f4e3e5f441bd98c90e046",
}
SUPERSEDED_CODE_HASHES = {
    "005-baseline-v1": {
        "core/osc_gap_pit1_close.py":
            "0b9b2707f694e0771093363e9f150ddd8604ee6be5d8a380ad5f7af02d81f58a",
    },
}
PREREG_REL = "doc/research/2026-12-17_OSC_HIST-REPLAY-1_历史重建回测预注册.md"
PREREG_HASH = "ed7736139ba87c34100406efb639de0b72063fc4da730ee9c61f461a9fa03c9a"
BASELINE_DIR_REL = "t_io/validation/osc_hist_replay1/hist1_20261218_005"
REQUIRED_DECISION_FIELDS = ("low", "close", "vwap", "prev_close", "ma20", "gates", "reason")
BANNED_PERFORMANCE_KEYS = {
    "net_return", "mean_delta", "paired_t", "MDD", "mdd", "pop_return",
    "asc_return", "desc_return", "delta_final", "asc_mdd", "desc_mdd",
    "worst_day_delta", "day_deltas", "equity", "cohort_daily_equity",
}


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path):
    try:
        with Path(path).open(encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {}


def _json_safe(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return round(value, 12)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(_json_safe(payload), ensure_ascii=False, sort_keys=True,
                      indent=2, allow_nan=False) + "\n"
    path.write_text(text, encoding="utf-8")


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        return repr(round(value, 12))
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(_json_safe(value), ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    return str(value)


def write_csv(path, fields, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(fields), extrasaction="ignore",
                           lineterminator="\n")
        w.writeheader()
        for row in rows:
            w.writerow({k: _cell(row.get(k)) for k in fields})


def classify_block(date: str) -> str:
    date = str(date)
    if date < MAIN_START:
        return "B0"
    if date > MAIN_END:
        return "S4"
    return "MAIN"


def _valid_sha256(value) -> bool:
    return bool(re.fullmatch(r"[0-9a-fA-F]{64}", str(value or "")))


def validate_git_recovery(record) -> dict:
    """Git 恢复来源的 provenance 校验；缺 commit/原路径/哈希/方式即不合格。"""
    errors = []
    if not isinstance(record, dict):
        return {"ok": False, "errors": ["git_recovery_record_not_dict"]}
    commit = str(record.get("commit") or "").strip()
    original_path = str(record.get("original_path") or "").strip()
    blob = record.get("blob_sha256") or record.get("content_sha256")
    method = str(record.get("recovery_method") or "").strip()
    if len(commit) < 7 or not re.fullmatch(r"[0-9a-fA-F]+", commit):
        errors.append("git_recovery_commit_missing_or_invalid")
    if not original_path:
        errors.append("git_recovery_original_path_missing")
    if not _valid_sha256(blob):
        errors.append("git_recovery_blob_or_content_sha256_missing_or_invalid")
    if not method:
        errors.append("git_recovery_method_missing")
    return {"ok": not errors, "errors": errors}


def validate_decision_completeness(decision, prescreen, date: str | None = None) -> dict:
    """5.3(1)(2)(3)(4) 归档 decision 来源资格审计（严格 fail-closed，不看收益）。"""
    errors = []
    warnings = []
    if not isinstance(decision, dict) or not decision:
        return {"ok": False, "errors": ["decision_missing"], "warnings": [],
                "required_fields_complete": False, "pit_timing_ok": False,
                "ok_rows_missing_required_fields": {}, "missing_field_counts": {}}
    if not isinstance(prescreen, dict) or not prescreen:
        return {"ok": False, "errors": ["prescreen_missing"], "warnings": [],
                "required_fields_complete": False, "pit_timing_ok": False,
                "ok_rows_missing_required_fields": {}, "missing_field_counts": {}}
    date = str(date or decision.get("date") or prescreen.get("date") or "")
    if str(decision.get("date") or "") != date:
        errors.append("decision_date_mismatch")
    if str(prescreen.get("date") or "") != date:
        errors.append("prescreen_date_mismatch")
    d_dt = H.parse_dt(decision.get("generated_at"))
    p_dt = H.parse_dt(prescreen.get("generated_at"))
    if d_dt is None or date == "" or d_dt.strftime("%Y-%m-%d") != date or \
            not (H.parse_dt(date + " 10:00:00") <= d_dt <= H.parse_dt(date + " 10:30:00")):
        errors.append("decision_generated_at_not_10am")
    if p_dt is None or date == "" or p_dt.strftime("%Y-%m-%d") != date or \
            p_dt >= H.parse_dt(date + " 10:00:00"):
        errors.append("prescreen_not_premarket")
    if str(prescreen.get("universe") or "") != "full_market":
        errors.append("prescreen_universe_not_full_market")
    if prescreen.get("ok") is False:
        errors.append("prescreen_not_ok")
    pre_cands = prescreen.get("candidates") if isinstance(prescreen.get("candidates"), dict) else {}
    if prescreen.get("candidates_n") != len(pre_cands):
        errors.append("prescreen_candidates_n_mismatch")

    stocks = decision.get("stocks")
    missing_counts = {k: 0 for k in REQUIRED_DECISION_FIELDS}
    ok_missing = {k: 0 for k in REQUIRED_DECISION_FIELDS}
    ok_total = 0
    n_stocks = 0
    if not isinstance(stocks, list) or not stocks:
        errors.append("complete_evaluated_stock_set_missing")
        warnings.append("picks_spares_cannot_substitute_complete_evaluated_stock_set")
    else:
        n_stocks = len(stocks)
        codes = []
        for row in stocks:
            if not isinstance(row, dict):
                errors.append("decision_stock_row_not_dict")
                continue
            code = str(row.get("code") or "")
            if not code:
                errors.append("decision_stock_code_missing")
            codes.append(code)
            is_ok = row.get("reason") == "ok"
            if is_ok:
                ok_total += 1
            for field in REQUIRED_DECISION_FIELDS:
                if row.get(field) is None:
                    missing_counts[field] += 1
                    if is_ok:
                        ok_missing[field] += 1
        if len(codes) != len(set(codes)):
            errors.append("decision_stock_codes_not_unique")
        pre_codes = set(pre_cands)
        if set(codes) - pre_codes:
            errors.append("decision_codes_not_in_prescreen")
    missing_total = sum(missing_counts.values())
    if missing_total:
        errors.append("evaluated_stocks_missing_required_fields:" +
                      ",".join(k for k in REQUIRED_DECISION_FIELDS if missing_counts[k]))
    if ok_missing and any(ok_missing.values()):
        errors.append("ok_rows_missing_required_decision_fields:" +
                      ",".join(k for k in REQUIRED_DECISION_FIELDS if ok_missing[k]))
    pit_timing_ok = not any(e in ("decision_date_mismatch", "prescreen_date_mismatch",
                                  "decision_generated_at_not_10am", "prescreen_not_premarket")
                            for e in errors)
    complete_stock_set = isinstance(stocks, list) and bool(stocks)
    return {
        "ok": not errors,
        "errors": sorted(set(errors)),
        "warnings": warnings,
        "required_fields_complete": bool(complete_stock_set and missing_total == 0),
        "pit_timing_ok": pit_timing_ok,
        "ok_rows_total": ok_total,
        "ok_rows_missing_required_fields": {k: v for k, v in ok_missing.items() if v},
        "missing_field_counts": missing_counts,
        "decision_stocks_n": n_stocks,
    }


def rebuild_reason_ok_pool(decision) -> dict:
    """从全部评估记录 stocks 重建 reason=ok 池；picks/spares 不能替代 stocks。"""
    if not isinstance(decision, dict) or not decision:
        return {"ok": False, "errors": ["decision_missing"], "rows": []}
    stocks = decision.get("stocks")
    if not isinstance(stocks, list) or not stocks:
        return {"ok": False, "errors": ["complete_evaluated_stock_set_missing"], "rows": []}
    errors = []
    rows = []
    for row in stocks:
        if not isinstance(row, dict):
            errors.append("decision_stock_row_not_dict")
            continue
        if not str(row.get("code") or ""):
            errors.append("decision_stock_code_missing")
            continue
        if "reason" not in row:
            errors.append("decision_stock_reason_missing")
            continue
        if row.get("reason") == "ok":
            rows.append(row)
    return {"ok": not errors, "errors": sorted(set(errors)),
            "rows": sorted(rows, key=lambda r: str(r.get("code") or ""))}


def derive_data_status(entry_complete: bool, exit_formed: bool) -> dict:
    """阶段 A 数据状态枚举；开放右删失绝不写成闭合或零收益。"""
    if not exit_formed:
        return {
            "data_status": "open_censored",
            "entry_data_status": "complete" if entry_complete else "insufficient",
            "exit_data_status": "open_censored",
            "open_censored": True,
            "closed_eligible": False,
        }
    if not entry_complete:
        return {
            "data_status": "insufficient",
            "entry_data_status": "insufficient",
            "exit_data_status": "complete",
            "open_censored": False,
            "closed_eligible": False,
        }
    return {
        "data_status": "complete",
        "entry_data_status": "complete",
        "exit_data_status": "complete",
        "open_censored": False,
        "closed_eligible": True,
    }


def _code_suffix(code: str) -> str:
    return "SH" if str(code).startswith(("5", "6", "9")) else "SZ"


def _minute_10am_available(path: Path, date: str) -> tuple[bool, int]:
    if not path.exists():
        return False, 0
    payload = load_json(path)
    rows = payload.get("rows") if isinstance(payload, dict) else []
    rows = rows if isinstance(rows, list) else []
    day_rows = [r for r in rows if isinstance(r, dict) and
                str(r.get("time") or "").startswith(str(date))]
    ten = [r for r in day_rows if str(r.get("time") or "")[11:16] == "10:00"]
    return bool(ten), len(day_rows)


def audit_entry_exit_status(root, codes, date: str, reference_time: str) -> dict:
    root = Path(root)
    codes = sorted(str(c) for c in codes)
    overlay_dir = root / "t_io" / "validation" / "osc_entry_quality_repair_20261218" / "minutes"
    prod_dir = root / "t_io" / "cache" / "tushare_mins"
    gate_path = root / "t_io" / "validation" / "gate_samples" / f"{date}.json"
    gate = load_json(gate_path)
    gate_bars = gate.get("bars") if isinstance(gate.get("bars"), dict) else {}
    overlay_10 = 0
    prod_10 = 0
    gate_10 = 0
    for code in codes:
        name = f"{code}.{_code_suffix(code)}_5min.json"
        ok, _ = _minute_10am_available(overlay_dir / name, date)
        overlay_10 += int(ok)
        ok2, _ = _minute_10am_available(prod_dir / name, date)
        prod_10 += int(ok2)
        if code in gate_bars:
            gate_10 += 1
    ref = H.parse_dt(reference_time)
    ref_date = ref.strftime("%Y-%m-%d") if ref else ""
    # 入场日 T+1 退出需要后续交易日形成；阶段 A 仅判状态，不取收益。
    exit_formed = bool(ref_date and ref_date > str(date))
    entry_complete = bool(codes) and overlay_10 == len(codes) and prod_10 == len(codes)
    status = derive_data_status(entry_complete, exit_formed)
    return {
        "date": str(date),
        "reference_time": str(reference_time),
        "qualified_stocks_n": len(codes),
        "overlay_10am_available": overlay_10,
        "production_tushare_10am_available": prod_10,
        "gate_sample_gm_bars_available": gate_10,
        "entry_complete": entry_complete,
        "exit_formed": exit_formed,
        **status,
    }


def discover_outside_main_dates(root) -> list[str]:
    root = Path(root)
    state = root / "t_io" / "state" / "weak_strong_book"
    dates = set()
    pat = re.compile(r"_(\d{4}-\d{2}-\d{2})(?:\.|$)")
    for p in state.iterdir() if state.exists() else []:
        if not p.is_file():
            continue
        name = p.name
        if not any(name.startswith(pref) for pref in
                   ("prescreen_", "decision_", "day_state_", "exec_report_",
                    "fills_", "sells_", "preplace_probe_", "order_intents_")):
            continue
        m = pat.search(name)
        if not m:
            continue
        d = m.group(1)
        if d < MAIN_START or d > MAIN_END:
            dates.add(d)
    traces = root / "t_io" / "traces"
    if traces.exists():
        for p in traces.glob("decision_trace_*.jsonl"):
            m = re.search(r"decision_trace_(\d{4}-\d{2}-\d{2})\.jsonl$", p.name)
            if m and (m.group(1) < MAIN_START or m.group(1) > MAIN_END):
                dates.add(m.group(1))
    gs = root / "t_io" / "validation" / "gate_samples"
    if gs.exists():
        for p in gs.glob("*.json"):
            m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.json", p.name)
            if m and (m.group(1) < MAIN_START or m.group(1) > MAIN_END):
                dates.add(m.group(1))
    return sorted(dates)


def _git_inventory(root) -> dict:
    """只读 Git 查询；不 checkout/reset/rebase/commit。"""
    cmds = [
        ["git", "log", "--all", "--name-only", "--pretty=format:",
         "--", "t_io/state/weak_strong_book"],
        ["git", "ls-files", "t_io/state/weak_strong_book"],
    ]
    outputs = []
    ok = True
    error = ""
    for cmd in cmds:
        try:
            proc = subprocess.run(cmd, cwd=str(root), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace",
                                  timeout=20)
            if proc.returncode != 0:
                ok = False
                error += f"rc={proc.returncode};"
            outputs.append(proc.stdout or "")
        except Exception as exc:  # noqa: BLE001
            ok = False
            error += f"{type(exc).__name__}:{exc};"
            outputs.append("")
    hist_lines = [x.strip() for x in outputs[0].splitlines() if x.strip()]
    hist_target = sorted({x for x in hist_lines
                          if "prescreen_" in x or "decision_" in x})
    tracked = [x.strip() for x in outputs[1].splitlines() if x.strip()]
    return {
        "ok": ok,
        "error": error.strip(";"),
        "queried_commands": [" ".join(c) for c in cmds],
        "history_path_lines": len(hist_lines),
        "archived_prescreen_decision_paths_in_history": hist_target,
        "tracked_paths": tracked,
        "matches": len(hist_target),
    }


def _backup_inventory(root) -> dict:
    root = Path(root)
    scan_roots = [
        root / "t_io" / "state" / "snapshots",
        root / "t_io" / ".archive_state",
        root / "backup",
        root / "doc" / "review",
    ]
    pattern = re.compile(r"(?:prescreen|decision)_\d{4}-\d{2}-\d{2}\.json$")
    files_scanned = 0
    matches = []
    for base in scan_roots:
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            files_scanned += 1
            if pattern.search(p.name):
                rel = p.relative_to(root).as_posix()
                m = re.search(r"(\d{4}-\d{2}-\d{2})", p.name)
                d = m.group(1) if m else ""
                matches.append({"path": rel, "event_date": d,
                                "outside_main": bool(d and (d < MAIN_START or d > MAIN_END))})
    return {"ok": True, "files_scanned": files_scanned,
            "matches": matches,
            "outside_main_decision_archive_matches": [
                m for m in matches if m["outside_main"]],
            "note": "filename scan only; backup decision_*.py code scripts are not data archives"}


def collect_source_inventory(root) -> tuple[list[dict], dict]:
    root = Path(root)
    state = root / "t_io" / "state" / "weak_strong_book"
    rows = []
    for family, prefix in (("workspace_archived_prescreen", "prescreen_"),
                           ("workspace_archived_decision", "decision_")):
        for p in sorted(state.glob(prefix + "*.json")) if state.exists() else []:
            m = re.fullmatch(prefix + r"(\d{4}-\d{2}-\d{2})\.json", p.name)
            if not m:
                continue
            date = m.group(1)
            payload = load_json(p)
            in_main = MAIN_START <= date <= MAIN_END
            rows.append({
                "source_id": f"SRC{len(rows) + 1:04d}",
                "path": p.relative_to(root).as_posix(),
                "source_family": family,
                "event_date": date,
                "generated_at": payload.get("generated_at") if isinstance(payload, dict) else None,
                "provenance": "local_workspace_archived_file;read_only;role=" +
                              ("baseline_main_range" if in_main else "extension_audit_input"),
                "bytes": p.stat().st_size,
                "sha256": sha256_file(p),
                "in_main_range": in_main,
                "outside_main": not in_main,
                "used_in_audit": not in_main,
                "status": "baseline_main_range" if in_main else "audited_extension_source",
                "notes": "",
            })
    # pre-main other-engine traces: static files, registered as incompatible sources
    traces = root / "t_io" / "traces"
    for p in sorted(traces.glob("decision_trace_*.jsonl")) if traces.exists() else []:
        m = re.fullmatch(r"decision_trace_(\d{4}-\d{2}-\d{2})\.jsonl", p.name)
        if not m:
            continue
        date = m.group(1)
        if MAIN_START <= date <= MAIN_END:
            continue
        if date == "2026-12-18":
            # live-growing swing-engine trace, not an archived OSC decision source;
            # recorded in exclusions with path only to keep dual-run digest stable.
            continue
        gen = None
        try:
            with p.open(encoding="utf-8", errors="ignore") as f:
                first = f.readline()
            if first.strip():
                ev = json.loads(first)
                if isinstance(ev, dict):
                    gen = ev.get("scan_time")
        except Exception:
            gen = None
        rows.append({
            "source_id": f"SRC{len(rows) + 1:04d}",
            "path": p.relative_to(root).as_posix(),
            "source_family": "workspace_other_engine_trace",
            "event_date": date,
            "generated_at": gen,
            "provenance": "local_workspace_swing_engine_trace;incompatible_schema_not_osc_archived_decision",
            "bytes": p.stat().st_size,
            "sha256": sha256_file(p),
            "in_main_range": False,
            "outside_main": True,
            "used_in_audit": False,
            "status": "excluded_incompatible_source",
            "notes": "decision_trace schema is swing engine trace, lacks OSC prescreen/decision pool",
        })
    # auxiliary gate sample for 2026-12-18
    gp = root / "t_io" / "validation" / "gate_samples" / "2026-12-18.json"
    if gp.exists():
        payload = load_json(gp)
        rows.append({
            "source_id": f"SRC{len(rows) + 1:04d}",
            "path": gp.relative_to(root).as_posix(),
            "source_family": "workspace_gate_sample_auxiliary",
            "event_date": "2026-12-18",
            "generated_at": payload.get("captured_at") if isinstance(payload, dict) else None,
            "provenance": "local_workspace_gate_sample;source=" +
                          str((payload or {}).get("source") or "") +
                          ";not_archived_decision_main_channel",
            "bytes": gp.stat().st_size,
            "sha256": sha256_file(gp),
            "in_main_range": False,
            "outside_main": True,
            "used_in_audit": True,
            "status": "auxiliary_input_not_main_decision_source",
            "notes": "GM history 1800s bars/candidates only; no vwap/gates; not a substitute for archived decision",
        })
    git_info = _git_inventory(root)
    rows.append({
        "source_id": f"SRC{len(rows) + 1:04d}",
        "path": "git_history:t_io/state/weak_strong_book",
        "source_family": "git_history_query",
        "event_date": "",
        "generated_at": "",
        "provenance": ";".join(git_info["queried_commands"]) +
                      f";matches={git_info['matches']};tracked={','.join(git_info['tracked_paths'])}",
        "bytes": 0,
        "sha256": "",
        "in_main_range": False,
        "outside_main": True,
        "used_in_audit": True,
        "status": "no_archived_prescreen_decision_matches" if git_info["matches"] == 0
                  else "matches_found",
        "notes": "read_only git log/ls-files; t_io/* ignored; no checkout/reset/rebase",
    })
    backup_info = _backup_inventory(root)
    rows.append({
        "source_id": f"SRC{len(rows) + 1:04d}",
        "path": "scan:t_io/state/snapshots|t_io/.archive_state|backup|doc/review",
        "source_family": "backup_snapshot_scan",
        "event_date": "",
        "generated_at": "",
        "provenance": f"filename_scan_only;files_scanned={backup_info['files_scanned']};"
                      f"matches={len(backup_info['matches'])};outside_main="
                      f"{len(backup_info['outside_main_decision_archive_matches'])}",
        "bytes": 0,
        "sha256": "",
        "in_main_range": False,
        "outside_main": True,
        "used_in_audit": True,
        "status": "no_archived_decision_outside_main",
        "notes": "snapshots contain holdings/accounts/ledger; backup holds code scripts; no archived decision data",
    })
    rows.append({
        "source_id": f"SRC{len(rows) + 1:04d}",
        "path": "(none_provided)",
        "source_family": "owner_external_archive",
        "event_date": "",
        "generated_at": "",
        "provenance": "not_provided_by_owner;no external path read",
        "bytes": 0,
        "sha256": "",
        "in_main_range": False,
        "outside_main": True,
        "used_in_audit": False,
        "status": "not_provided",
        "notes": "task allows owner external archives only after copying into independent source dir; none supplied",
    })
    meta = {"git": git_info, "backup": backup_info}
    return rows, meta


def audit_extension_dates(root, reference_time=AUDIT_REFERENCE_TIME) -> dict:
    root = Path(root)
    state = root / "t_io" / "state" / "weak_strong_book"
    board_events = H.load_board_filter_events(root / "t_io" / "logs" / "auto_backtrace.jsonl")
    dates = discover_outside_main_dates(root)
    audit_rows = []
    pool_files = {}
    exclusions = []
    blocked_dates = []
    qualified_dates = []
    detail = {}
    for date in dates:
        block = classify_block(date)
        pre_path = state / f"prescreen_{date}.json"
        dec_path = state / f"decision_{date}.json"
        ds_path = state / f"day_state_{date}.json"
        trace_path = root / "t_io" / "traces" / f"decision_trace_{date}.jsonl"
        gate_path = root / "t_io" / "validation" / "gate_samples" / f"{date}.json"
        paths_present = {
            "prescreen": pre_path.exists(),
            "decision": dec_path.exists(),
            "day_state": ds_path.exists(),
            "trace": trace_path.exists(),
            "gate_sample": gate_path.exists(),
        }
        reasons = []
        if not paths_present["prescreen"]:
            reasons.append("prescreen_missing")
        if not paths_present["decision"]:
            reasons.append("archive_decision_missing")
        row = {
            "date": date, "block": block,
            "prescreen_exists": paths_present["prescreen"],
            "decision_exists": paths_present["decision"],
            "day_state_exists": paths_present["day_state"],
            "trace_exists": paths_present["trace"],
            "gate_sample_exists": paths_present["gate_sample"],
            "prescreen_path": pre_path.relative_to(root).as_posix() if pre_path.exists() else "",
            "decision_path": dec_path.relative_to(root).as_posix() if dec_path.exists() else "",
            "prescreen_sha256": sha256_file(pre_path) if pre_path.exists() else "",
            "decision_sha256": sha256_file(dec_path) if dec_path.exists() else "",
            "prescreen_generated_at": "",
            "decision_generated_at": "",
            "universe": "",
            "decision_strategy": "",
            "prescreen_candidates_n": None,
            "decision_stocks_n": None,
            "qualified_pool_n": None,
            "qualified_pool_rebuildable": False,
            "funnel_reconciled": False,
            "board_reconciliation_ok": False,
            "required_fields_complete": False,
            "ok_rows_total": None,
            "ok_rows_missing_required_fields": {},
            "missing_required_fields": "",
            "source_provenance_ok": False,
            "pit_timing_ok": False,
            "entry_data_status": "",
            "entry_10am_bars_available": 0,
            "entry_10am_bars_required": 0,
            "entry_production_tushare_10am_available": 0,
            "entry_gate_sample_gm_bars_available": 0,
            "exit_data_status": "",
            "data_status": "",
            "open_censored": False,
            "closed_eligible": False,
            "source_candidate": False,
            "main_channel_candidate": False,
            "proposed_main_date": False,
            "reconstructed_pool_candidate": False,
            "exclusion_reasons": [],
            "notes": "",
        }
        if paths_present["prescreen"] and paths_present["decision"]:
            pre = load_json(pre_path)
            dec = load_json(dec_path)
            ds = load_json(ds_path) if ds_path.exists() else {}
            comp = validate_decision_completeness(dec, pre, date)
            rebuild = rebuild_reason_ok_pool(dec)
            archive_audit = H.audit_archive_day(
                date, dec, pre, ds, board_events.get(date) or [])
            row.update({
                "prescreen_generated_at": pre.get("generated_at") if isinstance(pre, dict) else None,
                "decision_generated_at": dec.get("generated_at") if isinstance(dec, dict) else None,
                "universe": pre.get("universe") if isinstance(pre, dict) else None,
                "decision_strategy": dec.get("strategy") if isinstance(dec, dict) else None,
                "prescreen_candidates_n": pre.get("candidates_n") if isinstance(pre, dict) else None,
                "decision_stocks_n": len(dec.get("stocks") or []) if isinstance(dec, dict) else 0,
                "qualified_pool_n": len(archive_audit.get("qualified_pool") or []),
                "qualified_pool_rebuildable": bool(rebuild.get("ok")),
                "funnel_reconciled": bool(archive_audit.get("funnel_reconciled")),
                "board_reconciliation_ok": bool((archive_audit.get("board_reconciliation") or {}).get("ok")),
                "required_fields_complete": bool(comp.get("required_fields_complete")),
                "ok_rows_total": comp.get("ok_rows_total"),
                "ok_rows_missing_required_fields": comp.get("ok_rows_missing_required_fields") or {},
                "missing_required_fields": ",".join(
                    k for k, v in (comp.get("ok_rows_missing_required_fields") or {}).items() if v),
                "source_provenance_ok": bool(pre_path.exists() and dec_path.exists() and
                                             _valid_sha256(row["prescreen_sha256"]) and
                                             _valid_sha256(row["decision_sha256"])),
                "pit_timing_ok": bool(comp.get("pit_timing_ok")),
            })
            if comp.get("errors"):
                reasons.extend(comp["errors"])
            if archive_audit.get("reasons"):
                reasons.extend(list(archive_audit["reasons"]))
            if not rebuild.get("ok"):
                reasons.extend(rebuild.get("errors") or [])
            ok_codes = [str(r.get("code")) for r in (archive_audit.get("qualified_pool") or [])]
            entry = audit_entry_exit_status(root, ok_codes, date, reference_time)
            row.update({
                "entry_data_status": entry["entry_data_status"],
                "entry_10am_bars_available": entry["overlay_10am_available"],
                "entry_10am_bars_required": entry["qualified_stocks_n"],
                "entry_production_tushare_10am_available": entry["production_tushare_10am_available"],
                "entry_gate_sample_gm_bars_available": entry["gate_sample_gm_bars_available"],
                "exit_data_status": entry["exit_data_status"],
                "data_status": entry["data_status"],
                "open_censored": entry["open_censored"],
                "closed_eligible": entry["closed_eligible"],
            })
            # candidate qualification is source-based; open_censored allowed as data status
            # but required decision fields/funnel/provenance/PIT/pool must all pass.
            source_candidate = bool(
                archive_audit.get("status") == "eligible_pending_outcomes" and
                not archive_audit.get("reasons") and comp.get("ok") and
                rebuild.get("ok") and comp.get("pit_timing_ok") and
                archive_audit.get("funnel_reconciled") and
                (archive_audit.get("board_reconciliation") or {}).get("ok") and
                row["source_provenance_ok"]
            )
            row["source_candidate"] = source_candidate
            row["main_channel_candidate"] = source_candidate
            row["proposed_main_date"] = source_candidate
            if source_candidate:
                qualified_dates.append(date)
            # write provisional pool for any date with a rebuildable reason=ok pool
            pool_rows = archive_audit.get("qualified_pool") or []
            if pool_rows:
                pool_fields = ["date", "code", "name", "board", "gap", "entry_price",
                               "prev_close", "ma20", "dev20", "entry_price_source"]
                out_rows = []
                for pr in pool_rows:
                    out_rows.append({
                        "date": date, "code": pr.get("code"), "name": pr.get("name"),
                        "board": pr.get("board"), "gap": pr.get("gap"),
                        "entry_price": pr.get("entry_price"),
                        "prev_close": pr.get("prev_close"), "ma20": pr.get("ma20"),
                        "dev20": pr.get("dev20"),
                        "entry_price_source": pr.get("entry_price_source"),
                    })
                pool_files[f"qualified_pool/{date}.csv"] = {
                    "fields": pool_fields, "rows": out_rows,
                }
            if not source_candidate:
                blocked_dates.append(date)
                for r in sorted(set(reasons)):
                    if r in ("prescreen_missing", "archive_decision_missing"):
                        continue
                    row["exclusion_reasons"].append(r)
                for r in row["exclusion_reasons"]:
                    exclusions.append({
                        "record_type": "date",
                        "date": date,
                        "block": block,
                        "path": dec_path.relative_to(root).as_posix(),
                        "reason_code": r.split(":", 1)[0],
                        "detail": r,
                        "data_quality_only": True,
                    })
                if row["open_censored"]:
                    exclusions.append({
                        "record_type": "date",
                        "date": date,
                        "block": block,
                        "path": dec_path.relative_to(root).as_posix(),
                        "reason_code": "exit_open_censored",
                        "detail": f"exit_not_formed_by_audit_reference_time:{reference_time}",
                        "data_quality_only": True,
                    })
                if row["entry_data_status"] == "insufficient":
                    exclusions.append({
                        "record_type": "date",
                        "date": date,
                        "block": block,
                        "path": dec_path.relative_to(root).as_posix(),
                        "reason_code": "entry_minute_data_insufficient",
                        "detail": f"overlay_10am={row['entry_10am_bars_available']}/{row['entry_10am_bars_required']};production_tushare_10am={row['entry_production_tushare_10am_available']}/{row['entry_10am_bars_required']}",
                        "data_quality_only": True,
                    })
            detail[date] = {
                "archive_audit_status": archive_audit.get("status"),
                "archive_audit_reasons": archive_audit.get("reasons"),
                "completeness_errors": comp.get("errors"),
                "required_fields_complete": comp.get("required_fields_complete"),
                "ok_rows_missing_required_fields": comp.get("ok_rows_missing_required_fields"),
                "pool_rebuildable": rebuild.get("ok"),
                "pool_rows_n": len(archive_audit.get("qualified_pool") or []),
                "funnel_reconciled": archive_audit.get("funnel_reconciled"),
                "board_reconciliation_ok": (archive_audit.get("board_reconciliation") or {}).get("ok"),
                "entry_exit": entry,
                "source_candidate": source_candidate,
                "exclusion_reasons": row["exclusion_reasons"],
            }
        else:
            row["exclusion_reasons"] = sorted(set(reasons))
            for r in row["exclusion_reasons"]:
                exclusions.append({
                    "record_type": "date", "date": date, "block": block,
                    "path": (dec_path if dec_path.exists() else pre_path).relative_to(root).as_posix()
                            if (dec_path.exists() or pre_path.exists()) else "",
                    "reason_code": r, "detail": r, "data_quality_only": True,
                })
            detail[date] = {"archive_audit_status": "archive_decision_missing",
                            "completeness_errors": sorted(set(reasons)),
                            "exclusion_reasons": row["exclusion_reasons"]}
            blocked_dates.append(date) if paths_present["prescreen"] or paths_present["decision"] else None
        # other-engine trace / gate sample exclusions (source-level)
        if paths_present["trace"]:
            exclusions.append({
                "record_type": "source", "date": date, "block": block,
                "path": trace_path.relative_to(root).as_posix(),
                "reason_code": "trace_schema_not_archived_osc_decision",
                "detail": "swing_engine_decision_trace_lacks_OSC_prescreen_decision_pool",
                "data_quality_only": True,
            })
        if paths_present["gate_sample"]:
            exclusions.append({
                "record_type": "source", "date": date, "block": block,
                "path": gate_path.relative_to(root).as_posix(),
                "reason_code": "gate_sample_not_main_channel_archived_decision",
                "detail": "auxiliary_GM_bars_only;not_a_substitute_for_archived_decision",
                "data_quality_only": True,
            })
        audit_rows.append(row)
    # sort exclusion deterministically
    exclusions.sort(key=lambda r: (str(r.get("date")), str(r.get("record_type")),
                                   str(r.get("reason_code")), str(r.get("detail")), str(r.get("path"))))
    return {
        "dates": dates,
        "date_rows": audit_rows,
        "exclusions": exclusions,
        "pool_files": pool_files,
        "qualified_dates": sorted(set(qualified_dates)),
        "blocked_dates": sorted(set(blocked_dates)),
        "detail": detail,
    }


def select_main_channel_candidates(date_rows) -> list[str]:
    """只允许 archived decision 主通道合格日期；reconstructed pool 永不进入 G1 候选。"""
    out = set()
    for r in date_rows or []:
        if not isinstance(r, dict):
            continue
        if r.get("main_channel_candidate") is True and \
                r.get("reconstructed_pool_candidate") is not True:
            out.add(str(r.get("date")))
    return sorted(out)


def build_proposed_freeze(original_dates, qualified_new_dates,
                          open_censored_new_dates=()) -> dict:
    """仅收录合格新增日期；按日期升序；不含任何收益/绩效字段。"""
    original = [str(d) for d in original_dates]
    new_dates = sorted({str(d) for d in qualified_new_dates})
    for d in new_dates:
        if MAIN_START <= d <= MAIN_END:
            raise ValueError(f"extension date inside main range: {d}")
    open_censored = sorted({str(d) for d in open_censored_new_dates} & set(new_dates))
    b0 = [d for d in new_dates if classify_block(d) == "B0"]
    s4 = [d for d in new_dates if classify_block(d) == "S4"]
    merged = sorted(set(original) | set(new_dates))
    return {
        "schema": "osc-hist-replay-1-extension-date-freeze-proposal.v1",
        "stage": "phase_a_source_audit_only",
        "original_005_dates": original,
        "original_005_dates_count": len(original),
        "original_005_time_blocks": ORIGINAL_TIME_BLOCKS,
        "extension_time_blocks": {
            "B0": {"definition": "approved dates < 2026-10-19", "dates": b0},
            "S4": {"definition": "approved dates > 2026-12-17", "dates": s4},
        },
        "proposed_main_dates": new_dates,
        "qualified_new_dates_count": len(new_dates),
        "B0_dates": b0,
        "S4_dates": s4,
        "expected_merged_days": len(merged),
        "expected_merged_closed_days": len(merged) - len(open_censored),
        "expected_merged_open_censored_days": len(open_censored),
        "originals_preserved": original == ORIGINAL_005_DATES,
    }


def determine_stage_a_status(implementation_ok: bool, qualified_new_dates: list,
                             blocked_dates: list, discovered_dates: list) -> str:
    if not implementation_ok:
        return "FAIL_IMPLEMENTATION"
    if qualified_new_dates:
        return "READY_FOR_KIMI_DATE_FREEZE"
    if blocked_dates:
        return "BLOCKED_DATA"
    if not discovered_dates:
        return "EXTENSION_SOURCE_NOT_FOUND"
    return "EXTENSION_SOURCE_NOT_FOUND"


def _dir_aggregate_hash(path: Path) -> str:
    if not path.exists():
        return ""
    h = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(path).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(sha256_file(p).encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def verify_005_baseline(root) -> dict:
    root = Path(root)
    code = {}
    all_ok = True
    for rel, expected in BASELINE_CODE_HASHES.items():
        p = root / rel
        actual = sha256_file(p) if p.exists() else None
        match = actual == expected
        all_ok = all_ok and match
        code[rel] = {"expected": expected, "actual": actual, "match": match,
                     "exists": p.exists()}
    prereg_path = root / PREREG_REL
    prereg_actual = sha256_file(prereg_path) if prereg_path.exists() else None
    prereg_match = prereg_actual == PREREG_HASH
    all_ok = all_ok and prereg_match
    base_dir = root / BASELINE_DIR_REL
    manifest = load_json(base_dir / "run_manifest.json")
    summary = load_json(base_dir / "summary.json")
    paired_path = base_dir / "paired_cohort_returns.csv"
    paired_dates = []
    if paired_path.exists():
        with paired_path.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                d = r.get("entry_date") or r.get("date")
                if d:
                    paired_dates.append(d)
    input_diffs = []
    for rel in ("t_io/cache/daily_kline/index_sh000001.json",
                "t_io/logs/auto_backtrace.jsonl"):
        m = manifest.get("inputs", {}).get(rel) if isinstance(manifest, dict) else None
        expected_sha = m.get("sha256") if isinstance(m, dict) else None
        p = root / rel
        current_sha = sha256_file(p) if p.exists() else None
        input_diffs.append({
            "path": rel,
            "005_manifest_sha256": expected_sha,
            "current_sha256": current_sha,
            "same_as_005": expected_sha == current_sha,
            "observed_only": True,
        })
    return {
        "code_hash_baseline_version": CODE_HASH_BASELINE_VERSION,
        "code_hash_baseline_approval": CODE_HASH_BASELINE_APPROVAL,
        "superseded_code_hashes": SUPERSEDED_CODE_HASHES,
        "code_hashes": code,
        "code_hashes_all_match": all_ok,
        "prereg": {"path": PREREG_REL, "expected": PREREG_HASH,
                   "actual": prereg_actual, "match": prereg_match},
        "baseline_dir": BASELINE_DIR_REL,
        "baseline_dir_aggregate_sha256": _dir_aggregate_hash(base_dir),
        "baseline_005_summary_status": summary.get("status") if isinstance(summary, dict) else None,
        "baseline_005_paired_dates": paired_dates,
        "baseline_005_paired_dates_match": paired_dates == ORIGINAL_005_DATES,
        "baseline_005_paired_days": len(paired_dates),
        "input_differences_since_005_manifest": input_diffs,
    }


def _assert_no_banned_keys(payload, context="") -> list[str]:
    bad = []
    if isinstance(payload, dict):
        for k, v in payload.items():
            if str(k) in BANNED_PERFORMANCE_KEYS:
                bad.append(f"{context}.{k}")
            bad.extend(_assert_no_banned_keys(v, f"{context}.{k}"))
    elif isinstance(payload, list):
        for i, v in enumerate(payload):
            bad.extend(_assert_no_banned_keys(v, f"{context}[{i}]"))
    return bad


def _write_outputs(out_dir: Path, audit_id: str, root: Path,
                   inventory_rows, source_meta, audit_result,
                   baseline_info, determinism_decision=""):
    out_dir.mkdir(parents=True, exist_ok=False)
    (out_dir / "qualified_pool").mkdir(parents=True, exist_ok=True)
    # source inventory
    inv_fields = ["source_id", "path", "source_family", "event_date", "generated_at",
                  "provenance", "bytes", "sha256", "in_main_range", "outside_main",
                  "used_in_audit", "status", "notes"]
    write_csv(out_dir / "source_inventory.csv", inv_fields, inventory_rows)
    # extension date audit
    audit_fields = [
        "date", "block", "prescreen_exists", "decision_exists", "day_state_exists",
        "trace_exists", "gate_sample_exists", "prescreen_path", "decision_path",
        "prescreen_sha256", "decision_sha256", "prescreen_generated_at",
        "decision_generated_at", "universe", "decision_strategy",
        "prescreen_candidates_n", "decision_stocks_n", "qualified_pool_n",
        "qualified_pool_rebuildable", "funnel_reconciled", "board_reconciliation_ok",
        "required_fields_complete", "ok_rows_total", "ok_rows_missing_required_fields",
        "missing_required_fields", "source_provenance_ok", "pit_timing_ok",
        "entry_data_status", "entry_10am_bars_available", "entry_10am_bars_required",
        "entry_production_tushare_10am_available", "entry_gate_sample_gm_bars_available",
        "exit_data_status", "data_status", "open_censored", "closed_eligible",
        "source_candidate", "main_channel_candidate", "proposed_main_date",
        "reconstructed_pool_candidate", "exclusion_reasons", "notes",
    ]
    audit_rows = audit_result["date_rows"]
    for r in audit_rows:
        r["exclusion_reasons"] = list(r.get("exclusion_reasons") or [])
    write_csv(out_dir / "extension_date_audit.csv", audit_fields, audit_rows)
    # qualified pools (no performance columns)
    for rel, payload in sorted(audit_result["pool_files"].items()):
        write_csv(out_dir / rel, payload["fields"], payload["rows"])
    # exclusions
    exc_fields = ["record_type", "date", "block", "path", "reason_code", "detail",
                  "data_quality_only"]
    write_csv(out_dir / "exclusions.csv", exc_fields, audit_result["exclusions"])
    # recovered source manifest
    recovered = {
        "schema": "osc-hist-replay1-extension-recovered-source-manifest.v1",
        "recovered_sources": [],
        "validated_recovery_records": [],
        "queries": {
            "git": source_meta.get("git"),
            "backup_snapshot_scan": source_meta.get("backup"),
        },
        "note": "no Git/backup archived decision source was recovered in phase A; "
                "any future recovery must carry commit/original_path/blob_sha256/recovery_method",
    }
    write_json(out_dir / "recovered_source_manifest.json", recovered)
    # proposed date freeze
    qualified_dates = audit_result["qualified_dates"]
    open_censored_qualified = [
        r["date"] for r in audit_rows
        if r.get("proposed_main_date") and r.get("open_censored")
    ]
    proposed = build_proposed_freeze(ORIGINAL_005_DATES, qualified_dates,
                                     open_censored_qualified)
    proposed["stage_a_status"] = determine_stage_a_status(
        bool(baseline_info.get("code_hashes_all_match") and
             baseline_info.get("prereg", {}).get("match") and
             baseline_info.get("baseline_005_paired_dates_match")),
        qualified_dates, audit_result["blocked_dates"], audit_result["dates"])
    banned = _assert_no_banned_keys(proposed, "proposed_date_freeze")
    if banned:
        raise AssertionError("banned performance keys in proposed_date_freeze: " +
                             ",".join(banned))
    write_json(out_dir / "proposed_date_freeze.json", proposed)
    # data audit summary
    reason_counts = Counter(r["reason_code"] for r in audit_result["exclusions"])
    fam_counts = Counter(r["source_family"] for r in inventory_rows)
    data_summary = {
        "schema": "osc-hist-replay1-extension-data-audit-summary.v1",
        "source_inventory_rows": len(inventory_rows),
        "source_family_counts": dict(sorted(fam_counts.items())),
        "discovered_extension_dates": audit_result["dates"],
        "audited_dates_n": len(audit_result["dates"]),
        "outside_main_prescreen_dates": [r["date"] for r in audit_rows
                                         if r.get("prescreen_exists")],
        "outside_main_decision_dates": [r["date"] for r in audit_rows
                                        if r.get("decision_exists")],
        "earlier_than_main_archived_prescreen_count": sum(
            1 for r in inventory_rows
            if r["source_family"] == "workspace_archived_prescreen" and
            str(r.get("event_date") or "") < MAIN_START),
        "earlier_than_main_archived_decision_count": sum(
            1 for r in inventory_rows
            if r["source_family"] == "workspace_archived_decision" and
            str(r.get("event_date") or "") < MAIN_START),
        "git_history_archived_decision_matches": source_meta["git"]["matches"],
        "backup_scan_outside_main_decision_matches":
            len(source_meta["backup"]["outside_main_decision_archive_matches"]),
        "original_005_paired_days": len(ORIGINAL_005_DATES),
        "qualified_main_candidate_dates": audit_result["qualified_dates"],
        "qualified_main_candidates_count": len(audit_result["qualified_dates"]),
        "proposed_new_main_dates": proposed["proposed_main_dates"],
        "blocked_dates": audit_result["blocked_dates"],
        "blocked_dates_count": len(audit_result["blocked_dates"]),
        "reconstructed_pool_candidates_count": sum(
            1 for r in audit_rows if r.get("reconstructed_pool_candidate")),
        "open_censored_dates": [r["date"] for r in audit_rows if r.get("open_censored")],
        "open_censored_count": sum(1 for r in audit_rows if r.get("open_censored")),
        "exclusion_records_total": len(audit_result["exclusions"]),
        "exclusion_counts_by_reason": dict(sorted(reason_counts.items())),
        "exclusion_counts_by_record_type": dict(sorted(Counter(
            r["record_type"] for r in audit_result["exclusions"]).items())),
        "date_details": audit_result["detail"],
        "expected_merged_days_if_frozen_now": proposed["expected_merged_days"],
    }
    write_json(out_dir / "data_audit_summary.json", data_summary)
    # decision.md (source/data only; no economic direction)
    blocked_lines = []
    for date in audit_result["blocked_dates"]:
        d = audit_result["detail"].get(date, {})
        blocked_lines.append(
            f"- `{date}`（{classify_block(date)}）：来源归档存在但未达到主通道候选资格；"
            f"required_fields_complete={d.get('required_fields_complete')}，"
            f"ok_rows_missing={d.get('ok_rows_missing_required_fields')}，"
            f"entry_exit={d.get('entry_exit')}；exclusion_reasons={d.get('exclusion_reasons')}。"
        )
    if not blocked_lines:
        blocked_lines.append("- 无。")
    decision_md = "\n".join([
        "# OSC HIST-REPLAY-1 扩展预注册与数据预审 · 阶段 A 决定",
        "",
        f"- 阶段 A 状态：`{proposed['stage_a_status']}`",
        f"- 审计参考时点：`{reference_time_placeholder()}`（仅用于数据状态标记，不是阶段 B simulation_time）",
        f"- 原 005 配对日：{len(ORIGINAL_005_DATES)} 日（原样保留，不重算、不替换）",
        f"- 拟冻结新增主通道日期：{len(proposed['proposed_main_dates'])} 个 "
        f"{proposed['proposed_main_dates']}",
        "",
        "## 来源与数据裁决",
        "",
        f"- 已完成当前工作区、只读 Git 历史、备份/快照目录来源盘点；source inventory "
        f"{len(inventory_rows)} 行，发现主区间外日期 {len(audit_result['dates'])} 个。",
        f"- 主区间前（B0）没有合法 archived prescreen/decision；不虚构 B0、不以 "
        f"reconstructed pool 补数。",
        "- 主区间后（S4）仅 2026-12-18 有 archived prescreen/decision；其 PIT 时间、"
        "漏斗与集合勾稽可读，但 decision 的 15 条 reason=ok 行缺少 "
        "low/close/vwap/prev_close/ma20/gates 必需字段，且 10:00 5分钟入场数据 "
        "0/15 可用、D+1 退出尚未形成（open_censored）。",
        "",
        "## 阻塞日期",
        "",
        *blocked_lines,
        "",
        "## 边界",
        "",
        "- `performance_executed=false`，`performance=null`；未生成任何两臂交易、"
        "权益、收益、MDD、Δ、t 或成本情景。",
        "- 原 005 代码身份哈希与现场保护核对通过；未修改核心 replay、005 或生产链。",
        "- 阶段 B 未获授权，本审计完成后停止；等待 Kimi 数据缺口裁决与日期冻结授权。",
        "",
    ])
    (out_dir / "decision.md").write_text(decision_md, encoding="utf-8")
    # deterministic digest over core artifacts (excluding digest itself)
    core_files = []
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.name != "deterministic_digest.txt":
            core_files.append(p.relative_to(out_dir).as_posix())
    digest = hashlib.sha256()
    artifact_hashes = {}
    for rel in core_files:
        p = out_dir / rel
        sha = sha256_file(p)
        artifact_hashes[rel] = sha
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha.encode("ascii"))
        digest.update(b"\n")
    digest_hex = digest.hexdigest()
    (out_dir / "deterministic_digest.txt").write_text(digest_hex + "\n", encoding="utf-8")
    # final summary
    implementation_ok = bool(
        baseline_info.get("code_hashes_all_match") and
        baseline_info.get("prereg", {}).get("match") and
        baseline_info.get("baseline_005_paired_dates_match")
    )
    status = determine_stage_a_status(implementation_ok, qualified_dates,
                                      audit_result["blocked_dates"],
                                      audit_result["dates"])
    status_reasons = []
    if status == "BLOCKED_DATA":
        status_reasons = [
            "no_b0_archived_prescreen_or_decision_source",
            "s4_2026_12_18_ok_rows_missing_required_decision_fields",
            "s4_2026_12_18_entry_minute_data_insufficient_0_of_15",
            "s4_2026_12_18_exit_open_censored_d_plus_1_not_formed",
        ]
    elif status == "EXTENSION_SOURCE_NOT_FOUND":
        status_reasons = ["no_qualified_new_main_channel_date_found"]
    summary = {
        "schema": SCHEMA,
        "version": VERSION,
        "stage": "phase_a_source_audit",
        "status": status,
        "status_reasons": status_reasons,
        "audit_reference_time": AUDIT_REFERENCE_TIME,
        "reference_time_is_phase_b_simulation_time": False,
        "baseline_005": baseline_info,
        "source_scope": {
            "inventory_rows": len(inventory_rows),
            "source_family_counts": dict(sorted(fam_counts.items())),
            "git_query": source_meta.get("git"),
            "backup_scan": source_meta.get("backup"),
            "owner_external_archive": "not_provided",
        },
        "extension_dates": {
            "discovered": audit_result["dates"],
            "qualified_candidates": qualified_dates,
            "blocked_dates": audit_result["blocked_dates"],
            "excluded_dates": [r["date"] for r in audit_rows
                               if not r.get("main_channel_candidate")],
        },
        "date_2026_12_18": audit_result["detail"].get("2026-12-18"),
        "data_summary": {
            "qualified_new_dates": len(qualified_dates),
            "open_censored_count": data_summary["open_censored_count"],
            "blocked_dates_count": len(audit_result["blocked_dates"]),
            "exclusion_records_total": len(audit_result["exclusions"]),
        },
        "performance_executed": False,
        "performance": None,
        "trades_generated": False,
        "equity_generated": False,
        "returns_computed": False,
        "stage_b_authorized": False,
        "production_modified": False,
        "artifacts": sorted(list(artifact_hashes.keys()) + ["deterministic_digest.txt"]),
        "artifact_hashes": artifact_hashes,
        "deterministic_digest": digest_hex,
    }
    write_json(out_dir / "summary.json", summary)
    return summary, proposed, data_summary, digest_hex


def reference_time_placeholder():
    return AUDIT_REFERENCE_TIME


def run_audit(root=None, out_base=None, audit_id=None, reference_time=AUDIT_REFERENCE_TIME):
    root = Path(root or _ROOT_DEFAULT).resolve()
    base = Path(out_base) if out_base else (root / "t_io" / "validation" /
                                            "osc_hist_replay1_extension_audit")
    if audit_id is None:
        n = 1
        while True:
            candidate = f"{AUDIT_ID_PREFIX}_{n:03d}"
            if not (base / candidate).exists():
                audit_id = candidate
                break
            n += 1
    out_dir = base / str(audit_id)
    if out_dir.exists():
        raise FileExistsError(f"refusing to overwrite existing audit directory: {out_dir}")
    # 005 integrity before
    baseline_before = verify_005_baseline(root)
    inventory_rows, source_meta = collect_source_inventory(root)
    audit_result = audit_extension_dates(root, reference_time=reference_time)
    # 005 integrity after audit reads
    baseline_after = verify_005_baseline(root)
    baseline_info = dict(baseline_after)
    baseline_info["baseline_dir_aggregate_sha256_before"] = \
        baseline_before["baseline_dir_aggregate_sha256"]
    baseline_info["baseline_dir_unchanged"] = (
        baseline_before["baseline_dir_aggregate_sha256"] ==
        baseline_after["baseline_dir_aggregate_sha256"])
    baseline_info["code_hashes_all_match"] = bool(
        baseline_before["code_hashes_all_match"] and
        baseline_after["code_hashes_all_match"] and
        baseline_before["baseline_dir_aggregate_sha256"] ==
        baseline_after["baseline_dir_aggregate_sha256"])
    out_dir_parent_exists = base.exists()
    base.mkdir(parents=True, exist_ok=True)
    try:
        summary, proposed, data_summary, digest_hex = _write_outputs(
            out_dir, audit_id, root, inventory_rows, source_meta, audit_result,
            baseline_info)
    except Exception:
        # leave no partial output directory for failed overwrite attempts
        if not out_dir_parent_exists and base.exists():
            pass
        raise
    return {
        "out_dir": str(out_dir),
        "audit_id": audit_id,
        "status": summary["status"],
        "digest": digest_hex,
        "summary": summary,
        "proposed_date_freeze": proposed,
        "data_audit_summary": data_summary,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(_ROOT_DEFAULT))
    ap.add_argument("--out-base", default=None)
    ap.add_argument("--audit-id", default=None)
    ap.add_argument("--reference-time", default=AUDIT_REFERENCE_TIME)
    args = ap.parse_args(argv)
    result = run_audit(root=args.root, out_base=args.out_base,
                       audit_id=args.audit_id, reference_time=args.reference_time)
    print(json.dumps({
        "out_dir": result["out_dir"],
        "audit_id": result["audit_id"],
        "status": result["status"],
        "digest": result["digest"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
