# -*- coding: utf-8 -*-
"""OSC 高点捕捉 V0：因果性、利润启动、板块时点与成交可行性。"""
import datetime as dt
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_highpoint_engine as H  # noqa: E402
from scripts.experiment import osc_highpoint_engine_replay_20261216 as R  # noqa: E402


def bars(n=80):
    base = dt.datetime(2026, 12, 1, 9, 30)
    return [{"time": (base + dt.timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M:%S"),
             "open": 10 + i * 0.01, "high": 10.03 + i * 0.01,
             "low": 9.99 + i * 0.01, "close": 10.02 + i * 0.01,
             "volume": 1000 + i % 7} for i in range(n)]


def feature_bar(**changes):
    row = {"history_n": 50, "atr14": 0.1, "atr_pct": 0.01, "rsi14": 72.0,
           "rsi_delta": -4.0, "macd_delta": -0.01, "macd_hist": 0.02,
           "upper_shadow": 0.5, "open": 10.4, "close": 10.2, "high": 10.8,
           "vwap": 10.1, "mom3": 0.01, "ema8": 10.2, "ema21": 10.0,
           "vol_ratio": 1.5}
    row.update(changes)
    return row


class TestHighpointEngine(unittest.TestCase):
    def test_future_bars_do_not_change_past_features(self):
        full = H.prepare_bars(bars(100))
        prefix = H.prepare_bars(bars(60))
        for col in ("ema8", "ema21", "macd_hist", "rsi14", "mom3", "atr14", "vwap"):
            self.assertTrue(np.isclose(float(full.loc[59, col]), float(prefix.loc[59, col]),
                                       equal_nan=True), col)

    def test_profit_arm_is_mandatory(self):
        row = feature_bar(rsi14=40, rsi_delta=-5, close=9.8, high=9.9, vwap=10.0,
                          mom3=-0.02, macd_hist=-0.1, ema8=9.8, ema21=10.0)
        result = H.evaluate_bar(row, feature_bar(), {"armed": False, "peak_price": 10.0},
                                {"dropout_top5": True}, 10.0, 0.03)
        self.assertFalse(result["armed"])
        self.assertEqual(result["signal"], "HOLD")

    def test_climax_reversal_uses_multiple_confirmations(self):
        result = H.evaluate_bar(feature_bar(), feature_bar(),
                                {"armed": True, "peak_price": 10.8},
                                {"rank_prev1": 2, "rank_delta": 1}, 10.0, 0.03)
        self.assertEqual(result["signal"], "EXIT_CLIMAX_REVERSAL")

    def test_trend_break_and_sector_confirmation_are_separate_reasons(self):
        row = feature_bar(rsi14=45, rsi_delta=-1, close=9.9, high=10.1,
                          vwap=10.0, mom3=-0.02, macd_hist=-0.1,
                          ema8=9.8, ema21=10.0)
        sector = {"rank_prev1": 12, "rank_delta": -3, "dropout_top5": False}
        result = H.evaluate_bar(row, feature_bar(), {"armed": True, "peak_price": 10.8},
                                sector, 10.0, 0.03)
        self.assertIn("EXIT_TREND_BREAK", result["rules"])
        self.assertIn("EXIT_SECTOR_BREAK", result["rules"])

    def test_sector_uses_previous_eod_not_same_day_or_future(self):
        calendar = ["2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16"]
        eod = {
            "2026-12-14": {"大消费": {"排名": 2, "涨停数": 16, "热度": 50}},
            "2026-12-15": {"大消费": {"排名": 6, "涨停数": 5, "热度": 30}},
            "2026-12-16": {"大消费": {"排名": 1, "涨停数": 99, "热度": 99}},
        }
        state = R.sector_at(eod, calendar, "2026-12-16", "大消费")
        self.assertEqual(state["as_of"], "2026-12-15")
        self.assertTrue(state["dropout_top5"])
        self.assertEqual(state["rank_prev1"], 6)
        self.assertEqual(state["limit_up"], 5)

    def test_impact_only_applies_to_independent_hypothetical_exits(self):
        base = {"entry_price": 10.0, "h_price": 10.2, "a_net": 0.01}
        original = dict(base, h_reason="original_pop_exit")
        changed = R.with_impact([original], 20)[0]
        self.assertAlmostEqual(changed["h_net"], 10.2 / 10.0 - 1 - R.COST)
        independent = dict(base, h_reason="EXIT_TREND_BREAK")
        changed = R.with_impact([independent], 20)[0]
        self.assertAlmostEqual(changed["h_net"], 10.2 * 0.998 / 10.0 - 1 - R.COST)

    def test_locked_down_next_bar_is_not_a_fill(self):
        signal = {"close": 10.0}
        self.assertFalse(H.next_bar_sell_feasible(
            signal, {"open": 9.5, "high": 9.5, "low": 9.5}))
        self.assertTrue(H.next_bar_sell_feasible(
            signal, {"open": 9.8, "high": 10.1, "low": 9.7}))


if __name__ == "__main__":
    unittest.main()
