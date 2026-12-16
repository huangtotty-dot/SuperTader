# -*- coding: utf-8 -*-
"""OSC V2：原 pop 完全优先与 R1/R3 消融。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_highpoint_challenger_v2 as C  # noqa: E402


def feature_bar(**changes):
    row = {"history_n": 50, "atr14": 0.1, "atr_pct": 0.01, "rsi14": 45.0,
           "rsi_delta": -1.0, "macd_delta": -0.01, "macd_hist": -0.02,
           "upper_shadow": 0.1, "open": 10.3, "close": 9.9, "high": 10.8,
           "vwap": 10.1, "mom3": -0.02, "ema8": 9.8, "ema21": 10.0,
           "vol_ratio": 1.5}
    row.update(changes)
    return row


def evaluate(row, sector=None, held=2, hhmm="10:05", mode="full"):
    return C.evaluate_bar(row, feature_bar(), {"armed": True, "peak_price": 10.8},
                          sector or {"rank_prev1": 2, "rank_delta": 1},
                          10.0, 0.02, held, hhmm, mode=mode)


class TestHighpointChallengerV2(unittest.TestCase):
    def test_early_pop_window_suppresses_every_new_exit(self):
        row = feature_bar(rsi14=75, rsi_delta=-5, upper_shadow=0.5)
        result = evaluate(row, sector={"rank_prev1": 12, "rank_delta": -2},
                          held=1, hhmm="09:55")
        self.assertTrue(result["early_pop_window"])
        self.assertTrue(result["early_filter_applied"])
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("EXIT_CLIMAX_REVERSAL", result["v0_rules"])
        self.assertIn("EXIT_TREND_BREAK", result["v0_rules"])
        self.assertIn("EXIT_SECTOR_BREAK", result["v0_rules"])

    def test_same_rules_are_available_after_pop_window(self):
        early = evaluate(feature_bar(), held=1, hhmm="09:55")
        later = evaluate(feature_bar(), held=1, hhmm="10:00")
        self.assertEqual(early["signal"], "HOLD")
        self.assertEqual(later["signal"], "EXIT_TREND_BREAK")
        self.assertEqual(later["subengine"], "nonpop_highpoint")

    def test_no_r1_only_removes_climax_reversal(self):
        row = feature_bar(rsi14=75, rsi_delta=-5, upper_shadow=0.5,
                          close=10.2, high=10.8, vwap=10.0, mom3=0.01,
                          macd_hist=0.02, ema8=10.2, ema21=10.0)
        full = evaluate(row, mode="full")
        ablated = evaluate(row, mode="no_r1")
        self.assertEqual(full["signal"], "EXIT_CLIMAX_REVERSAL")
        self.assertEqual(ablated["signal"], "HOLD")
        self.assertTrue(ablated["ablation_filter_applied"])

    def test_no_r3_only_removes_sector_break(self):
        row = feature_bar(macd_hist=0.02)
        sector = {"rank_prev1": 12, "rank_delta": -2}
        full = evaluate(row, sector=sector, mode="full")
        ablated = evaluate(row, sector=sector, mode="no_r3")
        self.assertEqual(full["signal"], "EXIT_SECTOR_BREAK")
        self.assertEqual(ablated["signal"], "HOLD")
        self.assertTrue(ablated["ablation_filter_applied"])

    def test_v2_has_no_v1_trend_veto(self):
        config = C.config_for("full")
        self.assertFalse(config["trend_continuation_veto"])
        self.assertEqual(config["early_allowed_rules"], [])
        self.assertEqual(len(config["nonpop_allowed_rules"]), 4)


if __name__ == "__main__":
    unittest.main()
