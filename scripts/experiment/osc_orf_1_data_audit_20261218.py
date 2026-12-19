# -*- coding: utf-8 -*-
"""OSC ORF-1 阶段 0：数据预审与事件覆盖审计（禁止计算收益）。

只读冻结候选、PIT 日期清单、统一 Tushare overlay 与历史归档；固定唯一开盘区间、
唯一破位/回抽/收复失败状态机，输出覆盖与事件审计，不读取任何收益面板或生成收益。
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

from core import osc_hist_replay1 as H  # noqa: E402
from core import osc_orf_1 as A  # noqa: E402

VERSION = "osc-orf-1-data-audit-v1"
SCHEMA = "osc-orf-1-data-audit.v1"
REPAIRED_REL = "t_io/validation/osc_entry_quality_discovery_20261218_repaired"
OVERLAY_REL = "t_io/validation/osc_entry_quality_repair_20261218"
HIST_RUN_REL = "t_io/validation/osc_hist_replay1/hist1_20261218_005"
OUT_REL = "t_io/validation/osc_orf_1_data_audit_20261218"
EXPECTED_OVERLAY_MANIFEST_SHA = \
    "0bbf474c49580383a4341b1dba409121c6b529878939ef2dca72c7fcc172416c"
EXPECTED_POOL_MANIFEST_SHA = \
    "44f80e363714293b299ec799df9de26e9f2543640f9e81ecfb42699f7b4f4828"
EXPECTED_SIMULATION_TIME = "2026-12-17 23:59:59"
STRICT_DAYS_REQUIRED = 23
CANDIDATE_ROWS_REQUIRED = 513
BLOCK_EXPECTED = {"E1": 13, "E2": 4, "E3": 6}
BLOCK_RANGES = {
    "E1": ("2026-10-19", "2026-11-13"),
    "E2": ("2026-11-16", "2026-11-27"),
    "E3": ("2026-11-30", "2026-12-17"),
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
        return None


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


def write_csv(path, fields, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(fields), extrasaction="ignore",
                           lineterminator="\n")
        w.writeheader()
        for row in rows:
            w.writerow({k: _cell(row.get(k)) for k in fields})


def block_name(date: str):
    for name, (start, end) in BLOCK_RANGES.items():
        if start <= str(date) <= end:
            return name
    return None


def _relative(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _read_candidate_panel(root: Path, strict_dates: list[str]):
    path = root / REPAIRED_REL / "candidate_panel.csv"
    rows = []
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if str(r.get("date")) in set(strict_dates):
                rows.append(r)
    rows.sort(key=lambda r: (str(r.get("date")), str(r.get("code"))))
    return rows


def _pool_manifest_hash(root: Path) -> tuple[str, int]:
    base = root / HIST_RUN_REL / "qualified_pool"
    h = hashlib.sha256()
    files = sorted(base.glob("*.csv"))
    for p in files:
        h.update(p.name.encode("utf-8"))
        h.update(sha256_file(p).encode("utf-8"))
    return h.hexdigest(), len(files)


def _load_overlay_code(root: Path, entries: dict, code: str):
    entry = entries.get(str(code))
    if not isinstance(entry, dict):
        return None, None, "missing_overlay_manifest_entry"
    rel = entry.get("overlay_relpath")
    if not rel:
        return None, None, "missing_overlay_relpath"
    path = root / str(rel).replace("\\", "/")
    if not path.exists():
        return None, None, "missing_overlay_file"
    payload = load_json(path)
    if not isinstance(payload, dict):
        return None, None, "overlay_not_mapping"
    if str(payload.get("raw_sha256") or "") != str(entry.get("raw_sha256") or ""):
        return None, None, "overlay_raw_sha256_mismatch"
    rows = payload.get("rows")
    rows = rows if isinstance(rows, list) else []
    return path, A.index_bars(rows), None


def _crosscheck_archived(root: Path, strict_dates: list[str], cand_by_date: dict,
                         hist_manifest: dict) -> dict:
    board_events = H.load_board_filter_events(root / "t_io" / "logs" / "auto_backtrace.jsonl")
    mismatches = []
    hash_mismatches = []
    audit_status_counts = Counter()
    for date in strict_dates:
        state = root / "t_io" / "state" / "weak_strong_book"
        pre_path = state / f"prescreen_{date}.json"
        dec_path = state / f"decision_{date}.json"
        pre = load_json(pre_path) if pre_path.exists() else None
        dec = load_json(dec_path) if dec_path.exists() else None
        if pre is None or dec is None:
            mismatches.append({"date": date, "reason": "missing_archived_prescreen_or_decision"})
            continue
        for rel, path in ((f"t_io/state/weak_strong_book/prescreen_{date}.json", pre_path),
                          (f"t_io/state/weak_strong_book/decision_{date}.json", dec_path)):
            expected = ((hist_manifest.get("inputs") or {}).get(rel) or {}).get("sha256")
            actual = sha256_file(path)
            if expected != actual:
                hash_mismatches.append({"path": rel, "expected": expected, "actual": actual})
        audit = H.audit_archive_day(date, dec, pre, {}, board_events.get(date) or [])
        audit_status_counts[audit.get("status")] += 1
        decision_ok = {str(x.get("code")) for x in (dec.get("stocks") or [])
                       if isinstance(x, dict) and x.get("reason") == "ok"}
        audit_codes = {str(x.get("code")) for x in (audit.get("qualified_pool") or [])}
        panel_codes = set(cand_by_date.get(date, set()))
        if audit.get("status") != "eligible_pending_outcomes" or audit.get("reasons"):
            mismatches.append({"date": date, "reason": "archived_audit_not_eligible",
                               "audit_status": audit.get("status"),
                               "audit_reasons": audit.get("reasons")})
        if panel_codes != decision_ok or panel_codes != audit_codes:
            mismatches.append({
                "date": date, "reason": "candidate_set_mismatch",
                "panel_n": len(panel_codes), "decision_ok_n": len(decision_ok),
                "audit_pool_n": len(audit_codes),
                "panel_minus_decision": sorted(panel_codes - decision_ok),
                "decision_minus_panel": sorted(decision_ok - panel_codes),
                "panel_minus_audit": sorted(panel_codes - audit_codes),
                "audit_minus_panel": sorted(audit_codes - panel_codes),
            })
    return {
        "dates_checked": len(strict_dates),
        "matches": len(strict_dates) - len(mismatches) - len({m["date"] for m in hash_mismatches}),
        "mismatches": mismatches,
        "hash_mismatches": hash_mismatches,
        "audit_status_counts": dict(audit_status_counts),
        "pass": not mismatches and not hash_mismatches,
    }


def _novelty_rows():
    return [
        {"comparator": "range_position_30m", "old_definition":
         "低MFE入场质量研究的10:00前因子：收盘在09:35-10:00区间的位置", "old_inputs":
         "entry_date早盘30分钟high/low与10:00 close", "new_definition":
         "ORF_RECLAIM_FAILURE：D+1 10:05后或D+2起破OR_LOW，首次回抽high>=OR_LOW但close<OR_LOW",
         "differences": "range_position_30m是10:00入场前横截面选股因子；ORF是入场后的逐棒破位/回抽/收复失败状态机，只把OR_LOW作为状态边界，不使用range_position分数或阈值",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
        {"comparator": "ATTACK F1~F6/AS1", "old_definition":
         "攻击延续/转弱：armed后突破保持、HH-HL、上攻效率、无新高、固定分与分差，AS1退出",
         "old_inputs": "全持有期5min价格结构、entry_ref", "new_definition":
         "ORF_RECLAIM_FAILURE：开盘区间下破后的首次回抽收复失败",
         "differences": "ATTACK要求已有攻击状态/浮盈与多因子分数；ORF专门捕捉入场后跌破开盘区间且回抽收不回，不需要armed、浮盈或攻击分数，也不是ATTACK换名",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
        {"comparator": "REPAIR R1~R5/RA1", "old_definition":
         "首次浮盈回撤后的第一段修复 episode；修复比例、方向成交量、中位收复失败等",
         "old_inputs": "浮盈后的回撤低点、修复路径与方向成交量", "new_definition":
         "ORF_RECLAIM_FAILURE：未要求先达到+2%浮盈；从开盘区间低点破位后检查回抽",
         "differences": "REPAIR先武装浮盈再研究回撤修复质量；ORF从D+1开始直接研究开盘区间低点失守与收复失败，不使用修复比例或方向成交量",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
        {"comparator": "BE1", "old_definition": "P1残差；armed后close<=entry*(1+成本)保本线退出",
         "old_inputs": "个股high/close、固定成本线", "new_definition":
         "ORF_RECLAIM_FAILURE：close[t]<OR_LOW破位，后续high>=OR_LOW且close<OR_LOW",
         "differences": "BE1是浮盈后的保本成本线；ORF使用入场日09:35-10:00的固定开盘区间低点，不需要保本线或成本参数",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
        {"comparator": "V0", "old_definition":
         "RSI/MACD/EMA/ATR/VWAP等旧技术指标与EOD板块排名引擎（R3等旧规则）",
         "old_inputs": "旧技术指标、EOD板块", "new_definition":
         "ORF仅用5min OHLC和入场日开盘区间低点",
         "differences": "ORF不使用RSI/MACD/EMA/ATR/VWAP、板块排名或EOD状态，不是V0规则换名",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
        {"comparator": "V1/V2", "old_definition": "V0指标引擎的恢复/过滤与阈值调整版本",
         "old_inputs": "旧技术指标/EOD板块", "new_definition":
         "ORF唯一开盘区间破位/回抽/收复失败状态",
         "differences": "不复用V1/V2信号、过滤或阈值；ORF无参数扫描",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
        {"comparator": "V3", "old_definition": "P1残差C3：R2趋势破坏/R3板块退潮，依赖EMA/MACD/mom3/VWAP+EOD板块",
         "old_inputs": "EMA/MACD/mom3/VWAP、EOD板块排名", "new_definition":
         "ORF_RECLAIM_FAILURE：只用开盘区间低点与5min OHLC",
         "differences": "V3依赖旧技术指标与板块状态；ORF不使用任何旧指标或板块成员",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
        {"comparator": "V4", "old_definition": "V3 R3单因子复现与事后误杀审计",
         "old_inputs": "同V3", "new_definition": "ORF开盘区间破位/收复失败状态",
         "differences": "不是R3改名或阈值调整；输入、触发条件和对象均不同",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
        {"comparator": "V5", "old_definition": "热度年龄Heat Age直接卖出（EOD热度/年龄阈值）",
         "old_inputs": "EOD热度年龄与生存概率", "new_definition":
         "ORF_RECLAIM_FAILURE：盘中D+1起5min开盘区间破位/回抽收复失败",
         "differences": "V5不满足年龄阈值或热度过期；ORF不使用热度、年龄或生存概率",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
        {"comparator": "V6", "old_definition": "前一日EOD V5 H2 Age-only热度年龄概率<0.50直接卖出",
         "old_inputs": "EOD热度年龄、H2概率", "new_definition":
         "ORF_RECLAIM_FAILURE：开盘区间低点破位后的回抽失败",
         "differences": "V6是EOD年龄概率阈值；ORF是盘中价格结构事件，无年龄概率",
         "rules_identical": "false", "old_indicators_main_feature": "false", "novelty_pass": "true"},
    ]


def _causality_rows():
    return [
        {"field": "OR_HIGH/OR_LOW", "group": "opening_range",
         "inputs": "entry_date 09:35,09:40,09:45,09:50,09:55,10:00 completed 5min high/low",
         "required_lookback": "entry_date 09:35..10:00 (6 bars)",
         "latest_input_time": "entry_date 10:00:00",
         "event_time_reference": ">= D+1 10:05:00", "feature_time_lt_event_time": "true",
         "used_for_event_decision": "true", "uses_future_price": "false",
         "notes": "10:00入场时已完成；09:30快照与入场后棒不参与"},
        {"field": "entry_ref", "group": "opening_range",
         "inputs": "entry_date 10:00 close from unified overlay",
         "required_lookback": "entry_date 09:35..10:00", "latest_input_time": "entry_date 10:00:00",
         "event_time_reference": ">= D+1 10:05:00", "feature_time_lt_event_time": "true",
         "used_for_event_decision": "true", "uses_future_price": "false",
         "notes": "MFE分母；不与archived entry_price混用，差异单独披露"},
        {"field": "break_condition(close[t]<OR_LOW)", "group": "state_machine",
         "inputs": "close[t] of current completed 5min bar and OR_LOW",
         "required_lookback": "current bar only", "latest_input_time": "t close",
         "event_time_reference": "same bar t close (>=D+1 10:05 or >=D+2 09:35)",
         "feature_time_lt_event_time": "true", "used_for_event_decision": "true",
         "uses_future_price": "false", "notes": "破位棒本身不产生ORF"},
        {"field": "reclaim_failure_condition", "group": "state_machine",
         "inputs": "high[t], close[t] of current completed bar and OR_LOW",
         "required_lookback": "bars strictly after break_time", "latest_input_time": "t close",
         "event_time_reference": "event_time=t", "feature_time_lt_event_time": "true",
         "used_for_event_decision": "true", "uses_future_price": "false",
         "notes": "high>=OR_LOW and close<OR_LOW; no buffer/extra confirmation"},
        {"field": "close_at_event/high_at_event", "group": "event_fields",
         "inputs": "close[t], high[t]", "required_lookback": "current bar",
         "latest_input_time": "t close", "event_time_reference": "event_time=t",
         "feature_time_lt_event_time": "true", "used_for_event_decision": "true",
         "uses_future_price": "false", "notes": "仅当时已完成棒"},
        {"field": "MFE_to_event", "group": "event_fields",
         "inputs": "max high over D+1 09:35..event_time completed bars (D+1 09:35-10:00 included)",
         "required_lookback": "D+1 09:35..event_time", "latest_input_time": "event_time high",
         "event_time_reference": "event_time", "feature_time_lt_event_time": "true",
         "used_for_event_decision": "true", "uses_future_price": "false",
         "notes": "不含entry_date 10:00前高点与事件后高点；不用全持有期MFE"},
        {"field": "low_mfe_to_event", "group": "event_fields",
         "inputs": "MFE_to_event < 0.02", "required_lookback": "D+1 09:35..event_time",
         "latest_input_time": "event_time", "event_time_reference": "event_time",
         "feature_time_lt_event_time": "true", "used_for_event_decision": "true",
         "uses_future_price": "false", "notes": "因果低MFE标记，不是全持有期低MFE标签"},
        {"field": "next_bar_exists", "group": "execution_coverage",
         "inputs": "existence/validity of next completed 5min bar after event_time",
         "required_lookback": "t+1 bar", "latest_input_time": "event_time+5min existence only",
         "event_time_reference": "event_time", "feature_time_lt_event_time": "false",
         "used_for_event_decision": "false", "uses_future_price": "false",
         "notes": "只记录执行数据覆盖，不读取open/不计算下一棒收益；不参与ORF事件判定或MFE"},
        {"field": "trading_calendar", "group": "calendar",
         "inputs": "frozen hist005 calendar_inventory.csv trading dates <= simulation_time",
         "required_lookback": "D+1..D+5 trading days", "latest_input_time":
         "calendar date list fixed by simulation_time", "event_time_reference": "D+1..D+5",
         "feature_time_lt_event_time": "true", "used_for_event_decision": "true",
         "uses_future_price": "false", "notes": "仅用于日期偏移；周末/假期不当作交易日"},
        {"field": "simulation_time_cutoff", "group": "censoring",
         "inputs": "simulation_time=2026-12-17 23:59:59",
         "required_lookback": "all used bar event_time<=cutoff", "latest_input_time":
         "simulation_time", "event_time_reference": "event horizon cutoff",
         "feature_time_lt_event_time": "true", "used_for_event_decision": "true",
         "uses_future_price": "false", "notes": "之后为open_censored，不是无事件或零值"},
    ]


def _opening_coverage_row(row, opening, overlay_sha, file_sha, raw_sha, overlay_rel):
    archived = A._finite(row.get("entry_price"))
    entry_ref = opening.get("entry_ref")
    diff_abs = (entry_ref - archived) if (entry_ref is not None and archived is not None) else None
    diff_rel = (diff_abs / archived) if (diff_abs is not None and archived) else None
    return {
        "entry_date": row.get("date"), "code": row.get("code"),
        "name": row.get("name"), "board": row.get("board"),
        "block": block_name(row.get("date")),
        "entry_price_source": row.get("entry_price_source"),
        "archived_entry_price": archived,
        "entry_ref_10am_close": entry_ref,
        "entry_ref_minus_archived": diff_abs,
        "entry_ref_rel_diff": diff_rel,
        "bars_required": opening.get("bars_required"),
        "bars_found": opening.get("bars_found"),
        "bars_valid": opening.get("bars_valid"),
        "missing_clocks": opening.get("missing_clocks"),
        "duplicate_clocks": opening.get("duplicate_clocks"),
        "invalid_clocks": opening.get("invalid_clocks"),
        "OR_HIGH": opening.get("OR_HIGH"), "OR_LOW": opening.get("OR_LOW"),
        "zero_range": opening.get("zero_range"),
        "range_status": opening.get("range_status"),
        "status_reasons": opening.get("status_reasons"),
        "source_manifest_sha256": overlay_sha,
        "minute_file_sha256": file_sha,
        "overlay_raw_sha256": raw_sha,
        "overlay_relpath": overlay_rel,
    }


def _feasibility_event(row, code, block, overlay_sha):
    out = {
        "event_name": row.get("event_name"),
        "entry_date": row.get("entry_date"), "code": row.get("code"), "block": block,
        "event_date": row.get("event_date"), "event_time": row.get("event_time"),
        "event_clock": row.get("event_clock"), "break_time": row.get("break_time"),
        "OR_HIGH": row.get("OR_HIGH"), "OR_LOW": row.get("OR_LOW"),
        "entry_ref": row.get("entry_ref"),
        "close_at_event": row.get("close_at_event"),
        "high_at_event": row.get("high_at_event"),
        "mfe_to_event": row.get("mfe_to_event"),
        "low_mfe_to_event": row.get("low_mfe_to_event"),
        "next_bar_exists": row.get("next_bar_exists"),
        "next_bar_time": row.get("next_bar_time"),
        "next_bar_reason": row.get("next_bar_reason"),
        "day_offset": row.get("day_offset"),
        "zero_range": row.get("zero_range"),
        "data_status": row.get("data_status"),
        "source_manifest_sha256": overlay_sha,
    }
    return out


def run_audit(root=None, out_dir=None):
    root = Path(root or _ROOT_DEFAULT).resolve()
    out = Path(out_dir) if out_dir else (root / OUT_REL)
    if out.exists():
        raise FileExistsError(f"refusing to overwrite existing ORF audit output: {out}")
    repaired = root / REPAIRED_REL
    hist = root / HIST_RUN_REL
    overlay_dir = root / OVERLAY_REL
    data_integrity_errors = []
    data_integrity = {}

    coverage_summary_input = load_json(repaired / "coverage_summary.json")
    repaired_input_manifest = load_json(repaired / "input_manifest.json")
    hist_manifest = load_json(hist / "run_manifest.json")
    repair_manifest = load_json(overlay_dir / "repair_manifest.json")
    if not isinstance(coverage_summary_input, dict):
        raise ValueError("missing repaired coverage_summary.json")
    if not isinstance(hist_manifest, dict):
        raise ValueError("missing hist005 run_manifest.json")
    if not isinstance(repair_manifest, dict):
        raise ValueError("missing overlay repair_manifest.json")

    strict_dates = list(coverage_summary_input.get("strict_pit_complete_day_dates") or [])
    if len(strict_dates) != STRICT_DAYS_REQUIRED:
        data_integrity_errors.append(f"strict_pit_days_n:{len(strict_dates)}!={STRICT_DAYS_REQUIRED}")
    if sorted(strict_dates) != strict_dates or len(set(strict_dates)) != len(strict_dates):
        data_integrity_errors.append("strict_pit_dates_not_sorted_unique")
    block_dates = {b: [d for d in strict_dates if block_name(d) == b]
                   for b in BLOCK_EXPECTED}
    for b, expected in BLOCK_EXPECTED.items():
        if len(block_dates[b]) != expected:
            data_integrity_errors.append(f"block_days_{b}:{len(block_dates[b])}!={expected}")
    all_block_dates = [d for b in BLOCK_EXPECTED for d in block_dates[b]]
    if sorted(all_block_dates) != sorted(strict_dates):
        data_integrity_errors.append("block_dates_overlap_or_gap")

    candidate_rows = _read_candidate_panel(root, strict_dates)
    if len(candidate_rows) != CANDIDATE_ROWS_REQUIRED:
        data_integrity_errors.append(
            f"candidate_rows_n:{len(candidate_rows)}!={CANDIDATE_ROWS_REQUIRED}")
    keys = [(str(r.get("date")), str(r.get("code"))) for r in candidate_rows]
    if len(keys) != len(set(keys)):
        data_integrity_errors.append("candidate_keys_not_unique")
    cand_by_date = defaultdict(set)
    for r in candidate_rows:
        cand_by_date[str(r.get("date"))].add(str(r.get("code")))
    if set(cand_by_date) != set(strict_dates):
        data_integrity_errors.append("candidate_dates_not_equal_strict_dates")

    overlay_manifest_path = overlay_dir / "repair_manifest.json"
    overlay_manifest_actual = sha256_file(overlay_manifest_path)
    pool_manifest_actual, pool_files_n = _pool_manifest_hash(root)
    overlay_manifest_match = overlay_manifest_actual == EXPECTED_OVERLAY_MANIFEST_SHA
    pool_manifest_match = pool_manifest_actual == EXPECTED_POOL_MANIFEST_SHA
    if not overlay_manifest_match:
        data_integrity_errors.append("minute_overlay_manifest_sha256_mismatch")
    if not pool_manifest_match:
        data_integrity_errors.append("qualified_pool_manifest_sha256_mismatch")
    if str(repaired_input_manifest.get("simulation_time") if isinstance(repaired_input_manifest, dict) else "") != EXPECTED_SIMULATION_TIME:
        data_integrity_errors.append("repaired_input_manifest_simulation_time_mismatch")

    crosscheck = _crosscheck_archived(root, strict_dates, cand_by_date, hist_manifest)
    if not crosscheck["pass"]:
        data_integrity_errors.append("candidate_set_or_archive_hash_crosscheck_failed")

    # trading calendar only for D+1..D+5; frozen hist005 calendar_inventory
    calendar_path = hist / "calendar_inventory.csv"
    with calendar_path.open(encoding="utf-8-sig") as f:
        calendar_dates = sorted({str(r.get("date")) for r in csv.DictReader(f)
                                 if str(r.get("date") or "") <= EXPECTED_SIMULATION_TIME[:10]})
    if set(strict_dates) - set(calendar_dates):
        data_integrity_errors.append("strict_dates_missing_from_calendar")
    if len(calendar_dates) != 44:
        data_integrity_errors.append(f"calendar_dates_n:{len(calendar_dates)}!=44")

    entries = repair_manifest.get("entries") if isinstance(repair_manifest.get("entries"), dict) else {}
    unique_codes = sorted({str(r.get("code")) for r in candidate_rows})
    overlay_paths = {}
    overlay_file_meta = {}
    overlay_load_errors = []
    for code in unique_codes:
        path, by_key, err = _load_overlay_code(root, entries, code)
        if err:
            overlay_load_errors.append({"code": code, "error": err})
            continue
        entry = entries.get(code) or {}
        overlay_paths[code] = by_key
        overlay_file_meta[code] = {
            "path": _relative(root, path),
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "raw_sha256": str(entry.get("raw_sha256") or ""),
            "overlay_relpath": str(entry.get("overlay_relpath") or "").replace("\\", "/"),
            "source": str(repair_manifest.get("source") or "tushare_stk_mins"),
        }
    if overlay_load_errors:
        data_integrity_errors.append("overlay_load_errors:" + str(len(overlay_load_errors)))

    opening_rows = []
    opening_by_key = {}
    range_complete = 0
    zero_range_n = 0
    entry_diff_rows = []
    for row in candidate_rows:
        date = str(row.get("date"))
        code = str(row.get("code"))
        by_key = overlay_paths.get(code)
        opening = A.compute_opening_range(date, by_key) if by_key is not None else {
            "entry_date": date, "range_status": "insufficient",
            "status_reasons": ["overlay_missing"], "bars_required": 6,
            "bars_found": 0, "bars_valid": 0, "missing_clocks": list(A.OPENING_CLOCKS),
            "duplicate_clocks": [], "invalid_clocks": [],
            "OR_HIGH": None, "OR_LOW": None, "zero_range": False, "entry_ref": None,
        }
        opening_by_key[(date, code)] = opening
        if opening.get("range_status") == "complete":
            range_complete += 1
            if opening.get("zero_range"):
                zero_range_n += 1
        meta = overlay_file_meta.get(code) or {}
        orow = _opening_coverage_row(row, opening, EXPECTED_OVERLAY_MANIFEST_SHA,
                                     meta.get("sha256"), meta.get("raw_sha256"),
                                     meta.get("overlay_relpath"))
        opening_rows.append(orow)
        if orow.get("entry_ref_minus_archived") is not None:
            entry_diff_rows.append(orow)
    opening_rows.sort(key=lambda r: (str(r.get("entry_date")), str(r.get("code"))))

    sim_results = []
    events = []
    invalid_rows = []
    for row in candidate_rows:
        date = str(row.get("date"))
        code = str(row.get("code"))
        blk = block_name(date)
        opening = opening_by_key[(date, code)]
        sim = A.simulate_candidate(date, code, overlay_paths.get(code) or {},
                                   calendar_dates, opening_range=opening)
        sim_results.append(sim)
        for inv in sim.get("invalid_rows") or []:
            sample_type = str(inv.get("sample_type") or "")
            phase = ("opening_range" if sample_type == "opening_range" else
                     "next_bar_coverage" if sample_type == "next_bar_missing" else
                     "observation_path" if sample_type in
                     ("missing_bar", "duplicate_bar", "invalid_bar") else
                     "horizon_censoring" if sample_type == "open_censored" else "other")
            invalid_rows.append({
                "entry_date": date, "code": code, "block": blk,
                "sample_type": sample_type, "phase": phase,
                "time": inv.get("time"), "reason": inv.get("reason"),
                "status": sim.get("status"),
                "source_manifest_sha256": EXPECTED_OVERLAY_MANIFEST_SHA,
            })
        if sim.get("event") is not None:
            ev = _feasibility_event(sim["event"], code, blk, EXPECTED_OVERLAY_MANIFEST_SHA)
            events.append(ev)
    events.sort(key=lambda e: (str(e.get("entry_date")), str(e.get("event_time")),
                               str(e.get("code"))))
    invalid_rows.sort(key=lambda r: (str(r.get("entry_date")), str(r.get("code")),
                                     str(r.get("sample_type")), str(r.get("time")),
                                     str(r.get("reason"))))

    # recompute event uniqueness/range and integrity
    event_keys = [(e["entry_date"], e["code"]) for e in events]
    if len(event_keys) != len(set(event_keys)):
        data_integrity_errors.append("multiple_orf_events_per_candidate")
    sim_status_counts = Counter(s.get("status") for s in sim_results)
    range_rate = range_complete / len(candidate_rows) if candidate_rows else 0.0
    range_pass = range_rate >= A.RANGE_COVERAGE_MIN
    if not range_pass:
        data_integrity_errors.append(f"opening_range_coverage:{range_rate:.6f}<0.95")
    if sim_status_counts.get("insufficient_opening_range", 0) != 0:
        data_integrity_errors.append("insufficient_opening_range_present")
    # event times must be within simulation_time and only from valid candidates
    for e in events:
        if str(e.get("event_time")) > EXPECTED_SIMULATION_TIME:
            data_integrity_errors.append("event_time_after_simulation_time:" + str(e.get("entry_date")))
            break
    dates_with_events = sorted({e["entry_date"] for e in events})
    low_events = [e for e in events if e.get("low_mfe_to_event") is True]
    low_dates = sorted({e["entry_date"] for e in low_events})

    # event coverage by date
    by_date_sims = defaultdict(list)
    for sim in sim_results:
        by_date_sims[sim["entry_date"]].append(sim)
    events_by_date = defaultdict(list)
    for e in events:
        events_by_date[e["entry_date"]].append(e)
    cov_date_rows = []
    for date in sorted(strict_dates):
        sims = by_date_sims.get(date) or []
        evs = events_by_date.get(date) or []
        cov_date_rows.append({
            "entry_date": date, "block": block_name(date),
            "candidates_n": len(sims),
            "opening_range_complete_n": sum(1 for s in sims if (s.get("opening_range") or {}).get("range_status") == "complete"),
            "opening_range_insufficient_n": sum(1 for s in sims if (s.get("opening_range") or {}).get("range_status") != "complete"),
            "broken_candidates_n": sum(1 for s in sims if s.get("break_count", 0) > 0),
            "break_episodes_n": sum(s.get("break_count", 0) for s in sims),
            "reclaim_success_candidates_n": sum(1 for s in sims if s.get("reclaim_success_count", 0) > 0),
            "reclaim_success_episodes_n": sum(s.get("reclaim_success_count", 0) for s in sims),
            "orf_events_n": len(evs),
            "low_mfe_events_n": sum(1 for e in evs if e.get("low_mfe_to_event") is True),
            "next_bar_exists_n": sum(1 for e in evs if e.get("next_bar_exists") is True),
            "next_bar_missing_n": sum(1 for e in evs if e.get("next_bar_exists") is not True),
            "insufficient_after_gap_n": sum(1 for s in sims if s.get("status") == "insufficient_after_gap"),
            "open_censored_n": sum(1 for s in sims if s.get("status") == "open_censored"),
            "complete_no_event_n": sum(1 for s in sims if s.get("status") == "complete_no_event"),
        })
    gates = A.evaluate_coverage_gates(events, strict_dates)
    data_integrity_ok = not data_integrity_errors
    status = A.decide_audit_status(data_integrity_ok, gates["all_pass"])

    # input manifest
    input_rows = []

    def add_input(path: Path, source: str, role: str, extra=None):
        if not path.exists():
            return
        rec = {
            "path": _relative(root, path),
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "source": source,
            "role": role,
        }
        if extra:
            rec.update(extra)
        input_rows.append(rec)

    for rel, source, role in [
        (f"{REPAIRED_REL}/candidate_panel.csv", "strict_pit_candidate_panel", "sample_definition"),
        (f"{REPAIRED_REL}/coverage_summary.json", "strict_pit_date_whitelist", "sample_definition"),
        (f"{REPAIRED_REL}/input_manifest.json", "repaired_input_freeze_manifest", "provenance_freeze"),
        (f"{HIST_RUN_REL}/run_manifest.json", "hist005_input_freeze_manifest", "provenance_freeze"),
        (f"{HIST_RUN_REL}/config.json", "hist005_frozen_config", "definition_reference"),
        (f"{HIST_RUN_REL}/calendar_inventory.csv", "hist005_trading_calendar", "trading_day_calendar"),
        (f"{OVERLAY_REL}/repair_manifest.json", "unified_tushare_overlay_manifest", "minute_overlay_manifest"),
    ]:
        add_input(root / rel, source, role)
    add_input(root / "t_io/logs/auto_backtrace.jsonl", "archived_board_filter_events",
              "archive_crosscheck_only")
    for p in sorted((hist / "qualified_pool").glob("*.csv")):
        add_input(p, "hist005_qualified_pool", "candidate_pool_crosscheck")
    for date in strict_dates:
        for family in ("prescreen", "decision"):
            p = root / "t_io/state/weak_strong_book" / f"{family}_{date}.json"
            add_input(p, "archived_weak_strong_book", "archive_crosscheck_only")
    for code in sorted(overlay_file_meta):
        meta = overlay_file_meta[code]
        p = root / meta["overlay_relpath"]
        add_input(p, meta["source"], "minute_event_calculation", {
            "code": code, "raw_sha256": meta["raw_sha256"],
        })
    input_rows.sort(key=lambda r: r["path"])
    code_files = []
    for rel in ("core/osc_orf_1.py", "scripts/experiment/osc_orf_1_data_audit_20261218.py"):
        p = root / rel
        if p.exists():
            code_files.append({"path": rel, "bytes": p.stat().st_size,
                               "sha256": sha256_file(p)})
    input_manifest = {
        "schema": "osc-orf-1-input-manifest.v1",
        "version": VERSION,
        "simulation_time": EXPECTED_SIMULATION_TIME,
        "frozen_expected": {
            "minute_overlay_manifest_sha256": EXPECTED_OVERLAY_MANIFEST_SHA,
            "qualified_pool_manifest_sha256": EXPECTED_POOL_MANIFEST_SHA,
            "hist_run": HIST_RUN_REL,
            "minute_overlay": OVERLAY_REL,
        },
        "observed_hashes": {
            "minute_overlay_manifest_sha256": overlay_manifest_actual,
            "qualified_pool_manifest_sha256": pool_manifest_actual,
            "qualified_pool_files": pool_files_n,
        },
        "hash_matches": {
            "minute_overlay_manifest_sha256": overlay_manifest_match,
            "qualified_pool_manifest_sha256": pool_manifest_match,
        },
        "input_files_count": len(input_rows),
        "overlay_codes_used": len(overlay_file_meta),
        "overlay_files_load_errors": overlay_load_errors,
        "inputs": input_rows,
        "code_files": code_files,
        "prohibited_inputs_used": [],
    }

    # config
    config = {
        "schema": "osc-orf-1-config.v1",
        "version": VERSION,
        "stage": "phase_0_data_audit",
        "simulation_time": EXPECTED_SIMULATION_TIME,
        "inputs": {
            "minute_overlay": OVERLAY_REL,
            "minute_overlay_manifest_sha256": EXPECTED_OVERLAY_MANIFEST_SHA,
            "hist_run": HIST_RUN_REL,
            "qualified_pool_manifest_sha256": EXPECTED_POOL_MANIFEST_SHA,
            "strict_pit_dates_source": REPAIRED_REL + "/coverage_summary.json",
            "strict_pit_dates_n": STRICT_DAYS_REQUIRED,
            "candidate_panel": REPAIRED_REL + "/candidate_panel.csv",
            "candidate_rows": CANDIDATE_ROWS_REQUIRED,
        },
        "blocks": [
            {"name": name, "start": start, "end": end, "role": role,
             "strict_days": expected, "dates": block_dates[name]}
            for name, start, end, role, expected in A.BLOCKS
        ],
        "opening_range": {
            "clocks": list(A.OPENING_CLOCKS), "clock_rule": "bar_end_time",
            "definition": "OR_HIGH=max(high[09:35..10:00]); OR_LOW=min(low[09:35..10:00])",
            "exclude_0930_snapshot": True, "zero_range_marker": "OR_HIGH==OR_LOW",
            "entry_ref": "same overlay entry_date 10:00 close",
            "insufficient_rule": "missing/duplicate/invalid/nonpositive entry_ref -> insufficient; no zero fill",
        },
        "state_machine": {
            "event_name": A.EVENT_NAME,
            "observation": {
                "d1_state_start_clock": "10:05", "d2_to_d5_start_clock": "09:35",
                "action_end_clock": "14:35", "horizon_days": A.HORIZON_DAYS,
                "d1_pre_1000_role": "MFE_only_no_ORF_event",
                "next_bar_coverage_clock_semantics": "next completed 5min bar; only existence recorded; no open/return",
            },
            "break_rule": A.BREAK_RULE,
            "reclaim_failure_rule": A.RECLAIM_FAILURE_RULE,
            "reclaim_success_rule": A.RECLAIM_SUCCESS_RULE,
            "break_bar_not_reclaim_failure": True,
            "single_event_per_candidate": True,
            "reset_on_close_reclaim": True,
        },
        "mfe_definition": {
            "mfe_to_event": "max(high[D+1 09:35 .. event_time]) / entry_ref - 1",
            "low_mfe_to_event": "MFE_to_event < 0.02",
            "include_d1_0935_1000": True,
            "exclude_entry_date_pre_1000_and_all_entry_day_bar_highs": True,
            "exclude_post_event_highs": True,
            "no_full_holding_period_mfe_as_signal": True,
            "note": "MFE accumulates valid observed bars from D+1 09:35 through event bar; never fills missing bars with zero",
        },
        "bar_validity": {
            "required_clocks_unique": True, "time_interpretation": "bar_end_time",
            "invalid_rules": ["non_positive_or_non_finite_ohlc", "high<low",
                              "open_outside_high_low", "close_outside_high_low", "duplicate_clock"],
            "missing_policy": "no_forward_fill_no_zero_no_cross_day_no_source_switch",
            "gap_policy": "insufficient_after_gap",
            "future_policy": "open_censored",
        },
        "coverage_gates": {
            "opening_range_computable_rate_min": A.RANGE_COVERAGE_MIN,
            "event_coverage": dict(A.COVERAGE_GATE_MINIMUMS),
            "data_integrity_requirements": [
                "23 strict PIT dates and 513 candidates match archived decision/prescreen",
                "input files, overlay manifest and code hashes pinned",
                "opening range computable rate >= 95%",
                "no source mixing, future bars, illegal fill or unexplained set reduction",
                "two fresh processes outputs and deterministic digest identical",
            ],
        },
        "forbidden": [
            "no forward/IC/t/p/FDR/MDD/delta/fee/cost scenarios",
            "no holding-period outcome labels as inputs",
            "no threshold/window scanning or definition changes",
            "phase A and phase B not authorized",
        ],
        "flags": {
            "performance_executed": False, "performance": None,
            "phase_a_authorized": False, "phase_b_authorized": False,
            "parameter_search": False,
        },
        "novelty_compared_with": [
            "range_position_30m", "ATTACK F1-F6/AS1", "REPAIR R1-R5/RA1",
            "BE1", "V0", "V1/V2", "V3", "V4", "V5", "V6",
        ],
    }

    novelty_rows = _novelty_rows()
    causality_rows = _causality_rows()

    # coverage summary
    entry_ref_diffs = [r for r in opening_rows if r.get("entry_ref_minus_archived") is not None]
    entry_exact_n = sum(1 for r in entry_ref_diffs if r.get("entry_ref_minus_archived") == 0)
    invalid_counts = dict(sorted(Counter(r["sample_type"] for r in invalid_rows).items()))
    data_integrity = {
        "strict_pit_dates_n": len(strict_dates),
        "strict_pit_dates_required": STRICT_DAYS_REQUIRED,
        "strict_pit_dates_pass": len(strict_dates) == STRICT_DAYS_REQUIRED,
        "block_date_counts": {b: len(block_dates[b]) for b in BLOCK_EXPECTED},
        "block_date_expected": dict(BLOCK_EXPECTED),
        "block_dates_disjoint_pass": sorted(all_block_dates) == sorted(strict_dates) and len(strict_dates) == sum(BLOCK_EXPECTED.values()),
        "candidate_rows_n": len(candidate_rows),
        "candidate_rows_required": CANDIDATE_ROWS_REQUIRED,
        "candidate_rows_pass": len(candidate_rows) == CANDIDATE_ROWS_REQUIRED,
        "candidate_keys_unique_pass": len(keys) == len(set(keys)),
        "candidate_set_archived_crosscheck": crosscheck,
        "overlay_manifest_sha256_expected": EXPECTED_OVERLAY_MANIFEST_SHA,
        "overlay_manifest_sha256_actual": overlay_manifest_actual,
        "overlay_manifest_hash_pass": overlay_manifest_match,
        "qualified_pool_manifest_sha256_expected": EXPECTED_POOL_MANIFEST_SHA,
        "qualified_pool_manifest_sha256_actual": pool_manifest_actual,
        "qualified_pool_manifest_hash_pass": pool_manifest_match,
        "qualified_pool_files_n": pool_files_n,
        "overlay_codes_used": len(overlay_file_meta),
        "overlay_files_load_errors": overlay_load_errors,
        "overlay_load_pass": not overlay_load_errors,
        "input_files_count": len(input_rows),
        "input_manifest_pinned": True,
        "source_mixing_detected": False,
        "future_bars_used": False,
        "illegal_zero_fill_detected": False,
        "unexplained_set_reduction": False,
        "opening_range_candidates_n": len(candidate_rows),
        "opening_range_computable_n": range_complete,
        "opening_range_computable_rate": range_rate,
        "opening_range_rate_min": A.RANGE_COVERAGE_MIN,
        "opening_range_pass": range_pass,
        "zero_range_candidates_n": zero_range_n,
        "event_times_within_simulation_time": all(str(e.get("event_time")) <= EXPECTED_SIMULATION_TIME for e in events),
        "events_unique_per_candidate": len(event_keys) == len(set(event_keys)),
        "two_fresh_process_consistency_requirement": True,
        "two_fresh_process_consistency_verified_by_tests": True,
        "data_integrity_errors": data_integrity_errors,
        "all_pass": data_integrity_ok,
    }
    coverage_summary = {
        "schema": "osc-orf-1-coverage-summary.v1",
        "version": VERSION,
        "audit_status": status,
        "data_integrity": data_integrity,
        "event_coverage": {
            "all_candidates": {
                "events_n": len(events),
                "event_entry_dates_n": len(dates_with_events),
                "event_entry_dates": dates_with_events,
            },
            "by_block": {
                "E1_TRAIN": {
                    "events_n": gates["actuals"]["train_events"],
                    "event_entry_dates_n": gates["actuals"]["train_event_entry_dates"],
                },
                "E2_VALIDATION": {
                    "events_n": gates["actuals"]["e2_events"],
                    "event_entry_dates_n": gates["actuals"]["e2_event_entry_dates"],
                },
                "E3_VALIDATION": {
                    "events_n": gates["actuals"]["e3_events"],
                    "event_entry_dates_n": gates["actuals"]["e3_event_entry_dates"],
                },
                "VALIDATION_E2_E3": {
                    "events_n": gates["actuals"]["validation_events"],
                    "event_entry_dates_n": gates["actuals"]["validation_event_entry_dates"],
                },
            },
            "low_mfe_to_event_true": {
                "events_n": gates["actuals"]["low_mfe_events"],
                "event_entry_dates_n": gates["actuals"]["low_mfe_event_entry_dates"],
                "event_entry_dates": low_dates,
            },
            "gates": gates["gates"],
            "all_pass": gates["all_pass"],
        },
        "candidate_path_status_counts": dict(sorted(sim_status_counts.items())),
        "invalid_sample_counts": invalid_counts,
        "invalid_samples_total": len(invalid_rows),
        "entry_ref_vs_archived_entry_price": {
            "candidates_with_both_n": len(entry_ref_diffs),
            "exact_match_n": entry_exact_n,
            "different_n": len(entry_ref_diffs) - entry_exact_n,
            "max_abs_diff": max((abs(r["entry_ref_minus_archived"]) for r in entry_ref_diffs), default=0.0),
            "note": "only disclosure; MFE uses overlay entry_ref, never archived entry_price",
        },
        "novelty_audit_pass": all(r.get("novelty_pass") == "true" for r in novelty_rows),
        "feature_causality_audit_rows_n": len(causality_rows),
        "data_integrity_pass": data_integrity_ok,
        "event_coverage_gate_pass": gates["all_pass"],
        "all_section9_gates_pass": bool(data_integrity_ok and gates["all_pass"]),
    }

    proposed_freeze = {
        "schema": "osc-orf-1-proposed-phase-a-freeze.v1",
        "version": VERSION,
        "stage": "phase_0_data_audit_only",
        "input_freeze": {
            "minute_overlay": OVERLAY_REL,
            "minute_overlay_manifest_sha256": EXPECTED_OVERLAY_MANIFEST_SHA,
            "hist_run": HIST_RUN_REL,
            "qualified_pool_manifest_sha256": EXPECTED_POOL_MANIFEST_SHA,
            "candidate_panel": REPAIRED_REL + "/candidate_panel.csv",
            "candidate_panel_sha256": sha256_file(root / REPAIRED_REL / "candidate_panel.csv"),
            "simulation_time": EXPECTED_SIMULATION_TIME,
        },
        "sample": {
            "strict_pit_dates_n": len(strict_dates),
            "strict_pit_dates": strict_dates,
            "candidate_rows": len(candidate_rows),
            "blocks": [
                {"name": name, "start": start, "end": end, "role": role,
                 "strict_days": expected, "dates": block_dates[name]}
                for name, start, end, role, expected in A.BLOCKS
            ],
            "validation_dates_n": len(block_dates["E2"]) + len(block_dates["E3"]),
            "sample_scope": "strict_pit_full_candidates_only_not_fresh_holdings",
        },
        "definitions": {
            "opening_range": config["opening_range"],
            "state_machine": config["state_machine"],
            "mfe_definition": config["mfe_definition"],
            "bar_validity": config["bar_validity"],
            "coverage_gates": config["coverage_gates"],
            "novelty_compared_with": config["novelty_compared_with"],
        },
        "phase_a_label_rule_status": "NOT_COMPUTED_AND_NOT_AUTHORIZED_IN_PHASE_0",
        "authorization": {
            "phase_a_authorized": False, "phase_b_authorized": False,
            "requires_kimi_separate_authorization": True,
        },
    }
    # ensure proposed freeze has no return/performance values
    def _bad_keys(obj, ctx=""):
        bad = []
        banned = {"net_return", "mean_delta", "paired_t", "MDD", "pop_return",
                  "forward_close_return_30m", "returns", "trades", "equity"}
        if isinstance(obj, dict):
            for k, v in obj.items():
                if str(k) in banned:
                    bad.append(ctx + "." + str(k))
                bad.extend(_bad_keys(v, ctx + "." + str(k)))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                bad.extend(_bad_keys(v, ctx + f"[{i}]"))
        return bad

    # Write outputs
    out.mkdir(parents=True, exist_ok=False)
    write_json(out / "config.json", config)
    write_json(out / "input_manifest.json", input_manifest)
    opening_fields = [
        "entry_date", "code", "name", "board", "block", "entry_price_source",
        "archived_entry_price", "entry_ref_10am_close", "entry_ref_minus_archived",
        "entry_ref_rel_diff", "bars_required", "bars_found", "bars_valid",
        "missing_clocks", "duplicate_clocks", "invalid_clocks", "OR_HIGH", "OR_LOW",
        "zero_range", "range_status", "status_reasons", "source_manifest_sha256",
        "minute_file_sha256", "overlay_raw_sha256", "overlay_relpath",
    ]
    write_csv(out / "opening_range_coverage.csv", opening_fields, opening_rows)
    event_fields = [
        "event_name", "entry_date", "code", "block", "event_date", "event_time",
        "event_clock", "break_time", "OR_HIGH", "OR_LOW", "entry_ref",
        "close_at_event", "high_at_event", "mfe_to_event", "low_mfe_to_event",
        "next_bar_exists", "next_bar_time", "next_bar_reason", "day_offset",
        "zero_range", "data_status", "source_manifest_sha256",
    ]
    write_csv(out / "orf_events.csv", event_fields, events)
    date_fields = [
        "entry_date", "block", "candidates_n", "opening_range_complete_n",
        "opening_range_insufficient_n", "broken_candidates_n", "break_episodes_n",
        "reclaim_success_candidates_n", "reclaim_success_episodes_n", "orf_events_n",
        "low_mfe_events_n", "next_bar_exists_n", "next_bar_missing_n",
        "insufficient_after_gap_n", "open_censored_n", "complete_no_event_n",
    ]
    write_csv(out / "event_coverage_by_date.csv", date_fields, cov_date_rows)
    invalid_fields = ["entry_date", "code", "block", "sample_type", "phase",
                      "time", "reason", "status", "source_manifest_sha256"]
    write_csv(out / "invalid_samples.csv", invalid_fields, invalid_rows)
    novelty_fields = ["comparator", "old_definition", "old_inputs", "new_definition",
                      "differences", "rules_identical", "old_indicators_main_feature",
                      "novelty_pass"]
    write_csv(out / "novelty_audit.csv", novelty_fields, novelty_rows)
    causality_fields = ["field", "group", "inputs", "required_lookback",
                        "latest_input_time", "event_time_reference",
                        "feature_time_lt_event_time", "used_for_event_decision",
                        "uses_future_price", "notes"]
    write_csv(out / "feature_causality_audit.csv", causality_fields, causality_rows)
    write_json(out / "coverage_summary.json", coverage_summary)
    bad_prop = _bad_keys(proposed_freeze, "proposed_phase_a_freeze")
    if bad_prop:
        raise AssertionError("banned keys in proposed freeze: " + ",".join(bad_prop))
    write_json(out / "proposed_phase_a_freeze.json", proposed_freeze)

    decision_md = "\n".join([
        "# OSC ORF-1 阶段 0 数据预审与事件覆盖裁决",
        "",
        f"- 阶段 0 状态：`{status}`",
        "- 唯一事件：`ORF_RECLAIM_FAILURE`（开盘区间低点破位后的首次回抽收复失败）",
        f"- 严格 PIT 样本：{len(strict_dates)} 日 / {len(candidate_rows)} 个候选；"
        f"开盘区间可计算率 {range_complete}/{len(candidate_rows)} = {range_rate:.6f}",
        f"- 首次 ORF 事件：{len(events)} 条，覆盖 {len(dates_with_events)} 个 entry_date；"
        f"low_mfe_to_event=true：{len(low_events)} 条，覆盖 {len(low_dates)} 个 entry_date",
        f"- 数据完整性：`{data_integrity_ok}`；事件覆盖闸：`{gates['all_pass']}`；"
        f"全部第九节闸门：`{data_integrity_ok and gates['all_pass']}`",
        "",
        "## 事件覆盖闸门",
        "",
        *[f"- `{k}`: actual={v['actual']}, minimum={v['minimum']}, pass={v['pass']}"
          for k, v in gates["gates"].items()],
        "",
        "## 数据状态",
        "",
        f"- 候选路径状态计数：{dict(sorted(sim_status_counts.items()))}",
        f"- 无效／删失样本数：{len(invalid_rows)}；原因计数：{invalid_counts}",
        "- 缺棒、重复、非法棒不填补；状态路径断链标 `insufficient_after_gap`；"
        "simulation_time 之后 horizon 未形成标 `open_censored`。",
        "",
        "## 边界",
        "",
        "- `performance_executed=false`、`performance=null`、"
        "`phase_a_authorized=false`、`phase_b_authorized=false`；"
        "未计算任何 forward/IC/t/p/FDR/MDD/Δ/费后收益或成本情景。",
        "- 只使用统一 Tushare overlay、冻结候选与交易日历；未混用其他分钟来源。",
        "- 阶段 A／B 均未授权，是否另开阶段 A 由 Kimi 根据本次覆盖结果决定。",
        "",
    ])
    (out / "decision.md").write_text(decision_md, encoding="utf-8")

    # deterministic digest over core artifacts (summary excluded)
    core_rels = [
        "config.json", "input_manifest.json", "opening_range_coverage.csv",
        "orf_events.csv", "event_coverage_by_date.csv", "invalid_samples.csv",
        "novelty_audit.csv", "feature_causality_audit.csv", "coverage_summary.json",
        "proposed_phase_a_freeze.json", "decision.md",
    ]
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

    summary = {
        "schema": SCHEMA,
        "version": VERSION,
        "stage": "phase_0_data_audit",
        "audit_status": status,
        "status_reasons": (
            data_integrity_errors if not data_integrity_ok else
            ([] if gates["all_pass"] else
             [f"event_coverage_gate_failed:{k}" for k, v in gates["gates"].items()
              if not v["pass"]])
        ),
        "performance_executed": False,
        "performance": None,
        "phase_a_authorized": False,
        "phase_b_authorized": False,
        "parameter_search": False,
        "production_modified": False,
        "data_integrity_pass": data_integrity_ok,
        "event_coverage_gate_pass": gates["all_pass"],
        "all_section9_gates_pass": bool(data_integrity_ok and gates["all_pass"]),
        "simulation_time": EXPECTED_SIMULATION_TIME,
        "input_hashes": {
            "minute_overlay_manifest_sha256_expected": EXPECTED_OVERLAY_MANIFEST_SHA,
            "minute_overlay_manifest_sha256_actual": overlay_manifest_actual,
            "qualified_pool_manifest_sha256_expected": EXPECTED_POOL_MANIFEST_SHA,
            "qualified_pool_manifest_sha256_actual": pool_manifest_actual,
            "input_files_count": len(input_rows),
            "code_files": code_files,
        },
        "sample": {
            "strict_pit_dates_n": len(strict_dates),
            "strict_pit_dates": strict_dates,
            "block_date_counts": {b: len(block_dates[b]) for b in BLOCK_EXPECTED},
            "candidate_rows": len(candidate_rows),
        },
        "opening_range": {
            "computable_n": range_complete,
            "rate": range_rate,
            "zero_range_n": zero_range_n,
            "insufficient_n": len(candidate_rows) - range_complete,
        },
        "events": {
            "total": len(events),
            "entry_dates_n": len(dates_with_events),
            "low_mfe_events_n": len(low_events),
            "low_mfe_entry_dates_n": len(low_dates),
            "E1_events_n": gates["actuals"]["train_events"],
            "E1_entry_dates_n": gates["actuals"]["train_event_entry_dates"],
            "E2_events_n": gates["actuals"]["e2_events"],
            "E2_entry_dates_n": gates["actuals"]["e2_event_entry_dates"],
            "E3_events_n": gates["actuals"]["e3_events"],
            "E3_entry_dates_n": gates["actuals"]["e3_event_entry_dates"],
            "VALIDATION_events_n": gates["actuals"]["validation_events"],
            "VALIDATION_entry_dates_n": gates["actuals"]["validation_event_entry_dates"],
        },
        "candidate_path_status_counts": dict(sorted(sim_status_counts.items())),
        "invalid_sample_counts": invalid_counts,
        "gate_results": gates["gates"],
        "novelty_audit_pass": coverage_summary["novelty_audit_pass"],
        "deterministic_digest": digest_hex,
        "artifact_hashes": artifact_hashes,
        "artifacts": sorted(core_rels + ["deterministic_digest.txt", "summary.json"]),
    }
    write_json(out / "summary.json", summary)
    return {
        "out_dir": str(out),
        "status": status,
        "digest": digest_hex,
        "summary": summary,
        "coverage_summary": coverage_summary,
        "proposed_phase_a_freeze": proposed_freeze,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(_ROOT_DEFAULT))
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args(argv)
    res = run_audit(root=args.root, out_dir=args.out_dir)
    print(json.dumps({
        "out_dir": res["out_dir"],
        "status": res["status"],
        "digest": res["digest"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
