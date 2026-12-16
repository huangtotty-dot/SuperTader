# -*- coding: utf-8 -*-
"""V6 前向覆盖：cohort、P1/pop优先级、幂等与只读日期作用域。"""
import sys
import unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_heat_age_forward_v6 as F  # noqa: E402
from core import osc_heat_age_p1_v6 as C  # noqa: E402
from scripts.experiment import osc_heat_age_forward_v6_20261216 as FR  # noqa: E402
from scripts.experiment import fetch_osc_heat_age_forward_bars_20261216 as FB  # noqa: E402


def toy_model():
    return {"type": "logistic", "features": ["age_cap3"], "train_mean": [0.0],
            "train_std_ddof0": [1.0], "intercept_and_coefficients": [-2.0, 1.0],
            "l2": 2.0, "intercept_penalized": False}


def frame(rows):
    defaults = {"open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "volume": 0.0}
    return pd.DataFrame([{**defaults, **row} for row in rows])


class TestHeatAgeForwardV6(unittest.TestCase):
    def setUp(self):
        self.calendar = ["2026-12-15", "2026-12-16", "2026-12-17"]
        self.age_map = {("2026-12-15", "A"): {"age": 1, "age_cap3": 1, "left_censored": False},
                        ("2026-12-16", "A"): {"age": 2, "age_cap3": 2, "left_censored": False}}
        self.model = toy_model()
        self.position = {"key": "600001|2026-12-15", "code": "600001", "entry_date": "2026-12-15",
                         "board": "A", "target_px": 20.0, "p1_active": True}
        self.plan = {"natural": False, "late_start": True, "positions": [self.position]}
        self.frames = {"600001": frame([
            {"time": "2026-12-16 10:00:00"},
            {"time": "2026-12-16 10:05:00", "open": 10.2, "high": 10.3, "low": 10.1},
        ])}

    def run_coverage(self, **kwargs):
        return F.daily_coverage(kwargs.pop("plan", self.plan), kwargs.pop("book", {}),
                                kwargs.pop("date", "2026-12-16"), self.calendar,
                                kwargs.pop("age_map", self.age_map), self.model,
                                kwargs.pop("frames", self.frames), kwargs.pop("completed", None))

    def test_cohort_and_independent_freshness_boundary(self):
        self.assertEqual(F.cohort_for_entry("2026-12-15"), "coverage_only_pre_reserved")
        self.assertEqual(F.cohort_for_entry("2026-12-16"), "reserved")
        self.assertTrue(F.independent_eligible({"entry_date": "2026-12-16", "freshness": "fresh"}))
        self.assertFalse(F.independent_eligible({"entry_date": "2026-12-16", "freshness": "stale"}))
        self.assertFalse(F.independent_eligible({"entry_date": "2026-12-15", "freshness": "fresh"}))

    def test_low_age_records_next_open_without_production_action(self):
        row = self.run_coverage()[0]
        self.assertEqual(row["v6_status"], "hypothetical_age_next_open")
        self.assertEqual(row["v6_price"], 10.2)
        self.assertEqual(row["sector_eod_date"], "2026-12-15")
        self.assertEqual(row["production_action"], "NONE")
        self.assertFalse(row["plan_natural"])

    def test_p1_target_at_or_before_1000_has_priority(self):
        frames = {"600001": frame([
            {"time": "2026-12-16 09:55:00", "open": 20.4, "high": 20.5, "low": 20.2},
            {"time": "2026-12-16 10:00:00"},
            {"time": "2026-12-16 10:05:00", "open": 10.2},
        ])}
        self.position["target_px"] = 20.0
        row = self.run_coverage(frames=frames)[0]
        self.assertEqual(row["v6_status"], "p1_target_priority")
        self.assertEqual(row["p1_price_before_or_at_1000"], 20.4)
        self.assertIsNone(row["v6_price"])

    def test_real_pop_cannot_create_1005_exit(self):
        book = {"closed": {"600001": {"entry_date": "2026-12-15", "exit_date": "2026-12-16",
                                       "exit_reason": "pop_sell"}}}
        row = self.run_coverage(book=book)[0]
        self.assertEqual(row["v6_status"], "actual_pop_before_next_bar")
        self.assertIsNone(row["v6_price"])

    def test_p1_or_v6_completed_prior_blocks_repeat(self):
        p1_done = {"positions": [{**self.position, "p1_active": False}], "natural": True}
        self.assertEqual(self.run_coverage(plan=p1_done)[0]["v6_status"], "p1_completed_prior")
        completed = {self.position["key"]: {"date": "2026-12-15", "price": 9.8}}
        row = self.run_coverage(completed=completed)[0]
        self.assertEqual(row["v6_status"], "v6_completed_prior")
        self.assertEqual(row["v6_price"], 9.8)

    def test_missing_next_bar_and_left_censor_are_explicit(self):
        missing = {"600001": frame([{"time": "2026-12-16 10:00:00"}])}
        self.assertEqual(self.run_coverage(frames=missing)[0]["v6_status"],
                         "invalid_coverage_missing_1000_or_1005")
        censored = {("2026-12-15", "A"): {"age": 1, "age_cap3": 1, "left_censored": True}}
        row = self.run_coverage(age_map=censored)[0]
        self.assertEqual(row["coverage_status"], "left_censored")
        self.assertEqual(row["v6_status"], "age_unavailable_no_signal")

    def test_locked_next_bar_does_not_record_fill(self):
        locked = {"600001": frame([
            {"time": "2026-12-16 10:00:00", "close": 10.0},
            {"time": "2026-12-16 10:05:00", "open": 9.0, "high": 9.0, "low": 9.0},
        ])}
        row = self.run_coverage(frames=locked)[0]
        self.assertEqual(row["v6_status"], "locked_sell_skip")
        self.assertIsNone(row["v6_price"])

    def test_completed_update_is_same_day_idempotent(self):
        rows = self.run_coverage()
        first = F.update_completed({}, rows, "2026-12-16")
        second = F.update_completed(first, rows, "2026-12-16")
        self.assertEqual(first, second)
        self.assertEqual(len(second), 1)
        self.assertEqual(second[self.position["key"]]["date"], "2026-12-16")

    def test_completed_update_preserves_other_position_future_state(self):
        future_key = "600002|2026-12-16"
        existing = {future_key: {"date": "2026-12-17", "price": 12.0}}
        rows = self.run_coverage()
        result = F.update_completed(existing, rows, "2026-12-16")
        self.assertEqual(result[future_key]["date"], "2026-12-17")
        self.assertIn(self.position["key"], result)

    def test_progress_never_counts_pre_reserved(self):
        rows = [{"entry_date": "2026-12-15", "freshness": "fresh", "actual_reason": "pop_sell",
                 "actual_exit_date": "2026-12-16"}]
        progress = F.independent_progress(rows)
        self.assertEqual(progress["paired_fresh_n"], 0)
        self.assertFalse(progress["performance_verdict_allowed"])

    def test_complete_day_scope_restores_frozen_dates(self):
        old_b, old_v0 = FR.B.AS_OF, FR.V0.AS_OF
        with FR.complete_day("2026-12-16"):
            self.assertEqual(FR.B.AS_OF, "2026-12-16")
            self.assertEqual(FR.V0.AS_OF, "2026-12-16")
        self.assertEqual(FR.B.AS_OF, old_b)
        self.assertEqual(FR.V0.AS_OF, old_v0)

    def test_research_source_overlay_replaces_duplicate_without_touching_other_days(self):
        frames = {"600001": frame([
            {"time": "2026-12-15 10:00:00", "open": 9.0},
            {"time": "2026-12-16 10:00:00", "open": 9.5},
        ])}
        payload = {"rows_by_code": {"600001": [
            {"time": "2026-12-16 10:00:00", "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.1, "volume": 100},
            {"time": "2026-12-16 10:05:00", "open": 10.2, "high": 10.3, "low": 10.1, "close": 10.2, "volume": 100},
        ]}, "audit": {"600001": {"complete_day": True, "source": "tencent_mkline"}}}
        used = FR.overlay_source_bars(frames, payload, "2026-12-16")
        rows = frames["600001"].to_dict("records")
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["open"], 10.0)
        self.assertEqual(rows[0]["open"], 9.0)
        self.assertEqual(used["600001"], "tencent_mkline")

    def test_source_bar_normalization_rejects_invalid_and_other_dates(self):
        raw = pd.DataFrame([
            {"time": "2026-12-16 10:00:00", "open": 10, "high": 10.2, "low": 9.9, "close": 10.1, "volume": 100, "amount": 1000},
            {"time": "2026-12-16 10:05:00", "open": 10, "high": 9, "low": 9.8, "close": 10.1, "volume": 100, "amount": 1000},
            {"time": "2026-12-15 10:00:00", "open": 10, "high": 10.2, "low": 9.9, "close": 10.1, "volume": 100, "amount": 1000},
        ])
        rows = FB.normalize_rows(raw, "2026-12-16")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["time"], "2026-12-16 10:00:00")

    def test_source_bar_audit_requires_full_existing_time_grid(self):
        rows = [{"time": "2026-12-16 %s:00" % t} for t in FR.B.expected_times()]
        self.assertTrue(FB.audit_rows(rows, "2026-12-16")["complete_day"])
        incomplete = [r for r in rows if not r["time"].endswith("10:05:00")]
        audit = FB.audit_rows(incomplete, "2026-12-16")
        self.assertFalse(audit["complete_day"])
        self.assertIn("10:05", audit["missing_times"])

    def test_research_only_config(self):
        cfg = F.config(self.model)
        self.assertFalse(cfg["production_change_authorized"])
        self.assertFalse(cfg["live_hook_connected"])
        self.assertFalse(cfg["late_start_is_natural"])
        self.assertEqual(C.THRESHOLD, cfg["probability_threshold_strictly_below"])


if __name__ == "__main__":
    unittest.main()
