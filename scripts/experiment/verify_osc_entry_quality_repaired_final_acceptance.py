# -*- coding: utf-8 -*-
"""Kimi 独立验收 OSC 低 MFE 数据修复后冻结复验。

只导入上一轮 Kimi 自己写的独立重算工具，不导入被验 discovery 脚本。
从归档、统一 repair overlay 和复验产物重算覆盖、特征、路径、因子及 B 两臂。
最终返修验收：报告两臂均应为同一 overlay；旧 hist005 仅保留为差异诊断。只写独立最终验收目录。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
from collections import Counter, defaultdict
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "t_io/validation/osc_entry_quality_discovery_20261218_repaired"
REPAIR = ROOT / "t_io/validation/osc_entry_quality_repair_20261218"
HIST = ROOT / "t_io/validation/osc_hist_replay1/hist1_20261218_005"
OUT = ROOT / "t_io/validation/osc_entry_quality_discovery_20261218_repaired_kimi_final_acceptance"
BASE_PATH = ROOT / "scripts/experiment/verify_osc_entry_quality_discovery_acceptance.py"
SPEC = importlib.util.spec_from_file_location("osc_kimi_independent_base", BASE_PATH)
B = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(B)

EXPECTED_REPAIR_HASH = "0bbf474c49580383a4341b1dba409121c6b529878939ef2dca72c7fcc172416c"
EXPECTED_SCRIPT_HASH = "56e9e677abb5c0bddd0621019e4a273b0ed99dccd2b40d0a69453eebb984bd8b"
FACTORS = B.FACTORS
BLOCKS = B.BLOCKS
START = B.START


@lru_cache(maxsize=None)
def overlay_bars_by_date(code: str, date: str):
    suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
    path = REPAIR / "minutes" / f"{code}.{suffix}_5min.json"
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    out = defaultdict(list)
    for row in payload.get("rows") or []:
        if isinstance(row, dict) and str(row.get("time") or "").startswith(date):
            out[str(row.get("time"))].append(row)
    return dict(out)


# 所有上一轮独立函数均动态解析其模块全局 bars_by_date；这里只替换原始数据源。
B.bars_by_date = overlay_bars_by_date


def mean(values):
    return B.mean(values)


def median(values):
    return B.median(values)


def summarize_delta(records, prefix=""):
    deltas = [r["delta"] for r in records]
    all_days = [x for r in records for x in r["day_deltas"]]
    return {
        "paired_days": len(records),
        "original_entries": sum(r["original_entries"] for r in records),
        "confirmed_entries": sum(r["confirmed_entries"] for r in records),
        "skipped_entries": sum(r["skipped_entries"] for r in records),
        "mean_delta_final": mean(deltas),
        "median_delta_final": median(deltas),
        "paired_t": B.paired_t(deltas),
        "worst_day_delta": min(all_days) if all_days else None,
        "excl_max_delta_mean": mean(sorted(deltas)[:-1]),
        "mean_delta_10bp": mean([r["delta_10bp"] for r in records]),
        "mean_delta_20bp": mean([r["delta_20bp"] for r in records]),
        "time_blocks": {
            name: {"days": sum(start <= r["entry_date"] <= end for r in records),
                   "mean_delta": mean([r["delta"] for r in records
                                       if start <= r["entry_date"] <= end])}
            for name, start, end in BLOCKS},
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    checks = []

    def check(name, passed, observed=None, expected=None, severity="critical", note=""):
        checks.append({"check": name, "passed": bool(passed), "severity": severity,
                       "observed": observed, "expected": expected, "note": note})

    cand = B.read_csv(SRC / "candidate_panel.csv")
    outcome = B.read_csv(SRC / "outcome_panel.csv")
    coverage_date = B.read_csv(SRC / "coverage_by_date.csv")
    factor_official = B.read_csv(SRC / "factor_summary.csv")
    pairs = B.read_csv(SRC / "delayed_entry_pairs.csv")
    cohorts = B.read_csv(SRC / "delayed_entry_cohorts.csv")
    hist_trades = B.read_csv(HIST / "trades.csv")
    hist_equity = B.read_csv(HIST / "cohort_daily_equity.csv")
    hist_audit = B.read_csv(HIST / "daily_data_audit.csv")
    summary = json.loads((SRC / "summary.json").read_text(encoding="utf-8"))
    coverage_summary = json.loads((SRC / "coverage_summary.json").read_text(encoding="utf-8"))
    manifest = json.loads((SRC / "input_manifest.json").read_text(encoding="utf-8"))
    repair_manifest = json.loads((REPAIR / "repair_manifest.json").read_text(encoding="utf-8"))
    repair_audit = json.loads((REPAIR / "repair_audit_summary.json").read_text(encoding="utf-8"))
    with (SRC / "experiments.jsonl").open(encoding="utf-8") as handle:
        experiments = [json.loads(line) for line in handle if line.strip()]

    # 冻结清单和候选池。
    pool_frames = []
    pool_hasher = hashlib.sha256()
    pool_files = sorted((HIST / "qualified_pool").glob("*.csv"))
    for path in pool_files:
        pool_hasher.update(path.name.encode("utf-8"))
        pool_hasher.update(B.sha256(path).encode("utf-8"))
        frame = B.read_csv(path)
        frame["date"] = path.stem
        pool_frames.append(frame)
    pool = pd.concat(pool_frames, ignore_index=True)
    for frame in (pool, cand, outcome, pairs):
        frame["code"] = frame["code"].astype(str)
    check("pool_files_44", len(pool_files) == 44, len(pool_files), 44)
    check("pool_manifest_hash", pool_hasher.hexdigest() == manifest["qualified_pool_manifest_sha256"],
          pool_hasher.hexdigest(), manifest["qualified_pool_manifest_sha256"])
    check("frozen_script_hash", B.sha256(ROOT / "scripts/experiment/osc_entry_quality_discovery_20261218.py")
          == manifest["script_sha256"] == EXPECTED_SCRIPT_HASH)
    check("repair_manifest_hash", B.sha256(REPAIR / "repair_manifest.json")
          == summary["input_hashes"]["minute_overlay_manifest_sha256"]
          == repair_audit["repair_manifest_sha256"] == EXPECTED_REPAIR_HASH)
    check("candidate_rows_1173", len(pool) == len(cand) == len(outcome) == 1173,
          [len(pool), len(cand), len(outcome)], [1173, 1173, 1173])
    keys = ["date", "code"]
    check("candidate_key_unique", not cand.duplicated(keys).any() and not outcome.duplicated(keys).any())
    check("pool_panel_one_to_one", set(map(tuple, pool[keys].values)) == set(map(tuple, cand[keys].values)))
    check("code_strings_six_digits", cand["code"].str.fullmatch(r"\d{6}").all())
    check("ledger_14_and_no_hidden_nomination", len(experiments) == summary["experiment_count"] == 14
          and summary["nominations"] == [] and summary["production_change_authorized"] is False)
    required = {"experiment_id", "hypothesis", "feature_or_rule", "window", "threshold",
                "sample_start", "sample_end", "coverage", "result_status", "key_metrics",
                "code_sha256", "input_manifest_sha256", "created_at"}
    check("ledger_schema_unique", len({x["experiment_id"] for x in experiments}) == 14
          and all(required <= set(x) for x in experiments))
    check("frozen_windows_blocks_and_costs", manifest["frozen"]["blocks"] == [list(x) for x in BLOCKS]
          and manifest["frozen"]["temp"] == 40.0 and manifest["frozen"]["top_n"] == 4
          and summary["simulation_time"] == "2026-12-17 23:59:59")
    check("overlay_hash_in_input_manifest", manifest.get("minute_overlay_manifest_sha256") == EXPECTED_REPAIR_HASH,
          manifest.get("minute_overlay_manifest_sha256"), EXPECTED_REPAIR_HASH,
          note="返修后 overlay 哈希必须同时写入 input_manifest.json 与 summary.input_hashes")

    # 修复覆盖由候选池代码驱动，而非按收益挑样；逐文件核对来源、覆盖和实际内容。
    entries = repair_manifest.get("entries") or {}
    pool_codes = sorted(set(pool["code"]))
    check("repair_universe_coverage_driven", set(entries) == set(pool_codes) and len(entries) == 922,
          {"entries": len(entries), "pool_codes": len(pool_codes),
           "missing": sorted(set(pool_codes) - set(entries))[:20]}, {"entries": 922, "pool_codes": 922})
    overlay_files = sorted((REPAIR / "minutes").glob("*_5min.json"))
    overlay_hasher = hashlib.sha256()
    integrity_problems = []
    totals = Counter()
    volume_ratios = []
    conflict_codes = 0
    for code in pool_codes:
        entry = entries.get(code) or {}
        suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
        path = REPAIR / "minutes" / f"{code}.{suffix}_5min.json"
        if not path.exists():
            integrity_problems.append({"code": code, "issue": "overlay_missing"})
            continue
        overlay_hasher.update(path.name.encode("utf-8"))
        overlay_hasher.update(B.sha256(path).encode("utf-8"))
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        rows = payload.get("rows") or []
        times = [str(r.get("time") or "") for r in rows if isinstance(r, dict)]
        days = sorted({t[:10] for t in times})
        expected_meta = {
            "source": "tushare_stk_mins", "request_start": "2026-09-01 09:00:00",
            "request_end": "2026-12-17 19:00:00", "fetched_at": entry.get("fetched_at"),
            "raw_sha256": entry.get("raw_sha256")}
        for field, expected in expected_meta.items():
            if payload.get(field) != expected or entry.get(field) != expected:
                integrity_problems.append({"code": code, "issue": "metadata:" + field})
        if (entry.get("status") != "ok" or len(rows) != int(entry.get("rows") or -1)
                or len(days) != int(entry.get("days") or -1)
                or (times and times[0] != entry.get("first_event_time"))
                or (times and times[-1] != entry.get("last_event_time"))
                or len(times) != len(set(times)) or not days
                or days[-1] > "2026-12-17"
                or any(t < expected_meta["request_start"] or t > expected_meta["request_end"] for t in times)
                or any(not B.valid_bar(r) for r in rows)):
            integrity_problems.append({"code": code, "issue": "rows_or_event_times"})
        totals["rows"] += len(rows)
        totals["days"] += len(days)
        cache_path = ROOT / "t_io/cache/tushare_mins" / f"{code}.{suffix}_5min.json"
        cache = json.loads(cache_path.read_text(encoding="utf-8-sig")) if cache_path.exists() else {}
        old_map = {str(r.get("time")): r for r in (cache.get("rows") or []) if isinstance(r, dict)}
        new_map = {str(r.get("time")): r for r in rows}
        added = replaced = combined_conflicts = price_conf = vol_conf = 0
        for stamp, new in new_map.items():
            old = old_map.get(stamp)
            if old is None:
                added += 1
                continue
            try:
                diffs = {k: abs(float(old[k]) - float(new[k])) for k in ("open", "high", "low", "close", "volume")}
            except (KeyError, TypeError, ValueError, OverflowError):
                replaced += 1
                continue
            if not B.valid_bar(old):
                replaced += 1
            elif any(v > 1e-4 for v in diffs.values()):
                combined_conflicts += 1
            pc = any(diffs[k] > 1e-4 for k in ("open", "high", "low", "close"))
            vc = diffs["volume"] > 1e-4
            price_conf += int(pc)
            vol_conf += int(vc)
            if vc:
                old_vol, new_vol = float(old["volume"]), float(new["volume"])
                if new_vol > 0 and 0.01 < old_vol / new_vol < 1000:
                    volume_ratios.append(old_vol / new_vol)
        if price_conf or vol_conf:
            conflict_codes += 1
        if (added != int(entry.get("added_times") or 0)
                or replaced != int(entry.get("replaced_invalid_times") or 0)
                or combined_conflicts != int(entry.get("conflict_times") or 0)):
            integrity_problems.append({"code": code, "issue": "cache_diff_counts",
                                       "recalc": [added, replaced, combined_conflicts],
                                       "official": [entry.get("added_times"), entry.get("replaced_invalid_times"),
                                                    entry.get("conflict_times")]})
        totals["added"] += added
        totals["replaced"] += replaced
        totals["combined_conflicts"] += combined_conflicts
        totals["overlap"] += len(set(old_map) & set(new_map))
        totals["price_conflicts"] += price_conf
        totals["volume_conflicts"] += vol_conf
    ratios = sorted(volume_ratios)
    ratio_median = ratios[len(ratios) // 2] if ratios else None
    check("repair_922_files_and_provenance", len(overlay_files) == 922 and not integrity_problems,
          {"files": len(overlay_files), "problems": integrity_problems[:20]}, {"files": 922, "problems": []})
    recalc_repair = {"rows_total": totals["rows"], "days_total": totals["days"],
                     "added_times_total": totals["added"],
                     "replaced_invalid_times_total": totals["replaced"],
                     "conflict_times_total": totals["combined_conflicts"]}
    check("repair_totals_independent", all(repair_manifest.get(k) == v for k, v in recalc_repair.items()),
          recalc_repair, {k: repair_manifest.get(k) for k in recalc_repair})
    recalc_overlap = {"overlap_times_total": totals["overlap"],
                      "codes_with_overlap_difference": conflict_codes,
                      "price_conflict_times": totals["price_conflicts"],
                      "volume_conflict_times": totals["volume_conflicts"],
                      "volume_ratio_median_cache_over_repair": ratio_median}
    official_overlap = repair_audit["cache_overlap_audit"]
    check("cache_conflict_audit_independent",
          all(B.close_enough(recalc_overlap[k], official_overlap.get(k), 1e-12) for k in recalc_overlap),
          recalc_overlap, official_overlap)
    check("uniform_overlay_not_production_cache", repair_manifest.get("production_cache_modified") is False
          and all(str((REPAIR / "minutes").resolve()) in str((REPAIR / "minutes" / f"{c}.{'SH' if c.startswith(('5','6','9')) else 'SZ'}_5min.json").resolve())
                  for c in pool_codes[:1]))

    # 覆盖、完整日和严格 PIT 主样本。上游归档状态取 archive_status，避免把旧缓存缺数误当归档 PIT 不合格。
    status_counts = outcome["outcome_status"].value_counts().to_dict()
    check("outcome_status_counts", status_counts == {"closed_data_complete": 1145,
          "insufficient_path_data": 5, "not_run/insufficient_data": 3, "open_censored": 20}, status_counts)
    out_by_date = defaultdict(list)
    for row in outcome.to_dict("records"):
        out_by_date[row["date"]].append(row)
    audit_by_date = {r["date"]: r for r in hist_audit.to_dict("records")}
    label_complete = sorted(d for d, rows in out_by_date.items()
                            if all(r["outcome_status"] == "closed_data_complete" and B.boolean(r["low_mfe"]) is not None
                                   for r in rows))
    strict_complete = []
    for date in label_complete:
        ar = audit_by_date.get(date) or {}
        if (ar.get("archive_status") == "eligible_pending_outcomes"
                and str(ar.get("funnel_reconciled")).lower() == "true"
                and int(float(ar.get("qualified_n") or 0)) == len(out_by_date[date])):
            strict_complete.append(date)
    check("label_complete_24_independent", len(label_complete) == 24
          and label_complete == coverage_summary["label_complete_day_dates"], label_complete)
    check("strict_pit_complete_23_independent", len(strict_complete) == 23
          and strict_complete == coverage_summary["strict_pit_complete_day_dates"]
          and "2026-10-22" not in strict_complete, strict_complete)
    cov_by_date = {r["date"]: r for r in coverage_date.to_dict("records")}
    coverage_mismatch = []
    for date in sorted(out_by_date):
        cr = cov_by_date[date]
        expected_label = date in label_complete
        expected_strict = date in strict_complete
        if (B.boolean(cr["complete_day"]) != expected_label
                or B.boolean(cr["strict_pit_complete_day"]) != expected_strict
                or int(float(cr["candidate_n"])) != len(out_by_date[date])
                or int(float(cr["archive_qualified_n"])) != len(out_by_date[date])):
            coverage_mismatch.append(date)
    check("coverage_by_date_reconciles", not coverage_mismatch, coverage_mismatch, [])
    strict_set = set(strict_complete)
    main_panel = cand[cand["date"].isin(strict_set)].copy()
    check("strict_main_panel_513", len(main_panel) == 513, len(main_panel), 513)

    # 从统一 overlay 原始分钟棒重算全部候选特征。
    feature_records = [{**row, **B.raw_features(row)} for row in cand.to_dict("records")]
    feature_by_group = defaultdict(list)
    for row in feature_records:
        if B.num(row.get("morning_return")) is not None:
            feature_by_group[(row["date"], str(row.get("board") or ""))].append(row)
    for row in feature_records:
        group = feature_by_group.get((row["date"], str(row.get("board") or "")), [])
        returns = [float(x["morning_return"]) for x in group]
        for key in ("rel_to_board", "board_morning_median", "board_morning_breadth"):
            row[key] = None
        if len(group) >= 2 and B.num(row.get("morning_return")) is not None:
            med = median(returns)
            row["rel_to_board"] = float(row["morning_return"]) - med
            row["board_morning_median"] = med
            row["board_morning_breadth"] = sum(v > 0 for v in returns) / len(returns)
    feature_mismatches = []
    for original, recomputed in zip(cand.to_dict("records"), feature_records):
        for factor in FACTORS:
            if factor == "dev20":
                continue
            if not B.close_enough(original.get(factor), recomputed.get(factor), 1e-11):
                feature_mismatches.append({"date": original["date"], "code": original["code"],
                                           "factor": factor, "official": original.get(factor),
                                           "recalc": recomputed.get(factor)})
        if B.text(original.get("entry_open_source")) != B.text(recomputed.get("entry_open_source")):
            feature_mismatches.append({"date": original["date"], "code": original["code"],
                                       "factor": "entry_open_source"})
    check("raw_features_all_match_overlay", not feature_mismatches, feature_mismatches[:20], [])
    feature_coverage = {f: sum(B.num(r.get(f)) is not None for r in feature_records) for f in FACTORS}
    expected_feature_coverage = {"morning_return": 1173, "late_momentum_15m": 1173,
          "range_position_30m": 1172, "upper_shadow_30m": 1172, "vwap_deviation": 1173,
          "dev20": 1173, "volume_confirm": 1173, "rel_to_board": 1142,
          "board_morning_median": 1142, "board_morning_breadth": 1142}
    check("raw_feature_coverage", feature_coverage == expected_feature_coverage,
          feature_coverage, expected_feature_coverage)

    # 独立重放全部已闭合候选的退出、路径、费用和持有期。
    cand_by_key = {(r["date"], r["code"]): r for r in cand.to_dict("records")}
    outcome_by_key = {(r["date"], r["code"]): r for r in outcome.to_dict("records")}
    outcome_mismatches = []
    labeled_n = 0
    for row in outcome.to_dict("records"):
        if row["outcome_status"] != "closed_data_complete":
            if any(B.num(row.get(k)) is not None for k in ("mfe_until_frozen_exit", "mae_until_frozen_exit")):
                outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "invalid_has_path"})
            continue
        labeled_n += 1
        base_row = cand_by_key[(row["date"], row["code"])]
        entry_price = float(base_row["entry_price"])
        expected = B.expected_exit(row["code"], row["date"], entry_price, float(base_row["dev20"]), row["exit_date"])
        if expected.get("status") != "closed":
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "exit_not_replayed",
                                       "recalc": expected})
            continue
        for key in ("exit_date", "exit_reason"):
            if str(row[key]) != str(expected[key]):
                outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": key,
                                           "official": row[key], "recalc": expected[key]})
        if not B.close_enough(row["exit_price"], expected["exit_price"]):
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "exit_price"})
        path = B.path_labels(row["code"], row["date"], "10:00", entry_price, row["exit_date"], row["exit_reason"])
        if path is None:
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "path_missing"})
            continue
        for official_key, recalc_key in (("mfe_until_frozen_exit", "mfe"), ("mae_until_frozen_exit", "mae"),
                                         ("time_to_first_2pct", "time_to_first_2pct")):
            if not B.close_enough(row.get(official_key), path.get(recalc_key), 1e-10):
                outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": official_key})
        for official_key, recalc_key in (("low_mfe", "low_mfe"), ("hit_2pct_before_exit", "hit2")):
            if B.boolean(row.get(official_key)) != path[recalc_key]:
                outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": official_key})
        if B.boolean(row["pop_label"]) != (row["exit_reason"] == "pop_sell") or \
                B.boolean(row["sl5_label"]) != (row["exit_reason"] == "sl5_deep"):
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "exit_labels"})
        values = B.trade_values(entry_price, 100, float(row["exit_price"]))
        if not B.close_enough(row["frozen_net_return"], values["net_return_pct"], 1e-9):
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "frozen_net_return"})
        held = list(B.calendar()).index(row["exit_date"]) - list(B.calendar()).index(row["date"])
        if int(float(row["entry_to_exit_days"])) != held:
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "holding_days"})
    check("outcomes_1145_independent_replay", labeled_n == 1145 and not outcome_mismatches,
          {"labeled": labeled_n, "mismatches": outcome_mismatches[:20]}, {"labeled": 1145, "mismatches": []})

    # 严格主样本上的按日三分位、时间块、去最大日和右尾指标。
    merged = cand.merge(outcome[keys + ["low_mfe", "pop_label", "hit_2pct_before_exit", "sl5_label"]],
                        on=keys, how="left", validate="one_to_one")
    merged = merged[merged["date"].isin(strict_set)].copy()
    feature_map = {(r["date"], r["code"]): r for r in feature_records}
    for factor in FACTORS:
        if factor != "dev20":
            merged[factor] = [feature_map[(r["date"], r["code"])].get(factor)
                              for r in merged.to_dict("records")]
    for col in ("low_mfe", "pop_label", "hit_2pct_before_exit", "sl5_label"):
        merged[col] = merged[col].map(B.boolean)
    factor_daily_rows = []
    factor_recalc_rows = []
    factor_comparisons = []
    for factor in FACTORS:
        daily = []
        for date, group in merged.groupby("date", sort=True):
            valid = group[group["low_mfe"].notna() & group[factor].map(B.num).notna()].copy()
            if len(valid) < 4:
                continue
            valid["factor_value"] = valid[factor].astype(float)
            valid = valid.sort_values(["factor_value", "code"], kind="mergesort")
            k = max(1, int(math.ceil(len(valid) / 3.0)))
            low, high = valid.iloc[:k], valid.iloc[-k:]
            rec = {"date": date, "factor": factor, "n": len(valid)}
            for metric in ("low_mfe", "pop_label", "hit_2pct_before_exit", "sl5_label"):
                rec[f"high_{metric}"] = float(high[metric].mean())
                rec[f"low_{metric}"] = float(low[metric].mean())
                rec[f"spread_{metric}"] = rec[f"high_{metric}"] - rec[f"low_{metric}"]
            rec["good_low_mfe"] = -rec["spread_low_mfe"]
            rec["good_pop"] = rec["spread_pop_label"]
            rec["good_hit2"] = rec["spread_hit_2pct_before_exit"]
            rec["good_sl5"] = -rec["spread_sl5_label"]
            daily.append(rec)
            factor_daily_rows.append(rec)
        good = [r["good_low_mfe"] for r in daily]
        blocks = {}
        for name, start, end in BLOCKS:
            vals = [r for r in daily if start <= r["date"] <= end]
            blocks[name] = {"dates": len(vals),
                            "median_good_low_mfe": median([r["good_low_mfe"] for r in vals]),
                            "median_good_pop": median([r["good_pop"] for r in vals]),
                            "median_spread_low_mfe": median([r["spread_low_mfe"] for r in vals])}
        excluded = median(sorted(good)[:-1]) if len(good) >= 2 else (0.0 if good else None)
        promising_blocks = sum(v["median_good_low_mfe"] is not None and v["median_good_low_mfe"] > 0
                               for v in blocks.values())
        valid_mask = merged["low_mfe"].notna() & merged[factor].map(B.num).notna()
        stable = promising_blocks >= 2 and excluded is not None and excluded > 0
        rec = {"factor": factor, "valid_candidates": int(valid_mask.sum()), "valid_dates": len(daily),
               "coverage_rate": int(valid_mask.sum()) / len(main_panel),
               "low_mfe_good_median": median(good),
               "low_mfe_direction_win_rate": mean([v > 0 for v in good]),
               "low_mfe_spread_median": median([r["spread_low_mfe"] for r in daily]),
               "pop_good_median": median([r["good_pop"] for r in daily]),
               "pop_direction_win_rate": mean([r["good_pop"] > 0 for r in daily]),
               "pop_spread_median": median([r["spread_pop_label"] for r in daily]),
               "hit2_good_median": median([r["good_hit2"] for r in daily]),
               "hit2_direction_win_rate": mean([r["good_hit2"] > 0 for r in daily]),
               "sl5_good_median": median([r["good_sl5"] for r in daily]),
               "sl5_direction_win_rate": mean([r["good_sl5"] > 0 for r in daily]),
               "median_low_mfe_rate_high": median([r["high_low_mfe"] for r in daily]),
               "median_low_mfe_rate_low": median([r["low_low_mfe"] for r in daily]),
               "median_pop_rate_high": median([r["high_pop_label"] for r in daily]),
               "median_pop_rate_low": median([r["low_pop_label"] for r in daily]),
               "median_hit2_rate_high": median([r["high_hit_2pct_before_exit"] for r in daily]),
               "median_hit2_rate_low": median([r["low_hit_2pct_before_exit"] for r in daily]),
               "median_sl5_rate_high": median([r["high_sl5_label"] for r in daily]),
               "median_sl5_rate_low": median([r["low_sl5_label"] for r in daily]),
               "promising_blocks": promising_blocks,
               "excl_max_date_good_low_mfe_median": excluded,
               "direction_stable_exploratory": stable, "block_summary": blocks}
        factor_recalc_rows.append(rec)
        official = factor_official[factor_official["factor"] == factor].iloc[0]
        for metric in [k for k in rec if k not in ("factor", "block_summary")]:
            expected = official.get(metric)
            if metric in ("valid_candidates", "valid_dates", "promising_blocks"):
                match = int(float(expected)) == rec[metric]
            elif metric == "direction_stable_exploratory":
                match = B.boolean(expected) == rec[metric]
            else:
                match = B.close_enough(expected, rec[metric], 1e-11)
            factor_comparisons.append({"factor": factor, "metric": metric,
                                       "recalc": rec[metric], "official": expected, "match": match})
        for block in blocks:
            for metric in ("dates", "median_good_low_mfe", "median_good_pop", "median_spread_low_mfe"):
                expected = summary["factors"][factor]["block_summary"][block][metric]
                match = (int(expected) == blocks[block][metric] if metric == "dates"
                         else B.close_enough(expected, blocks[block][metric], 1e-11))
                factor_comparisons.append({"factor": factor, "metric": f"{block}.{metric}",
                                           "recalc": blocks[block][metric], "official": expected, "match": match})
        expected_formal = bool(stable and rec["pop_good_median"] >= 0 and rec["hit2_good_median"] >= 0)
        factor_comparisons.append({"factor": factor, "metric": "formal_screen_candidate",
                                   "recalc": expected_formal,
                                   "official": B.boolean(official["formal_screen_candidate"]),
                                   "match": expected_formal == B.boolean(official["formal_screen_candidate"])})
        factor_comparisons.append({"factor": factor, "metric": "status",
                                   "recalc": "DISCOVERY_PROMISING" if expected_formal else "DISCOVERY_NEGATIVE",
                                   "official": official["status"],
                                   "match": official["status"] == ("DISCOVERY_PROMISING" if expected_formal else "DISCOVERY_NEGATIVE")})
    check("strict_factor_stats_all_match", all(x["match"] for x in factor_comparisons),
          [x for x in factor_comparisons if not x["match"]][:30], [])
    check("all_10_factors_negative_no_D", len(factor_recalc_rows) == 10
          and all(not x["direction_stable_exploratory"] for x in factor_recalc_rows)
          and all(B.boolean(r["formal_screen_candidate"]) is False for r in factor_official.to_dict("records"))
          and summary["status_D_detail"] == "NOT_STARTED_NO_FORMAL_STABLE_AC_FACTOR"
          and summary["nominations"] == [])
    range_rec = next(x for x in factor_recalc_rows if x["factor"] == "range_position_30m")
    check("range_position_closed_not_stable", range_rec["valid_candidates"] == 512
          and range_rec["valid_dates"] == 17 and range_rec["promising_blocks"] == 0
          and B.close_enough(range_rec["low_mfe_good_median"], 0.0)
          and B.close_enough(range_rec["excl_max_date_good_low_mfe_median"], 0.0),
          {k: range_rec[k] for k in ("valid_candidates", "valid_dates", "low_mfe_good_median",
                                      "low_mfe_direction_win_rate", "promising_blocks",
                                      "excl_max_date_good_low_mfe_median")})
    check("prior_eod_C_remains_blocked", summary["status_C_prior_eod"] == "BLOCKED_DATA"
          and not any(x["feature_or_rule"].startswith("prior_eod") and x["result_status"] != "BLOCKED_DATA"
                      for x in experiments))

    # B：先复现报告的旧 hist 基线 vs overlay 延迟臂，再计算同一 overlay 的基线 vs 延迟臂。
    pair_index = {(r["variant"], r["entry_date"], r["code"]): r for r in pairs.to_dict("records")}
    selection_mismatches = []
    confirmation_mismatches = []
    eligible_dates = [d for d in sorted(set(pairs["entry_date"]))
                      if (audit_by_date.get(d) or {}).get("status") == "eligible"]
    for date in eligible_dates:
        day_pool = pool[pool["date"] == date].copy()
        if day_pool.empty:
            continue
        day_pool["gap_num"] = day_pool["gap"].astype(float)
        selected = day_pool.sort_values(["gap_num", "code"], ascending=[False, True]).head(4)
        for rank, selected_row in enumerate(selected.to_dict("records"), 1):
            for variant in ("10:30", "10:15"):
                pair = pair_index.get((variant, date, selected_row["code"]))
                if pair is None:
                    selection_mismatches.append({"date": date, "code": selected_row["code"], "variant": variant})
                    continue
                if int(float(pair["rank"])) != rank or not B.close_enough(pair["baseline_entry_price"], selected_row["entry_price"]):
                    selection_mismatches.append({"date": date, "code": selected_row["code"], "variant": variant})
                rec = B.confirm(selected_row["code"], date, variant)
                if not rec["data_ok"]:
                    confirmation_mismatches.append({"date": date, "code": selected_row["code"], "variant": variant,
                                                    "issue": "raw_data_insufficient"})
                    continue
                if B.boolean(pair["confirmed"]) != rec["ok"] or B.text(pair.get("confirm_reason")) != rec["reason"] \
                        or not B.close_enough(pair["delayed_entry_price"], rec["entry_price"]):
                    confirmation_mismatches.append({"date": date, "code": selected_row["code"], "variant": variant,
                                                    "official": pair, "recalc": rec})
    check("delayed_baseline_selection_frozen", not selection_mismatches, selection_mismatches[:20], [])
    check("delayed_confirmation_all_match", not confirmation_mismatches, confirmation_mismatches[:3], [])

    reported_recalc = {"10:30": [], "10:15": []}
    uniform_recalc = {"10:30": [], "10:15": []}
    equity_mismatches = []
    cross_source_differences = []
    for variant in ("10:30", "10:15"):
        variant_pairs = pairs[pairs["variant"] == variant]
        paired_dates = sorted(variant_pairs.loc[variant_pairs["in_paired_stats"].str.lower() == "true",
                                                "entry_date"].unique())
        for date in paired_dates:
            day_pairs = variant_pairs[variant_pairs["entry_date"] == date].sort_values("rank")
            # 同一 overlay 基线：归档 10:00 入场价、原选股和数量分配，退出及 EOD 全部用 overlay。
            baseline_input = []
            for pair in day_pairs.to_dict("records"):
                base_row = cand_by_key[(date, pair["code"])]
                baseline_input.append({"code": pair["code"], "date": date, "entry_clock": "10:00",
                                       "entry_price": float(pair["baseline_entry_price"]),
                                       "dev20": float(base_row["dev20"]), "pair": pair})
            baseline_fills = B.allocate(baseline_input)
            for fill in baseline_fills:
                out = outcome_by_key[(date, fill["code"])]
                fill["exit"] = {"exit_date": out["exit_date"], "exit_reason": out["exit_reason"],
                                "exit_price": float(out["exit_price"])}
                fill["values"] = B.trade_values(fill["entry_price"], fill["qty"], float(out["exit_price"]))
            uniform_base_equity = START + sum((x["values"]["net_pnl"] for x in baseline_fills), Decimal(0))
            uniform_base_return = float(uniform_base_equity / START - 1)
            uniform_base_turnover = sum((x["values"]["buy_notional"] + x["values"]["sell_notional"]
                                         for x in baseline_fills), Decimal(0))
            uniform_base_daily = B.independent_daily_equity(date, baseline_fills)

            confirmed = []
            for pair in day_pairs.to_dict("records"):
                if B.boolean(pair["confirmed"]):
                    confirmed.append({"code": pair["code"], "date": date, "entry_clock": variant,
                                      "entry_price": float(pair["delayed_entry_price"]),
                                      "dev20": float(cand_by_key[(date, pair["code"])]["dev20"]), "pair": pair})
            fills = B.allocate(confirmed)
            if len(fills) != int(day_pairs["confirmed"].str.lower().eq("true").sum()):
                equity_mismatches.append({"date": date, "variant": variant, "issue": "allocation_fill_count"})
            for fill in fills:
                pair = fill["pair"]
                if int(float(pair["delayed_qty"])) != fill["qty"]:
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "qty"})
                exit_result = B.expected_exit(fill["code"], date, fill["entry_price"], fill["dev20"])
                if exit_result.get("status") != "closed":
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "delayed_exit_open"})
                    continue
                fill["exit"] = exit_result
                fill["values"] = B.trade_values(fill["entry_price"], fill["qty"], exit_result["exit_price"])
                for key in ("delayed_exit_date", "delayed_exit_reason"):
                    if str(pair[key]) != str(exit_result[key.replace("delayed_", "")]):
                        equity_mismatches.append({"date": date, "code": fill["code"], "issue": key})
                if not B.close_enough(pair["delayed_net_return_pct"], fill["values"]["net_return_pct"], 1e-9):
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "delayed_net_return"})
                path = B.path_labels(fill["code"], date, variant, fill["entry_price"],
                                     exit_result["exit_date"], exit_result["exit_reason"])
                if path is None or B.boolean(pair["delayed_low_mfe"]) != path["low_mfe"] \
                        or not B.close_enough(pair["delayed_mfe"], path["mfe"], 1e-10):
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "delayed_path"})
                if B.boolean(pair["delayed_pop"]) != (exit_result["exit_reason"] == "pop_sell") \
                        or B.boolean(pair["delayed_sl5"]) != (exit_result["exit_reason"] == "sl5_deep"):
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "delayed_exit_labels"})
            fills = [x for x in fills if "values" in x]
            delayed_equity = START + sum((x["values"]["net_pnl"] for x in fills), Decimal(0))
            delayed_return = float(delayed_equity / START - 1)
            delayed_turnover = sum((x["values"]["buy_notional"] + x["values"]["sell_notional"]
                                    for x in fills), Decimal(0))
            delayed_daily = B.independent_daily_equity(date, fills)

            # 报告基线：hist005 旧缓存结果，仅用于证明报告算术可复现。
            base_day = hist_trades[(hist_trades["entry_date"] == date)
                                   & (hist_trades["arm"] == "gap_descending")]
            base_closed = base_day[base_day["round_trip_status"] == "closed_data_complete"]
            reported_base_pnl = Decimal(0)
            reported_base_turnover = Decimal(0)
            for trade in base_closed.to_dict("records"):
                values = B.trade_values(float(trade["entry_price"]), int(float(trade["qty"])), float(trade["exit_price"]))
                reported_base_pnl += values["net_pnl"]
                reported_base_turnover += values["buy_notional"] + values["sell_notional"]
            reported_base_equity = START + reported_base_pnl
            reported_base_return = float(reported_base_equity / START - 1)
            official_cohort = cohorts[(cohorts["entry_date"] == date) & (cohorts["variant"] == variant)].iloc[0]
            if not B.close_enough(official_cohort["baseline_return"], uniform_base_return, 1e-11) \
                    or not B.close_enough(official_cohort["delayed_return"], delayed_return, 1e-11):
                equity_mismatches.append({"date": date, "variant": variant, "issue": "reported_cohort_final_equity"})
            if not B.close_enough(official_cohort["baseline_return"], uniform_base_return, 1e-10):
                cross_source_differences.append({"entry_date": date, "variant": variant,
                                                 "official_reported_baseline": official_cohort["baseline_return"],
                                                 "uniform_overlay_baseline": uniform_base_return})

            reported_delta = delayed_return - reported_base_return
            reported_rec = {"entry_date": date, "variant": variant,
                            "original_entries": len(day_pairs),
                            "confirmed_entries": len(fills), "skipped_entries": len(day_pairs) - len(fills),
                            "delta": reported_delta,
                            "delta_10bp": float((delayed_equity - delayed_turnover * Decimal("0.001")) / START - 1)
                                - float((reported_base_equity - reported_base_turnover * Decimal("0.001")) / START - 1),
                            "delta_20bp": float((delayed_equity - delayed_turnover * Decimal("0.002")) / START - 1)
                                - float((reported_base_equity - reported_base_turnover * Decimal("0.002")) / START - 1),
                            "day_deltas": []}
            base_eq_rows = hist_equity[(hist_equity["entry_date"] == date)
                                       & (hist_equity["arm"] == "gap_descending")]
            reported_base_daily = {r["date"]: float(r["total_equity"]) for r in base_eq_rows.to_dict("records")
                                   if B.num(r.get("total_equity")) is not None}
            for target, base_daily in ((reported_rec, reported_base_daily),):
                dates = sorted(set(base_daily) | set(delayed_daily))
                last_base = last_delayed = None
                for day in dates:
                    if day in base_daily:
                        last_base = base_daily[day]
                    if day in delayed_daily:
                        last_delayed = delayed_daily[day]
                    if last_base is not None and last_delayed is not None:
                        target["day_deltas"].append(last_delayed / float(START) - last_base / float(START))
            reported_recalc[variant].append(reported_rec)

            uniform_delta = delayed_return - uniform_base_return
            uniform_rec = {"entry_date": date, "variant": variant,
                           "original_entries": len(day_pairs), "confirmed_entries": len(fills),
                           "skipped_entries": len(day_pairs) - len(fills),
                           "baseline_return": uniform_base_return, "delayed_return": delayed_return,
                           "delta": uniform_delta,
                           "delta_10bp": float((delayed_equity - delayed_turnover * Decimal("0.001") - uniform_base_equity
                                                + uniform_base_turnover * Decimal("0.001")) / START),
                           "delta_20bp": float((delayed_equity - delayed_turnover * Decimal("0.002") - uniform_base_equity
                                                + uniform_base_turnover * Decimal("0.002")) / START),
                           "day_deltas": []}
            dates = sorted(set(uniform_base_daily) | set(delayed_daily))
            last_base = last_delayed = None
            for day in dates:
                if day in uniform_base_daily:
                    last_base = uniform_base_daily[day]
                if day in delayed_daily:
                    last_delayed = delayed_daily[day]
                if last_base is not None and last_delayed is not None:
                    uniform_rec["day_deltas"].append(last_delayed / float(START) - last_base / float(START))
            uniform_recalc[variant].append(uniform_rec)
    check("delayed_trade_and_equity_reconciliation", not equity_mismatches, equity_mismatches[:20], [])

    reported_summaries = {v: summarize_delta(reported_recalc[v]) for v in ("10:30", "10:15")}
    uniform_summaries = {v: summarize_delta(uniform_recalc[v]) for v in ("10:30", "10:15")}
    for variant in ("10:30", "10:15"):
        variant_pairs = pairs[pairs["variant"] == variant]
        official = summary["delayed_summary"][variant]
        rec = uniform_summaries[variant]
        metrics = ("paired_days", "original_entries", "confirmed_entries", "skipped_entries",
                   "mean_delta_final", "median_delta_final", "paired_t", "worst_day_delta",
                   "excl_max_delta_mean", "mean_delta_10bp", "mean_delta_20bp")
        for metric in metrics:
            observed = rec[metric]
            expected = official[metric]
            match = int(expected) == observed if metric in ("paired_days", "original_entries",
                    "confirmed_entries", "skipped_entries") else B.close_enough(expected, observed, 1e-10)
            check(f"reported_uniform_{variant}_{metric}", match, observed, expected)
        for block in BLOCKS:
            for metric in ("days", "mean_delta"):
                observed = rec["time_blocks"][block[0]][metric]
                expected = official["time_blocks"][block[0]][metric]
                match = int(expected) == observed if metric == "days" else B.close_enough(expected, observed, 1e-10)
                check(f"reported_uniform_{variant}_{block[0]}_{metric}", match, observed, expected)
        confirmed_pairs = pairs[(pairs["variant"] == variant)
                                & (pairs["in_paired_stats"].str.lower() == "true")
                                & (pairs["confirmed"].str.lower() == "true")]
        trade_weighted = mean([float(x) for x in confirmed_pairs["price_change_pct"]])
        day_equal = mean([mean([float(r["price_change_pct"]) for r in day_pairs.to_dict("records")
                                if B.boolean(r["confirmed"])])
                          for day_pairs in [variant_pairs[variant_pairs["entry_date"] == d]
                                            for d in sorted(set(variant_pairs["entry_date"]))]])
        check(f"delayed_{variant}_price_change_weights",
              B.close_enough(official["confirm_count_weighted_avg_price_change_pct"], trade_weighted)
              and B.close_enough(official["day_equal_weight_avg_price_change_pct"], day_equal),
              [trade_weighted, day_equal],
              [official["confirm_count_weighted_avg_price_change_pct"], official["day_equal_weight_avg_price_change_pct"]])
        # 同源诊断数量与右尾。
        check(f"delayed_{variant}_label_counts",
              int(official["baseline_low_mfe"]) == 11 and int(official["baseline_pop"]) == 24
              and int(official["baseline_sl5"]) == 11 and int(official["confirmed_entries"]) == 14
              and int(official["skipped_baseline_pop"]) == 15,
              {k: official[k] for k in ("baseline_low_mfe", "baseline_pop", "baseline_sl5",
                                         "confirmed_entries", "skipped_baseline_pop")})
    check("b_report_cohort_uses_uniform_source", not cross_source_differences
          and all(summary["delayed_summary"][v].get("baseline_mode") == "uniform_overlay"
                  and summary["delayed_summary"][v].get("both_arms_same_source") is True
                  for v in ("10:30", "10:15")),
          {"different_cohorts": len(cross_source_differences), "examples": cross_source_differences[:10],
           "modes": {v: summary["delayed_summary"][v].get("baseline_mode") for v in ("10:30", "10:15")}},
          "0 different cohorts; both arms must use the same overlay",
          note="最终返修验收：官方 cohort 基线必须与独立统一 overlay 基线逐日一致")

    # 输出证据。
    pd.DataFrame(factor_daily_rows).to_csv(OUT / "factor_daily_recalc.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame([{k: v for k, v in row.items() if k != "block_summary"} for row in factor_recalc_rows]) \
        .to_csv(OUT / "factor_recalc.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(factor_comparisons).to_csv(OUT / "factor_comparisons.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(reported_recalc["10:30"] + reported_recalc["10:15"]).to_csv(
        OUT / "reported_cross_source_cohort_recalc.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(uniform_recalc["10:30"] + uniform_recalc["10:15"]).to_csv(
        OUT / "uniform_overlay_cohort_recalc.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(cross_source_differences).to_csv(OUT / "cross_source_differences.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(checks).to_csv(OUT / "checks.csv", index=False, encoding="utf-8-sig")
    B.write_json(OUT / "repair_integrity_audit.json", {
        "files": len(overlay_files), "aggregate_overlay_sha256": overlay_hasher.hexdigest(),
        "totals": recalc_repair, "overlap": recalc_overlap,
        "integrity_problem_count": len(integrity_problems),
        "integrity_problem_examples": integrity_problems[:50]})
    B.write_json(OUT / "raw_feature_audit.json", {"coverage": feature_coverage,
                                                  "mismatch_count": len(feature_mismatches),
                                                  "mismatch_examples": feature_mismatches[:50]})
    B.write_json(OUT / "outcome_audit.json", {"labeled": labeled_n,
                                              "mismatch_count": len(outcome_mismatches),
                                              "mismatch_examples": outcome_mismatches[:50]})
    B.write_json(OUT / "delayed_reported_cross_source_recalc.json", reported_summaries)
    B.write_json(OUT / "delayed_uniform_overlay_recalc.json", uniform_summaries)
    B.write_json(OUT / "cross_source_differences.json", cross_source_differences)
    critical_failures = [x for x in checks if x["severity"] == "critical" and not x["passed"]]
    acceptance = {
        "independent_recalculation_pass": not critical_failures,
        "critical_failure_count": len(critical_failures),
        "critical_failures": critical_failures,
        "label_complete_days": len(label_complete),
        "strict_pit_eligible_complete_days": len(strict_complete),
        "strict_main_candidates": len(main_panel),
        "proposed_disposition": "ACCEPT_REPAIRED_RESEARCH_DISPOSITION" if not critical_failures else "RETURN_FOR_FIX",
        "formal_challenger_authorized": False,
        "production_change_authorized": False,
        "b_uniform_overlay_results": uniform_summaries,
        "notes": ["A/C 的统一 overlay 因子与路径独立复算通过不代表正式晋级。",
                  "B 官方两臂须与独立统一 overlay 重算逐日一致；旧 hist005 结果仅作差异诊断。",
                  "修复后的历史复验不是独立前向，不是生产或实盘放行。"],
    }
    B.write_json(OUT / "acceptance_summary.json", acceptance)
    print(json.dumps(B.json_safe({"out": str(OUT), "checks": len(checks),
                                  "critical_failures": len(critical_failures),
                                  "strict_pit_complete_days": len(strict_complete),
                                  "strict_main_candidates": len(main_panel),
                                  "reported_cross_source": reported_summaries,
                                  "uniform_overlay": uniform_summaries,
                                  "disposition": acceptance["proposed_disposition"]}),
                     ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if critical_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
