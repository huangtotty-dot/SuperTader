# -*- coding: utf-8 -*-
"""W50 gap 排序离线研究的纯函数定向测试；不读生产状态、不写研究产物。"""
from __future__ import annotations

import importlib.util
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "scripts" / "experiment" / "gap_range_ordering_w50.py"
SPEC = importlib.util.spec_from_file_location("gap_range_ordering_w50", MODULE_PATH)
w50 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(w50)


def bar(open_=9.0, high=11.0, low=8.0, close=10.0, volume=1000):
    return {"open": open_, "high": high, "low": low, "close": close, "volume": volume}


class GapDefinitionTests(unittest.TestCase):
    def test_gap_uses_1000_close_not_open_gap(self):
        # open/prev-1=10%，10:00 close/prev-1=5%；必须取后者。
        self.assertAlmostEqual(w50.gap_at_1000(10.5, 10.0), 0.05)
        self.assertNotAlmostEqual(w50.gap_at_1000(10.5, 10.0), 0.10)

    def test_zero_and_negative_gap_are_not_near_flat_open_guard(self):
        self.assertFalse(w50.near_flat_open_guard(0.0))
        self.assertFalse(w50.near_flat_open_guard(-0.0001))
        self.assertTrue(w50.near_flat_open_guard(0.0005))
        self.assertFalse(w50.near_flat_open_guard(0.001))

    def test_baseline_min_gap_zero_adds_no_filter(self):
        self.assertEqual(w50.BASELINE_MIN_GAP, 0.0)
        self.assertTrue(w50.passes_sensitivity_gap(-0.02, 0.0))
        self.assertTrue(w50.passes_sensitivity_gap(0.0, 0.0))
        self.assertFalse(w50.passes_sensitivity_gap(0.0009, 0.001))
        self.assertEqual(w50.PREREGISTERED_SENSITIVITY, (0.001, 0.002))

    def test_original_gap_not_held_reason_is_verbatim(self):
        reason = "gap_not_held(low<prev_close)"
        rows = w50.original_exclusions("2026-12-08", [
            {"code": "A", "reason": reason, "gap": -0.01},
            {"code": "B", "reason": "ok", "gap": 0.02},
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"], reason)
        self.assertEqual(rows[0]["original_reason"], reason)
        self.assertIn("未套用 min_gap", rows[0]["detail"])


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.pool = [
            {"code": "000002", "gap": 0.03},
            {"code": "000001", "gap": 0.03},
            {"code": "000003", "gap": -0.01},
            {"code": "000004", "gap": 0.04},
            {"code": "000005", "gap": 0.02},
        ]

    def test_same_pool_two_arms_top4_and_code_tiebreak(self):
        result = w50.select_arms(self.pool, top_n=4)
        self.assertEqual([r["code"] for r in result[w50.ARMS[0]]],
                         ["000003", "000005", "000001", "000002"])
        self.assertEqual([r["code"] for r in result[w50.ARMS[1]]],
                         ["000004", "000001", "000002", "000005"])
        # 不原地修改同一合格池。
        self.assertEqual(self.pool[0]["code"], "000002")
        self.assertNotIn("selection_rank", self.pool[0])

    def test_missing_any_qualified_bar_blocks_entire_ranking(self):
        stocks = [{"code": "A", "reason": "ok"}, {"code": "B", "reason": "ok"}]
        with self.assertRaises(w50.InsufficientData):
            w50.reconstruct_pool(stocks, {"A": 10, "B": 10}, {"A": bar()})

    def test_reconstruction_recomputes_not_stored_gap(self):
        stocks = [{"code": "A", "reason": "ok", "gap": 99.0}]
        rows = w50.reconstruct_pool(stocks, {"A": 10}, {"A": bar(close=10.5)})
        self.assertAlmostEqual(rows[0]["gap"], 0.05)


class ExitTests(unittest.TestCase):
    def test_d1_pop_uses_e1_not_next_day_full_high(self):
        # E0 全日 high=99 不在函数输入中；E1 high=10.2 未达 +3%。
        e1 = bar(open_=10.0, high=10.2, low=9.9, close=10.1)
        decision = w50.d1_pop_decision(10.0, e1, temp=50)
        self.assertEqual(decision["reason"], "hold")
        e0_full_day_high = 99.0
        self.assertGreaterEqual(e0_full_day_high, 10.3)
        self.assertNotEqual(decision["reason"], "pop_sell")

    def test_d1_pop_trigger_and_fill_both_from_e1(self):
        e1 = bar(open_=10.0, high=10.4, low=9.9, close=10.2)
        decision = w50.d1_pop_decision(10.0, e1, temp=50)
        self.assertEqual(decision["reason"], "pop_sell")
        self.assertEqual(decision["trigger_high"], 10.4)
        self.assertEqual(decision["exit_price"], 10.2)

    def test_t1_precedes_stop_and_expiry(self):
        decision = w50.close_exit_decision(
            "2026-12-11", "2026-12-11", 10.0, 1.0, 99, -0.2, temp=20)
        self.assertEqual(decision["reason"], "t1_same_day")
        self.assertIsNone(decision["exit_price"])

    def test_expiry_precedes_deep_stop_after_t1(self):
        decision = w50.close_exit_decision(
            "2026-12-08", "2026-12-15", 10.0, 8.0, 5, -0.2, temp=50)
        self.assertEqual(decision["reason"], "horizon_expired")


class AccountingTests(unittest.TestCase):
    def test_lot_cash_headroom_and_fee_reconciliation(self):
        selected = [{"code": "A", "gap": 0.01, "entry_price": 9.0,
                     "entry_bar": bar(open_=9, high=9.2, low=8.8, close=9)}]
        rows, cash_after = w50.allocate_entries(selected, 1000.0)
        self.assertEqual(rows[0]["qty"], 100)  # floor(950/9/100)*100
        self.assertAlmostEqual(rows[0]["buy_notional"], 900.0)
        self.assertAlmostEqual(rows[0]["entry_fee"], 900.0 * 0.0000954)
        self.assertAlmostEqual(float(cash_after), 100.0 - 900.0 * 0.0000954)
        self.assertGreaterEqual(cash_after, Decimal(0))
        self.assertEqual(rows[0]["cash_after"], float(cash_after))

    def test_below_min_lot_does_not_change_cash(self):
        selected = [{"code": "A", "gap": 0.01, "entry_price": 20.0,
                     "entry_bar": bar(open_=20, high=21, low=19, close=20)}]
        rows, cash_after = w50.allocate_entries(selected, 1000.0)
        self.assertEqual(rows[0]["entry_status"], "below_min_lot")
        self.assertEqual(rows[0]["qty"], 0)
        self.assertEqual(cash_after, Decimal("1000.0"))

    def test_one_price_bar_is_not_assumed_executable(self):
        selected = [{"code": "A", "gap": 0.1, "entry_price": 11.0,
                     "entry_bar": bar(open_=11, high=11, low=11, close=11)}]
        rows, _ = w50.allocate_entries(selected, 100000.0)
        self.assertEqual(rows[0]["entry_status"], "one_price_bar_unexecutable")
        self.assertEqual(rows[0]["qty"], 0)

    def test_open_trade_is_censored_not_zero_pnl(self):
        trade = w50.open_censored_trade({"code": "A", "entry_status": "filled"})
        self.assertEqual(trade["round_trip_status"], "censored")
        self.assertIsNone(trade["net_pnl"])
        self.assertIsNone(trade["net_return_pct"])
        self.assertNotEqual(trade["net_pnl"], 0)

    def test_mdd_is_na_when_any_required_equity_missing(self):
        self.assertIsNone(w50.maximum_drawdown([100.0, None, 90.0]))
        self.assertIsNone(w50.maximum_drawdown([]))
        self.assertAlmostEqual(w50.maximum_drawdown([100.0, 110.0, 99.0]), 0.1)

    def test_production_gate_and_decisions_are_fail_closed(self):
        self.assertFalse(w50.PRODUCTION_GATE)
        self.assertFalse(w50.SET_PRODUCTION_MIN_GAP)
        self.assertFalse(w50.APPROVE_ORDERING_CHANGE)


if __name__ == "__main__":
    unittest.main()
