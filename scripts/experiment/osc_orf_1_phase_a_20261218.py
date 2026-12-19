# -*- coding: utf-8 -*-
"""OSC ORF-1 阶段 A：事件后 30 分钟标签与同期非 ORF 对照验证。

两段执行：
  --stage train      只计算 TRAIN(E1) 的对照与统计；EVENT LABELS 全量落盘用于覆盖审计；
  --stage validation 仅当 TRAIN 已提名且 train_freeze 校验通过，计算 E2/E3 与合计确认。
本模块不读取任何退出收益／真实持仓配对，不计算费用、MDD、阶段 B 结果。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

_ROOT_DEFAULT = Path(__file__).resolve().parents[2]
if str(_ROOT_DEFAULT) not in sys.path:
    sys.path.insert(0, str(_ROOT_DEFAULT))

from core import osc_orf_1 as STAGE0  # noqa: E402
from core import osc_orf_1_phase_a as P  # noqa: E402

VERSION = P.VERSION
SCHEMA = P.SCHEMA
STAGE0_FILES = (
    "summary.json", "config.json", "orf_events.csv",
    "opening_range_coverage.csv", "invalid_samples.csv",
)
CODE_FILES = (
    "core/osc_orf_1.py",
    "core/osc_orf_1_phase_a.py",
    "scripts/experiment/osc_orf_1_phase_a_20261218.py",
)


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path):
    with Path(path).open(encoding="utf-8-sig") as f:
        return json.load(f)


def _safe(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return round(value, 12)
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    return value


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_safe(payload), ensure_ascii=False, sort_keys=True,
                               indent=2, allow_nan=False) + "\n", encoding="utf-8")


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
        return json.dumps(_safe(value), ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    return str(value)


def _md_num(value) -> str:
    """decision.md 与机器产物同口径固定舍入（12 位、固定文本序列化）。"""
    if value is None:
        return "NA"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if not math.isfinite(value):
            return "NA"
        return repr(round(value, 12))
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


def _bool_from_csv(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() == "true"


def _float(value):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


class OverlayCache:
    """懒加载统一 Tushare 5 分钟 overlay；只读，不访问生产缓存。"""

    def __init__(self, root: Path, entries: dict):
        self.root = root
        self.entries = entries
        self.cache = {}
        self.meta = {}

    def get(self, code: str):
        code = str(code)
        if code in self.cache:
            return self.cache[code]
        entry = self.entries.get(code)
        if not isinstance(entry, dict):
            raise ValueError(f"missing_overlay_manifest_entry:{code}")
        rel = str(entry.get("overlay_relpath") or "").replace("\\", "/")
        path = self.root / rel
        if not path.exists():
            raise ValueError(f"missing_overlay_file:{code}:{rel}")
        payload = load_json(path)
        if not isinstance(payload, dict):
            raise ValueError(f"overlay_not_mapping:{code}")
        if str(payload.get("raw_sha256") or "") != str(entry.get("raw_sha256") or ""):
            raise ValueError(f"overlay_raw_sha256_mismatch:{code}")
        rows = payload.get("rows")
        rows = rows if isinstance(rows, list) else []
        by_key = STAGE0.index_bars(rows)
        self.cache[code] = by_key
        self.meta[code] = {
            "path": path,
            "relpath": rel,
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "raw_sha256": str(entry.get("raw_sha256") or ""),
            "source": str(payload.get("source") or entry.get("source") or "tushare_stk_mins"),
        }
        return by_key


def prepare_context(root: Path, cache: OverlayCache | None = None):
    root = Path(root).resolve()
    s0 = root / P.STAGE0_DIR_REL
    data_integrity_errors = []
    # 1) stage0 digest and artifact hashes immutable
    digest_file = s0 / "deterministic_digest.txt"
    stage0_digest_actual = digest_file.read_text(encoding="utf-8").strip() if digest_file.exists() else None
    if stage0_digest_actual != P.STAGE0_DIGEST:
        data_integrity_errors.append("stage0_digest_mismatch")
    stage0_summary = load_json(s0 / "summary.json")
    stage0_config = load_json(s0 / "config.json")
    if stage0_summary.get("audit_status") != "READY_FOR_KIMI_PHASE_A_REVIEW":
        data_integrity_errors.append("stage0_audit_status_not_ready")
    for rel, expected_sha in (stage0_summary.get("artifact_hashes") or {}).items():
        p = s0 / rel
        if not p.exists() or sha256_file(p) != expected_sha:
            data_integrity_errors.append(f"stage0_artifact_changed:{rel}")
    # 2) overlay manifest / pool manifest / calendar hashes
    overlay_manifest_path = root / P.OVERLAY_REL / "repair_manifest.json"
    overlay_manifest_actual = sha256_file(overlay_manifest_path)
    if overlay_manifest_actual != P.OVERLAY_MANIFEST_SHA:
        data_integrity_errors.append("minute_overlay_manifest_sha256_mismatch")
    hist = root / P.HIST_RUN_REL
    pool_hasher = hashlib.sha256()
    pool_files = sorted((hist / "qualified_pool").glob("*.csv"))
    for pf in pool_files:
        pool_hasher.update(pf.name.encode("utf-8"))
        pool_hasher.update(sha256_file(pf).encode("utf-8"))
    pool_manifest_actual = pool_hasher.hexdigest()
    if pool_manifest_actual != P.POOL_MANIFEST_SHA:
        data_integrity_errors.append("qualified_pool_manifest_sha256_mismatch")
    repair_manifest = load_json(overlay_manifest_path)
    entries = repair_manifest.get("entries") or {}
    calendar_path = hist / "calendar_inventory.csv"
    with calendar_path.open(encoding="utf-8-sig") as f:
        calendar_dates = sorted({str(r.get("date")) for r in csv.DictReader(f)
                                 if str(r.get("date") or "") <= P.SIMULATION_TIME[:10]})
    if len(calendar_dates) != 44:
        data_integrity_errors.append(f"calendar_dates_n:{len(calendar_dates)}!=44")
    # 3) load stage0 events/opening/invalid
    with (s0 / "orf_events.csv").open(encoding="utf-8") as f:
        event_rows_raw = list(csv.DictReader(f))
    with (s0 / "opening_range_coverage.csv").open(encoding="utf-8") as f:
        opening_rows_raw = list(csv.DictReader(f))
    with (s0 / "invalid_samples.csv").open(encoding="utf-8") as f:
        invalid_rows_raw = list(csv.DictReader(f))
    if len(event_rows_raw) != 174:
        data_integrity_errors.append(f"stage0_events_n:{len(event_rows_raw)}!=174")
    if len(opening_rows_raw) != 513:
        data_integrity_errors.append(f"stage0_candidates_n:{len(opening_rows_raw)}!=513")
    events = []
    for r in event_rows_raw:
        e = dict(r)
        for k in ("OR_HIGH", "OR_LOW", "entry_ref", "close_at_event", "high_at_event",
                  "mfe_to_event"):
            e[k] = _float(e.get(k))
        e["low_mfe_to_event"] = _bool_from_csv(e.get("low_mfe_to_event"))
        e["next_bar_exists"] = _bool_from_csv(e.get("next_bar_exists"))
        e["zero_range"] = _bool_from_csv(e.get("zero_range"))
        try:
            e["day_offset_int"] = int(str(e.get("day_offset")))
        except Exception:
            e["day_offset_int"] = None
        events.append(e)
    events.sort(key=lambda e: (str(e.get("entry_date")), str(e.get("event_time")),
                               str(e.get("code"))))
    event_keys = [(e["entry_date"], e["code"]) for e in events]
    if len(event_keys) != len(set(event_keys)):
        data_integrity_errors.append("stage0_event_keys_not_unique")
    candidates = []
    opening_by_key = {}
    for r in opening_rows_raw:
        c = {
            "entry_date": str(r.get("entry_date")),
            "code": str(r.get("code")),
            "name": r.get("name") or "",
            "board": r.get("board") or "",
            "block": r.get("block") or P.block_for_date(r.get("entry_date")),
            "entry_price_source": r.get("entry_price_source") or "",
            "entry_ref": _float(r.get("entry_ref_10am_close")),
            "OR_HIGH": _float(r.get("OR_HIGH")),
            "OR_LOW": _float(r.get("OR_LOW")),
            "zero_range": _bool_from_csv(r.get("zero_range")),
            "range_status": r.get("range_status") or "",
        }
        candidates.append(c)
        opening_by_key[(c["entry_date"], c["code"])] = c
    candidates.sort(key=lambda c: (c["entry_date"], c["code"]))
    if len(set(opening_by_key)) != len(candidates):
        data_integrity_errors.append("stage0_candidate_keys_not_unique")
    if set(event_keys) - set(opening_by_key):
        data_integrity_errors.append("stage0_event_key_not_in_candidates")
    if any(c["range_status"] != "complete" for c in candidates):
        data_integrity_errors.append("stage0_opening_range_not_complete")
    for e in events:
        blk = P.block_for_date(e.get("entry_date"))
        if e.get("block") != blk:
            data_integrity_errors.append(f"event_block_mismatch:{e['entry_date']}:{e['code']}")
    if cache is None:
        cache = OverlayCache(root, entries)
    # 4) event labels all 174, data validity & feature consistency
    labels = []
    label_by_key = {}
    event_features = {}
    for e in events:
        key = (e["entry_date"], e["code"])
        c = opening_by_key[key]
        by_key = cache.get(e["code"])
        lab = P.compute_event_label(e, by_key, P.SIMULATION_TIME)
        lab["low_mfe_to_event"] = bool(e["low_mfe_to_event"])
        lab["board"] = c["board"]
        lab["day_offset"] = e.get("day_offset")
        lab["zero_range"] = bool(e["zero_range"])
        lab["source_manifest_sha256"] = e.get("source_manifest_sha256")
        if lab["label_status"] not in P.LABEL_STATUSES:
            data_integrity_errors.append(f"invalid_label_status:{key}:{lab['label_status']}")
        labels.append(lab)
        label_by_key[key] = lab
        pre, pre_reason = P.pre1000_pop_feature(c, by_key, calendar_dates)
        mfe, mfe_reason = P.mfe_to_time_feature(c, by_key, calendar_dates,
                                                 e["event_date"], e["event_clock"])
        stage0_mfe = _float(e.get("mfe_to_event"))
        stage0_low = bool(e["low_mfe_to_event"])
        low_t = (mfe < P.LOW_MFE_THRESHOLD) if mfe is not None else None
        if pre is None:
            data_integrity_errors.append(f"event_pre1000_unavailable:{key}:{pre_reason}")
        if mfe is None:
            data_integrity_errors.append(f"event_mfe_unavailable:{key}:{mfe_reason}")
        elif stage0_mfe is None or abs(mfe - stage0_mfe) > 1e-8:
            data_integrity_errors.append(f"event_mfe_mismatch_stage0:{key}")
        if low_t is None or low_t != stage0_low:
            data_integrity_errors.append(f"event_low_mfe_mismatch_stage0:{key}")
        event_features[key] = {
            "pre1000_pop": pre,
            "pre1000_pop_reason": pre_reason,
            "mfe_to_t": mfe,
            "low_mfe_to_t": low_t,
            "mfe_reason": mfe_reason,
        }
    return {
        "root": root,
        "stage0_dir": s0,
        "stage0_summary": stage0_summary,
        "stage0_config": stage0_config,
        "stage0_digest": stage0_digest_actual,
        "overlay_manifest_path": overlay_manifest_path,
        "overlay_manifest_sha256": overlay_manifest_actual,
        "pool_manifest_sha256": pool_manifest_actual,
        "pool_files": pool_files,
        "repair_manifest": repair_manifest,
        "entries": entries,
        "calendar_path": calendar_path,
        "calendar_dates": calendar_dates,
        "events": events,
        "events_by_key": {e_key: e for e_key, e in zip(event_keys, events)},
        "event_rows_raw": event_rows_raw,
        "opening_rows_raw": opening_rows_raw,
        "invalid_rows_raw": invalid_rows_raw,
        "candidates": candidates,
        "opening_by_key": opening_by_key,
        "candidates_by_date": {
            d: [c for c in candidates if c["entry_date"] == d]
            for d in sorted({c["entry_date"] for c in candidates})
        },
        "cache": cache,
        "labels": labels,
        "label_by_key": label_by_key,
        "event_features": event_features,
        "data_integrity_errors": sorted(set(data_integrity_errors)),
    }


def label_coverage_summary(events, label_by_key) -> dict:
    scopes = {
        "ALL": lambda e: True,
        "E1": lambda e: P.block_for_date(e["entry_date"]) == "E1",
        "E2": lambda e: P.block_for_date(e["entry_date"]) == "E2",
        "E3": lambda e: P.block_for_date(e["entry_date"]) == "E3",
        "VALIDATION": lambda e: P.block_for_date(e["entry_date"]) in ("E2", "E3"),
    }
    scope_rows = []
    for scope, flt in scopes.items():
        evs = [e for e in events if flt(e)]
        labs = [label_by_key[(e["entry_date"], e["code"])] for e in evs]
        complete = [l for l in labs if l["label_status"] == "label_complete"]
        low_complete = [l for l in complete if l["low_mfe_to_event"]]
        row = {
            "scope": scope,
            "events_n": len(evs),
            "label_complete_n": len(complete),
            "label_complete_entry_dates_n": len({l["entry_date"] for l in complete}),
            "low_mfe_label_complete_n": len(low_complete),
            "low_mfe_label_complete_entry_dates_n": len({l["entry_date"] for l in low_complete}),
            "label_insufficient_same_day_n": sum(
                1 for l in labs if l["label_status"] == "label_insufficient_same_day"),
            "label_invalid_bar_n": sum(
                1 for l in labs if l["label_status"] == "label_invalid_bar"),
            "label_after_simulation_time_n": sum(
                1 for l in labs if l["label_status"] == "label_after_simulation_time"),
        }
        scope_rows.append(row)
    by = {r["scope"]: r for r in scope_rows}
    gates = {
        "all_complete_events": {
            "actual": by["ALL"]["label_complete_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["all_complete_events"],
            "pass": by["ALL"]["label_complete_n"] >= P.LABEL_COVERAGE_MINIMUMS["all_complete_events"],
        },
        "all_complete_entry_dates": {
            "actual": by["ALL"]["label_complete_entry_dates_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["all_complete_entry_dates"],
            "pass": by["ALL"]["label_complete_entry_dates_n"] >= P.LABEL_COVERAGE_MINIMUMS["all_complete_entry_dates"],
        },
        "E1_complete_events": {
            "actual": by["E1"]["label_complete_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["E1_complete_events"],
            "pass": by["E1"]["label_complete_n"] >= P.LABEL_COVERAGE_MINIMUMS["E1_complete_events"],
        },
        "E1_complete_entry_dates": {
            "actual": by["E1"]["label_complete_entry_dates_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["E1_complete_entry_dates"],
            "pass": by["E1"]["label_complete_entry_dates_n"] >= P.LABEL_COVERAGE_MINIMUMS["E1_complete_entry_dates"],
        },
        "VALIDATION_complete_events": {
            "actual": by["VALIDATION"]["label_complete_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["VALIDATION_complete_events"],
            "pass": by["VALIDATION"]["label_complete_n"] >= P.LABEL_COVERAGE_MINIMUMS["VALIDATION_complete_events"],
        },
        "VALIDATION_complete_entry_dates": {
            "actual": by["VALIDATION"]["label_complete_entry_dates_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["VALIDATION_complete_entry_dates"],
            "pass": by["VALIDATION"]["label_complete_entry_dates_n"] >= P.LABEL_COVERAGE_MINIMUMS["VALIDATION_complete_entry_dates"],
        },
        "E2_complete_entry_dates": {
            "actual": by["E2"]["label_complete_entry_dates_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["E2_complete_entry_dates"],
            "pass": by["E2"]["label_complete_entry_dates_n"] >= P.LABEL_COVERAGE_MINIMUMS["E2_complete_entry_dates"],
        },
        "E3_complete_entry_dates": {
            "actual": by["E3"]["label_complete_entry_dates_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["E3_complete_entry_dates"],
            "pass": by["E3"]["label_complete_entry_dates_n"] >= P.LABEL_COVERAGE_MINIMUMS["E3_complete_entry_dates"],
        },
        "low_mfe_complete_events": {
            "actual": by["ALL"]["low_mfe_label_complete_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["low_mfe_complete_events"],
            "pass": by["ALL"]["low_mfe_label_complete_n"] >= P.LABEL_COVERAGE_MINIMUMS["low_mfe_complete_events"],
        },
        "low_mfe_complete_entry_dates": {
            "actual": by["ALL"]["low_mfe_label_complete_entry_dates_n"],
            "minimum": P.LABEL_COVERAGE_MINIMUMS["low_mfe_complete_entry_dates"],
            "pass": by["ALL"]["low_mfe_label_complete_entry_dates_n"] >= P.LABEL_COVERAGE_MINIMUMS["low_mfe_complete_entry_dates"],
        },
    }
    return {"scopes": scope_rows, "gates": gates,
            "all_pass": all(g["pass"] for g in gates.values())}


def compute_controls_for_events(ctx: dict, target_blocks, all_label_complete_keys=None):
    """按冻结因果切片构造 matched controls；只处理 target_blocks 的事件。"""
    events = ctx["events"]
    labels = ctx["label_by_key"]
    features = ctx["event_features"]
    candidates_by_date = ctx["candidates_by_date"]
    opening_by_key = ctx["opening_by_key"]
    events_by_key = ctx["events_by_key"]
    cache = ctx["cache"]
    calendar_dates = ctx["calendar_dates"]
    matched_rows = {}
    control_members = []
    # feature caches for candidate-time slices
    pre_cache = {}

    def get_pre(c):
        key = (c["entry_date"], c["code"])
        if key not in pre_cache:
            pre_cache[key] = P.pre1000_pop_feature(
                c, cache.get(c["code"]), calendar_dates)
        return pre_cache[key]

    for e in events:
        key = (e["entry_date"], e["code"])
        blk = P.block_for_date(e["entry_date"])
        if blk not in target_blocks:
            continue
        lab = labels[key]
        base_row = {
            "entry_date": e["entry_date"], "code": e["code"], "block": blk,
            "event_date": e["event_date"], "event_time": e["event_time"],
            "event_clock": e["event_clock"], "label_status": lab["label_status"],
            "label_reason": lab["label_reason"],
            "low_mfe_to_event": bool(e["low_mfe_to_event"]),
            "pre1000_pop": features[key]["pre1000_pop"],
            "event_" + P.MAIN_LABEL: lab.get(P.MAIN_LABEL),
            "event_" + P.AUX_LABELS[0]: lab.get(P.AUX_LABELS[0]),
            "event_" + P.AUX_LABELS[1]: lab.get(P.AUX_LABELS[1]),
            "event_" + P.AUX_LABELS[2]: lab.get(P.AUX_LABELS[2]),
            "processing_status": "processed",
            "matched_status": "",
            "control_n": 0,
            "control_forward_close_return_30m": None,
            "orf_minus_control_30m": None,
            "control_forward_high_return_30m": None,
            "orf_minus_control_high_30m": None,
            "control_forward_low_return_30m": None,
            "orf_minus_control_low_30m": None,
            "control_forward_close_reclaim_or_low_30m": None,
            "orf_minus_control_reclaim_or_low_30m": None,
            "unmatched_reason": "",
            "unmatched_reason_counts": {},
            "unmatched_candidate_reasons": {},
        }
        if lab["label_status"] != "label_complete":
            base_row["matched_status"] = "event_label_incomplete"
            base_row["unmatched_reason"] = f"event_{lab['label_status']}:{lab['label_reason']}"
            matched_rows[key] = base_row
            continue
        t_date = e["event_date"]
        t_clock = e["event_clock"]
        t_time = f"{t_date} {t_clock}:00"
        ev_pre = features[key]["pre1000_pop"]
        ev_mfe = features[key]["mfe_to_t"]
        ev_low = features[key]["low_mfe_to_t"]
        if ev_pre is None or ev_low is None or ev_mfe is None:
            base_row["matched_status"] = "event_slice_unavailable"
            base_row["unmatched_reason"] = "event_pre1000_or_mfe_unavailable"
            matched_rows[key] = base_row
            continue
        controls = []
        reason_counts = Counter()
        candidate_reasons = {}
        for c in candidates_by_date[e["entry_date"]]:
            ckey = (c["entry_date"], c["code"])
            if ckey == key:
                continue
            reasons = []
            ce = events_by_key.get(ckey)
            if ce is not None and not P.control_orf_free_as_of_t(ce["event_time"], t_time):
                reasons.append("orf_at_or_before_t")
                reason_counts["orf_at_or_before_t"] += 1
                candidate_reasons[c["code"]] = reasons
                continue
            by_c = cache.get(c["code"])
            synthetic = {
                "entry_date": c["entry_date"], "code": c["code"], "block": blk,
                "event_date": t_date, "event_clock": t_clock,
                "event_time": t_time, "OR_LOW": c["OR_LOW"],
            }
            clab = P.compute_event_label(synthetic, by_c, P.SIMULATION_TIME)
            if clab["label_status"] != "label_complete":
                # 当前或标签窗口断链/非法；事件后更晚的断链不在此检查范围内
                reason = f"control_{clab['label_status']}:{clab['label_reason']}"
                reasons.append(reason)
                reason_counts[clab["label_status"]] += 1
                candidate_reasons[c["code"]] = reasons
                continue
            pre, pre_reason = get_pre(c)
            if pre is None:
                reason = f"pre1000_pop_unavailable:{pre_reason}"
                reasons.append(reason)
                reason_counts["pre1000_pop_unavailable"] += 1
                candidate_reasons[c["code"]] = reasons
                continue
            if bool(pre) != bool(ev_pre):
                reason = "pre1000_pop_mismatch"
                reasons.append(reason)
                reason_counts["pre1000_pop_mismatch"] += 1
                candidate_reasons[c["code"]] = reasons
                continue
            mfe_c, mfe_reason = P.mfe_to_time_feature(
                c, by_c, calendar_dates, t_date, t_clock)
            if mfe_c is None:
                reason = f"mfe_to_t_unavailable:{mfe_reason}"
                reasons.append(reason)
                reason_counts["mfe_to_t_unavailable"] += 1
                candidate_reasons[c["code"]] = reasons
                continue
            low_c = bool(mfe_c < P.LOW_MFE_THRESHOLD)
            if low_c != bool(ev_low):
                reason = "low_mfe_to_t_mismatch"
                reasons.append(reason)
                reason_counts["low_mfe_to_t_mismatch"] += 1
                candidate_reasons[c["code"]] = reasons
                continue
            controls.append({
                "event_entry_date": e["entry_date"], "event_code": e["code"],
                "event_date": t_date, "event_time": e["event_time"],
                "control_entry_date": c["entry_date"], "control_code": c["code"],
                "control_board": c["board"],
                "same_entry_date": True, "same_event_date": True,
                "same_event_time": True,
                "pre1000_pop": bool(pre),
                "mfe_to_t": mfe_c,
                "low_mfe_to_t": low_c,
                "control_label_status": clab["label_status"],
                "control_" + P.MAIN_LABEL: clab.get(P.MAIN_LABEL),
                "control_" + P.AUX_LABELS[0]: clab.get(P.AUX_LABELS[0]),
                "control_" + P.AUX_LABELS[1]: clab.get(P.AUX_LABELS[1]),
                "control_" + P.AUX_LABELS[2]: clab.get(P.AUX_LABELS[2]),
                "data_status": "complete",
                "source_manifest_sha256": P.OVERLAY_MANIFEST_SHA,
            })
        n = len(controls)
        base_row["control_n"] = n
        base_row["unmatched_reason_counts"] = dict(sorted(reason_counts.items()))
        if n == 0:
            base_row["matched_status"] = "no_exact_causal_control"
            base_row["unmatched_reason"] = "no_exact_causal_control"
            base_row["unmatched_candidate_reasons"] = candidate_reasons
        else:
            base_row["matched_status"] = "matched"
            base_row["unmatched_reason"] = ""
            controls.sort(key=lambda x: str(x["control_code"]))
            cmean_main = math.fsum(x["control_" + P.MAIN_LABEL] for x in controls) / n
            cmean_hi = math.fsum(x["control_" + P.AUX_LABELS[0]] for x in controls) / n
            cmean_lo = math.fsum(x["control_" + P.AUX_LABELS[1]] for x in controls) / n
            cmean_rc = math.fsum(1.0 if x["control_" + P.AUX_LABELS[2]] else 0.0
                                 for x in controls) / n
            base_row["control_forward_close_return_30m"] = cmean_main
            base_row["orf_minus_control_30m"] = lab[P.MAIN_LABEL] - cmean_main
            base_row["control_forward_high_return_30m"] = cmean_hi
            base_row["orf_minus_control_high_30m"] = lab[P.AUX_LABELS[0]] - cmean_hi
            base_row["control_forward_low_return_30m"] = cmean_lo
            base_row["orf_minus_control_low_30m"] = lab[P.AUX_LABELS[1]] - cmean_lo
            base_row["control_forward_close_reclaim_or_low_30m"] = cmean_rc
            base_row["orf_minus_control_reclaim_or_low_30m"] = \
                (1.0 if lab[P.AUX_LABELS[2]] else 0.0) - cmean_rc
            for cm in controls:
                cm["event_label_status"] = lab["label_status"]
                cm["event_low_mfe_to_event"] = bool(e["low_mfe_to_event"])
                cm["event_pre1000_pop"] = bool(ev_pre)
                control_members.append(cm)
        matched_rows[key] = base_row
    return matched_rows, control_members


def build_stat_pairs(events, label_by_key, matched_rows, subset_filter=None,
                     matched_only=False):
    pairs = []
    for e in events:
        if subset_filter and not subset_filter(e):
            continue
        key = (e["entry_date"], e["code"])
        lab = label_by_key[key]
        if lab["label_status"] != "label_complete":
            continue
        if matched_only:
            mr = matched_rows.get(key)
            if not mr or mr.get("matched_status") != "matched":
                continue
            value = mr.get("orf_minus_control_30m")
        else:
            value = lab.get(P.MAIN_LABEL)
        pairs.append((e["entry_date"], value))
    return pairs


def build_aux_pairs(events, label_by_key, matched_rows, aux_name, subset_filter=None,
                    matched_only=False):
    pairs = []
    for e in events:
        if subset_filter and not subset_filter(e):
            continue
        key = (e["entry_date"], e["code"])
        lab = label_by_key[key]
        if lab["label_status"] != "label_complete":
            continue
        if matched_only:
            mr = matched_rows.get(key)
            if not mr or mr.get("matched_status") != "matched":
                continue
            diff_field = {
                P.AUX_LABELS[0]: "orf_minus_control_high_30m",
                P.AUX_LABELS[1]: "orf_minus_control_low_30m",
                P.AUX_LABELS[2]: "orf_minus_control_reclaim_or_low_30m",
            }[aux_name]
            value = mr.get(diff_field)
        else:
            val = lab.get(aux_name)
            value = (1.0 if val else 0.0) if aux_name == P.AUX_LABELS[2] else val
        pairs.append((e["entry_date"], value))
    return pairs


def control_coverage_for_block(events, label_by_key, matched_rows, block):
    evs = [e for e in events if P.block_for_date(e["entry_date"]) == block and
           label_by_key[(e["entry_date"], e["code"])]["label_status"] == "label_complete"]
    matched = [e for e in evs
               if matched_rows.get((e["entry_date"], e["code"]), {}).get("matched_status") == "matched"]
    coverage = len(matched) / len(evs) if evs else None
    dates_matched = len({e["entry_date"] for e in matched})
    gate = {
        "label_complete_events_n": len(evs),
        "matched_events_n": len(matched),
        "matched_coverage": coverage,
        "min_coverage": P.CONTROL_COVERAGE_MIN_COVERAGE,
        "coverage_pass": bool(coverage is not None and coverage >= P.CONTROL_COVERAGE_MIN_COVERAGE),
        "matched_entry_dates_n": dates_matched,
        "min_matched_entry_dates": P.CONTROL_COVERAGE_MIN_ENTRY_DATES[block],
        "matched_entry_dates_pass": dates_matched >= P.CONTROL_COVERAGE_MIN_ENTRY_DATES[block],
        "min_matched_events": P.CONTROL_COVERAGE_MIN_EVENTS[block],
        "matched_events_pass": len(matched) >= P.CONTROL_COVERAGE_MIN_EVENTS[block],
    }
    gate["pass"] = bool(gate["coverage_pass"] and gate["matched_entry_dates_pass"] and
                        gate["matched_events_pass"])
    return gate


def _stats_fields(prefix, stats):
    out = {
        f"{prefix}_events_n": stats.get("events_n"),
        f"{prefix}_entry_dates_n": stats.get("entry_dates_n"),
        f"{prefix}_pooled_mean": stats.get("pooled_mean"),
        f"{prefix}_entry_date_cluster_mean": stats.get("entry_date_cluster_mean"),
        f"{prefix}_day_means_median": stats.get("day_means_median"),
        f"{prefix}_negative_day_ratio": stats.get("negative_day_ratio"),
        f"{prefix}_day_means_std": stats.get("day_means_std"),
        f"{prefix}_min_day_mean": stats.get("min_day_mean"),
        f"{prefix}_max_day_mean": stats.get("max_day_mean"),
        f"{prefix}_df": stats.get("df"),
        f"{prefix}_cluster_t": stats.get("cluster_t"),
        f"{prefix}_p_negative": stats.get("p_negative"),
        f"{prefix}_significance_status": stats.get("significance_status"),
        f"{prefix}_most_favorable_entry_date": stats.get("most_favorable_entry_date"),
        f"{prefix}_leave_most_favorable_entry_date_mean":
            stats.get("leave_most_favorable_entry_date_mean"),
        f"{prefix}_fdr_m": (stats.get("fdr_single") or {}).get("m"),
        f"{prefix}_fdr_q": (stats.get("fdr_single") or {}).get("q"),
        f"{prefix}_fdr_p_adjusted": (stats.get("fdr_single") or {}).get("p_adjusted"),
        f"{prefix}_fdr_pass": (stats.get("fdr_single") or {}).get("pass"),
    }
    return out


def build_block_row(block, role, events, labels, matched_rows):
    subset = lambda e: P.block_for_date(e["entry_date"]) == block
    raw = P.summarize_pairs(build_stat_pairs(events, labels, matched_rows, subset, False))
    diff = P.summarize_pairs(build_stat_pairs(events, labels, matched_rows, subset, True))
    low_f = lambda e: subset(e) and bool(e["low_mfe_to_event"])
    low_raw = P.summarize_pairs(build_stat_pairs(events, labels, matched_rows, low_f, False))
    low_diff = P.summarize_pairs(build_stat_pairs(events, labels, matched_rows, low_f, True))
    row = {
        "block": block, "role": role, "computed": True,
        "status": "COMPUTED",
        **_stats_fields("raw", raw),
        **_stats_fields("diff", diff),
        **_stats_fields("low_mfe_raw", low_raw),
        **_stats_fields("low_mfe_diff", low_diff),
    }
    for aux in P.AUX_LABELS:
        ar = P.summarize_pairs(build_aux_pairs(events, labels, matched_rows, aux, subset, False))
        ad = P.summarize_pairs(build_aux_pairs(events, labels, matched_rows, aux, subset, True))
        row[f"aux_{aux}_raw_pooled_mean"] = ar.get("pooled_mean")
        row[f"aux_{aux}_raw_entry_date_cluster_mean"] = ar.get("entry_date_cluster_mean")
        row[f"aux_{aux}_diff_pooled_mean"] = ad.get("pooled_mean")
        row[f"aux_{aux}_diff_entry_date_cluster_mean"] = ad.get("entry_date_cluster_mean")
    return row, {"raw": raw, "diff": diff, "low_mfe_raw": low_raw,
                 "low_mfe_diff": low_diff}


def not_run_block_row(block, role):
    row = {"block": block, "role": role, "computed": False,
           "status": "NOT_RUN_TRAIN_NO_NOMINATION"}
    for prefix in ("raw", "diff", "low_mfe_raw", "low_mfe_diff"):
        row.update(_stats_fields(prefix, {}))
    for aux in P.AUX_LABELS:
        row[f"aux_{aux}_raw_pooled_mean"] = None
        row[f"aux_{aux}_raw_entry_date_cluster_mean"] = None
        row[f"aux_{aux}_diff_pooled_mean"] = None
        row[f"aux_{aux}_diff_entry_date_cluster_mean"] = None
    return row


def _subgroup_row(scope, subgroup, definition, events, labels, matched_rows,
                  matched_controls, event_features, opening_by_key):
    e_scope = [e for e in events if P.block_for_date(e["entry_date"]) == scope]
    evs = [e for e in e_scope if definition(e)]
    labs = [labels[(e["entry_date"], e["code"])] for e in evs]
    complete = [e for e in evs if labels[(e["entry_date"], e["code"])]["label_status"] == "label_complete"]
    matched = [e for e in complete
               if matched_rows.get((e["entry_date"], e["code"]), {}).get("matched_status") == "matched"]
    raw = P.summarize_pairs([(e["entry_date"], labels[(e["entry_date"], e["code"])][P.MAIN_LABEL])
                             for e in complete])
    diff = P.summarize_pairs([(e["entry_date"], matched_rows[(e["entry_date"], e["code"])]["orf_minus_control_30m"])
                              for e in matched])
    missing_label = len(evs) - len(complete)
    missing_control = len(complete) - len(matched)
    return {
        "scope": scope, "subgroup": subgroup,
        "events_total_n": len(evs),
        "raw_events_n": raw["events_n"],
        "raw_entry_dates_n": raw["entry_dates_n"],
        "raw_pooled_mean": raw["pooled_mean"],
        "raw_entry_date_cluster_mean": raw["entry_date_cluster_mean"],
        "raw_leave_most_favorable_entry_date_mean":
            raw["leave_most_favorable_entry_date_mean"],
        "diff_events_n": diff["events_n"],
        "diff_entry_dates_n": diff["entry_dates_n"],
        "diff_pooled_mean": diff["pooled_mean"],
        "diff_entry_date_cluster_mean": diff["entry_date_cluster_mean"],
        "diff_leave_most_favorable_entry_date_mean":
            diff["leave_most_favorable_entry_date_mean"],
        "missing_label_n": missing_label,
        "missing_control_n": missing_control,
        "computed": True,
        "status": "COMPUTED",
        "control_memberships_total": None,
        "unique_controls_used": None,
        "max_control_reuse_count": None,
        "max_control_reuse_concentration": None,
    }


def build_subgroup_rows(events, labels, matched_rows, matched_controls,
                        event_features, opening_by_key, scopes):
    rows = []
    for scope in scopes:
        e_scope = [e for e in events if P.block_for_date(e["entry_date"]) == scope]
        if not e_scope:
            continue
        if scope != "E1":
            # 未运行 VALIDATION：不计算 E2/E3 子组统计
            for subgroup in ("low_mfe_to_event", "pre1000_pop", "day_offset_window",
                             "board_big_consumer", "zero_range",
                             "leave_most_favorable_entry_date", "control_reuse"):
                rows.append({
                    "scope": scope, "subgroup": subgroup, "events_total_n": None,
                    "computed": False, "status": "NOT_RUN_TRAIN_NO_NOMINATION",
                    "raw_events_n": None, "raw_entry_dates_n": None,
                    "raw_pooled_mean": None, "raw_entry_date_cluster_mean": None,
                    "raw_leave_most_favorable_entry_date_mean": None,
                    "diff_events_n": None, "diff_entry_dates_n": None,
                    "diff_pooled_mean": None, "diff_entry_date_cluster_mean": None,
                    "diff_leave_most_favorable_entry_date_mean": None,
                    "missing_label_n": None, "missing_control_n": None,
                    "control_memberships_total": None, "unique_controls_used": None,
                    "max_control_reuse_count": None,
                    "max_control_reuse_concentration": None,
                })
            continue
        for sub, defn in [
            ("low_mfe_to_event=true", lambda e: bool(e["low_mfe_to_event"])),
            ("low_mfe_to_event=false", lambda e: not bool(e["low_mfe_to_event"])),
            ("pre1000_pop=true", lambda e: event_features[(e["entry_date"], e["code"])]["pre1000_pop"] is True),
            ("pre1000_pop=false", lambda e: event_features[(e["entry_date"], e["code"])]["pre1000_pop"] is False),
            ("D+1", lambda e: e.get("day_offset_int") == 1),
            ("D+2~D+5", lambda e: e.get("day_offset_int") is not None and e.get("day_offset_int") >= 2),
            ("大消费", lambda e: opening_by_key[(e["entry_date"], e["code"])]["board"] == P.BIG_CONSUMER_BOARD),
            ("非大消费", lambda e: opening_by_key[(e["entry_date"], e["code"])]["board"] != P.BIG_CONSUMER_BOARD),
            ("zero_range=true", lambda e: bool(e["zero_range"])),
            ("zero_range=false", lambda e: not bool(e["zero_range"])),
        ]:
            row = _subgroup_row(scope, sub, defn, events, labels, matched_rows,
                                matched_controls, event_features, opening_by_key)
            rows.append(row)
        # leave most favorable row
        row = _subgroup_row(scope, "leave_most_favorable_entry_date",
                            lambda e: True, events, labels,
                            matched_rows, matched_controls, event_features, opening_by_key)
        rows.append(row)
        # control reuse row
        cms = [m for m in matched_controls
               if P.block_for_date(m.get("event_entry_date")) == scope]
        reuse = Counter((m["control_entry_date"], m["control_code"]) for m in cms)
        total = sum(reuse.values())
        max_reuse = max(reuse.values()) if reuse else 0
        rows.append({
            "scope": scope, "subgroup": "control_reuse",
            "events_total_n": len(e_scope), "computed": True, "status": "COMPUTED",
            "raw_events_n": None, "raw_entry_dates_n": None,
            "raw_pooled_mean": None, "raw_entry_date_cluster_mean": None,
            "raw_leave_most_favorable_entry_date_mean": None,
            "diff_events_n": None, "diff_entry_dates_n": None,
            "diff_pooled_mean": None, "diff_entry_date_cluster_mean": None,
            "diff_leave_most_favorable_entry_date_mean": None,
            "missing_label_n": None, "missing_control_n": None,
            "control_memberships_total": total,
            "unique_controls_used": len(reuse),
            "max_control_reuse_count": max_reuse,
            "max_control_reuse_concentration": (max_reuse / total) if total else None,
        })
    return rows


def build_daily_rows(events, labels, matched_rows, matched_controls, scopes):
    rows = []
    by_date = defaultdict(list)
    for e in events:
        by_date[e["entry_date"]].append(e)
    for date in sorted(by_date):
        evs = by_date[date]
        blk = P.block_for_date(date)
        if blk not in scopes:
            rows.append({
                "block": blk, "entry_date": date, "computed": False,
                "status": "NOT_RUN_TRAIN_NO_NOMINATION",
                "events_n": len(evs), "label_complete_n": None,
                "raw_day_mean": None, "matched_n": None, "control_diff_day_mean": None,
                "low_mfe_raw_n": None, "low_mfe_raw_day_mean": None,
                "low_mfe_matched_n": None, "low_mfe_control_diff_day_mean": None,
            })
            continue
        labs = [labels[(e["entry_date"], e["code"])] for e in evs]
        complete = [e for e in evs if labels[(e["entry_date"], e["code"])]["label_status"] == "label_complete"]
        matched = [e for e in complete
                   if matched_rows.get((e["entry_date"], e["code"]), {}).get("matched_status") == "matched"]
        low_complete = [e for e in complete if bool(e["low_mfe_to_event"])]
        low_matched = [e for e in matched if bool(e["low_mfe_to_event"])]
        cms = [m for m in matched_controls if m.get("event_entry_date") == date]
        reuse = Counter((m["control_entry_date"], m["control_code"]) for m in cms)
        rows.append({
            "block": blk, "entry_date": date, "computed": True, "status": "COMPUTED",
            "events_n": len(evs),
            "label_complete_n": len(complete),
            "label_insufficient_same_day_n": sum(1 for l in labs if l["label_status"] == "label_insufficient_same_day"),
            "label_invalid_bar_n": sum(1 for l in labs if l["label_status"] == "label_invalid_bar"),
            "label_after_simulation_time_n": sum(1 for l in labs if l["label_status"] == "label_after_simulation_time"),
            "raw_n": len(complete),
            "raw_day_mean": (math.fsum(sorted(labels[(e["entry_date"], e["code"])][P.MAIN_LABEL]
                                                  for e in complete)) / len(complete)) if complete else None,
            "matched_n": len(matched),
            "matched_coverage": (len(matched) / len(complete)) if complete else None,
            "control_diff_day_mean": (math.fsum(sorted(matched_rows[(e["entry_date"], e["code"])]["orf_minus_control_30m"]
                                                          for e in matched)) / len(matched)) if matched else None,
            "low_mfe_raw_n": len(low_complete),
            "low_mfe_raw_day_mean": (math.fsum(sorted(labels[(e["entry_date"], e["code"])][P.MAIN_LABEL]
                                                             for e in low_complete)) / len(low_complete)) if low_complete else None,
            "low_mfe_matched_n": len(low_matched),
            "low_mfe_control_diff_day_mean": (math.fsum(sorted(matched_rows[(e["entry_date"], e["code"])]["orf_minus_control_30m"]
                                                                  for e in low_matched)) / len(low_matched)) if low_matched else None,
            "control_memberships_total": sum(reuse.values()),
            "unique_controls_used": len(reuse),
            "max_control_reuse_count": max(reuse.values()) if reuse else 0,
            "max_control_reuse_concentration": (max(reuse.values()) / sum(reuse.values())) if sum(reuse.values()) else None,
        })
    return rows


def _input_manifest(ctx, stage_used_codes):
    root = ctx["root"]
    rows = []

    def add(path: Path, source: str, role: str, extra=None):
        if not path.exists():
            return
        rec = {
            "path": path.resolve().relative_to(root).as_posix(),
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "source": source,
            "role": role,
        }
        if extra:
            rec.update(extra)
        rows.append(rec)

    s0 = ctx["stage0_dir"]
    for fn in STAGE0_FILES + ("deterministic_digest.txt",):
        add(s0 / fn, "orf_stage0_official_site", "stage0_frozen_input")
    add(ctx["overlay_manifest_path"], "unified_tushare_overlay_manifest",
        "minute_overlay_manifest")
    add(ctx["calendar_path"], "hist005_trading_calendar", "trading_day_calendar")
    for pf in ctx["pool_files"]:
        add(pf, "hist005_qualified_pool", "qualified_pool_freeze_verification")
    all_codes = sorted({c["code"] for c in ctx["candidates"]})
    for code in all_codes:
        entry = ctx["entries"].get(code)
        if not isinstance(entry, dict):
            continue
        rel = str(entry.get("overlay_relpath") or "").replace("\\", "/")
        path = root / rel
        if not path.exists():
            continue
        add(path, str(entry.get("source") or "tushare_stk_mins"),
            "minute_label_and_control_slices", {
                "code": code,
                "raw_sha256": str(entry.get("raw_sha256") or ""),
            })
    rows.sort(key=lambda r: r["path"])
    code_files = []
    for rel in CODE_FILES:
        p = root / rel
        code_files.append({"path": rel, "bytes": p.stat().st_size,
                           "sha256": sha256_file(p)})
    return {
        "schema": "osc-orf-1-phase-a-input-manifest.v1",
        "version": VERSION,
        "simulation_time": P.SIMULATION_TIME,
        "frozen_expected": {
            "stage0_digest": P.STAGE0_DIGEST,
            "minute_overlay_manifest_sha256": P.OVERLAY_MANIFEST_SHA,
            "qualified_pool_manifest_sha256": P.POOL_MANIFEST_SHA,
        },
        "observed_hashes": {
            "stage0_digest": ctx["stage0_digest"],
            "minute_overlay_manifest_sha256": ctx["overlay_manifest_sha256"],
            "qualified_pool_manifest_sha256": ctx["pool_manifest_sha256"],
        },
        "input_files_count": len(rows),
        "overlay_codes_frozen": len(all_codes),
        "inputs": rows,
        "code_files": code_files,
        "prohibited_return_inputs_used": [],
    }


def _config_payload():
    return {
        "schema": "osc-orf-1-phase-a-config.v1",
        "version": VERSION,
        "stage": "phase_a_train_or_validation",
        "simulation_time": P.SIMULATION_TIME,
        "stage0_input": {
            "dir": P.STAGE0_DIR_REL,
            "expected_digest": P.STAGE0_DIGEST,
            "expected_events_n": 174,
            "expected_candidates_n": 513,
        },
        "minutes": {
            "overlay_dir": P.OVERLAY_REL + "/minutes",
            "overlay_manifest_sha256": P.OVERLAY_MANIFEST_SHA,
            "clock_sequence": list(P.CLOCK_SEQUENCE),
            "excluded_clocks": ["09:30", "14:55", "15:00"],
            "bar_end_time_semantics": True,
        },
        "labels": {
            "main": P.MAIN_LABEL,
            "formula": "close[t+6]/close[t]-1",
            "steps": P.LABEL_STEPS,
            "same_event_date_only": True,
            "starts_after_t": True,
            "allowed_statuses": list(P.LABEL_STATUSES),
            "insufficient_same_day_clocks": ["14:25", "14:30", "14:35"],
            "auxiliary": {
                "forward_high_return_30m": "max(high[t+1:t+6])/close[t]-1",
                "forward_low_return_30m": "min(low[t+1:t+6])/close[t]-1",
                "forward_close_reclaim_or_low_30m": "max(close[t+1:t+6])>=OR_LOW",
            },
            "auxiliary_diagnostic_only": True,
        },
        "control_definition": {
            "same_entry_date": True,
            "same_event_date_and_event_clock": True,
            "must_be_orf_free_as_of_t": True,
            "exclude_event_time_le_t": True,
            "allow_later_orf_or_no_orf": True,
            "match_pre1000_pop": True,
            "pre1000_pop": "max(high[D+1 09:35..10:00])/entry_ref-1>=0.02",
            "match_low_mfe_to_t": True,
            "low_mfe_to_t": "MFE_to_t<0.02",
            "MFE_to_t": "max(high[D+1 09:35..t])/entry_ref-1",
            "require_current_and_label_bars_complete_unique_valid": True,
            "data_gap_policy": "gap_at_t_or_label_window_excludes; later_gap_does_not_exclude",
            "no_extra_board_code_neighbor_matching": True,
            "control_mean": "equal_weight_within_event",
            "matched_min_controls": 1,
            "no_control_reason": "no_exact_causal_control",
            "reuse_tracked": True,
        },
        "blocks": [
            {"name": b, "role": P.BLOCK_ROLES[b],
             "start": P.BLOCK_RANGES[b][0], "end": P.BLOCK_RANGES[b][1]}
            for b in ("E1", "E2", "E3")
        ],
        "label_coverage_gates": dict(P.LABEL_COVERAGE_MINIMUMS),
        "control_coverage_gates": {
            "min_matched_coverage": P.CONTROL_COVERAGE_MIN_COVERAGE,
            "min_matched_events": dict(P.CONTROL_COVERAGE_MIN_EVENTS),
            "min_matched_entry_dates": dict(P.CONTROL_COVERAGE_MIN_ENTRY_DATES),
        },
        "statistics": {
            "estimators": ["pooled_mean", "entry_date_cluster_mean"],
            "primary_estimator": "entry_date_cluster_mean",
            "cluster_t": "m_bar/(sample_std(m_d,ddof=1)/sqrt(D))",
            "df": "D-1",
            "p_negative": "StudentT_CDF(t,df)",
            "one_sided_negative": True,
            "fdr": {"m": P.FDR_M, "q": P.FDR_Q, "method": "BH"},
            "leave_most_favorable": "remove entry_date with minimum daily mean; mean remaining days",
            "pooled_cluster_same_sign_required": True,
            "low_mfe_threshold": P.LOW_MFE_THRESHOLD,
            "pre1000_pop_threshold": P.PRE1000_POP_THRESHOLD,
            "big_consumer_board": P.BIG_CONSUMER_BOARD,
        },
        "train_gates": [
            "data_integrity", "label_coverage", "control_coverage",
            "E1_raw_pooled_lt_0", "E1_raw_cluster_lt_0",
            "E1_raw_p_negative_le_0.10_fdr_m1_q0.10",
            "E1_diff_pooled_lt_0", "E1_diff_cluster_lt_0",
            "E1_raw_leave_most_favorable_lt_0",
            "E1_diff_leave_most_favorable_lt_0",
            "E1_low_mfe_raw_cluster_lt_0", "E1_low_mfe_diff_cluster_lt_0",
            "determinism",
        ],
        "validation_gates": [
            "freeze_and_coverage", "E2_raw_both_negative", "E3_raw_both_negative",
            "E2_diff_both_negative", "E3_diff_both_negative",
            "VALIDATION_raw_cluster_negative_and_p_le_0.10",
            "VALIDATION_diff_cluster_negative",
            "VALIDATION_raw_leave_most_favorable_negative",
            "VALIDATION_diff_leave_most_favorable_negative",
            "low_mfe_E2_raw_and_diff_cluster_negative",
            "low_mfe_E3_raw_and_diff_cluster_negative", "determinism",
        ],
        "fixed_subgroups": [
            "low_mfe_to_event=true", "low_mfe_to_event=false",
            "pre1000_pop=true", "pre1000_pop=false",
            "E1", "E2", "E3", "D+1", "D+2~D+5",
            "大消费", "非大消费", "zero_range=true", "zero_range=false",
            "leave_most_favorable_entry_date", "control_reuse",
        ],
        "forbidden": [
            "no exit returns/MDD/fees/cost scenarios or phase B",
            "no window/match/alpha/subgroup scanning",
            "no future return-based control selection",
            "phase B not authorized",
        ],
        "flags": {
            "performance_executed": False, "performance": None,
            "phase_b_authorized": False, "phase_b_executed": False,
            "production_modified": False,
        },
    }


def _causality_rows():
    return [
        {"field": "event_fields_from_stage0", "group": "event_definition",
         "inputs": "stage0 orf_events.csv OR_LOW/OR_HIGH/entry_ref/break_time/event_time/mfe_to_event/low_mfe_to_event",
         "latest_input_time": "event_time", "event_time_reference": "event_time",
         "used_for_selection": "true", "uses_future_price": "false",
         "feature_time_lt_label_time": "true",
         "notes": "逐键继承阶段0，不重算择优"},
        {"field": "pre1000_pop", "group": "control_slice",
         "inputs": "D+1 09:35..10:00 high and entry_ref",
         "latest_input_time": "D+1 10:00:00", "event_time_reference": ">=D+1 10:05:00",
         "used_for_selection": "true", "uses_future_price": "false",
         "feature_time_lt_label_time": "true", "notes": "D+1 10:00固定；早于事件时"},
        {"field": "MFE_to_t/low_mfe_to_t", "group": "control_slice",
         "inputs": "D+1 09:35..t completed highs and entry_ref",
         "latest_input_time": "t", "event_time_reference": "t",
         "used_for_selection": "true", "uses_future_price": "false",
         "feature_time_lt_label_time": "true", "notes": "不使用t之后高点；事件值必须与阶段0一致"},
        {"field": "control_orf_free_as_of_t", "group": "control_slice",
         "inputs": "stage0 first ORF event_time comparison <=t",
         "latest_input_time": "as_of_t", "event_time_reference": "t",
         "used_for_selection": "true", "uses_future_price": "false",
         "feature_time_lt_label_time": "true",
         "notes": "只判断t时是否已发生首次ORF；event_time>t或无ORF允许，不使用回报"},
        {"field": "control_availability_bars", "group": "control_data",
         "inputs": "current bar t and same-day t+1..t+6 existence/uniqueness/OHLC validity",
         "latest_input_time": "t+6", "event_time_reference": "t",
         "used_for_selection": "true", "uses_future_price": "false",
         "feature_time_lt_label_time": "false",
         "notes": "只检查标签窗口数据完整性；不使用t+1..t+6收益值选择对照；晚于窗口的断链不影响"},
        {"field": "forward_close_return_30m", "group": "label_main",
         "inputs": "close[t+6]/close[t]-1, same event_date next 6 clocks in 09:35..11:30/13:05..14:50",
         "latest_input_time": "t+6 close", "event_time_reference": "label start t+1",
         "used_for_selection": "false", "uses_future_price": "true",
         "feature_time_lt_label_time": "true",
         "notes": "唯一主标签；t+1..t+6；不跨交易日；缺棒不缩窗不填0"},
        {"field": "forward_high_return_30m", "group": "label_aux",
         "inputs": "max(high[t+1:t+6])/close[t]-1",
         "latest_input_time": "t+6 high", "event_time_reference": "label start t+1",
         "used_for_selection": "false", "uses_future_price": "true",
         "feature_time_lt_label_time": "true", "notes": "仅辅助诊断，不用于晋级"},
        {"field": "forward_low_return_30m", "group": "label_aux",
         "inputs": "min(low[t+1:t+6])/close[t]-1",
         "latest_input_time": "t+6 low", "event_time_reference": "label start t+1",
         "used_for_selection": "false", "uses_future_price": "true",
         "feature_time_lt_label_time": "true", "notes": "仅辅助诊断，不用于晋级"},
        {"field": "forward_close_reclaim_or_low_30m", "group": "label_aux",
         "inputs": "max(close[t+1:t+6])>=OR_LOW",
         "latest_input_time": "t+6 close", "event_time_reference": "label start t+1",
         "used_for_selection": "false", "uses_future_price": "true",
         "feature_time_lt_label_time": "true", "notes": "仅辅助诊断，不用于晋级"},
        {"field": "simulation_time_cutoff", "group": "censoring",
         "inputs": "simulation_time=2026-12-17 23:59:59",
         "latest_input_time": "simulation_time", "event_time_reference": "label end",
         "used_for_selection": "true", "uses_future_price": "false",
         "feature_time_lt_label_time": "true", "notes": "标签结束晚于cutoff不计算"},
    ]


def _event_feature_integrity(ctx):
    errors = []
    labels = ctx["label_by_key"]
    features = ctx["event_features"]
    # all stage0 event keys retained exactly
    if len(ctx["events"]) != 174:
        errors.append("event_rows_not_174")
    # label rows unique
    if len(labels) != len(ctx["events"]):
        errors.append("label_rows_not_equal_events")
    # event low MFE matches stage0 and computed
    for e in ctx["events"]:
        key = (e["entry_date"], e["code"])
        feat = features[key]
        if feat.get("low_mfe_to_t") != bool(e["low_mfe_to_event"]):
            errors.append(f"low_mfe_event_integrity:{key}")
    return sorted(set(errors))


def compute_all_stats_for_scopes(ctx, matched_rows, matched_controls, scopes):
    events = ctx["events"]
    labels = ctx["label_by_key"]
    block_stats = {}
    block_rows = []
    if "E1" in scopes:
        row, stats = build_block_row("E1", "TRAIN", events, labels, matched_rows)
        block_stats["E1"] = stats
        block_rows.append(row)
    for b in ("E2", "E3"):
        if b in scopes:
            row, stats = build_block_row(b, P.BLOCK_ROLES[b], events, labels, matched_rows)
            block_stats[b] = stats
            block_rows.append(row)
        else:
            block_rows.append(not_run_block_row(b, P.BLOCK_ROLES[b]))
    if "VALIDATION" in scopes:
        val_events = [e for e in events if P.block_for_date(e["entry_date"]) in ("E2", "E3")]
        # Validate combined stats using same labels/controls; build directly
        raw = P.summarize_pairs(build_stat_pairs(events, labels, matched_rows,
                                                 lambda e: P.block_for_date(e["entry_date"]) in ("E2", "E3"), False))
        diff = P.summarize_pairs(build_stat_pairs(events, labels, matched_rows,
                                                  lambda e: P.block_for_date(e["entry_date"]) in ("E2", "E3"), True))
        low_f = lambda e: P.block_for_date(e["entry_date"]) in ("E2", "E3") and bool(e["low_mfe_to_event"])
        low_raw = P.summarize_pairs(build_stat_pairs(events, labels, matched_rows, low_f, False))
        low_diff = P.summarize_pairs(build_stat_pairs(events, labels, matched_rows, low_f, True))
        block_stats["VALIDATION"] = {"raw": raw, "diff": diff,
                                     "low_mfe_raw": low_raw, "low_mfe_diff": low_diff}
        row = {
            "block": "VALIDATION", "role": "VALIDATION_E2_E3", "computed": True,
            "status": "COMPUTED",
            **_stats_fields("raw", raw), **_stats_fields("diff", diff),
            **_stats_fields("low_mfe_raw", low_raw),
            **_stats_fields("low_mfe_diff", low_diff),
        }
        for aux in P.AUX_LABELS:
            ar = P.summarize_pairs(build_aux_pairs(events, labels, matched_rows, aux,
                                                   lambda e: P.block_for_date(e["entry_date"]) in ("E2", "E3"), False))
            ad = P.summarize_pairs(build_aux_pairs(events, labels, matched_rows, aux,
                                                   lambda e: P.block_for_date(e["entry_date"]) in ("E2", "E3"), True))
            row[f"aux_{aux}_raw_pooled_mean"] = ar.get("pooled_mean")
            row[f"aux_{aux}_raw_entry_date_cluster_mean"] = ar.get("entry_date_cluster_mean")
            row[f"aux_{aux}_diff_pooled_mean"] = ad.get("pooled_mean")
            row[f"aux_{aux}_diff_entry_date_cluster_mean"] = ad.get("entry_date_cluster_mean")
        block_rows.append(row)
    else:
        block_rows.append(not_run_block_row("VALIDATION", "VALIDATION_E2_E3"))
    return block_stats, block_rows


def _write_common(ctx, out: Path, stage: str, matched_rows, matched_controls,
                  scopes, data_integrity_ok, label_cov, control_cov_by_block,
                  block_stats, block_rows, subgroup_rows, daily_rows,
                  train_decision, summary_extra, train_freeze=None,
                  validation_confirmation=None):
    out.mkdir(parents=True, exist_ok=True)
    # labels file all 174
    label_fields = [
        "entry_date", "code", "block", "event_date", "event_time", "event_clock",
        "break_time", "OR_HIGH", "OR_LOW", "entry_ref", "close_at_event",
        "high_at_event", "mfe_to_event", "low_mfe_to_event", "next_bar_exists",
        "day_offset", "zero_range", "label_status", "label_reason", "current_close",
        "forward_close_return_30m", "forward_high_return_30m",
        "forward_low_return_30m", "forward_close_reclaim_or_low_30m",
        "label_end_time", "source_manifest_sha256",
    ]
    label_rows = []
    ev_by_key = ctx["events_by_key"]
    for lab in ctx["labels"]:
        key = (lab["entry_date"], lab["code"])
        ev = ev_by_key[key]
        row = dict(ev)
        row.update(lab)
        label_rows.append(row)
    write_csv(out / "orf_event_labels.csv", label_fields, label_rows)
    # control members (only processed matched controls)
    control_fields = [
        "event_entry_date", "event_code", "event_date", "event_time",
        "control_entry_date", "control_code", "control_board",
        "same_entry_date", "same_event_date", "same_event_time",
        "pre1000_pop", "mfe_to_t", "low_mfe_to_t",
        "control_label_status", "control_forward_close_return_30m",
        "control_forward_high_return_30m", "control_forward_low_return_30m",
        "control_forward_close_reclaim_or_low_30m",
        "data_status", "source_manifest_sha256", "control_reuse_count",
    ]
    cms = [dict(m) for m in matched_controls]
    reuse = Counter((m["control_entry_date"], m["control_code"]) for m in cms)
    for m in cms:
        m["control_reuse_count"] = reuse[(m["control_entry_date"], m["control_code"])]
    cms.sort(key=lambda m: (str(m.get("event_entry_date")), str(m.get("event_time")),
                            str(m.get("event_code")), str(m.get("control_code"))))
    write_csv(out / "control_members.csv", control_fields, cms)
    # matched event controls all 174 event keys
    matched_fields = [
        "entry_date", "code", "block", "event_date", "event_time", "event_clock",
        "label_status", "label_reason", "processing_status", "matched_status",
        "control_n", "low_mfe_to_event", "pre1000_pop",
        "event_forward_close_return_30m", "control_forward_close_return_30m",
        "orf_minus_control_30m",
        "event_forward_high_return_30m", "control_forward_high_return_30m",
        "orf_minus_control_high_30m",
        "event_forward_low_return_30m", "control_forward_low_return_30m",
        "orf_minus_control_low_30m",
        "event_forward_close_reclaim_or_low_30m",
        "control_forward_close_reclaim_or_low_30m",
        "orf_minus_control_reclaim_or_low_30m",
        "unmatched_reason", "unmatched_reason_counts",
        "unmatched_candidate_reasons", "control_max_reuse_count",
    ]
    matched_out = []
    for e in ctx["events"]:
        key = (e["entry_date"], e["code"])
        if key in matched_rows:
            row = dict(matched_rows[key])
            ctrl_keys = [(m["control_entry_date"], m["control_code"])
                         for m in cms if m["event_entry_date"] == e["entry_date"] and
                         m["event_code"] == e["code"] and m["event_time"] == e["event_time"]]
            row["control_max_reuse_count"] = max(
                (reuse[k] for k in ctrl_keys), default=0) if ctrl_keys else 0
            matched_out.append(row)
        else:
            lab = ctx["label_by_key"][key]
            matched_out.append({
                "entry_date": e["entry_date"], "code": e["code"],
                "block": P.block_for_date(e["entry_date"]),
                "event_date": e["event_date"], "event_time": e["event_time"],
                "event_clock": e["event_clock"], "label_status": lab["label_status"],
                "label_reason": lab["label_reason"],
                "processing_status": "not_run_validation_stage",
                "matched_status": "not_run_validation_stage",
                "control_n": None,
                "low_mfe_to_event": bool(e["low_mfe_to_event"]),
                "pre1000_pop": ctx["event_features"][key]["pre1000_pop"],
                "unmatched_reason": "VALIDATION_STAGE_NOT_RUN",
                "unmatched_reason_counts": {},
                "unmatched_candidate_reasons": {},
                "control_max_reuse_count": None,
            })
    write_csv(out / "matched_event_controls.csv", matched_fields, matched_out)
    # label coverage rows (all scopes)
    coverage_rows = []
    for row in label_cov["scopes"]:
        scope = row["scope"]
        cov = control_cov_by_block.get(scope) if scope in scopes else None
        outrow = dict(row)
        outrow["control_coverage_computed"] = bool(cov is not None)
        outrow["control_coverage_status"] = (
            "COMPUTED" if cov is not None else "NOT_RUN_TRAIN_NO_NOMINATION")
        if cov:
            outrow.update({
                "control_label_complete_events_n": cov["label_complete_events_n"],
                "control_matched_events_n": cov["matched_events_n"],
                "control_matched_coverage": cov["matched_coverage"],
                "control_matched_entry_dates_n": cov["matched_entry_dates_n"],
                "control_coverage_pass": cov["pass"],
            })
        coverage_rows.append(outrow)
    label_cov_fields = [
        "scope", "events_n", "label_complete_n", "label_complete_entry_dates_n",
        "low_mfe_label_complete_n", "low_mfe_label_complete_entry_dates_n",
        "label_insufficient_same_day_n", "label_invalid_bar_n",
        "label_after_simulation_time_n", "control_coverage_computed",
        "control_coverage_status", "control_label_complete_events_n",
        "control_matched_events_n", "control_matched_coverage",
        "control_matched_entry_dates_n", "control_coverage_pass",
    ]
    write_csv(out / "label_coverage.csv", label_cov_fields, coverage_rows)
    # daily statistics
    daily_fields = [
        "block", "entry_date", "computed", "status", "events_n", "label_complete_n",
        "label_insufficient_same_day_n", "label_invalid_bar_n",
        "label_after_simulation_time_n", "raw_n", "raw_day_mean", "matched_n",
        "matched_coverage", "control_diff_day_mean", "low_mfe_raw_n",
        "low_mfe_raw_day_mean", "low_mfe_matched_n",
        "low_mfe_control_diff_day_mean", "control_memberships_total",
        "unique_controls_used", "max_control_reuse_count",
        "max_control_reuse_concentration",
    ]
    write_csv(out / "daily_statistics.csv", daily_fields, daily_rows)
    # block statistics
    block_fields = list(block_rows[0].keys()) if block_rows else []
    write_csv(out / "block_statistics.csv", block_fields, block_rows)
    # subgroup statistics
    sg_fields = [
        "scope", "subgroup", "events_total_n", "computed", "status",
        "raw_events_n", "raw_entry_dates_n", "raw_pooled_mean",
        "raw_entry_date_cluster_mean", "raw_leave_most_favorable_entry_date_mean",
        "diff_events_n", "diff_entry_dates_n", "diff_pooled_mean",
        "diff_entry_date_cluster_mean", "diff_leave_most_favorable_entry_date_mean",
        "missing_label_n", "missing_control_n", "control_memberships_total",
        "unique_controls_used", "max_control_reuse_count",
        "max_control_reuse_concentration",
    ]
    write_csv(out / "subgroup_statistics.csv", sg_fields, subgroup_rows)
    write_csv(out / "feature_label_causality_audit.csv",
              ["field", "group", "inputs", "latest_input_time",
               "event_time_reference", "used_for_selection", "uses_future_price",
               "feature_time_lt_label_time", "notes"], _causality_rows())
    # config / input manifest must be written before hashes; build deterministic
    cfg = _config_payload()
    write_json(out / "config.json", cfg)
    used_codes = sorted(ctx["cache"].meta)
    input_manifest = _input_manifest(ctx, used_codes)
    write_json(out / "input_manifest.json", input_manifest)
    write_json(out / "train_decision.json", train_decision)
    if train_freeze is not None:
        write_json(out / "train_freeze.json", train_freeze)
    if validation_confirmation is not None:
        write_json(out / "validation_confirmation.json", validation_confirmation)
    # experiments.jsonl
    exp_lines = []
    raw = block_stats.get("E1", {}).get("raw", {})
    diff = block_stats.get("E1", {}).get("diff", {})
    low_raw = block_stats.get("E1", {}).get("low_mfe_raw", {})
    low_diff = block_stats.get("E1", {}).get("low_mfe_diff", {})
    exp_lines.append({
        "experiment_id": "TRAIN_PRIMARY_FORWARD_CLOSE_RETURN_30M",
        "stage": "train", "factor": "ORF_RECLAIM_FAILURE",
        "label": P.MAIN_LABEL, "estimator": "entry_date_cluster",
        "events_n": raw.get("events_n"), "entry_dates_n": raw.get("entry_dates_n"),
        "pooled_mean": raw.get("pooled_mean"),
        "entry_date_cluster_mean": raw.get("entry_date_cluster_mean"),
        "cluster_t": raw.get("cluster_t"), "p_negative": raw.get("p_negative"),
        "fdr_m": P.FDR_M, "fdr_q": P.FDR_Q,
        "fdr_pass": (raw.get("fdr_single") or {}).get("pass"),
        "gate_pass": train_decision["gates"].get("raw_entry_date_cluster_mean_lt_0")
        and train_decision["gates"].get("raw_p_negative_le_0_10_fdr_m1_q0_10"),
    })
    exp_lines.append({
        "experiment_id": "TRAIN_CONTROL_DIFF_30M",
        "stage": "train", "factor": "ORF_RECLAIM_FAILURE_vs_same_time_non_ORF",
        "label": "orf_minus_control_30m", "estimator": "entry_date_cluster",
        "events_n": diff.get("events_n"), "entry_dates_n": diff.get("entry_dates_n"),
        "pooled_mean": diff.get("pooled_mean"),
        "entry_date_cluster_mean": diff.get("entry_date_cluster_mean"),
        "p_negative": diff.get("p_negative"),
        "gate_pass": train_decision["gates"].get("diff_entry_date_cluster_mean_lt_0"),
    })
    exp_lines.append({
        "experiment_id": "TRAIN_LOW_MFE_GATE",
        "stage": "train", "factor": "ORF_RECLAIM_FAILURE_low_mfe",
        "label": P.MAIN_LABEL, "subset": "low_mfe_to_event=true",
        "raw_events_n": low_raw.get("events_n"),
        "raw_entry_date_cluster_mean": low_raw.get("entry_date_cluster_mean"),
        "diff_events_n": low_diff.get("events_n"),
        "diff_entry_date_cluster_mean": low_diff.get("entry_date_cluster_mean"),
        "gate_pass": train_decision["gates"].get("low_mfe_raw_cluster_mean_lt_0")
        and train_decision["gates"].get("low_mfe_diff_cluster_mean_lt_0"),
    })
    exp_lines.append({
        "experiment_id": "VALIDATION_CONFIRMATION",
        "stage": "validation",
        "validation_status": (validation_confirmation or {}).get(
            "validation_status", "NOT_RUN_TRAIN_NO_NOMINATION"),
        "executed": bool(validation_confirmation and
                         validation_confirmation.get("validation_executed")),
        "phase_b_authorized": False, "phase_b_executed": False,
    })
    with (out / "experiments.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for rec in exp_lines:
            f.write(json.dumps(_safe(rec), ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False) + "\n")
    # decision.md
    failed = sorted(k for k, v in train_decision["gates"].items() if not v)
    validation_status = (validation_confirmation or {}).get(
        "validation_status", "NOT_RUN_TRAIN_NO_NOMINATION")
    label_complete_n = sum(1 for l in ctx["labels"] if l["label_status"] == "label_complete")
    decision_md = "\n".join([
        "# OSC ORF-1 阶段 A：事件后 30 分钟标签与同期非 ORF 对照裁决",
        "",
        f"- 阶段 A 最终状态：`{summary_extra.get('a_stage_status')}`",
        f"- TRAIN 状态：`{train_decision.get('train_status')}`",
        f"- VALIDATION 状态：`{validation_status}`",
        f"- 主标签：`{P.MAIN_LABEL}`；主估计量：entry_date_cluster",
        f"- 全量事件标签：{len(ctx['events'])} 行；label_complete={label_complete_n}",
        "",
        "## TRAIN 统计与失败闸门",
        "",
        f"- E1 原始主标签：pooled={_md_num(raw.get('pooled_mean'))}，"
        f"entry_date_cluster={_md_num(raw.get('entry_date_cluster_mean'))}，"
        f"p_negative={_md_num(raw.get('p_negative'))}，去最有利日="
        f"{_md_num(raw.get('leave_most_favorable_entry_date_mean'))}",
        f"- E1 对照差：pooled={_md_num(diff.get('pooled_mean'))}，"
        f"entry_date_cluster={_md_num(diff.get('entry_date_cluster_mean'))}，"
        f"p_negative={_md_num(diff.get('p_negative'))}，去最有利日="
        f"{_md_num(diff.get('leave_most_favorable_entry_date_mean'))}",
        f"- E1 low MFE：raw_cluster={_md_num(low_raw.get('entry_date_cluster_mean'))}，"
        f"diff_cluster={_md_num(low_diff.get('entry_date_cluster_mean'))}",
        f"- 未通过闸门：{failed}",
        "",
        "## 边界",
        "",
        "- 最终状态不为提名：未运行 VALIDATION 对照/统计，未运行阶段 B；"
        "未计算退出收益、费用、MDD 或真实持仓配对。",
        "- `labels_computed=true`、`forward_label_statistics_computed=true`（仅 TRAIN）、"
        "`performance_executed=false`、`performance=null`、"
        "`phase_b_authorized=false`、`phase_b_executed=false`、`production_modified=false`。",
        "- 阶段 A 结果只描述事件后短期路径与同期对照；不证明 ORF 卖点能赚钱或可上线。",
        "",
    ])
    (out / "decision.md").write_text(decision_md, encoding="utf-8")

    core_rels = [
        "config.json", "input_manifest.json", "orf_event_labels.csv",
        "control_members.csv", "matched_event_controls.csv",
        "label_coverage.csv", "daily_statistics.csv", "block_statistics.csv",
        "subgroup_statistics.csv", "feature_label_causality_audit.csv",
        "train_decision.json", "validation_confirmation.json",
        "experiments.jsonl", "decision.md",
    ]
    if train_freeze is not None:
        core_rels.append("train_freeze.json")
    core_rels = [r for r in core_rels if (out / r).exists()]
    digest_hasher = hashlib.sha256()
    artifact_hashes = {}
    for rel in core_rels:
        p = out / rel
        sha = sha256_file(p)
        artifact_hashes[rel] = sha
        digest_hasher.update(rel.encode("utf-8"))
        digest_hasher.update(b"\0")
        digest_hasher.update(sha.encode("ascii"))
        digest_hasher.update(b"\n")
    digest_hex = digest_hasher.hexdigest()
    (out / "deterministic_digest.txt").write_text(digest_hex + "\n", encoding="utf-8")
    # data integrity final includes hashes/code
    summary = {
        "schema": SCHEMA,
        "version": VERSION,
        "stage": "phase_a",
        "a_stage_status": summary_extra.get("a_stage_status"),
        "status": summary_extra.get("a_stage_status"),
        "train_status": train_decision.get("train_status"),
        "validation_status": validation_status,
        "labels_computed": True,
        "forward_label_statistics_computed": bool(scopes),
        "validation_statistics_computed": bool("E2" in scopes and "E3" in scopes),
        "validation_controls_computed": bool("E2" in scopes and "E3" in scopes),
        "performance_executed": False,
        "performance": None,
        "phase_b_authorized": False,
        "phase_b_executed": False,
        "production_modified": False,
        "data_integrity": {
            "stage0_digest_expected": P.STAGE0_DIGEST,
            "stage0_digest_actual": ctx["stage0_digest"],
            "stage0_digest_pass": ctx["stage0_digest"] == P.STAGE0_DIGEST,
            "minute_overlay_manifest_sha256_expected": P.OVERLAY_MANIFEST_SHA,
            "minute_overlay_manifest_sha256_actual": ctx["overlay_manifest_sha256"],
            "minute_overlay_manifest_pass": ctx["overlay_manifest_sha256"] == P.OVERLAY_MANIFEST_SHA,
            "qualified_pool_manifest_sha256_expected": P.POOL_MANIFEST_SHA,
            "qualified_pool_manifest_sha256_actual": ctx["pool_manifest_sha256"],
            "qualified_pool_manifest_pass": ctx["pool_manifest_sha256"] == P.POOL_MANIFEST_SHA,
            "events_n": len(ctx["events"]),
            "candidates_n": len(ctx["candidates"]),
            "event_keys_unique": len({(e["entry_date"], e["code"]) for e in ctx["events"]}) == len(ctx["events"]),
            "errors": ctx["data_integrity_errors"],
            "all_pass": not ctx["data_integrity_errors"],
        },
        "label_coverage_gates": label_cov["gates"],
        "label_coverage_all_pass": label_cov["all_pass"],
        "control_coverage": control_cov_by_block,
        "input_files_count": len(input_manifest["inputs"]),
        "code_files": input_manifest["code_files"],
        "train_stats": {
            "raw": {k: v for k, v in (block_stats.get("E1", {}).get("raw", {}) or {}).items()
                    if k != "day_means"},
            "diff": {k: v for k, v in (block_stats.get("E1", {}).get("diff", {}) or {}).items()
                     if k != "day_means"},
            "low_mfe_raw": {k: v for k, v in (block_stats.get("E1", {}).get("low_mfe_raw", {}) or {}).items()
                            if k != "day_means"},
            "low_mfe_diff": {k: v for k, v in (block_stats.get("E1", {}).get("low_mfe_diff", {}) or {}).items()
                             if k != "day_means"},
        },
        "deterministic_digest": digest_hex,
        "artifact_hashes": artifact_hashes,
        "artifacts": sorted(core_rels + ["deterministic_digest.txt", "summary.json"]),
    }
    write_json(out / "summary.json", summary)
    return summary, digest_hex


def run_train(root=None, out_dir=None):
    root = Path(root or _ROOT_DEFAULT).resolve()
    out = Path(out_dir) if out_dir else (root / P.OUT_REL)
    if out.exists():
        raise FileExistsError(f"refusing to overwrite existing phase A output: {out}")
    ctx = prepare_context(root)
    label_cov = label_coverage_summary(ctx["events"], ctx["label_by_key"])
    # only TRAIN controls/stats are computed in train stage
    matched_rows, matched_controls = compute_controls_for_events(ctx, {"E1"})
    control_cov = {"E1": control_coverage_for_block(
        ctx["events"], ctx["label_by_key"], matched_rows, "E1")}
    ctrl_ok = control_cov["E1"]["pass"]
    block_stats, block_rows = compute_all_stats_for_scopes(ctx, matched_rows,
                                                           matched_controls, {"E1"})
    gates = P.evaluate_train_gates(
        block_stats.get("E1", {}).get("raw", {}),
        block_stats.get("E1", {}).get("diff", {}),
        block_stats.get("E1", {}).get("low_mfe_raw", {}),
        block_stats.get("E1", {}).get("low_mfe_diff", {}),
        data_integrity_ok=not ctx["data_integrity_errors"],
        label_coverage_ok=label_cov["all_pass"],
        control_coverage_ok=ctrl_ok,
        determinism_ok=True,
    )
    train_status = gates["train_status"]
    train_decision = {
        "schema": "osc-orf-1-phase-a-train-decision.v1",
        "version": VERSION,
        "stage": "train",
        "block": "E1",
        "train_status": train_status,
        "a_stage_status": train_status,
        "gates": gates["gates"],
        "all_gates_pass": gates["all_pass"],
        "failed_gates": sorted(k for k, v in gates["gates"].items() if not v),
        "data_integrity_errors": ctx["data_integrity_errors"],
        "label_coverage_gates": label_cov["gates"],
        "label_coverage_all_pass": label_cov["all_pass"],
        "control_coverage_E1": control_cov["E1"],
        "control_coverage_scope": "TRAIN_E1_ONLY_VALIDATION_NOT_RUN",
        "stats": block_stats.get("E1", {}),
        "validation_not_run": True,
        "validation_status": "NOT_RUN_TRAIN_NO_NOMINATION",
    }
    validation_confirmation = {
        "schema": "osc-orf-1-phase-a-validation-confirmation.v1",
        "version": VERSION,
        "stage": "validation",
        "validation_status": "NOT_RUN_TRAIN_NO_NOMINATION",
        "validation_executed": False,
        "reason": f"train_status={train_status}",
        "e2": None, "e3": None, "validation_combined": None,
        "phase_b_authorized": False, "phase_b_executed": False,
        "performance_executed": False, "performance": None,
    }
    train_freeze = None
    if train_status == "TRAIN_NOMINATED":
        validation_confirmation["validation_status"] = \
            "NOT_RUN_AWAITING_SEPARATE_VALIDATION_STAGE"
        validation_confirmation["reason"] = "train_nominated_validation_not_automatically_run"
        # write config/input manifest first to compute hashes? use deterministic payload
        cfg = _config_payload()
        # hashes of code/input files computed directly; freeze validated by recomputation
        code_sha = {}
        for rel in CODE_FILES:
            p = root / rel
            code_sha[rel] = sha256_file(p)
        # input manifest hash requires building exact same manifest as _write_common;
        # build temp canonical input manifest using used codes from cache
        input_manifest_preview = _input_manifest(ctx, sorted(ctx["cache"].meta))
        config_hash = hashlib.sha256(
            (json.dumps(_safe(cfg), ensure_ascii=False, sort_keys=True, indent=2,
                        allow_nan=False) + "\n").encode("utf-8")).hexdigest()
        input_hash = hashlib.sha256(
            (json.dumps(_safe(input_manifest_preview), ensure_ascii=False, sort_keys=True,
                        indent=2, allow_nan=False) + "\n").encode("utf-8")).hexdigest()
        event_input_hash = sha256_file(ctx["stage0_dir"] / "orf_events.csv")
        body = {
            "schema": "osc-orf-1-phase-a-train-freeze.v1",
            "version": VERSION,
            "stage": "train",
            "train_status": "TRAIN_NOMINATED",
            "stage0_digest": ctx["stage0_digest"],
            "minute_overlay_manifest_sha256": ctx["overlay_manifest_sha256"],
            "qualified_pool_manifest_sha256": ctx["pool_manifest_sha256"],
            "config_sha256": config_hash,
            "input_manifest_sha256": input_hash,
            "event_input_sha256": event_input_hash,
            "code_sha256": code_sha,
            "train_stats": block_stats.get("E1", {}),
            "train_gates": gates["gates"],
        }
        body["freeze_hash"] = P.freeze_payload_hash(body)
        train_freeze = body
    subgroup_rows = build_subgroup_rows(
        ctx["events"], ctx["label_by_key"], matched_rows, matched_controls,
        ctx["event_features"], ctx["opening_by_key"], ["E1", "E2", "E3"])
    daily_rows = build_daily_rows(ctx["events"], ctx["label_by_key"],
                                  matched_rows, matched_controls, {"E1"})
    summary_extra = {"a_stage_status": train_status}
    summary, digest = _write_common(
        ctx, out, "train", matched_rows, matched_controls, {"E1"},
        not ctx["data_integrity_errors"], label_cov, control_cov,
        block_stats, block_rows, subgroup_rows, daily_rows,
        train_decision, summary_extra, train_freeze=train_freeze,
        validation_confirmation=validation_confirmation)
    return {"out_dir": str(out), "status": train_status, "digest": digest,
            "summary": summary, "train_decision": train_decision}


def run_validation(root=None, out_dir=None, train_freeze_path=None):
    root = Path(root or _ROOT_DEFAULT).resolve()
    out = Path(out_dir) if out_dir else (root / P.OUT_REL)
    if not train_freeze_path or not Path(train_freeze_path).exists():
        raise ValueError("TRAIN_FREEZE_MISSING")
    freeze = load_json(train_freeze_path)
    if freeze.get("train_status") != "TRAIN_NOMINATED":
        raise ValueError("TRAIN_FREEZE_NOT_NOMINATED")
    ctx = prepare_context(root)
    cfg = _config_payload()
    input_manifest = _input_manifest(ctx, sorted(ctx["cache"].meta))
    config_hash = hashlib.sha256(
        (json.dumps(_safe(cfg), ensure_ascii=False, sort_keys=True, indent=2,
                    allow_nan=False) + "\n").encode("utf-8")).hexdigest()
    input_hash = hashlib.sha256(
        (json.dumps(_safe(input_manifest), ensure_ascii=False, sort_keys=True,
                    indent=2, allow_nan=False) + "\n").encode("utf-8")).hexdigest()
    code_sha = {rel: sha256_file(root / rel) for rel in CODE_FILES}
    expected = {
        "stage0_digest": ctx["stage0_digest"],
        "minute_overlay_manifest_sha256": ctx["overlay_manifest_sha256"],
        "qualified_pool_manifest_sha256": ctx["pool_manifest_sha256"],
        "config_sha256": config_hash,
        "input_manifest_sha256": input_hash,
        "event_input_sha256": sha256_file(ctx["stage0_dir"] / "orf_events.csv"),
        "code_sha256": code_sha,
    }
    check = P.validate_train_freeze(freeze, expected)
    if not check["ok"]:
        raise ValueError("TRAIN_FREEZE_MISMATCH:" + ",".join(check["errors"]))
    label_cov = label_coverage_summary(ctx["events"], ctx["label_by_key"])
    matched_rows, matched_controls = compute_controls_for_events(ctx, {"E1", "E2", "E3"})
    control_cov = {b: control_coverage_for_block(ctx["events"], ctx["label_by_key"],
                                                  matched_rows, b)
                   for b in ("E1", "E2", "E3")}
    ctrl_ok = all(v["pass"] for v in control_cov.values())
    block_stats, block_rows = compute_all_stats_for_scopes(
        ctx, matched_rows, matched_controls, {"E1", "E2", "E3", "VALIDATION"})
    vg = P.evaluate_validation_gates(
        block_stats, coverage_ok=(label_cov["all_pass"] and ctrl_ok),
        freeze_ok=True, determinism_ok=True)
    val_status = vg["validation_status"]
    final_status = vg["a_stage_status"]
    train_decision = {
        "schema": "osc-orf-1-phase-a-train-decision.v1",
        "version": VERSION, "stage": "train", "block": "E1",
        "train_status": "TRAIN_NOMINATED",
        "a_stage_status": "TRAIN_NOMINATED",
        "gates": freeze.get("train_gates") or {},
        "all_gates_pass": True,
        "failed_gates": [],
        "control_coverage_E1": control_cov["E1"],
        "stats": block_stats.get("E1", {}),
        "validation_not_run": False,
        "validation_status": val_status,
    }
    validation_confirmation = {
        "schema": "osc-orf-1-phase-a-validation-confirmation.v1",
        "version": VERSION, "stage": "validation",
        "validation_status": val_status,
        "validation_executed": True,
        "validation_combined": block_stats.get("VALIDATION", {}),
        "e2": block_stats.get("E2", {}),
        "e3": block_stats.get("E3", {}),
        "gates": vg["gates"],
        "all_gates_pass": vg["all_pass"],
        "failed_gates": sorted(k for k, v in vg["gates"].items() if not v),
        "control_coverage": control_cov,
        "phase_b_authorized": False, "phase_b_executed": False,
        "performance_executed": False, "performance": None,
    }
    subgroup_rows = build_subgroup_rows(
        ctx["events"], ctx["label_by_key"], matched_rows, matched_controls,
        ctx["event_features"], ctx["opening_by_key"], ["E1", "E2", "E3"])
    daily_rows = build_daily_rows(ctx["events"], ctx["label_by_key"],
                                  matched_rows, matched_controls, {"E1", "E2", "E3"})
    summary, digest = _write_common(
        ctx, out, "validation", matched_rows, matched_controls,
        {"E1", "E2", "E3", "VALIDATION"}, not ctx["data_integrity_errors"],
        label_cov, control_cov, block_stats, block_rows, subgroup_rows,
        daily_rows, train_decision, {"a_stage_status": final_status},
        train_freeze=None, validation_confirmation=validation_confirmation)
    return {"out_dir": str(out), "status": final_status, "digest": digest,
            "summary": summary, "validation_confirmation": validation_confirmation}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", choices=("train", "validation"), required=True)
    ap.add_argument("--root", default=str(_ROOT_DEFAULT))
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--train-freeze", default=None)
    args = ap.parse_args(argv)
    try:
        if args.stage == "train":
            res = run_train(root=args.root, out_dir=args.out_dir)
        else:
            res = run_validation(root=args.root, out_dir=args.out_dir,
                                 train_freeze_path=args.train_freeze)
    except Exception as exc:
        print(json.dumps({"error": f"{type(exc).__name__}:{exc}"}, ensure_ascii=False))
        return 2
    print(json.dumps({
        "out_dir": res["out_dir"], "status": res["status"], "digest": res["digest"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
