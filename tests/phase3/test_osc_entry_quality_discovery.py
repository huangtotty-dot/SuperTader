# -*- coding: utf-8 -*-
"""OSC 后 GAP 阶段探索（2026-12-18）测试：PIT 特征、路径标签、覆盖与产物边界。"""
from __future__ import annotations

import csv
import importlib.util
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "experiment" / "osc_entry_quality_discovery_20261218.py"
OUT = ROOT / "t_io" / "validation" / "osc_entry_quality_discovery_20261218"


def _load_mod():
    spec = importlib.util.spec_from_file_location("osc_entry_quality_discovery_test_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load_mod()


class _FakeAccess:
    def __init__(self, data):
        self.data = data
        self.sim_time = None

    def load_minute(self, code, date=None):
        rows = list(self.data.get((code, date), []))
        return {"rows": rows, "exists": bool(rows)}


def _bar(date, clock, o, h, l, c, v=1000.0):
    return {"time": f"{date} {clock}:00", "open": o, "high": h, "low": l,
            "close": c, "volume": v}


class TestModuleConstants(unittest.TestCase):
    def test_module_imports_and_contains_frozen_constants(self):
        self.assertEqual(M.TEMP, 40.0)
        self.assertEqual(M.TOP_N, 4)
        self.assertEqual(M.STARTING_CASH, 400000.0)
        self.assertAlmostEqual(M.FEE_BUY, float(M.H._w50().FEE_BUY), places=12)
        self.assertAlmostEqual(M.FEE_SELL, float(M.H._w50().FEE_SELL), places=12)


class TestValidatedBars(unittest.TestCase):
    def test_duplicate_or_missing_bar_is_invalid_not_zero(self):
        rows = [_bar("2026-10-19", "09:35", 10, 11, 9, 10.5)]
        rows.append(_bar("2026-10-19", "09:35", 10, 11, 9, 10.6))
        bars, problems = M._validated_bars(rows, "2026-10-19", ("09:35",))
        self.assertIsNone(bars)
        self.assertTrue(any(p.startswith("duplicate_bars:") for p in problems))

    def test_missing_and_bad_volume_are_invalid(self):
        rows = [_bar("2026-10-19", "09:35", 10, 11, 9, 10.5, v=0)]
        bars, problems = M._validated_bars(
            rows, "2026-10-19", ("09:35", "09:40"))
        self.assertIsNone(bars)
        self.assertTrue(any("volume_not_positive" in p for p in problems))
        self.assertTrue(any("missing:09:40" in p for p in problems))


class TestBaseFeatures(unittest.TestCase):
    def test_morning_and_vwap_features_use_only_10_00_bars(self):
        date = "2026-10-19"
        prior_dates = ["2026-10-14", "2026-10-15", "2026-10-16", "2026-10-17", "2026-10-18"]
        data = {}
        for pd in prior_dates:
            data[("000001", pd)] = [
                _bar(pd, c, 10, 10.1, 9.9, 10.0, v=100.0) for c in M.ENTRY_CLOCKS
            ]
        rows = []
        prices = {"09:35": 10.0, "09:40": 10.1, "09:45": 10.2,
                  "09:50": 10.3, "09:55": 10.4, "10:00": 10.5}
        for idx, c in enumerate(M.ENTRY_CLOCKS):
            p = prices[c]
            rows.append(_bar(date, c, p - 0.05, p + 0.05, p - 0.1, p,
                             v=100.0))
        rows.insert(0, _bar(date, "09:30", 10.0, 10.1, 9.9, 10.0))
        data[("000001", date)] = rows
        feat = M.compute_base_features(
            {"date": date, "code": "000001", "dev20": -0.1},
            _FakeAccess(data), [d for d in prior_dates + [date]])
        self.assertIsNotNone(feat["morning_return"])
        self.assertAlmostEqual(feat["morning_return"], 10.5 / 10.0 - 1.0)
        self.assertAlmostEqual(feat["late_momentum_15m"], 10.5 / 10.2 - 1.0)
        self.assertAlmostEqual(feat["range_position_30m"], (10.5 - 9.9) / (10.55 - 9.9))
        self.assertAlmostEqual(feat["volume_confirm"], 1.0)
        self.assertIsNotNone(feat["vwap_deviation"])
        self.assertGreater(feat["vwap_deviation"], 0.0)
        self.assertEqual(feat["entry_open_source"], "0930_open")

    def test_missing_bars_leave_features_none_not_zero(self):
        feat = M.compute_base_features(
            {"date": "2026-10-19", "code": "000001", "dev20": 0.0},
            _FakeAccess({}), ["2026-10-19"])
        for key in ("morning_return", "late_momentum_15m", "range_position_30m",
                    "upper_shadow_30m", "vwap_deviation", "volume_confirm"):
            self.assertIsNone(feat[key])
        self.assertTrue(feat["feature_reasons"])


class TestMinuteOverlay(unittest.TestCase):
    def test_overlay_is_authoritative_when_present_and_cache_untouched(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache_dir = root / "t_io" / "cache" / "tushare_mins"
            cache_dir.mkdir(parents=True)
            ov_dir = root / "overlay"
            ov_dir.mkdir()
            base_rows = [_bar("2026-10-19", "09:35", 10, 11, 9, 10.5, v=100)]
            ov_rows = [_bar("2026-10-19", "09:35", 10, 11, 9, 10.6, v=200),
                       _bar("2026-10-19", "15:00", 10, 11, 9, 10.7, v=300)]
            (cache_dir / "000001.SZ_5min.json").write_text(
                json.dumps({"rows": base_rows}), encoding="utf-8")
            (ov_dir / "000001.SZ_5min.json").write_text(
                json.dumps({"rows": ov_rows}), encoding="utf-8")
            got = M._load_minute_payload(root, "000001", ov_dir)
            self.assertTrue(got.get("repair_overlay_used"))
            self.assertTrue(got.get("repair_overlay_authoritative"))
            self.assertEqual(len(got["rows"]), 2)
            self.assertAlmostEqual(got["rows"][0]["close"], 10.6)
            # 无 overlay 时仍读原缓存
            got2 = M._load_minute_payload(root, "000001", None)
            self.assertEqual(len(got2["rows"]), 1)
            self.assertAlmostEqual(got2["rows"][0]["close"], 10.5)


class TestPathLabels(unittest.TestCase):
    def _full_rows(self, date, clocks, price=10.0):
        return [_bar(date, c, price, price * 1.01, price * 0.99, price)
                for c in clocks]

    def test_low_mfe_and_missing_path_rules(self):
        entry_date = "2026-10-19"
        exit_date = "2026-10-20"
        data = {
            ("000001", entry_date): self._full_rows(entry_date, M.AFTER_ENTRY_CLOCKS, 10.0),
        }
        # D+1 高点到 10.10 以下 +2%，且 10:05 前未触发 pop
        exit_rows = [_bar(exit_date, c, 10.0, 10.05, 9.9, 10.0) for c in M.C.E1_CLOCKS]
        data[("000001", exit_date)] = exit_rows
        acc = _FakeAccess(data)
        acc.trading_days = lambda: [entry_date, exit_date]
        labels = M.compute_path_labels(acc, "000001", entry_date, 10.0, exit_date,
                                       "pop_sell", "10:00")
        self.assertEqual(labels["path_status"], "complete")
        self.assertTrue(labels["low_mfe"])
        self.assertFalse(labels["hit_2pct_before_exit"])
        self.assertAlmostEqual(labels["mfe_until_frozen_exit"], 0.01)
        # 缺 exit 日一根必要棒：invalid / None，不能补 0
        data2 = dict(data)
        data2[("000001", exit_date)] = exit_rows[:-1]
        acc2 = _FakeAccess(data2)
        acc2.trading_days = lambda: [entry_date, exit_date]
        labels2 = M.compute_path_labels(acc2, "000001", entry_date, 10.0, exit_date,
                                        "pop_sell", "10:00")
        self.assertNotEqual(labels2["path_status"], "complete")
        self.assertIsNone(labels2["low_mfe"])
        self.assertIsNone(labels2["mfe_until_frozen_exit"])

    def test_hit_2pct_and_time_to_first(self):
        entry_date = "2026-10-19"
        exit_date = "2026-10-20"
        data = {
            ("000001", entry_date): self._full_rows(entry_date, M.AFTER_ENTRY_CLOCKS, 10.0),
        }
        exit_rows = []
        for c in M.C.E1_CLOCKS:
            rows = _bar(exit_date, c, 10.0, 10.25 if c == "09:45" else 10.05, 9.9, 10.0)
            exit_rows.append(rows)
        data[("000001", exit_date)] = exit_rows
        acc = _FakeAccess(data)
        acc.trading_days = lambda: [entry_date, exit_date]
        labels = M.compute_path_labels(acc, "000001", entry_date, 10.0, exit_date,
                                       "pop_sell", "10:00")
        self.assertEqual(labels["path_status"], "complete")
        self.assertFalse(labels["low_mfe"])
        self.assertTrue(labels["hit_2pct_before_exit"])
        self.assertAlmostEqual(labels["time_to_first_2pct"], 23 * 60 + 45)


class TestDelayedConfirmation(unittest.TestCase):
    def _payload(self, variant, entry_close=10.2, last_one_price=False):
        date = "2026-10-19"
        clocks = M.CONFIRM_1030_CLOCKS if variant == "10:30" else M.CONFIRM_1015_CLOCKS
        rows = []
        for c in ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00"):
            rows.append(_bar(date, c, 10.0, 10.05, 9.95, 10.0))
        for c in clocks:
            is_last = c == clocks[-1]
            px = entry_close if is_last else 10.1
            if is_last and last_one_price:
                rows.append(_bar(date, c, px, px, px, px))
            else:
                rows.append(_bar(date, c, px - 0.05, px + 0.05, px - 0.1, px))
        return {"rows": rows}

    def test_confirmed_when_close_above_1000_and_vwap(self):
        payload = self._payload("10:30", entry_close=10.3)
        res = M._confirm_delayed({"code": "000001", "entry_price": 10.0},
                                 ROOT, payload, {}, "2026-10-19", "10:30")
        self.assertTrue(res["data_ok"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["entry_clock"], "10:30")

    def test_below_1000_is_no_trade(self):
        payload = self._payload("10:30", entry_close=9.9)
        res = M._confirm_delayed({"code": "000001", "entry_price": 10.0},
                                 ROOT, payload, {}, "2026-10-19", "10:30")
        self.assertTrue(res["data_ok"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "close_below_1000")

    def test_one_price_is_unexecutable_and_missing_bar_is_data_insufficient(self):
        payload = self._payload("10:30", entry_close=10.3, last_one_price=True)
        res = M._confirm_delayed({"code": "000001", "entry_price": 10.0},
                                 ROOT, payload, {}, "2026-10-19", "10:30")
        self.assertTrue(res["data_ok"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "one_price_bar_unexecutable")
        bad = {"rows": payload["rows"][:-1]}
        res2 = M._confirm_delayed({"code": "000001", "entry_price": 10.0},
                                  ROOT, bad, {}, "2026-10-19", "10:30")
        self.assertFalse(res2["data_ok"])


class TestFactorStats(unittest.TestCase):
    def test_daily_cluster_direction_and_block_consistency(self):
        # 3 个块 × 2 日；高因子组低 MFE 更少，pop 更多 -> 方向为正
        rows = []
        dates = ["2026-10-20", "2026-10-21", "2026-11-17", "2026-11-18",
                 "2026-12-01", "2026-12-02"]
        for date in dates:
            for i, f in enumerate([0.0, 0.1, 0.9, 1.0]):
                rows.append({
                    "date": date, "code": f"{i:06d}", "factor": f,
                    "low_mfe": f < 0.5,
                    "pop_label": f >= 0.5,
                    "hit_2pct_before_exit": f >= 0.5,
                    "sl5_label": f < 0.5,
                })
        stats = M.compute_factor_stats("factor", "A", rows, rows)
        self.assertEqual(stats["valid_dates"], 6)
        self.assertGreater(stats["low_mfe_good_median"], 0)
        self.assertGreater(stats["pop_good_median"], 0)
        self.assertGreaterEqual(stats["promising_blocks"], 2)
        self.assertTrue(stats["direction_stable_exploratory"])
        self.assertGreater(stats["excl_max_date_good_low_mfe_median"], 0)


class TestArtifacts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OUT.exists():
            raise unittest.SkipTest("discovery output not generated yet")
        cls.summary = json.loads((OUT / "summary.json").read_text(encoding="utf-8"))
        cls.cov = json.loads((OUT / "coverage_summary.json").read_text(encoding="utf-8"))
        def read_csv(name):
            with (OUT / name).open(encoding="utf-8-sig", newline="") as f:
                return list(csv.DictReader(f))
        cls.cand = read_csv("candidate_panel.csv")
        cls.out = read_csv("outcome_panel.csv")
        with (OUT / "experiments.jsonl").open(encoding="utf-8") as f:
            cls.exp = [json.loads(line) for line in f if line.strip()]
        cls.pairs = read_csv("delayed_entry_pairs.csv")
        cls.fac = read_csv("factor_summary.csv")
        cls.cov_date = read_csv("coverage_by_date.csv")

    def test_required_artifacts_exist(self):
        for name in ("candidate_panel.csv", "outcome_panel.csv", "coverage_by_date.csv",
                     "coverage_summary.json", "factor_registry.csv", "experiments.jsonl",
                     "factor_summary.csv", "delayed_entry_pairs.csv", "summary.json"):
            self.assertTrue((OUT / name).exists(), name)

    def test_all_reason_ok_candidates_and_outcome_schema(self):
        self.assertEqual(len(self.cand), len(self.out))
        self.assertGreater(len(self.cand), 1000)
        for r in self.out:
            if r["outcome_status"] == "closed_data_complete":
                mfe = float(r["mfe_until_frozen_exit"])
                mae = float(r["mae_until_frozen_exit"])
                self.assertGreaterEqual(mfe, 0.0)
                self.assertLessEqual(mae, 0.0)
                self.assertEqual(r["low_mfe"].lower(), "true" if mfe < 0.02 else "false")
                self.assertEqual(r["hit_2pct_before_exit"].lower(),
                                 "true" if mfe >= 0.02 else "false")
            else:
                # 缺数不能伪装成零收益/零 MFE
                self.assertEqual(r["mfe_until_frozen_exit"], "NA")
                self.assertEqual(r["low_mfe"], "NA")

    def test_coverage_denominator_and_lt20_no_effect_claim(self):
        self.assertEqual(int(self.cov["candidate_rows"]), len(self.cand))
        complete_days = sum(1 for r in self.cov_date if r["complete_day"].lower() == "true")
        strict_days = sum(1 for r in self.cov_date if r["strict_pit_complete_day"].lower() == "true")
        self.assertEqual(complete_days, int(self.cov["complete_days"]))
        self.assertEqual(strict_days, int(self.cov["strict_pit_complete_days"]))
        self.assertLessEqual(strict_days, complete_days)
        self.assertIn("2026-10-22", self.cov["strict_pit_excluded_label_complete_dates"][0]["date"])
        if strict_days < 20:
            self.assertEqual(self.summary["status_A"], "BLOCKED_DATA")
            self.assertEqual(self.summary["status_C"], "BLOCKED_DATA")
            self.assertEqual(self.summary["nominations"], [])
            self.assertEqual(self.summary["production_change_authorized"], False)
        for r in self.fac:
            if strict_days < 20:
                self.assertEqual(r["status"], "BLOCKED_DATA")

    def test_experiments_ledger_fields_and_allowed_statuses(self):
        allowed = {"DISCOVERY_PROMISING", "DISCOVERY_NEGATIVE",
                   "BLOCKED_DATA", "FAIL_IMPLEMENTATION"}
        self.assertGreaterEqual(len(self.exp), 10)
        for e in self.exp:
            for k in ("experiment_id", "hypothesis", "feature_or_rule", "window",
                      "threshold", "sample_start", "sample_end", "coverage",
                      "result_status", "key_metrics", "code_sha256",
                      "input_manifest_sha256", "created_at"):
                self.assertIn(k, e)
            self.assertIn(e["result_status"], allowed)

    def test_prior_eod_sector_blocked_not_fabricated(self):
        self.assertEqual(self.summary["status_C_prior_eod"], "BLOCKED_DATA")
        self.assertNotIn("prior_eod_sector_rank", [r["factor"] for r in self.fac])
        self.assertIn("prior_eod_sector", self.summary["not_started_or_blocked"])

    def test_delayed_pairs_same_selection_no_reorder_and_cash_preserved(self):
        # 10:30/10:15 两个臂都只能出现；确认名单必须来自原 10:00 入选名
        variants = {r["variant"] for r in self.pairs}
        self.assertTrue({"10:30", "10:15"}.issubset(variants))
        for r in self.pairs:
            self.assertEqual(r["baseline_selected"].lower(), "true")
            if r["confirmed"].lower() == "false":
                self.assertEqual(r["status"], "skipped_no_trade")
                self.assertEqual(r["delayed_qty"], "NA")
            else:
                self.assertEqual(r["status"], "confirmed")
        # 对照 hist005 desc 臂的 10:00 入选名单（不重排）
        with (ROOT / "t_io/validation/osc_hist_replay1/hist1_20261218_005/trades.csv").open(
                encoding="utf-8-sig", newline="") as f:
            trades = list(csv.DictReader(f))
        by_date = {}
        for t in trades:
            if t["arm"] == "gap_descending":
                by_date.setdefault(t["entry_date"], []).append((t["code"], t["rank"]))
        for r in self.pairs:
            if r["variant"] == "10:30":
                self.assertIn((r["code"], str(r["rank"])), by_date.get(r["entry_date"], []))

    def test_delayed_price_change_reports_both_weighting_conventions(self):
        for variant in ("10:30", "10:15"):
            rows = [r for r in self.pairs
                    if r["variant"] == variant and r["in_paired_stats"].lower() == "true"
                    and r["confirmed"].lower() == "true"
                    and r["price_change_pct"] != "NA"]
            weighted = sum(float(r["price_change_pct"]) for r in rows) / len(rows)
            by_date = {}
            for r in rows:
                by_date.setdefault(r["entry_date"], []).append(float(r["price_change_pct"]))
            day_equal = sum(sum(v) / len(v) for v in by_date.values()) / len(by_date)
            s = self.summary["delayed_summary"][variant]
            self.assertAlmostEqual(
                s["confirm_count_weighted_avg_price_change_pct"], weighted, places=4)
            self.assertAlmostEqual(
                s["day_equal_weight_avg_price_change_pct"], day_equal, places=4)
            self.assertAlmostEqual(s["mean_avg_price_change_pct"], day_equal, places=4)
            self.assertGreater(weighted, 0)


class TestRepairArtifacts(unittest.TestCase):
    REPAIR = ROOT / "t_io" / "validation" / "osc_entry_quality_repair_20261218"
    REPAIRED_OUT = ROOT / "t_io" / "validation" / "osc_entry_quality_discovery_20261218_repaired"

    @classmethod
    def setUpClass(cls):
        if not (cls.REPAIR / "repair_manifest.json").exists() or not (
                cls.REPAIRED_OUT / "summary.json").exists():
            raise unittest.SkipTest("repair outputs not generated yet")
        cls.manifest = json.loads((cls.REPAIR / "repair_manifest.json").read_text(encoding="utf-8"))
        cls.audit = json.loads((cls.REPAIR / "repair_audit_summary.json").read_text(encoding="utf-8"))
        cls.before = json.loads((OUT / "summary.json").read_text(encoding="utf-8"))
        cls.after = json.loads((cls.REPAIRED_OUT / "summary.json").read_text(encoding="utf-8"))

    def test_repair_manifest_provenance_and_no_production_write(self):
        self.assertEqual(self.manifest.get("source"), "tushare_stk_mins")
        self.assertEqual(self.manifest.get("codes_failed"), 0)
        self.assertEqual(self.manifest.get("codes_ok"), self.manifest.get("codes_requested"))
        self.assertFalse(self.manifest.get("production_cache_modified"))
        entries = self.manifest.get("entries") or {}
        self.assertGreaterEqual(len(entries), 900)
        for code, e in entries.items():
            self.assertEqual(e.get("status"), "ok")
            self.assertTrue(e.get("raw_sha256"))
            self.assertTrue(e.get("fetched_at"))
            self.assertTrue(e.get("first_event_time"))
            self.assertLessEqual(str(e.get("last_event_time"))[:10], "2026-12-17")

    def test_repair_improves_strict_pit_complete_days(self):
        before = self.before.get("strict_pit_complete_days")
        after = self.after.get("strict_pit_complete_days")
        self.assertGreaterEqual(before, 10)
        self.assertGreaterEqual(after, before)
        self.assertEqual(self.audit["after"]["strict_pit_complete_days"], after)
        if after >= 20:
            self.assertNotEqual(self.after.get("coverage_summary", {}).get("main_sample_status"),
                                "coverage_only_lt_20_strict_pit_complete_days")
        for day in self.after.get("strict_pit_complete_day_dates") or []:
            self.assertNotEqual(day, "2026-10-22")

    def test_repaired_factor_scope_and_status_consistency(self):
        for r in self.audit.get("after", {}).values():
            pass
        for st in (self.after.get("factors") or {}).values():
            self.assertIn(st.get("analysis_scope"),
                          ("strict_pit_main_sample", "candidate_auxiliary_only"))
            self.assertIn(st.get("status"), {"DISCOVERY_PROMISING", "DISCOVERY_NEGATIVE",
                                             "BLOCKED_DATA", "FAIL_IMPLEMENTATION"})
            if (self.after.get("strict_pit_complete_days") or 0) >= 20:
                self.assertEqual(st.get("analysis_scope"), "strict_pit_main_sample")
            else:
                self.assertEqual(st.get("status"), "BLOCKED_DATA")

    def test_uniform_overlay_baseline_and_disclosures(self):
        after = self.after
        self.assertEqual(after.get("status_D"), "NOT_STARTED_NO_FORMAL_STABLE_AC_FACTOR")
        self.assertEqual(after.get("status_D_detail"), "NOT_STARTED_NO_FORMAL_STABLE_AC_FACTOR")
        self.assertEqual(after.get("nominations"), [])
        manifest = json.loads((self.REPAIRED_OUT / "input_manifest.json").read_text(encoding="utf-8"))
        self.assertIn("minute_overlay_manifest_sha256", manifest)
        self.assertEqual(manifest["minute_overlay_manifest_sha256"],
                         after["input_hashes"]["minute_overlay_manifest_sha256"])
        for variant in ("10:30", "10:15"):
            d = after["delayed_summary"][variant]
            self.assertEqual(d.get("baseline_mode"), "uniform_overlay")
            self.assertTrue(d.get("both_arms_same_source"))
            self.assertEqual(d.get("paired_days"), 13)
            self.assertEqual(d.get("original_entries"), 38)
            self.assertEqual(d.get("confirmed_entries"), 14)
            self.assertEqual(d.get("skipped_entries"), 24)
        self.assertAlmostEqual(after["delayed_summary"]["10:30"]["mean_delta_final"],
                               -0.0016679571771538693, places=9)
        self.assertAlmostEqual(after["delayed_summary"]["10:15"]["mean_delta_final"],
                               -0.0013760224228076877, places=9)
        self.assertGreater(after["delayed_summary"]["10:30"]["mean_delta_20bp"], 0)
        self.assertGreater(after["delayed_summary"]["10:15"]["mean_delta_20bp"], 0)


if __name__ == "__main__":
    unittest.main()
