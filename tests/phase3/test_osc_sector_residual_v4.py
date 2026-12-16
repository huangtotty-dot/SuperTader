# -*- coding: utf-8 -*-
"""OSC V4：R3继承边界、板块触发分层与事后恢复审计。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_p1_residual_v3 as V3  # noqa: E402
from core import osc_sector_residual_v4 as C  # noqa: E402


def bar(time, high=10.2, close=9.9):
    return {"time": time, "open": 10.0, "high": high, "low": 9.8, "close": close}


class TestSectorResidualV4(unittest.TestCase):
    def test_decision_config_exactly_inherits_v3_r3_only(self):
        config = C.config()
        parent = V3.config_for("r3_only")
        self.assertEqual(config["base_config"], parent["base_config"])
        self.assertEqual(config["residual_rules"], ["EXIT_SECTOR_BREAK"])
        self.assertEqual(config["same_bar_priority"], parent["same_bar_priority"])
        self.assertTrue(config["decision_rule_unchanged_from_parent"])
        self.assertFalse(config["future_labels_used_for_decision"])

    def test_sector_trigger_stratification_does_not_change_signal(self):
        self.assertEqual(C.sector_trigger_type({
            "sector_dropout_top5": True, "sector_rank_prev1": 12,
            "sector_rank_delta": -2}), "dropout_top5")
        self.assertEqual(C.sector_trigger_type({
            "sector_dropout_top5": False, "sector_rank_prev1": 12,
            "sector_rank_delta": -2}), "deep_rank_worsening")
        self.assertEqual(C.sector_trigger_type({
            "sector_dropout_top5": False, "sector_rank_prev1": 8,
            "sector_rank_delta": -2}), "unclassified")

    def test_path_audit_strictly_excludes_execution_bar(self):
        rows = [bar("2026-12-03 13:35:00", high=11.0, close=10.8),
                bar("2026-12-03 13:40:00", high=10.1, close=9.9)]
        result = C.path_audit(rows, "2026-12-03 13:35:00", "2026-12-03 14:50:00",
                              exit_price=10.0, target_price=10.5)
        self.assertEqual(result["future_bars_n"], 1)
        self.assertFalse(result["post_exit_target_hit"])
        self.assertFalse(result["post_exit_close_recovery"])

    def test_path_audit_records_later_recovery_and_target_touch(self):
        rows = [bar("2026-12-03 13:35:00"),
                bar("2026-12-03 13:40:00", high=10.51, close=10.1),
                bar("2026-12-04 09:35:00", high=10.8, close=10.7)]
        result = C.path_audit(rows, "2026-12-03 13:35:00", "2026-12-04 14:50:00",
                              exit_price=10.0, target_price=10.5)
        self.assertTrue(result["post_exit_target_hit"])
        self.assertTrue(result["post_exit_close_recovery"])
        self.assertAlmostEqual(result["post_exit_max_high_return_pp"], 8.0)
        self.assertAlmostEqual(result["post_exit_max_close_return_pp"], 7.0)

    def test_empty_future_window_has_unknown_recovery(self):
        result = C.path_audit([], "2026-12-03 13:35:00", "2026-12-03 14:50:00",
                              exit_price=10.0, target_price=10.5)
        self.assertEqual(result["future_bars_n"], 0)
        self.assertIsNone(result["post_exit_close_recovery"])
        self.assertIsNone(result["post_exit_max_high_return_pp"])


if __name__ == "__main__":
    unittest.main()
