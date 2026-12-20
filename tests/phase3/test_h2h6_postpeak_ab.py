# -*- coding: utf-8 -*-
"""H2/H6 离线对照的因果、费用与账本回归测试。"""
from __future__ import annotations

import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
for _path in (str(ROOT), str(ROOT / "execution" / "auto")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK  # noqa: E402
from oversold_gap_confirm.executor import layered_exit_params  # noqa: E402
from scripts.experiment import h2h6_postpeak_ab as h  # noqa: E402


class GateStateTests(unittest.TestCase):
    def rows(self, values):
        return [{"date": f"2026-11-{i + 1:02d}", "sent_ma": v}
                for i, v in enumerate(values)]

    def test_peak_confirmation_does_not_read_future(self):
        rows = self.rows([70, 80, 79, 100, 99])
        got = h.gate_states(rows, "sent_ma", "slope1")
        decline = got["2026-11-03"]
        self.assertTrue(decline["trigger"])
        self.assertEqual(decline["confirmed_peak"], 80)
        self.assertEqual(decline["postpeak_day"], 1)
        # 后一日 100 不得倒填成前一日的峰值。
        self.assertEqual(decline["confirmed_peak_date"], "2026-11-02")
        self.assertFalse(got["2026-11-04"]["trigger"])
        self.assertEqual(got["2026-11-05"]["confirmed_peak"], 100)

    def test_na_is_not_forward_filled_or_counted(self):
        got = h.gate_states(self.rows([80, 79, None, 78]), "sent_ma", "slope1")
        self.assertEqual(got["2026-11-02"]["postpeak_day"], 1)
        self.assertEqual(got["2026-11-03"]["status"], "na_no_fill")
        self.assertFalse(got["2026-11-03"]["trigger"])
        self.assertIsNone(got["2026-11-03"]["value"])
        self.assertIsNone(got["2026-11-03"]["postpeak_day"])
        self.assertEqual(got["2026-11-04"]["postpeak_day"], 2)

    def test_five_day_window_and_trough_reset(self):
        got = h.gate_states(self.rows([80, 79, 78, 77, 76, 75, 74]),
                            "sent_ma", "slope1")
        self.assertEqual(got["2026-11-06"]["postpeak_day"], 5)
        self.assertTrue(got["2026-11-06"]["trigger"])
        self.assertFalse(got["2026-11-07"]["in_postpeak"])
        self.assertFalse(got["2026-11-07"]["trigger"])
        reset = h.gate_states(self.rows([80, 79, 25, 78]), "sent_ma", "slope1")
        self.assertEqual(reset["2026-11-03"]["status"], "trough_reset")
        self.assertFalse(reset["2026-11-04"]["in_postpeak"])

    def test_all_three_variants(self):
        values = [70, 71, 72, 73, 74, 75, 76, 70, 69]
        rows = self.rows(values)
        slope1 = h.gate_states(rows, "sent_ma", "slope1")
        slope5 = h.gate_states(rows, "sent_ma", "slope5")
        strict = h.gate_states(rows, "sent_ma", "strict")
        self.assertTrue(slope1["2026-11-08"]["trigger"])
        self.assertTrue(slope5["2026-11-08"]["trigger"])
        # 11-08 只有第一天下降；11-09 才满足连续两日下降且距峰≥5。
        self.assertFalse(strict["2026-11-08"]["trigger"])
        self.assertTrue(strict["2026-11-09"]["trigger"])

    def test_t_combo_three_bands_unchanged(self):
        # 2026-12-20 owner 直投：pop 目标三档统一 -0.5%；hold/stop 分层不变
        self.assertEqual(layered_exit_params(40), (-0.005, 3, 0.03, True))
        self.assertEqual(layered_exit_params(50), (-0.005, 5, 0.05, False))
        self.assertEqual(layered_exit_params(61), (-0.005, 5, 0.05, False))
        self.assertEqual(layered_exit_params(None), (-0.005, 5, 0.05, False))

    def test_eod_only_changes_next_trading_day(self):
        calendar = ["2026-11-02", "2026-11-03", "2026-11-04"]
        states = {"2026-11-02": {"trigger": True, "value": 50, "in_postpeak": True},
                  "2026-11-03": {"trigger": True, "value": 50, "in_postpeak": True}}
        self.assertTrue(h.lagged_state(calendar, states, "2026-11-03")["trigger"])
        self.assertEqual(h.lagged_state(calendar, states, "2026-11-03")["source_date"],
                         "2026-11-02")
        # T 日自己的 EOD 不是 T 日早盘动作依据。
        direct_today = states["2026-11-03"]
        lagged = h.lagged_state(calendar, {"2026-11-02": {"trigger": False, "value": 50}},
                                "2026-11-03")
        self.assertTrue(direct_today["trigger"])
        self.assertFalse(lagged["trigger"])


class OutcomeAndClusterTests(unittest.TestCase):
    def setUp(self):
        self.calendar = ["2026-11-02", "2026-11-03", "2026-11-04",
                         "2026-11-05", "2026-11-06", "2026-11-09"]

    def sig(self, day="2026-11-02", code="000001"):
        return {"entry_date": day, "code": code, "entry_price": 10.0,
                "dev20": -0.02, "prod_temp": 50, "gap": 0.02, "board": "测试"}

    def bars(self):
        return {"000001": {d: {"date": d, "open": 10.0, "high": 10.2,
                                      "low": 9.9, "close": 10.1}
                           for d in self.calendar}}

    def test_tail_is_censored_not_complete_roundtrip(self):
        sig = self.sig(day="2026-11-09")
        oc = h.trade_outcome(sig, self.bars(), self.calendar)
        self.assertFalse(oc["closed"])
        self.assertTrue(oc["censored"])
        self.assertIsNone(oc["net_return"])

    def test_same_day_stocks_cluster_to_one_entry_day(self):
        rows = [{"entry_date": "2026-11-02", "net_pct": 2.0},
                {"entry_date": "2026-11-02", "net_pct": 4.0},
                {"entry_date": "2026-11-03", "net_pct": -1.0}]
        clusters = h.entry_day_clusters(rows, "net_pct")
        self.assertEqual(len(clusters), 2)
        self.assertEqual(clusters["2026-11-02"], 3.0)

    def test_expiry_fee_after_complete_roundtrip(self):
        oc = h.trade_outcome(self.sig(), self.bars(), self.calendar)
        self.assertTrue(oc["closed"])
        self.assertEqual(oc["reason"], "horizon_expired")
        expected = (10.1 * (1 - FEE_SELL_STOCK) - 10 * (1 + FEE_BUY_STOCK)) / 10
        self.assertAlmostEqual(oc["net_return"], expected)


class PortfolioLedgerTests(unittest.TestCase):
    def setUp(self):
        self.calendar = ["2026-11-02", "2026-11-03", "2026-11-04",
                         "2026-11-05", "2026-11-06", "2026-11-09", "2026-11-10"]
        self.key = "sent_ma|slope1"

    def sig(self, day, code, temp=50):
        return {"entry_date": day, "code": code, "entry_price": 10.0,
                "dev20": -0.02, "prod_temp": temp, "gap": 0.02, "board": "测试",
                "temperature_date": self.calendar[self.calendar.index(day) - 1]
                if self.calendar.index(day) > 0 else None,
                "gates": {self.key: {"trigger_by_zone": {"all": False, "mid60": False,
                                                          "mid70": False}}}}

    def bars(self, codes=("000001", "000002"), open_price=10.0):
        return {code: {d: {"date": d, "open": open_price, "high": 10.2,
                                  "low": 9.9, "close": 10.1} for d in self.calendar}
                for code in codes}

    def states(self, trigger_dates=()):
        return {d: {"trigger": d in trigger_dates, "value": 50,
                    "in_postpeak": d in trigger_dates} for d in self.calendar}

    def test_cash_lot_and_buy_fee_no_overdraft(self):
        result = h.simulate_portfolio([self.sig("2026-11-02", "000001")], self.bars(),
                                      self.calendar, self.states(), self.key, "baseline", "all")
        buy = next(e for e in result["events"] if e["side"] == "BUY")
        self.assertEqual(buy["qty"], 10000)  # 单票10万元 / 10元，100股整手
        self.assertAlmostEqual(buy["fee"], 100000 * FEE_BUY_STOCK)
        self.assertGreaterEqual(min(r["cash"] for r in result["daily"]), 0)

    def test_a_only_blocks_preregistered_trigger(self):
        blocked = self.sig("2026-11-02", "000001")
        allowed = self.sig("2026-11-02", "000002")
        blocked["gates"][self.key]["trigger_by_zone"]["all"] = True
        result = h.simulate_portfolio([blocked, allowed], self.bars(), self.calendar,
                                      self.states(), self.key, "A_no_buy", "all")
        self.assertEqual(result["summary"]["counts"]["A_blocked_signals"], 1)
        self.assertEqual(result["summary"]["executed_entries"], 1)
        self.assertFalse(any(e["side"] == "BUY" and e["code"] == "000001"
                             for e in result["events"]))

    def test_b_half_does_not_sell_same_day_new_buy(self):
        old = self.sig("2026-11-02", "000001")
        new = self.sig("2026-11-03", "000002")
        states = self.states(("2026-11-02",))
        result = h.simulate_portfolio([old, new], self.bars(), self.calendar,
                                      states, self.key, "B_half", "all")
        reductions = result["reductions"]
        self.assertEqual(len(reductions), 1)
        self.assertEqual(reductions[0]["code"], "000001")
        self.assertEqual(reductions[0]["qty"], 5000)
        self.assertFalse(any(e["code"] == "000002" for e in reductions))
        self.assertGreaterEqual(result["summary"]["counts"]["h6_action_days"], 1)

    def test_b_full_not_double_counted_and_fees_exact(self):
        sig = self.sig("2026-11-02", "000001", temp=70)  # pop5，10.2 高点不会先触发
        bars = self.bars(open_price=10.0)
        result = h.simulate_portfolio([sig], bars, self.calendar,
                                      self.states(("2026-11-02", "2026-11-03")),
                                      self.key, "B_full", "all")
        reductions = result["reductions"]
        self.assertEqual(len(reductions), 1)
        self.assertEqual(reductions[0]["qty"], 10000)
        self.assertEqual(reductions[0]["price"], 10.0)
        expected_cash = (h.CAPITAL - 100000 * (1 + FEE_BUY_STOCK)
                         + 10000 * 10.0 * (1 - FEE_SELL_STOCK))
        self.assertAlmostEqual(result["summary"]["final_equity"], expected_cash)
        self.assertEqual(result["summary"]["open_positions_tail"], 0)
        self.assertEqual(len(result["roundtrips"]), 1)


if __name__ == "__main__":
    unittest.main()
