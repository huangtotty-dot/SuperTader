# -*- coding: utf-8 -*-
"""core.universe_fill：缺失股票补缓存（假 provider/snapshot，无网络）。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import universe_fill as uf  # noqa: E402


class _FakeProv:
    def daily(self, code, days=800, **kw):
        rows = []
        for i in range(130):
            rows.append({"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}",
                         "open": 10.0, "high": 10.2, "low": 9.8,
                         "close": 10.0 + i * 0.01, "volume": 1000.0})
        rows[-1]["date"] = "2026-12-29"
        df = pd.DataFrame(rows)
        df.attrs["source"] = "tencent"
        return df


class TestUniverseFill(unittest.TestCase):
    def test_fill_688_and_skip_st(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache"
            wl = Path(tmp) / "watchlist.json"
            wl.write_text(json.dumps({"600000": {"name": "浦发银行"}}, ensure_ascii=False,
                                     indent=1), encoding="utf-8")
            snaps = {
                "688201": {"name": "信安世纪", "ts_date": "2026-12-30", "price": 10.30,
                           "open": 10.0, "high": 10.5, "low": 9.9,
                           "vol_hand": 2000000.0, "amount_wan": 20000.0},
                "600734": {"name": "*ST实达", "ts_date": "2026-12-30", "price": 2.0,
                           "open": 2.0, "high": 2.1, "low": 1.9,
                           "vol_hand": 1000.0, "amount_wan": 20.0},
            }
            with mock.patch("core.market_data.get_provider", return_value=_FakeProv()):
                out = uf.fill_missing_stocks(["688201", "600734"], "2026-12-30",
                                             snaps=snaps, cache_dir=cache,
                                             watchlist_path=wl)
            st = {x["code"]: x for x in out}
            self.assertEqual(st["600734"]["status"], "skipped_st")
            self.assertEqual(st["688201"]["status"], "filled")
            got = json.loads((cache / "688201.json").read_text(encoding="utf-8"))
            self.assertEqual(got["rows"][-1]["date"], "2026-12-30")
            # 688 vol_hand=股 → 缓存在手：2,000,000 股 = 20,000 手
            self.assertAlmostEqual(got["rows"][-1]["volume"], 20000.0)
            self.assertEqual(got["eod_verified"], ["2026-12-30"])
            wl2 = json.loads(wl.read_text(encoding="utf-8"))
            self.assertEqual(wl2["688201"]["name"], "信安世纪")
            self.assertNotIn("600734", wl2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
