# -*- coding: utf-8 -*-
"""比较 OSC 低 MFE 探索修复前后覆盖，并审计修复 overlay 的来源/冲突。只读 + 写研究目录。"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from core import osc_gap_pit1_close as C  # noqa: E402


def _load_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _read_csv(path: Path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _write_csv(path: Path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            out = {}
            for k in fields:
                v = r.get(k)
                if v is None:
                    out[k] = "NA"
                elif isinstance(v, (dict, list, tuple)):
                    out[k] = json.dumps(v, ensure_ascii=False, sort_keys=True)
                elif isinstance(v, bool):
                    out[k] = "true" if v else "false"
                else:
                    out[k] = v
            w.writerow(out)


def _sha256_file(path: Path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except Exception:
        return None


def _cache_conflicts(root: Path, repair_dir: Path, manifest: dict):
    price_conf = volume_conf = overlap_total = 0
    conflict_codes = 0
    volume_ratio_samples = []
    for code, e in (manifest.get("entries") or {}).items():
        if e.get("status") != "ok":
            continue
        suffix = "SH" if str(code).startswith(("5", "6", "9")) else "SZ"
        base_path = root / "t_io" / "cache" / "tushare_mins" / f"{code}.{suffix}_5min.json"
        ov_path = repair_dir / "minutes" / f"{code}.{suffix}_5min.json"
        base = _load_json(base_path)
        ov = _load_json(ov_path)
        bm = {str(r.get("time")): r for r in (base.get("rows") or []) if isinstance(r, dict)}
        om = {str(r.get("time")): r for r in (ov.get("rows") or []) if isinstance(r, dict)}
        pc = vc = 0
        for t in set(bm) & set(om):
            overlap_total += 1
            old, new = bm[t], om[t]
            try:
                if any(abs(float(old[k]) - float(new[k])) > 1e-4
                       for k in ("open", "high", "low", "close")):
                    pc += 1
                ov_old = float(old.get("volume") or 0)
                ov_new = float(new.get("volume") or 0)
                if abs(ov_old - ov_new) > 1e-4:
                    vc += 1
                    if ov_new > 0 and 0.01 < ov_old / ov_new < 1000:
                        volume_ratio_samples.append(ov_old / ov_new)
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
        if pc or vc:
            conflict_codes += 1
        price_conf += pc
        volume_conf += vc
    ratios = sorted(volume_ratio_samples)
    med_ratio = ratios[len(ratios) // 2] if ratios else None
    return {
        "overlap_times_total": overlap_total,
        "codes_with_overlap_difference": conflict_codes,
        "price_conflict_times": price_conf,
        "volume_conflict_times": volume_conf,
        "volume_ratio_median_cache_over_repair": med_ratio,
        "note": "既有缓存与新拉 Tushare 在重叠 bar 存在数值差异（大量为 volume 口径/来源差异）；"
                "修复重跑以 Tushare 统一源 overlay 为权威，生产缓存未改。",
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--before", default="t_io/validation/osc_entry_quality_discovery_20261218")
    ap.add_argument("--after", default="t_io/validation/osc_entry_quality_discovery_20261218_repaired")
    ap.add_argument("--repair", default="t_io/validation/osc_entry_quality_repair_20261218")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    before = root / args.before
    after = root / args.after
    repair = root / args.repair
    manifest = _load_json(repair / "repair_manifest.json")
    cov_before = {r["date"]: r for r in _read_csv(before / "coverage_by_date.csv")}
    cov_after = {r["date"]: r for r in _read_csv(after / "coverage_by_date.csv")}
    sum_before = _load_json(before / "summary.json")
    sum_after = _load_json(after / "summary.json")
    dates = sorted(set(cov_before) | set(cov_after))
    diff_rows = []
    for d in dates:
        b = cov_before.get(d) or {}
        a = cov_after.get(d) or {}
        diff_rows.append({
            "date": d,
            "pit_archive_status_after": a.get("pit_archive_status") or b.get("pit_archive_status"),
            "pit_archive_reasons_after": a.get("pit_archive_reasons") or b.get("pit_archive_reasons"),
            "candidate_n": a.get("candidate_n") if a.get("candidate_n") not in (None, "NA")
            else b.get("candidate_n"),
            "labeled_before": b.get("labeled_n"), "labeled_after": a.get("labeled_n"),
            "label_complete_before": b.get("complete_day"),
            "label_complete_after": a.get("complete_day"),
            "strict_pit_complete_before": b.get("strict_pit_complete_day"),
            "strict_pit_complete_after": a.get("strict_pit_complete_day"),
            "missing_before": b.get("outcome_missing_n"),
            "missing_after": a.get("outcome_missing_n"),
            "strict_pit_exclusion_reason_after": a.get("strict_pit_exclusion_reason"),
        })
    _write_csv(repair / "coverage_diff_by_date.csv", [
        "date", "pit_archive_status_after", "pit_archive_reasons_after", "candidate_n",
        "labeled_before", "labeled_after", "label_complete_before", "label_complete_after",
        "strict_pit_complete_before", "strict_pit_complete_after", "missing_before",
        "missing_after", "strict_pit_exclusion_reason_after"], diff_rows)
    # 因子摘要前后对照（修复前为辅助口径，修复后可能是严格主样本口径）
    fac_before = {r["factor"]: r for r in _read_csv(before / "factor_summary.csv")} \
        if (before / "factor_summary.csv").exists() else {}
    fac_after = {r["factor"]: r for r in _read_csv(after / "factor_summary.csv")} \
        if (after / "factor_summary.csv").exists() else {}
    comp_rows = []
    for factor in sorted(set(fac_before) | set(fac_after)):
        b = fac_before.get(factor) or {}
        a = fac_after.get(factor) or {}
        comp_rows.append({
            "factor": factor,
            "before_status": b.get("status"), "before_scope": b.get("analysis_scope"),
            "before_valid_candidates": b.get("valid_candidates"),
            "before_valid_dates": b.get("valid_dates"),
            "before_low_mfe_good_median": b.get("low_mfe_good_median"),
            "before_pop_good_median": b.get("pop_good_median"),
            "before_promising_blocks": b.get("promising_blocks"),
            "before_excl_max": b.get("excl_max_date_good_low_mfe_median"),
            "after_status": a.get("status"), "after_scope": a.get("analysis_scope"),
            "after_valid_candidates": a.get("valid_candidates"),
            "after_valid_dates": a.get("valid_dates"),
            "after_low_mfe_good_median": a.get("low_mfe_good_median"),
            "after_pop_good_median": a.get("pop_good_median"),
            "after_hit2_good_median": a.get("hit2_good_median"),
            "after_promising_blocks": a.get("promising_blocks"),
            "after_excl_max": a.get("excl_max_date_good_low_mfe_median"),
            "after_formal_screen_candidate": a.get("formal_screen_candidate"),
        })
    _write_csv(repair / "factor_comparison_before_after.csv", [
        "factor", "before_status", "before_scope", "before_valid_candidates",
        "before_valid_dates", "before_low_mfe_good_median", "before_pop_good_median",
        "before_promising_blocks", "before_excl_max", "after_status", "after_scope",
        "after_valid_candidates", "after_valid_dates", "after_low_mfe_good_median",
        "after_pop_good_median", "after_hit2_good_median", "after_promising_blocks",
        "after_excl_max", "after_formal_screen_candidate"], comp_rows)
    conflicts = _cache_conflicts(root, repair, manifest)
    entries = manifest.get("entries") or {}
    failed = sorted(k for k, v in entries.items() if v.get("status") != "ok")
    invalid_manifest = [k for k, v in entries.items()
                        if v.get("status") == "ok" and not v.get("raw_sha256")]
    audit = {
        "schema": "osc-entry-quality-repair-audit.v1",
        "repair_manifest_sha256": _sha256_file(repair / "repair_manifest.json"),
        "repair_source": manifest.get("source"),
        "request_start": manifest.get("request_start"),
        "request_end": manifest.get("request_end"),
        "production_cache_modified": manifest.get("production_cache_modified"),
        "codes_requested": manifest.get("codes_requested"),
        "codes_ok": manifest.get("codes_ok"),
        "codes_failed": manifest.get("codes_failed"),
        "failed_codes": failed,
        "missing_raw_sha256_codes": invalid_manifest,
        "rows_total": manifest.get("rows_total"),
        "days_total": manifest.get("days_total"),
        "added_times_total": manifest.get("added_times_total"),
        "conflict_times_total_manifest": manifest.get("conflict_times_total"),
        "cache_overlap_audit": conflicts,
        "before": {
            "label_complete_days": sum_before.get("label_complete_days"),
            "strict_pit_complete_days": sum_before.get("strict_pit_complete_days"),
            "outcome_labeled_rows": (sum_before.get("coverage_summary") or {}).get("outcome_labeled_rows"),
            "missing_status_counts": (sum_before.get("coverage_summary") or {}).get("missing_status_counts"),
            "status_A": sum_before.get("status_A"),
            "status_B": sum_before.get("status_B"),
            "status_C": sum_before.get("status_C"),
            "status_D": sum_before.get("status_D"),
            "nominations": sum_before.get("nominations"),
        },
        "after": {
            "label_complete_days": sum_after.get("label_complete_days"),
            "strict_pit_complete_days": sum_after.get("strict_pit_complete_days"),
            "strict_pit_complete_day_dates": sum_after.get("strict_pit_complete_day_dates"),
            "outcome_labeled_rows": (sum_after.get("coverage_summary") or {}).get("outcome_labeled_rows"),
            "missing_status_counts": (sum_after.get("coverage_summary") or {}).get("missing_status_counts"),
            "status_A": sum_after.get("status_A"),
            "status_B": sum_after.get("status_B"),
            "status_C": sum_after.get("status_C"),
            "status_D": sum_after.get("status_D"),
            "nominations": sum_after.get("nominations"),
        },
        "strict_complete_days_added": sorted(
            set(sum_after.get("strict_pit_complete_day_dates") or [])
            - set(sum_before.get("strict_pit_complete_day_dates") or [])),
        "strict_complete_days_lost": sorted(
            set(sum_before.get("strict_pit_complete_day_dates") or [])
            - set(sum_after.get("strict_pit_complete_day_dates") or [])),
    }
    (repair / "repair_audit_summary.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(audit, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
