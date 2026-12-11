"""hot_C臂研究员_W50 的纯内存单元测试；不读行情、不联网、不写文件。"""

from __future__ import annotations

import unittest
from pathlib import Path

from scripts.experiment.osc_hot_c_arm_w50 import (
    aggregate_sell_legs,
    build_hot_trade,
    compute_economics,
    estimate_sell_fee,
    paired_ci,
    resolve_temperatures,
    select_probe,
    summarize,
    temperature_class,
)


def batch(code="600000", date="2026-12-11", qty=100, price=10.0, fee=5.0):
    return {
        "batch_id": f"{date}_{code}", "code": code, "entry_date": date,
        "qty": qty, "entry_vwap": price, "entry_gross": qty * price,
        "entry_fee_actual": fee, "order_ids": [], "intent_ids": [], "buy_sources": [],
    }


def sell_leg(code, entry_date, qty, price, fee, date="2026-12-10", reason="horizon_expired"):
    return {
        "code": code, "entry_date": entry_date, "exit_date": date,
        "qty": qty, "price": price, "gross": qty * price,
        "fee_actual": fee, "reason": reason, "source": "memory",
    }


class HotCArmW50Tests(unittest.TestCase):
    def test_cross_day_add_on_uses_witness_not_inherited_temp(self):
        original = batch("605299", "2026-12-09", 200, 9.72)
        add_on = batch("605299", "2026-12-11", 700, 10.03)
        witness_a = batch("002327", "2026-12-11", 17600, 5.67)
        witness_b = batch("603908", "2026-12-11", 6200, 16.05)
        snapshots = [
            {"code": "605299", "entry_date": "2026-12-09", "qty": 200,
             "entry_price": 9.72, "temp": 48.0},
            # 当前聚合持仓：qty/entry_date/VWAP 均不能给第二笔直接赋值。
            {"code": "605299", "entry_date": "2026-12-09", "qty": 900,
             "entry_price": 9.9611, "temp": 48.0},
            {"code": "002327", "entry_date": "2026-12-11", "qty": 17600,
             "entry_price": 5.67, "temp": 64.2},
            {"code": "603908", "entry_date": "2026-12-11", "qty": 6200,
             "entry_price": 16.05, "temp": 64.2},
        ]
        resolved = {b["batch_id"]: b for b in resolve_temperatures(
            [original, add_on, witness_a, witness_b], snapshots)}
        self.assertEqual(resolved["2026-12-09_605299"]["temp"], 48.0)
        self.assertEqual(resolved["2026-12-11_605299"]["temp"], 64.2)
        self.assertEqual(resolved["2026-12-11_605299"]["temp_source"],
                         "same_day_direct_temp_witness")
        self.assertNotEqual(resolved["2026-12-11_605299"]["temp"], 48.0)

    def test_five_rmb_fee_floor(self):
        self.assertEqual(estimate_sell_fee(1000.0, 0.00121), 5.0)
        self.assertAlmostEqual(estimate_sell_fee(10000.0, 0.00121), 12.1)

    def test_missing_actual_sell_fee_is_na_not_zero(self):
        entry = batch("300892", "2026-12-03", 4700, 20.0, 20.5)
        actual = aggregate_sell_legs([
            sell_leg("300892", "2026-12-03", 4700, 21.0, None),
        ])
        result = compute_economics(entry, actual, 19.0, 0.00121)
        self.assertIsNone(result["a_net_rmb"])
        self.assertIsNone(result["a_net_return"])
        self.assertIsNone(result["delta_net_rmb"])
        self.assertIsNone(result["delta_pp"])
        self.assertIsNotNone(result["c_sell_fee_est"])

    def test_missing_entry_fee_propagates_na(self):
        entry = batch("X", "2026-12-03", 100, 10.0, None)
        actual = aggregate_sell_legs([
            sell_leg("X", "2026-12-03", 100, 11.0, 5.0),
        ])
        result = compute_economics(entry, actual, 10.5, 0.00121)
        self.assertIsNone(result["entry_cost"])
        self.assertIsNone(result["a_net_rmb"])
        self.assertIsNone(result["c_net_rmb"])
        self.assertIsNone(result["delta_pp"])

    def test_non_final_probe_is_excluded(self):
        entry = batch("600071", "2026-12-02", 200, 14.58)
        doc = {
            "date": "2026-12-03", "phase": "preliminary", "cutoff": "2026-12-03 10:00:00",
            "rows": [{"code": "600071", "entry_date": "2026-12-02", "qty": 200,
                      "px_10am_ref": 14.76, "n_bars": 29}],
        }
        result = select_probe([(Path("preplace_probe_2026-12-03.json"), doc)], entry)
        self.assertEqual(result["status"], "d1_non_final")

    def test_probe_qty_mismatch_is_rejected(self):
        entry = batch("600071", "2026-12-02", 200, 14.58)
        doc = {
            "date": "2026-12-03", "phase": "final", "cutoff": "2026-12-03 10:00:00",
            "rows": [{"code": "600071", "entry_date": "2026-12-02", "qty": 100,
                      "px_10am_ref": 14.76, "n_bars": 29}],
        }
        result = select_probe([(Path("preplace_probe_2026-12-03.json"), doc)], entry)
        self.assertEqual(result["status"], "d1_missing_row")

    def test_open_batch_before_d1_is_censored(self):
        entry = batch("002327", "2026-12-11", 17600, 5.67, 20.95)
        result = build_hot_trade(entry, [], [], 0.00121)
        self.assertEqual(result["status"], "censored_open")
        self.assertEqual(result["exclusion_reason"], "d1_horizon_pending")
        self.assertIsNone(result["d1_date"])
        self.assertNotIn("a_net_rmb", result)

    def test_partial_sell_legs_use_full_qty_vwap_and_fee_sum(self):
        legs = [
            sell_leg("300892", "2026-12-03", 2700, 21.860000610351562, 60.0),
            sell_leg("300892", "2026-12-03", 1900, 21.855870081030805, 50.0),
            sell_leg("300892", "2026-12-03", 100, 21.84, 14.2924146076),
        ]
        result = aggregate_sell_legs(legs)
        self.assertEqual(result["qty"], 4700)
        self.assertAlmostEqual(result["vwap"],
                               sum(leg["gross"] for leg in legs) / 4700)
        self.assertAlmostEqual(result["fee_actual"], 124.2924146076)
        self.assertNotEqual(result["qty"], 100)  # 不用 positions 残余 exit_qty=100。

    def test_paired_ci_small_or_zero_variance_is_na(self):
        self.assertIsNone(paired_ci([1.0]))
        self.assertIsNone(paired_ci([1.0, 1.0, 1.0]))
        self.assertIsNotNone(paired_ci([1.0, 2.0]))

    def test_non_hot_and_unavailable_temperature_are_distinct(self):
        self.assertEqual(temperature_class(60.0), "non_hot")
        self.assertEqual(temperature_class(48.0), "non_hot")
        self.assertEqual(temperature_class(60.0001), "hot")
        self.assertEqual(temperature_class(None), "temp_unavailable")

    def test_no_sample_statistics_are_na(self):
        result = summarize([])
        self.assertEqual(result["n"], 0)
        self.assertIsNone(result.get("a_net_rmb_sum"))
        self.assertIsNone(result.get("delta_pp_ci95"))

    def test_report_sensitivity_uses_grouped_results(self):
        from scripts.experiment.osc_hot_c_arm_w50 import render_report

        empty = summarize([])
        one = summarize([{
            "entry_date": "2026-12-03", "entry_cost": 10.0,
            "a_net_rmb": 1.0, "c_net_rmb": 2.0, "delta_net_rmb": 1.0,
            "a_net_return": 0.1, "c_net_return": 0.2, "delta_pp": 0.1,
        }])
        summary = {
            "asof": None, "positions_updated_at": None,
            "counts": {"actual_buy_batches": 0, "hot_batches": 0, "settled_main": 0,
                       "censored_open": 0, "hot_excluded_other": 0},
            "results": {"overall": empty, "pop": empty, "non_pop": empty},
            "robustness": {"entry_month": {}, "a_sell_fee_floor": {},
                           "exclude_crosscheck_difference": {
                               "overall": one, "pop": empty, "non_pop": empty}},
            "inputs": {"manifest": [], "manifest_sha256": "test"},
        }
        quality = {
            "fee_model": {"global_non_floor_rate": {"rate": None, "n": 0}},
            "quality_flags": {"incomplete_probe_coverage_n": 0, "crosscheck_match_n": 0,
                              "crosscheck_difference_n": 0, "crosscheck_unavailable_n": 0},
        }
        report = render_report(summary, quality, [])
        self.assertIn("| overall | 1（1） | 1.00 | 2.00 | 1.00 |", report)


if __name__ == "__main__":
    unittest.main()
