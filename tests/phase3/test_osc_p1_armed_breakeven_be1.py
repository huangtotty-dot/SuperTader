# -*- coding: utf-8 -*-
"""OSC BE1：冻结状态机、时点、成本与研究边界。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_p1_armed_breakeven_be1 as C  # noqa: E402
from scripts.experiment import osc_p1_armed_breakeven_be1_replay_20261217 as R  # noqa: E402


def bar(high=10.1, close=10.0, open_=10.0, low=9.9):
    return {"high": high, "close": close, "open": open_, "low": low,
            "time": "2026-12-17 10:05:00"}


class TestArmedBreakevenBE1(unittest.TestCase):
    def test_pop_window_blocks_arm_and_exit_including_1000(self):
        for hhmm in ("09:55", "10:00"):
            result = C.evaluate_bar(bar(high=10.5, close=9.0), {"armed": True}, 10.0, 1, hhmm)
            self.assertEqual(result["signal"], "HOLD")
            self.assertEqual(result["status"], "early_pop_window")
            self.assertTrue(result["armed"])

    def test_arm_bar_cannot_exit_on_same_bar(self):
        result = C.evaluate_bar(bar(high=10.3, close=9.0), {"armed": False}, 10.0, 1, "10:05")
        self.assertEqual(result["status"], "armed_this_bar")
        self.assertTrue(result["armed"])
        self.assertEqual(result["signal"], "HOLD")

    def test_exact_arm_threshold_and_fixed_cost_floor(self):
        exact = C.evaluate_bar(bar(high=10.2), {"armed": False}, 10.0, 2, "10:05")
        below = C.evaluate_bar(bar(high=10.199), {"armed": False}, 10.0, 2, "10:05")
        self.assertTrue(exact["armed"])
        self.assertFalse(below["armed"])
        floor = 10.0 * (1.0 + C.ROUNDTRIP_COST)
        trigger = C.evaluate_bar(bar(close=floor), {"armed": True}, 10.0, 2, "10:05")
        hold = C.evaluate_bar(bar(close=floor + 0.001), {"armed": True}, 10.0, 2, "10:05")
        self.assertEqual(trigger["signal"], C.RULE)
        self.assertEqual(hold["signal"], "HOLD")
        self.assertAlmostEqual(trigger["breakeven_floor"], floor)

    def test_armed_state_is_sticky_until_caller_exits(self):
        result = C.evaluate_bar(bar(close=10.5), {"armed": True}, 10.0, 2, "10:05")
        self.assertEqual(result["status"], "armed_holding")
        self.assertTrue(result["armed"])

    def test_locked_next_bar_is_rejected(self):
        signal = bar(close=10.0)
        locked = bar(open_=9.8, high=9.8, low=9.8, close=9.8)
        self.assertFalse(C.next_bar_sell_feasible(signal, locked))
        self.assertTrue(C.next_bar_sell_feasible(signal, bar(open_=10.0, high=10.1, low=9.9)))

    def test_frozen_sample_is_exactly_common_42(self):
        rows = R.load_frozen_rows()
        self.assertEqual(len(rows), 42)
        self.assertEqual(len({(r["code"], r["entry_date"]) for r in rows}), 42)
        self.assertTrue(all(r["freshness"] == "fresh" for r in rows))

    def test_remove_single_max_contribution(self):
        self.assertAlmostEqual(R.mean_without_max([1.0, 2.0, 9.0]), 1.5)
        self.assertIsNone(R.mean_without_max([1.0]))

    def test_research_only_config_has_no_hidden_parameters(self):
        cfg = C.config()
        self.assertFalse(cfg["production_change_authorized"])
        self.assertFalse(cfg["parameter_search"])
        self.assertFalse(cfg["rsi_atr_sector_heat_enabled"])
        self.assertFalse(cfg["forced_nonpop_time_exit"])
        self.assertFalse(cfg["same_bar_arm_and_exit"])
        self.assertEqual(cfg["reserved_entry_start"], "2026-12-18")


if __name__ == "__main__":
    unittest.main()
