# -*- coding: utf-8 -*-
"""OSC V6：冻结年龄模型、时点、删失与P1配对边界。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_heat_age_p1_v6 as C  # noqa: E402
from scripts.experiment import osc_heat_age_p1_v6_replay_20261216 as R  # noqa: E402


def toy_model():
    return {"type": "logistic", "features": ["age_cap3"], "train_mean": [0.0],
            "train_std_ddof0": [1.0], "intercept_and_coefficients": [-2.0, 1.0],
            "l2": 2.0, "intercept_penalized": False}


class TestHeatAgeP1V6(unittest.TestCase):
    def setUp(self):
        self.calendar = ["2026-10-29", "2026-10-30", "2026-11-02", "2026-11-03"]
        self.model = toy_model()

    def test_frozen_model_rejects_core(self):
        with self.assertRaises(ValueError):
            C.frozen_age_model({"H2": {"Age-only": {"type": "base"}}})

    def test_age_probability_caps_at_three_and_reproducible(self):
        p3 = C.age_probability(3, self.model)
        self.assertEqual(C.age_probability(99, self.model), p3)
        self.assertEqual(C.age_probability(1, self.model), C.age_probability(1, self.model))
        self.assertLess(C.age_probability(1, self.model), 0.5)
        self.assertAlmostEqual(C.age_probability(2, self.model), 0.5)
        self.assertGreater(p3, 0.5)

    def test_safe_age_map_whitelists_no_future_or_core_fields(self):
        rows = [{"k": "5", "day": "2026-10-30", "board": "大消费", "age": "1",
                 "age_cap3": "1.0", "left_censored": "False", "h2_retained": "0",
                 "rank_delta": "999", "heat_delta": "999"},
                {"k": "10", "day": "2026-10-30", "board": "大消费", "age": "9",
                 "age_cap3": "3.0", "left_censored": "False"}]
        age_map = C.safe_age_map(rows)
        item = age_map[("2026-10-30", "大消费")]
        self.assertEqual(item["age_cap3"], 1)
        self.assertEqual(set(item), {"age", "age_cap3", "left_censored"})
        self.assertEqual(len(age_map), 1)

    def test_early_pop_window_blocks_even_low_probability(self):
        age_map = {("2026-10-30", "A"): {"age": 1, "age_cap3": 1, "left_censored": False}}
        result = C.evaluate_age_signal("2026-11-02", "09:55", 1, "A", self.calendar,
                                       age_map, self.model)
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["status"], "early_pop_window")

    def test_before_model_test_start_never_triggers(self):
        age_map = {("2026-10-29", "A"): {"age": 1, "age_cap3": 1, "left_censored": False}}
        result = C.evaluate_age_signal("2026-10-30", "10:00", 1, "A", self.calendar,
                                       age_map, self.model)
        self.assertEqual(result["status"], "before_model_test_start")
        self.assertEqual(result["signal"], "HOLD")

    def test_entry_before_test_start_never_triggers_even_in_later_holding_days(self):
        age_map = {("2026-10-30", "A"): {"age": 1, "age_cap3": 1, "left_censored": False}}
        result = C.evaluate_age_signal("2026-11-02", "10:00", 5, "A", self.calendar,
                                       age_map, self.model, entry_date="2026-10-20")
        self.assertEqual(result["status"], "entry_before_model_test_start")
        self.assertEqual(result["signal"], "HOLD")

    def test_left_censored_age_never_triggers(self):
        age_map = {("2026-10-30", "A"): {"age": 1, "age_cap3": 1, "left_censored": True}}
        result = C.evaluate_age_signal("2026-11-02", "10:00", 1, "A", self.calendar,
                                       age_map, self.model)
        self.assertEqual(result["status"], "left_censored")
        self.assertEqual(result["signal"], "HOLD")
        self.assertIsNone(result["sector_h2_probability"])

    def test_missing_or_outside_top5_age_never_triggers(self):
        result = C.evaluate_age_signal("2026-11-02", "10:00", 1, "A", self.calendar,
                                       {}, self.model)
        self.assertEqual(result["status"], "age_unavailable")
        self.assertEqual(result["signal"], "HOLD")

    def test_low_h2_probability_triggers_but_threshold_equal_does_not(self):
        age_map = {("2026-10-30", "A"): {"age": 1, "age_cap3": 1, "left_censored": False},
                   ("2026-11-02", "A"): {"age": 2, "age_cap3": 2, "left_censored": False}}
        low = C.evaluate_age_signal("2026-11-02", "10:00", 1, "A", self.calendar,
                                    age_map, self.model)
        equal = C.evaluate_age_signal("2026-11-03", "10:00", 2, "A", self.calendar,
                                      age_map, self.model)
        self.assertEqual(low["signal"], C.RULE)
        self.assertEqual(equal["signal"], "HOLD")
        self.assertAlmostEqual(equal["sector_h2_probability"], 0.5)

    def test_high_age_is_preserved(self):
        age_map = {("2026-10-30", "A"): {"age": 8, "age_cap3": 3, "left_censored": False}}
        result = C.evaluate_age_signal("2026-11-02", "10:00", 1, "A", self.calendar,
                                       age_map, self.model)
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["sector_age"], 8)
        self.assertGreater(result["sector_h2_probability"], 0.5)

    def test_main_sample_date_and_freshness_only(self):
        self.assertTrue(C.main_sample_eligible({"freshness": "fresh", "entry_date": "2026-10-30"}))
        self.assertFalse(C.main_sample_eligible({"freshness": "stale", "entry_date": "2026-11-01"}))
        self.assertFalse(C.main_sample_eligible({"freshness": "fresh", "entry_date": "2026-10-29"}))

    def test_actual_frozen_v5_mapping_matches_preregistration(self):
        age_map, model, split = R.load_frozen_inputs()
        mapping = C.frozen_mapping(model)
        self.assertGreater(len(age_map), 0)
        self.assertEqual(split["test_start"], "2026-10-30")
        self.assertLess(mapping["1"], 0.5)
        self.assertLess(mapping["2"], 0.5)
        self.assertGreaterEqual(mapping["3"], 0.5)

    def test_research_only_config(self):
        cfg = C.config(self.model)
        self.assertFalse(cfg["production_change_authorized"])
        self.assertFalse(cfg["parameter_search"])
        self.assertFalse(cfg["individual_stock_confirmation_added"])
        self.assertEqual(cfg["residual_rules"], [C.RULE])


if __name__ == "__main__":
    unittest.main()
