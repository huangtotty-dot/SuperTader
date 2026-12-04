# -*- coding: utf-8 -*-
"""修正 B 账本、六变体、EOD 因果与 A2 baseline 等价回归。"""
from __future__ import annotations

import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
for _path in (str(ROOT), str(ROOT / "execution" / "auto")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK  # noqa: E402
from scripts.experiment import h2h6_postpeak_a2 as a  # noqa: E402
from scripts.experiment import h6_postpeak_b_corrected as b  # noqa: E402


CAL = ["2026-11-06", "2026-11-09", "2026-11-10", "2026-11-11",
       "2026-11-12", "2026-11-13", "2026-11-16"]


def sig(day, code="000001", temp=50.0, price=10.0, dev20=-0.02, gap=0.02):
    return {
        "code": code, "signal_date": day, "entry_date": day, "entry_price": price,
        "board": "测试", "dev20": dev20, "gap": gap, "open_gap": 0.01,
        "temperature_date": day, "prod_temp": temp,
        "gates": {a.GATE_KEY: {"field": "sent_ma", "variant": "slope1",
                                  "trigger": False, "value": temp,
                                  "trigger_by_zone": {a.ZONE: False}}},
    }


def bars(codes=("000001",), calendar=CAL, prices=None):
    prices = prices or {}
    out = {}
    for code in codes:
        price = prices.get(code, 10.0)
        out[code] = {day: {"date": day, "open": price, "high": price + 0.1,
                           "low": price - 0.1, "close": price} for day in calendar}
    return out


def states(trigger_dates=(), value=50.0, variant="slope1"):
    return {day: {"date": day, "field": "sent_ma", "variant": variant,
                  "trigger": day in trigger_dates, "value": value} for day in CAL}


def run(raw, market, arm="B_half", gate_states=None, zone="all", calendar=CAL,
        config=a.LedgerConfig()):
    originals = a.normalize_signals(raw)
    return b.simulate_b_portfolio(originals, market, calendar, arm,
                                  gate_states or {}, zone, calendar[0], calendar[-1], config)


class VariantAndCausalityTests(unittest.TestCase):
    def test_exact_six_preregistered_variants_all_execute(self):
        expected = [("all", "slope5"), ("mid60", "slope1"), ("mid60", "strict"),
                    ("mid70", "slope1"), ("mid70", "slope5"), ("mid70", "strict")]
        self.assertEqual([(v["zone"], v["variant"]) for v in b.VARIANTS], expected)
        self.assertEqual(len({b.variant_id(v) for v in b.VARIANTS}), 6)
        market = bars()
        for spec in b.VARIANTS:
            with self.subTest(variant=b.variant_id(spec)):
                gate_states = states((CAL[0],), value=50.0, variant=spec["variant"])
                half = run([sig(CAL[0])], market, "B_half", gate_states, spec["zone"])
                full = run([sig(CAL[0])], market, "B_full", gate_states, spec["zone"])
                self.assertEqual(half["summary"]["reduction_events"], 1)
                self.assertEqual(full["summary"]["reduction_events"], 1)
                self.assertEqual(half["reductions"][0]["gate_source_date"], CAL[0])
                self.assertEqual(full["reductions"][0]["qty"], 10000)

    def test_eod_only_acts_next_session_and_zone_is_causal(self):
        gate_states = states((CAL[0],), value=65.0)
        gate_states[CAL[1]]["trigger"] = False
        action = b.lagged_action(CAL, gate_states, CAL[1], "mid70")
        self.assertTrue(action["trigger"])
        self.assertEqual(action["source_date"], CAL[0])
        # 同一 T 日当前值不得反向影响 T；mid60 对 T-1 的65也不触发。
        self.assertFalse(b.lagged_action(CAL, gate_states, CAL[1], "mid60")["trigger"])
        self.assertFalse(b.lagged_action(CAL, gate_states, CAL[0], "all")["trigger"])
        self.assertFalse(b.zone_ok(None, "all"))
        self.assertTrue(b.zone_ok(69.999, "mid70"))
        self.assertFalse(b.zone_ok(70.0, "mid70"))


class BaselineEquivalenceTests(unittest.TestCase):
    def test_b_baseline_is_equivalent_to_a2_corrected_ledger(self):
        # 包含跨日同码加仓，确保比较确实经过修正 T+1 账本。
        market = bars()
        market["000001"][CAL[1]]["close"] = 9.0
        raw = [sig(CAL[0], dev20=-0.08), sig(CAL[1], dev20=-0.08),
               sig(CAL[0], code="000002")]
        market["000002"] = bars(("000002",))["000002"]
        originals = a.normalize_signals(raw)
        new, comparison = b.baseline_equivalence(originals, market, CAL, CAL[0], CAL[-1])
        self.assertTrue(comparison["passed"], comparison["issues"])
        self.assertEqual(comparison["issue_count"], 0)
        self.assertEqual(comparison["max_daily_numeric_abs_diff"], 0.0)
        self.assertEqual(comparison["max_event_fee_abs_diff"], 0.0)
        reference = a.simulate_portfolio(originals, market, CAL, "baseline",
                                         start_date=CAL[0], end_date=CAL[-1])
        self.assertAlmostEqual(new["summary"]["net_pnl"], reference["summary"]["net_pnl"])
        self.assertEqual(new["summary"]["complete_roundtrips"],
                         reference["summary"]["complete_roundtrips"])


class BReductionLedgerTests(unittest.TestCase):
    def test_b_half_precedes_new_buy_t1_fee_and_cash_are_exact(self):
        raw = [sig(CAL[0]), sig(CAL[1])]
        result = run(raw, bars(), "B_half", states((CAL[0],)))
        reductions = result["reductions"]
        self.assertEqual(len(reductions), 1)
        reduction = reductions[0]
        self.assertEqual(reduction["date"], CAL[1])
        self.assertEqual(reduction["qty"], 5000)
        self.assertEqual(reduction["position_qty_before"], 10000)
        self.assertEqual(reduction["today_buy_qty"], 0)
        self.assertEqual(reduction["sellable_qty_before"], 10000)
        self.assertAlmostEqual(reduction["fee"], 50000.0 * FEE_SELL_STOCK)
        day_events = [e for e in result["events"] if e["date"] == CAL[1]
                      and e["side"] in ("SELL", "BUY")]
        self.assertEqual([e["side"] for e in day_events], ["SELL", "BUY"])
        self.assertEqual(day_events[1]["today_buy_qty_after"], 10000)
        day = next(row for row in result["daily"] if row["date"] == CAL[1])
        expected_cash = (a.CAPITAL - 100000.0 * (1 + FEE_BUY_STOCK)
                         + 50000.0 * (1 - FEE_SELL_STOCK)
                         - 100000.0 * (1 + FEE_BUY_STOCK))
        self.assertAlmostEqual(day["cash"], expected_cash)
        self.assertEqual(day["today_buy_qty"], 10000)
        self.assertEqual(day["sellable_qty_eod"], 5000)
        self.assertTrue(all(row["cash"] >= 0 for row in result["daily"]))

    def test_half_rounds_down_to_lot_and_below_one_lot_skips(self):
        raw = [sig(CAL[0], code="000001", price=300.0),
               sig(CAL[0], code="000002", price=1000.0)]
        market = bars(("000001", "000002"), prices={"000001": 300.0, "000002": 1000.0})
        result = run(raw, market, "B_half", states((CAL[0],)))
        reductions = {e["code"]: e for e in result["reductions"]}
        self.assertEqual(reductions["000001"]["position_qty_before"], 300)
        self.assertEqual(reductions["000001"]["qty"], 100)  # 150股向下100股
        self.assertEqual(reductions["000001"]["remaining_qty"], 200)
        self.assertNotIn("000002", reductions)             # 100股减半不足一手
        self.assertEqual(result["summary"]["counts"].get("B_below_one_lot"), 1)
        self.assertEqual(result["summary"]["independent_action_days"], 1)

    def test_consecutive_half_uses_actual_remaining_not_virtual_original_qty(self):
        result = run([sig(CAL[0])], bars(), "B_half", states((CAL[0], CAL[1])))
        reductions = result["reductions"]
        self.assertEqual([e["date"] for e in reductions], [CAL[1], CAL[2]])
        self.assertEqual([e["position_qty_before"] for e in reductions], [10000, 5000])
        self.assertEqual([e["qty"] for e in reductions], [5000, 2500])
        self.assertEqual([e["remaining_qty"] for e in reductions], [5000, 2500])
        self.assertEqual(result["summary"]["triggered_action_days"], 2)
        self.assertEqual(result["summary"]["independent_action_days"], 2)

    def test_full_does_not_repeat_after_position_is_closed(self):
        result = run([sig(CAL[0])], bars(), "B_full", states((CAL[0], CAL[1])))
        self.assertEqual(len(result["reductions"]), 1)
        self.assertEqual(result["reductions"][0]["qty"], 10000)
        self.assertEqual(result["summary"]["triggered_action_days"], 2)
        self.assertEqual(result["summary"]["independent_action_days"], 1)
        self.assertEqual(result["summary"]["complete_roundtrips"], 1)
        self.assertEqual(result["roundtrips"][0]["reason"], "B_full")
        self.assertFalse(any(e["side"] == "SELL" and e["date"] == CAL[2]
                             for e in result["events"]))

    def test_remaining_position_continues_tcombo_and_roundtrip_fees_reconcile(self):
        result = run([sig(CAL[0], temp=40.0)], bars(), "B_half", states((CAL[0],)))
        self.assertEqual(len(result["reductions"]), 1)
        expiry = [e for e in result["events"]
                  if e["side"] == "SELL" and e["reason"] == "horizon_expired"]
        self.assertEqual(len(expiry), 1)
        self.assertEqual(expiry[0]["date"], CAL[3])  # 首次入场后第3个市场交易日
        self.assertEqual(expiry[0]["qty"], 5000)
        self.assertEqual(result["summary"]["complete_roundtrips"], 1)
        rt = result["roundtrips"][0]
        expected = (rt["sell_gross"] - rt["sell_fee"] - rt["buy_gross"] - rt["buy_fee"])
        self.assertAlmostEqual(rt["net_pnl"], expected)
        self.assertAlmostEqual(rt["sell_fee"],
                               100000.0 * FEE_SELL_STOCK)  # 两次各5000股、同价

    def test_independent_action_day_deduplicates_multiple_stocks(self):
        raw = [sig(CAL[0], code="000001"), sig(CAL[0], code="000002")]
        result = run(raw, bars(("000001", "000002")), "B_half", states((CAL[0],)))
        self.assertEqual(result["summary"]["reduction_events"], 2)
        self.assertEqual(result["summary"]["independent_action_days"], 1)
        self.assertEqual(result["summary"]["independent_action_day_dates"], [CAL[1]])
        self.assertEqual({e["action_id"] for e in result["reductions"]}, {f"B_half|{CAL[1]}"})

    def test_partial_reduction_at_tail_is_censored_not_complete(self):
        calendar = CAL[:2]
        raw = [sig(CAL[0])]
        result = run(raw, bars(calendar=calendar), "B_half",
                     states((CAL[0],)), calendar=calendar)
        self.assertEqual(result["summary"]["reduction_events"], 1)
        self.assertEqual(result["summary"]["complete_roundtrips"], 0)
        self.assertEqual(result["summary"]["tail_censored"], 1)
        self.assertEqual(result["summary"]["tail_censored_qty"], 5000)
        self.assertTrue(result["tail_positions"][0]["censored"])
        self.assertEqual(result["tail_positions"][0]["censor_date"], CAL[1])


if __name__ == "__main__":
    unittest.main()
