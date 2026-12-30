# -*- coding: utf-8 -*-
"""core.daily_volume_repair：成交量单位修复（TDX / quote_bus / amount 三参照）。"""
import os
import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import daily_volume_repair as dvr  # noqa: E402


class TestRepairPayload(unittest.TestCase):
    def test_688今日行按报价股转手(self):
        payload = {"rows": [{"date": "2026-12-30", "open": 38.0, "close": 39.54,
                             "high": 40.07, "low": 36.88, "volume": 72282898.0,
                             "amount": 2795391703.0, "src": "tencent_quote"}]}
        quote = {"q": {"ts_date": "2026-12-30", "vol_hand": 72282898.0, "price": 39.54}}
        changes, price_ok = dvr.repair_payload("688561", payload, "2026-12-30", {}, quote)
        self.assertTrue(price_ok)
        self.assertEqual(len(changes), 1)
        self.assertAlmostEqual(payload["rows"][0]["volume"], 722828.98, places=2)
        self.assertEqual(changes[0][3], "quote_bus")

    def test_002212今日行按成交额万股转手(self):
        payload = {"rows": [{"date": "2026-12-30", "open": 11.02, "close": 10.43,
                             "high": 11.28, "low": 10.24, "volume": 55853.55,
                             "amount": 6108316828.0, "src": "tencent_quote"}]}
        changes, _ = dvr.repair_payload("002212", payload, "2026-12-30", {}, None)
        self.assertTrue(changes)
        self.assertAlmostEqual(payload["rows"][0]["volume"] / 5585355.0, 1.0, places=2)
        self.assertIn(changes[-1][3], ("amount",))

    def test_历史行按通达信修复(self):
        payload = {"rows": [{"date": "2026-12-28", "open": 17.6, "close": 17.6,
                             "high": 17.9, "low": 17.2, "volume": 23403.92}]}
        tdx = {"2026-12-28": 2340391.59}
        changes, _ = dvr.repair_payload("002439", payload, "2026-12-30", tdx, None)
        self.assertEqual(changes[0][3], "tdx")
        self.assertAlmostEqual(payload["rows"][0]["volume"], 2340391.59, places=2)

    def test_正常行不动(self):
        payload = {"rows": [{"date": "2026-12-30", "open": 27.52, "close": 28.56,
                             "high": 28.56, "low": 27.48, "volume": 148135.0,
                             "amount": 420251415.0, "src": "tencent_quote"}]}
        quote = {"q": {"ts_date": "2026-12-30", "vol_hand": 148135.0, "price": 28.56}}
        changes, price_ok = dvr.repair_payload("003029", payload, "2026-12-30", {}, quote)
        self.assertEqual(changes, [])
        self.assertTrue(price_ok)
        self.assertEqual(payload["rows"][0]["volume"], 148135.0)

    def test_恢复eod证明(self):
        payload = {"rows": [{"date": "2026-12-30", "close": 10.43,
                             "volume": 5585355.0, "src": "tencent_quote"}],
                   "forming": ["2026-12-30"]}
        added = dvr._restore_eod_proof(payload, "2026-12-30", True)
        self.assertTrue(added)
        self.assertEqual(payload["eod_verified"], ["2026-12-30"])
        self.assertEqual(payload["eod_source"]["2026-12-30"], "volume_unit_repair_20261230")
        self.assertEqual(payload["forming"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
