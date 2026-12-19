# -*- coding: utf-8 -*-
"""W48：缺票估值 fail-closed，合法空仓仍计算。"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)
import scripts.equity_daily as ed  # noqa: E402

_DATE = "2026-11-27"


class TestPartialPositionValuation(unittest.TestCase):
    def _compute(self, positions, closes):
        hb = {"cash": 5000.0, "positions": positions, "_ts": 1.0}

        def _refresh(index, date):
            return index, f"{index}:test"

        def _ret(df, date):
            return (0.01 if df == ed._BENCH_MAIN else 0.02), "ok"

        with mock.patch.multiple(
                ed,
                force_refresh_index=mock.DEFAULT,
                index_ret=mock.DEFAULT,
                heartbeat_tail=mock.DEFAULT,
                _reject_unfreeze_cash=mock.DEFAULT,
                _apply_fill_overlay=mock.DEFAULT,
                _eod_close=mock.DEFAULT,
                probe_addon=mock.DEFAULT,
                t0_realized=mock.DEFAULT,
                find_prev_equity=mock.DEFAULT) as m:
            m["force_refresh_index"].side_effect = _refresh
            m["index_ret"].side_effect = _ret
            m["heartbeat_tail"].return_value = hb
            m["_reject_unfreeze_cash"].return_value = (0.0, [])
            m["_apply_fill_overlay"].return_value = ([], None)
            m["_eod_close"].side_effect = lambda code, date: closes.get(code, (None, None))
            m["probe_addon"].return_value = (0.0, [], [])
            m["t0_realized"].return_value = (None, 0)
            m["find_prev_equity"].return_value = (1000.0, "2026-11-26")
            return ed.compute(_DATE)

    def test_missing_and_stale_prices_block_formal_equity(self):
        out = self._compute(
            {"SHSE.600001": {"qty": 100}, "SHSE.600002": {"qty": 200},
             "SHSE.600003": {"qty": 300}},
            {"600001": (10.0, "cache"),
             "600002": (13.96, "stale_bar_warn:cache(saved_at=09:43)"),
             "600003": (None, None)})
        self.assertEqual(out["data_status"], "partial_position_valuation")
        self.assertIsNone(out["market_value"])
        self.assertIsNone(out["equity"])
        self.assertIsNone(out["account_ret"])
        self.assertIsNone(out["alpha"])
        self.assertEqual(out["partial_market_value"], 1000.0)
        self.assertEqual(out["missing_prices"], ["600002", "600003"])
        self.assertIn("仅供诊断", out["source"])

    def test_empty_positions_is_valid_cash_only_account(self):
        out = self._compute({}, {})
        self.assertEqual(out["data_status"], "complete")
        self.assertEqual(out["market_value"], 0.0)
        self.assertEqual(out["equity"], 5000.0)
        self.assertEqual(out["missing_prices"], [])
        self.assertAlmostEqual(out["account_ret"], 4.0)
        self.assertAlmostEqual(out["alpha"], 3.99)


class TestCashSnapshotFreshnessGate(unittest.TestCase):
    """12-17：14:58 现金快照后 15:00 才出现 BUY expired，不得生成虚假净值。"""

    def setUp(self):
        self._old_bridge = ed._BRIDGE_DIR
        self._tmp = tempfile.TemporaryDirectory(prefix="equity_cash_snapshot_")
        ed._BRIDGE_DIR = self._tmp.name
        with open(os.path.join(self._tmp.name, "events_20261127.jsonl"),
                  "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "event": "order_terminal", "time": "2026-11-27 15:00:00.179387",
                "code": "002963", "side": "BUY", "qty": 2400,
                "order_id": "OID-002963", "terminal": "expired", "raw_status": 12,
                "_ts": 1797490800.1793878,
            }, ensure_ascii=False) + "\n")

    def tearDown(self):
        ed._BRIDGE_DIR = self._old_bridge
        self._tmp.cleanup()

    def _compute(self, snapshot_at, frozen, heartbeat_ts=1.0):
        hb = {"cash": 5000.0, "cash_frozen": frozen,
              "positions": {"SZSE.002963": {"qty": 300}},
              "time": "2026-11-27 15:01:00+08:00", "_ts": heartbeat_ts}
        if snapshot_at is not None:
            hb["account_snapshot_at"] = snapshot_at

        def _refresh(index, date):
            return index, f"{index}:test"

        def _ret(df, date):
            return (0.01 if df == ed._BENCH_MAIN else 0.02), "ok"

        with mock.patch.multiple(
                ed,
                force_refresh_index=mock.DEFAULT,
                index_ret=mock.DEFAULT,
                heartbeat_tail=mock.DEFAULT,
                _apply_fill_overlay=mock.DEFAULT,
                _eod_close=mock.DEFAULT,
                probe_addon=mock.DEFAULT,
                t0_realized=mock.DEFAULT,
                find_prev_equity=mock.DEFAULT) as m:
            m["force_refresh_index"].side_effect = _refresh
            m["index_ret"].side_effect = _ret
            m["heartbeat_tail"].return_value = hb
            m["_apply_fill_overlay"].return_value = ([], None)
            m["_eod_close"].return_value = (10.0, "cache")
            m["probe_addon"].return_value = (0.0, [], [])
            m["t0_realized"].return_value = (None, 0)
            m["find_prev_equity"].return_value = (1000.0, "2026-11-26")
            return ed.compute(_DATE)

    def test_pre_terminal_cash_snapshot_blocks_equity_but_keeps_diagnostics(self):
        out = self._compute("2026-11-27T14:57:01", 32536.807)
        self.assertEqual(out["data_status"], "cash_snapshot_stale")
        self.assertEqual(out["cash_snapshot_status"], "stale_pre_terminal")
        self.assertIsNone(out["equity"])
        self.assertIsNone(out["account_ret"])
        self.assertIsNone(out["alpha"])
        self.assertEqual(out["cash"], 5000.0)
        self.assertEqual(out["cash_frozen"], 32536.807)
        self.assertEqual(out["market_value"], 3000.0)
        self.assertEqual(out["cash_snapshot_pending_terminals"], [{
            "code": "002963", "order_id": "OID-002963", "terminal": "expired",
            "raw_status": 12, "time": "2026-11-27 15:00:00.179387"}])
        self.assertIn("不估算回款", out["source"])

    def test_new_account_snapshot_after_terminal_is_complete(self):
        out = self._compute("2026-11-27T15:00:02", 32536.807)
        self.assertEqual(out["data_status"], "complete")
        self.assertEqual(out["cash_snapshot_pending_terminals"], [])
        self.assertEqual(out["market_value"], 3000.0)
        self.assertEqual(out["equity"], 8000.0)
        self.assertAlmostEqual(out["account_ret"], 7.0)

    def test_zero_frozen_cash_does_not_block(self):
        out = self._compute("2026-11-27T14:57:01", 0.0)
        self.assertEqual(out["data_status"], "complete")
        self.assertEqual(out["equity"], 8000.0)
        self.assertEqual(out["cash_snapshot_pending_terminals"], [])

    def test_cached_old_account_snapshot_stays_stale_despite_late_heartbeat(self):
        out = self._compute("2026-11-27T14:57:01", 32536.807,
                            heartbeat_ts=4102444800.0)
        self.assertEqual(out["data_status"], "cash_snapshot_stale")
        self.assertIsNone(out["equity"])
        self.assertEqual(out["cash_snapshot_at"], "2026-11-27T14:57:01")


class TestBarEodIntegrity(unittest.TestCase):
    def _row(self):
        return {"date": datetime.now().strftime("%Y-%m-%d"),
                "open": 10.0, "high": 10.4, "low": 9.9,
                "close": 10.2, "volume": 1000.0}

    def test_current_day_requires_explicit_proof(self):
        row = self._row()
        day = row["date"]
        with mock.patch.object(ed, "_observed_day_high", return_value=None):
            self.assertFalse(ed._bar_complete(
                "600000", day, row, f"{day} 15:30:00", {"forming": []}))
            self.assertTrue(ed._bar_complete(
                "600000", day, row, f"{day} 15:30:00",
                {"forming": [], "eod_verified": [day]}))

    def test_forming_and_invalid_ohlc_are_rejected(self):
        row = self._row()
        day = row["date"]
        with mock.patch.object(ed, "_observed_day_high", return_value=None):
            self.assertFalse(ed._bar_complete(
                "600000", day, row, f"{day} 15:30:00",
                {"forming": [day], "eod_verified": [day]}))
            bad = dict(row, high=9.8)
            self.assertFalse(ed._bar_complete(
                "600000", day, bad, f"{day} 15:30:00",
                {"forming": [], "eod_verified": [day]}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
