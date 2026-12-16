# -*- coding: utf-8 -*-
"""OSC V3：P1日标优先、残差规则边界与分批权重。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_p1_residual_v3 as C  # noqa: E402
from scripts.experiment import osc_p1_residual_v3_replay_20261216 as R  # noqa: E402


def feature_bar(**changes):
    row = {"history_n": 50, "atr14": 0.1, "atr_pct": 0.01, "rsi14": 45.0,
           "rsi_delta": -1.0, "macd_delta": -0.01, "macd_hist": -0.02,
           "upper_shadow": 0.1, "open": 10.3, "close": 9.9, "high": 10.8,
           "vwap": 10.1, "mom3": -0.02, "ema8": 9.8, "ema21": 10.0,
           "vol_ratio": 1.5}
    row.update(changes)
    return row


def evaluate(row, sector=None, held=2, hhmm="10:05", mode="full"):
    return C.evaluate_residual_bar(row, feature_bar(), {"armed": True, "peak_price": 10.8},
                                   sector or {"rank_prev1": 2, "rank_delta": 1},
                                   10.0, 0.02, held, hhmm, mode=mode)


class TestP1ResidualV3(unittest.TestCase):
    def test_pop_window_has_no_residual_exit(self):
        result = evaluate(feature_bar(), sector={"rank_prev1": 12, "rank_delta": -2},
                          held=1, hhmm="09:55")
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("EXIT_TREND_BREAK", result["v0_rules"])
        self.assertIn("EXIT_SECTOR_BREAK", result["v0_rules"])

    def test_full_allows_r2_and_r3_but_not_r1_or_r4(self):
        r2 = evaluate(feature_bar(), mode="full")
        self.assertEqual(r2["rules"], ["EXIT_TREND_BREAK"])
        r3 = evaluate(feature_bar(macd_hist=0.02),
                      sector={"rank_prev1": 12, "rank_delta": -2}, mode="full")
        self.assertEqual(r3["rules"], ["EXIT_SECTOR_BREAK"])

    def test_r2_and_r3_ablations_are_independent(self):
        self.assertEqual(evaluate(feature_bar(), mode="r3_only")["signal"], "HOLD")
        self.assertEqual(evaluate(feature_bar(macd_hist=0.02),
                                  sector={"rank_prev1": 12, "rank_delta": -2},
                                  mode="r2_only")["signal"], "HOLD")

    def test_r1_is_not_an_independent_p1_replacement(self):
        row = feature_bar(rsi14=75, rsi_delta=-5, upper_shadow=0.5,
                          close=10.2, high=10.8, vwap=10.0, mom3=0.01,
                          macd_hist=0.02, ema8=10.2, ema21=10.0)
        result = evaluate(row)
        self.assertIn("EXIT_CLIMAX_REVERSAL", result["v0_rules"])
        self.assertEqual(result["signal"], "HOLD")

    def test_partial_exit_is_exact_two_leg_weight(self):
        self.assertAlmostEqual(C.partial_exit_price(11.0, 10.0), 10.5)
        with self.assertRaises(ValueError):
            C.partial_exit_price(11.0, 10.0, target_weight=1.0)

    def test_p1_limit_fill_uses_existing_price_assumption(self):
        rec = {"target_price": 10.5}
        bar = {"time": "2026-12-16 10:05:00", "open": 10.6, "high": 10.7}
        result = R.target_result(bar, rec, "2026-12-16")
        self.assertEqual(result["h_price"], 10.6)
        self.assertEqual(result["h_reason"], "p1_target_limit")

    def test_identity_audit_normalizes_timestamp_and_hhmm(self):
        self.assertEqual(R.hhmm("2026-12-16 10:05:00"), "10:05")
        self.assertEqual(R.hhmm("10:05"), "10:05")

    def test_impact_partial_only_applies_to_target_leg(self):
        row = {"entry_price": 10.0, "h_price": 10.5, "a_net": 0.0,
               "p1_net": 0.05, "impact_weight": 0.5}
        changed = R.with_impact([row], 20)[0]
        expected_price = 10.5 * (1 - 0.5 * 0.002)
        self.assertAlmostEqual(changed["h_net"], expected_price / 10.0 - 1 - R.B.COST)


if __name__ == "__main__":
    unittest.main()
