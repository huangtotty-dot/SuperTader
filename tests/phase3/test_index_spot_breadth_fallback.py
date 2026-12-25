# -*- coding: utf-8 -*-
"""spot_em 失败后的 QuoteBus 同日市场宽度兜底（全离线）。"""
import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import analysis.index_regime as ir  # noqa: E402


class TestTencentBreadthFallback(unittest.TestCase):
    def test_counts_only_valid_same_day_quotes(self):
        codes = ["000001", "000002", "000003", "000004", "000005", "000006"]
        quotes = {
            "000001": {"ts_date": "2026-12-24", "price": 11.0, "pre_close": 10.0},
            "000002": {"ts_date": "2026-12-24", "price": 9.0, "pre_close": 10.0},
            "000003": {"ts_date": "2026-12-24", "price": 10.0, "pre_close": 10.0},
            "000004": {"ts_date": "2026-12-23", "price": 20.0, "pre_close": 10.0},
            "000005": {"ts_date": "2026-12-24", "price": 0.0, "pre_close": 10.0},
            "000006": {"ts_date": "2026-12-24", "price": None, "pre_close": 10.0},
        }
        with mock.patch("core.chart_cache.full_pool_codes", return_value=codes), \
                mock.patch("core.market_data.quote_bus.get_market_snapshot", return_value=quotes) as snapshot:
            rec = ir._ir_fetch_tencent_breadth("2026-12-24", min_coverage=3)
        snapshot.assert_called_once_with(codes)
        self.assertEqual(rec["up"], 1)
        self.assertEqual(rec["down"], 1)
        self.assertEqual(rec["flat"], 1)
        self.assertEqual(rec["coverage"], 3)
        self.assertEqual(rec["universe"], 6)
        self.assertEqual(rec["up_ratio"], 0.5)
        self.assertEqual(rec["source"], "quote_bus_tencent")
        self.assertEqual(rec["quote_date"], "2026-12-24")

    def test_low_coverage_is_rejected(self):
        codes = ["000001", "000002"]
        quotes = {code: {"ts_date": "2026-12-24", "price": 11.0, "pre_close": 10.0}
                  for code in codes}
        with mock.patch("core.chart_cache.full_pool_codes", return_value=codes), \
                mock.patch("core.market_data.quote_bus.get_market_snapshot", return_value=quotes):
            rec = ir._ir_fetch_tencent_breadth("2026-12-24", min_coverage=3)
        self.assertIsNone(rec)

    def test_spot_failure_uses_same_day_fallback(self):
        params = {"http_retry": 2, "http_retry_sleep": 0.0, "http_timeout": 0.1}
        fallback = {"up": 3000, "down": 2000, "flat": 100,
                    "up_ratio": 0.6, "source": "quote_bus_tencent",
                    "coverage": 5100, "universe": 5400, "quote_date": "2026-12-24"}
        with mock.patch.object(ir, "_ir_call_with_timeout",
                               return_value=(None, ConnectionError("offline"))) as call, \
                mock.patch.object(ir, "_ir_fetch_tencent_breadth", return_value=fallback) as fb:
            rec = ir._ir_fetch_spot_breadth(params, "2026-12-24")
        self.assertEqual(call.call_count, 2)
        fb.assert_called_once_with("2026-12-24")
        for key, value in fallback.items():
            self.assertEqual(rec[key], value)
        self.assertEqual(rec["source"], "quote_bus_tencent")
        self.assertTrue(rec["degraded"])
        self.assertEqual(rec["quality_status"], "ready")
        self.assertEqual(rec["data_status"], "degraded_ready")
        self.assertTrue(rec["primary_failed"])
        self.assertTrue(rec["fallback_ready"])
        self.assertEqual(rec["primary_status"], "failed")
        self.assertEqual(rec["fallback_status"], "ready")
        self.assertEqual(rec["primary_source"], "spot_em")
        self.assertEqual(rec["fallback_source"], "quote_bus_tencent")
        self.assertEqual(rec["primary_attempts"], 2)
        self.assertEqual(rec["primary_last_error_type"], "ConnectionError")
        self.assertEqual(rec["fallback_quote_date"], "2026-12-24")
        self.assertEqual(rec["as_of"], "2026-12-24")

    def test_all_stale_or_all_flat_snapshots_are_not_market_breadth(self):
        codes = ["000001", "000002"]
        for label, quotes in (
            ("all_stale", {c: {"ts_date": "2026-12-23", "price": 11.0, "pre_close": 10.0}
                           for c in codes}),
            ("all_flat", {c: {"ts_date": "2026-12-24", "price": 10.0, "pre_close": 10.0}
                          for c in codes}),
        ):
            with self.subTest(label=label), \
                    mock.patch("core.chart_cache.full_pool_codes", return_value=codes), \
                    mock.patch("core.market_data.quote_bus.get_market_snapshot", return_value=quotes):
                self.assertIsNone(ir._ir_fetch_tencent_breadth("2026-12-24", min_coverage=2))

    def test_snapshot_exception_degrades_without_raising(self):
        with mock.patch("core.chart_cache.full_pool_codes", return_value=["000001"]), \
                mock.patch("core.market_data.quote_bus.get_market_snapshot",
                           side_effect=RuntimeError("bus broken")):
            self.assertIsNone(ir._ir_fetch_tencent_breadth("2026-12-24", min_coverage=1))

    def test_valid_spot_result_never_calls_fallback(self):
        params = {"http_retry": 3, "http_retry_sleep": 0.0, "http_timeout": 0.1}
        spot = {"up": 2, "down": 1, "flat": 0, "up_ratio": 2 / 3, "source": "spot_em"}
        with mock.patch.object(ir, "_ir_call_with_timeout", return_value=(spot, None)), \
                mock.patch.object(ir, "_ir_fetch_tencent_breadth") as fallback:
            rec = ir._ir_fetch_spot_breadth(params, "2026-12-24")
        for key, value in spot.items():
            self.assertEqual(rec[key], value)
        self.assertFalse(rec["degraded"])
        self.assertEqual(rec["quality_status"], "ready")
        self.assertEqual(rec["data_status"], "ready")
        self.assertFalse(rec["primary_failed"])
        self.assertFalse(rec["fallback_ready"])
        self.assertEqual(rec["primary_attempts"], 1)
        self.assertFalse(rec["primary_recovered"])
        self.assertEqual(rec["as_of"], "2026-12-24")
        fallback.assert_not_called()

    def test_primary_retry_success_is_ready_and_recovered(self):
        params = {"http_retry": 3, "http_retry_sleep": 0.0, "http_timeout": 0.1}
        spot = {"up": 2, "down": 1, "flat": 0, "up_ratio": 2 / 3, "source": "spot_em"}
        with mock.patch.object(ir, "_ir_call_with_timeout",
                               side_effect=[(None, TimeoutError("slow")), (spot, None)]) as call, \
                mock.patch.object(ir, "_ir_fetch_tencent_breadth") as fallback:
            rec = ir._ir_fetch_spot_breadth(params, "2026-12-24")
        self.assertEqual(call.call_count, 2)
        self.assertEqual(rec["source"], "spot_em")
        self.assertFalse(rec["degraded"])
        self.assertEqual(rec["data_status"], "ready")
        self.assertFalse(rec["primary_failed"])
        self.assertEqual(rec["primary_attempts"], 2)
        self.assertTrue(rec["primary_recovered"])
        fallback.assert_not_called()

    def test_full_coverage_fallback_remains_explicitly_degraded(self):
        params = {"http_retry": 2, "http_retry_sleep": 0.0, "http_timeout": 0.1}
        fallback = {"up": 3000, "down": 2000, "flat": 410,
                    "up_ratio": 0.6, "source": "quote_bus_tencent",
                    "coverage": 5410, "universe": 5410, "quote_date": "2026-12-24"}
        with mock.patch.object(ir, "_ir_call_with_timeout",
                               return_value=(None, ConnectionError("offline"))), \
                mock.patch.object(ir, "_ir_fetch_tencent_breadth", return_value=fallback):
            rec = ir._ir_fetch_spot_breadth(params, "2026-12-24")
        self.assertEqual(rec["coverage"], 5410)
        self.assertEqual(rec["universe"], 5410)
        self.assertEqual(rec["source"], "quote_bus_tencent")
        self.assertNotEqual(rec["source"], "spot_em")
        self.assertTrue(rec["degraded"])
        self.assertTrue(rec["primary_failed"])
        self.assertEqual(rec["data_status"], "degraded_ready")

    def test_fallback_failure_does_not_reuse_spot_error_as_data(self):
        params = {"http_retry": 1, "http_retry_sleep": 0.0, "http_timeout": 0.1}
        with mock.patch.object(ir, "_ir_call_with_timeout",
                               return_value=(None, ConnectionError("offline"))), \
                mock.patch.object(ir, "_ir_fetch_tencent_breadth", return_value=None):
            self.assertIsNone(ir._ir_fetch_spot_breadth(params, "2026-12-24"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
