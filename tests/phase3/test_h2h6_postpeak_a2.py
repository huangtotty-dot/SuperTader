# -*- coding: utf-8 -*-
"""Stage 25 A2 独立账本、延迟变换与结构口径的定向回归。"""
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


CAL = ["2026-11-06", "2026-11-09", "2026-11-10", "2026-11-11",
       "2026-11-12", "2026-11-13", "2026-11-16"]


def sig(day, code="000001", trigger=False, temp=50.0, price=10.0,
        dev20=-0.02, gap=0.02):
    gate_trigger = bool(trigger)
    zone_trigger = gate_trigger and temp is not None and 40.0 <= temp < 60.0
    return {
        "code": code, "signal_date": day, "entry_date": day, "entry_price": price,
        "board": "测试", "dev20": dev20, "gap": gap, "open_gap": 0.01,
        "temperature_date": day, "prod_temp": temp,
        "gates": {a.GATE_KEY: {
            "field": "sent_ma", "variant": "slope1", "trigger": gate_trigger,
            "value": temp, "trigger_by_zone": {a.ZONE: zone_trigger},
        }},
    }


def bars(codes=("000001",), calendar=CAL, price=10.0):
    return {code: {day: {"date": day, "open": price, "high": price + 0.1,
                         "low": price - 0.1, "close": price}
                   for day in calendar} for code in codes}


def prepare(raw, market_bars, arm, calendar=CAL, config=a.LedgerConfig()):
    originals = a.normalize_signals(raw)
    transformed, exclusions = a.build_arm_signals(originals, market_bars, calendar, arm)
    result = a.simulate_portfolio(
        transformed, market_bars, calendar, arm, start_date=calendar[0], end_date=calendar[-1],
        original_count=len(originals),
        triggered_original_count=sum(s["primary_trigger"] for s in originals),
        exclusions=exclusions, config=config)
    return originals, transformed, exclusions, result


class PrimaryVariantTests(unittest.TestCase):
    def test_primary_variant_unique_and_other_gates_not_propagated(self):
        raw = sig(CAL[0])
        raw["gates"]["comp|strict"] = {"trigger": True, "value": 50}
        normalized = a.normalize_signals([raw])
        self.assertEqual(a.GATE_KEY, "sent_ma|slope1")
        self.assertEqual(a.ZONE, "mid60")
        self.assertEqual(a.ARMS, ("baseline", "A2a_half_entry", "A2b_delay_one_session"))
        self.assertEqual(list(normalized[0]["gates"]), [a.GATE_KEY])
        self.assertEqual(normalized[0]["source_signal_id"], f"{CAL[0]}|000001")

    def test_mid60_exact_boundaries_and_na(self):
        for value, expected in ((39.999, False), (40.0, True),
                                (59.999, True), (60.0, False), (None, False)):
            with self.subTest(value=value):
                self.assertEqual(a.primary_trigger(sig(CAL[0], trigger=True, temp=value)), expected)


class DelayTransformTests(unittest.TestCase):
    def test_exact_weekend_shift_preserves_original_identity_and_attributes(self):
        original = sig(CAL[0], trigger=True, temp=50, price=9.5, dev20=-0.08, gap=0.07)
        market = bars()
        market["000001"][CAL[1]]["open"] = 10.25
        _, transformed, exclusions, _ = prepare([original], market, "A2b_delay_one_session")
        self.assertEqual(exclusions, [])
        rec = transformed[0]
        self.assertEqual(rec["original_entry_date"], "2026-11-06")  # 周五
        self.assertEqual(rec["entry_date"], "2026-11-09")          # 精确下周一
        self.assertEqual(rec["original_entry_price"], 9.5)
        self.assertEqual(rec["entry_price"], 10.25)
        self.assertEqual(rec["source_signal_id"], "2026-11-06|000001")
        self.assertEqual(rec["execution_signal_id"], "2026-11-06|000001|delayed1")
        self.assertEqual((rec["prod_temp"], rec["dev20"], rec["gap"]), (50, -0.08, 0.07))
        self.assertEqual(rec["delay_sessions"], 1)

    def test_missing_next_open_excludes_without_later_date_or_close_substitution(self):
        market = bars()
        market["000001"].pop(CAL[1])
        market["000001"][CAL[2]]["open"] = 99.0
        _, transformed, exclusions, result = prepare(
            [sig(CAL[0], trigger=True)], market, "A2b_delay_one_session")
        self.assertEqual(transformed, [])
        self.assertEqual(exclusions[0]["reason"], "missing_next_session_open")
        self.assertEqual(exclusions[0]["intended_entry_date"], CAL[1])
        self.assertEqual(result["summary"]["executed_entries"], 0)
        self.assertEqual(result["summary"]["execution_rate_denominator"], 1)

    def test_right_boundary_excludes_and_keeps_original_denominator(self):
        raw = [sig(CAL[0], code="000001"), sig(CAL[-1], code="000002", trigger=True)]
        _, transformed, exclusions, result = prepare(raw, bars(("000001", "000002")),
                                                       "A2b_delay_one_session")
        self.assertEqual([s["code"] for s in transformed], ["000001"])
        self.assertEqual(exclusions[0]["reason"], "right_boundary_no_next_session")
        self.assertIsNone(exclusions[0]["intended_entry_date"])
        self.assertEqual(result["summary"]["execution_rate_denominator"], 2)
        self.assertEqual(result["summary"]["entry_execution_rate_pct"], 50.0)

    def test_consecutive_triggers_each_shift_once_not_recursively(self):
        raw = [sig(CAL[0], trigger=True), sig(CAL[1], trigger=True)]
        _, transformed, exclusions, _ = prepare(raw, bars(), "A2b_delay_one_session")
        self.assertEqual(exclusions, [])
        self.assertEqual([s["entry_date"] for s in transformed], [CAL[1], CAL[2]])
        self.assertEqual([s["delay_sessions"] for s in transformed], [1, 1])
        self.assertEqual([s["original_entry_date"] for s in transformed], [CAL[0], CAL[1]])

    def test_same_code_collision_unshifted_wins_and_delayed_id_not_overwritten(self):
        delayed = sig(CAL[0], trigger=True, gap=0.09)
        original = sig(CAL[1], trigger=False, gap=0.01)
        _, transformed, exclusions, result = prepare([delayed, original], bars(),
                                                       "A2b_delay_one_session")
        self.assertEqual(len(transformed), 1)
        self.assertEqual(transformed[0]["source_signal_id"], f"{CAL[1]}|000001")
        self.assertFalse(transformed[0]["delayed"])
        self.assertEqual(exclusions[0]["reason"], "collision_skip")
        self.assertEqual(exclusions[0]["source_signal_id"], f"{CAL[0]}|000001")
        self.assertEqual(exclusions[0]["execution_signal_id"], f"{CAL[0]}|000001|delayed1")
        self.assertEqual(result["summary"]["execution_rate_denominator"], 2)


class BudgetAndFeeTests(unittest.TestCase):
    def test_a2a_half_single_cap_not_half_of_final_available_cap(self):
        config = a.LedgerConfig(capital=1_000_000.0)
        triggered = sig(CAL[0], trigger=True)
        other = sig(CAL[0], code="000002", trigger=False)
        market = bars(("000001", "000002"))
        _, _, _, half = prepare([triggered, other], market, "A2a_half_entry", config=config)
        _, _, _, base = prepare([triggered, other], market, "baseline", config=config)
        half_buys = {e["code"]: e for e in half["events"] if e["side"] == "BUY"}
        base_buys = {e["code"]: e for e in base["events"] if e["side"] == "BUY"}
        self.assertEqual(half_buys["000001"]["single_cap"], 50000.0)
        self.assertEqual(half_buys["000001"]["qty"], 5000)  # 不是2500
        self.assertEqual(half_buys["000002"]["qty"], 10000)
        self.assertEqual(base_buys["000001"]["qty"], 10000)

    def test_cap_uses_daily_left_and_cash_without_second_halving(self):
        config = a.LedgerConfig()
        self.assertEqual(a.buy_cap(True, 30000.0, 100000.0, config, "A2a_half_entry"), 30000.0)
        self.assertEqual(a.buy_cap(True, 100000.0, 20000.0, config, "A2a_half_entry"), 19000.0)
        self.assertEqual(a.buy_cap(False, 100000.0, 20000.0, config, "A2a_half_entry"), 19000.0)

    def test_daily_gross_budget_shared_in_order(self):
        config = a.LedgerConfig(capital=1_000_000.0, daily_budget=150000.0)
        raw = [sig(CAL[0], code=f"00000{i}", gap=0.05 - i * 0.01) for i in range(1, 4)]
        market = bars(tuple(s["code"] for s in raw))
        _, _, _, result = prepare(raw, market, "baseline", config=config)
        buys = [e for e in result["events"] if e["side"] == "BUY"]
        self.assertEqual([e["qty"] for e in buys], [10000, 5000])
        self.assertEqual([e["gross"] for e in buys], [100000.0, 50000.0])
        self.assertEqual(buys[-1]["daily_left_after"], 0.0)
        self.assertTrue(any(e["side"] == "BUY_SKIP" and e["reason"] == "daily_budget_exhausted"
                            for e in result["events"]))

    def test_cash_headroom_lot_rounding_and_exact_buy_fee(self):
        config = a.LedgerConfig(capital=60000.0)
        raw = [sig(CAL[0], price=100.0)]
        market = bars(price=100.0)
        _, _, _, result = prepare(raw, market, "baseline", config=config)
        buy = next(e for e in result["events"] if e["side"] == "BUY")
        self.assertEqual(buy["cap"], 57000.0)  # cash*0.95
        self.assertEqual(buy["qty"], 500)      # 600股会超过95%帽
        self.assertEqual(buy["gross"], 50000.0)
        self.assertAlmostEqual(buy["fee"], 50000.0 * FEE_BUY_STOCK)
        self.assertAlmostEqual(result["daily"][0]["cash"],
                               60000.0 - 50000.0 * (1.0 + FEE_BUY_STOCK))
        self.assertGreaterEqual(min(row["cash"] for row in result["daily"]), 0.0)


class CorrectedT1LedgerTests(unittest.TestCase):
    def test_cross_day_add_stop_sells_only_preexisting_qty(self):
        market = bars()
        market["000001"][CAL[1]]["close"] = 9.0
        raw = [sig(CAL[0], dev20=-0.08), sig(CAL[1], dev20=-0.08)]
        _, _, _, result = prepare(raw, market, "baseline")
        sells = [e for e in result["events"] if e["side"] == "SELL" and e["date"] == CAL[1]]
        self.assertEqual(len(sells), 1)
        sell = sells[0]
        self.assertEqual(sell["reason"], "sl5_deep")
        self.assertEqual(sell["position_qty_before"], 20000)
        self.assertEqual(sell["today_buy_qty"], 10000)
        self.assertEqual(sell["sellable_qty_before"], 10000)
        self.assertEqual(sell["qty"], 10000)
        self.assertEqual(sell["remaining_qty"], 10000)
        self.assertEqual(sell["remaining_today_buy_qty"], 10000)

    def test_cross_day_add_expiry_sells_only_preexisting_qty(self):
        # prod_temp=50 -> hold=5；第二个信号正好在首次入场后的第5个交易日加仓。
        raw = [sig(CAL[0]), sig(CAL[5])]
        _, _, _, result = prepare(raw, bars(), "baseline")
        sells = [e for e in result["events"] if e["side"] == "SELL" and e["date"] == CAL[5]]
        self.assertEqual(len(sells), 1)
        sell = sells[0]
        self.assertEqual(sell["reason"], "horizon_expired")
        self.assertEqual(sell["position_qty_before"], 20000)
        self.assertEqual(sell["today_buy_qty"], 10000)
        self.assertEqual(sell["qty"], 10000)
        self.assertEqual(sell["remaining_qty"], 10000)

    def test_morning_pop_sell_then_same_day_rebuy_is_allowed(self):
        market = bars()
        market["000001"][CAL[1]] = {"date": CAL[1], "open": 10.4, "high": 10.4,
                                     "low": 10.3, "close": 10.4}
        raw = [sig(CAL[0]), sig(CAL[1], price=10.4)]
        _, _, _, result = prepare(raw, market, "baseline")
        day_events = [e for e in result["events"]
                      if e["date"] == CAL[1] and e["side"] in ("SELL", "BUY")]
        self.assertEqual([e["side"] for e in day_events], ["SELL", "BUY"])
        self.assertEqual(day_events[0]["reason"], "pop_sell")
        self.assertEqual(day_events[1]["today_buy_qty_after"], 9600)  # 10.4元时向下整手

    def test_delayed_exit_reanchors_to_actual_execution_date(self):
        raw = [sig(CAL[0], trigger=True, temp=40.0)]  # hold=3
        _, transformed, _, result = prepare(raw, bars(), "A2b_delay_one_session")
        self.assertEqual(transformed[0]["entry_date"], CAL[1])
        exits = [e for e in result["events"] if e["side"] == "SELL"]
        self.assertEqual(len(exits), 1)
        self.assertEqual(exits[0]["reason"], "horizon_expired")
        self.assertEqual(exits[0]["date"], CAL[4])  # 实际 CAL[1] 后第3日，而非原日重锚
        self.assertEqual(result["roundtrips"][0]["entry_date"], CAL[1])
        self.assertEqual(result["roundtrips"][0]["holding_sessions"], 3)

    def test_missing_exit_bars_keep_position_open(self):
        market = bars()
        market["000001"] = {CAL[0]: market["000001"][CAL[0]]}
        _, _, _, result = prepare([sig(CAL[0])], market, "baseline")
        self.assertEqual(result["summary"]["complete_roundtrips"], 0)
        self.assertEqual(result["summary"]["tail_censored"], 1)
        self.assertTrue(all(row["open_positions"] == 1 for row in result["daily"]))
        self.assertGreater(result["summary"]["counts"].get("exit_bar_missing_keep_open", 0), 0)

    def test_tail_censored_not_counted_as_complete_roundtrip(self):
        _, _, _, result = prepare([sig(CAL[-1])], bars(), "baseline")
        self.assertEqual(result["summary"]["complete_roundtrips"], 0)
        self.assertEqual(result["summary"]["tail_censored"], 1)
        self.assertTrue(result["tail_positions"][0]["censored"])
        self.assertEqual(result["tail_positions"][0]["censor_date"], CAL[-1])


class WindowAndEvidenceTests(unittest.TestCase):
    def test_all_arms_use_identical_fixed_window(self):
        raw = [sig(CAL[0], trigger=True)]
        market = bars()
        results = []
        for arm in a.ARMS:
            *_, result = prepare(raw, market, arm)
            results.append(result)
        dates = [[row["date"] for row in result["daily"]] for result in results]
        self.assertTrue(all(rows == CAL for rows in dates))
        self.assertEqual(results[0]["summary"]["window"], results[1]["summary"]["window"])
        self.assertEqual(results[1]["summary"]["window"], results[2]["summary"]["window"])
        self.assertEqual(results[0]["events"][0]["date"], CAL[0])
        delayed_buys = [e for e in results[2]["events"] if e["side"] == "BUY"]
        self.assertEqual(delayed_buys[0]["date"], CAL[1])

    def test_zero_trigger_is_explicit_no_evidence_and_mechanical_delta_zero(self):
        originals = a.normalize_signals([sig(CAL[0]), sig(CAL[1], code="000002")])
        data = {"layer": "recent", "originals": originals,
                "bars": bars(("000001", "000002")),
                "window": {"start": CAL[0], "end": CAL[-1]}}
        arms_doc, _, _ = a.run_layer(data, CAL)
        self.assertEqual(arms_doc["primary_trigger_count"], 0)
        self.assertEqual(arms_doc["evidence_status"], "no_evidence_zero_trigger")
        self.assertIn("无证据", arms_doc["evidence_note"])
        for arm in a.ARMS:
            self.assertEqual(arms_doc["arms"][arm]["summary"]["evidence_status"],
                             "no_evidence_zero_trigger")
            self.assertFalse(arms_doc["arms"][arm]["summary"]["production_gate"])
        for delta in arms_doc["deltas"].values():
            self.assertAlmostEqual(delta["net_pnl_delta"], 0.0)
            self.assertAlmostEqual(delta["mdd_delta_pp"], 0.0)


if __name__ == "__main__":
    unittest.main()
