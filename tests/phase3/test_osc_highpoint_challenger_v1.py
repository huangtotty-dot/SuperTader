# -*- coding: utf-8 -*-
"""OSC V1：趋势否决、因果 pop 窗口与预注册消融边界。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_highpoint_challenger_v1 as C  # noqa: E402


def feature_bar(**changes):
    row = {"history_n": 50, "atr14": 0.1, "atr_pct": 0.01, "rsi14": 45.0,
           "rsi_delta": -1.0, "macd_delta": -0.01, "macd_hist": -0.02,
           "upper_shadow": 0.1, "open": 10.3, "close": 10.2, "high": 10.8,
           "vwap": 10.3, "mom3": -0.01, "ema8": 10.25, "ema21": 10.1,
           "vol_ratio": 1.5}
    row.update(changes)
    return row


def evaluate(row, sector=None, held=2, hhmm="10:05", mode="combined"):
    return C.evaluate_bar(row, feature_bar(), {"armed": True, "peak_price": 10.8},
                          sector or {"rank_prev1": 2, "rank_delta": 1},
                          10.0, 0.02, held, hhmm, mode=mode)


class TestHighpointChallengerV1(unittest.TestCase):
    def test_continuation_vetoes_r2_and_r4(self):
        row = feature_bar(macd_delta=0.01)
        base = evaluate(row, mode="pop_window_only", held=2)
        self.assertIn("EXIT_TREND_BREAK", base["rules"])
        self.assertIn("EXIT_TARGET_STALL", base["rules"])
        result = evaluate(row, mode="veto_only")
        self.assertTrue(result["trend_continuation"])
        self.assertTrue(result["trend_veto_applied"])
        self.assertNotIn("EXIT_TREND_BREAK", result["rules"])
        self.assertNotIn("EXIT_TARGET_STALL", result["rules"])

    def test_sector_weakness_overrides_continuation_veto(self):
        result = evaluate(feature_bar(macd_delta=0.01),
                          sector={"rank_prev1": 12, "rank_delta": -2}, mode="veto_only")
        self.assertFalse(result["trend_continuation"])
        self.assertIn("EXIT_TREND_BREAK", result["rules"])

    def test_macd_worsening_blocks_continuation_veto(self):
        result = evaluate(feature_bar(macd_delta=-0.01), mode="veto_only")
        self.assertFalse(result["trend_continuation"])
        self.assertIn("EXIT_TREND_BREAK", result["rules"])

    def test_pop_window_allows_only_r1_and_r3(self):
        result = evaluate(feature_bar(macd_delta=-0.01), held=1, hhmm="09:55",
                          mode="pop_window_only")
        self.assertTrue(result["pop_window"])
        self.assertTrue(result["pop_filter_applied"])
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("EXIT_TREND_BREAK", result["v0_rules"])

    def test_pop_window_does_not_suppress_sector_break(self):
        result = evaluate(feature_bar(macd_delta=-0.01),
                          sector={"rank_prev1": 12, "rank_delta": -2},
                          held=1, hhmm="09:55", mode="pop_window_only")
        self.assertEqual(result["signal"], "EXIT_SECTOR_BREAK")

    def test_after_pop_window_uses_trend_following_engine(self):
        result = evaluate(feature_bar(macd_delta=-0.01), held=1, hhmm="10:00",
                          mode="pop_window_only")
        self.assertFalse(result["pop_window"])
        self.assertEqual(result["subengine"], "trend_following")
        self.assertIn("EXIT_TREND_BREAK", result["rules"])

    def test_main_combines_both_preregistered_changes(self):
        result = evaluate(feature_bar(macd_delta=-0.01), held=1, hhmm="09:55",
                          mode="combined")
        self.assertEqual(result["challenger_version"], C.VERSION)
        self.assertEqual(result["signal"], "HOLD")
        self.assertTrue(result["pop_filter_applied"])


if __name__ == "__main__":
    unittest.main()
