# -*- coding: utf-8 -*-
"""2026-12-30 成交量口径统一回归：缓存一律「手」、腾讯 688 股→手、主升浪/板块轮动同口径。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.market_data import tencent_provider as tp  # noqa: E402
from strategies import main_wave as mw  # noqa: E402
from strategies import sector_rotation_ma5 as sr  # noqa: E402


def _quote_fields(close=39.54, high=40.07, low=36.88, vol_raw=72282898, amount=2795391703):
    f = [""] * 50
    f[3] = str(close)
    f[5] = str(close)
    f[6] = str(vol_raw)
    f[30] = "20261230150000"
    f[33] = str(high)
    f[34] = str(low)
    f[35] = f"{close}/{vol_raw}/{amount}"
    return f


class TestQuoteDailyBarVolume(unittest.TestCase):
    def test_688_股归一为手(self):
        with mock.patch.object(tp, "_qt_snapshot_raw", return_value=_quote_fields()):
            bar = tp.quote_daily_bar("688561")
        self.assertAlmostEqual(bar["volume"], 722828.98, places=2)

    def test_主板手不变(self):
        with mock.patch.object(tp, "_qt_snapshot_raw",
                               return_value=_quote_fields(5.85, 6.0, 5.7, 260387, 152013640)):
            bar = tp.quote_daily_bar("600313")
        self.assertAlmostEqual(bar["volume"], 260387.0, places=2)


class TestStrategyVolumeUnits(unittest.TestCase):
    def _make_cache(self, tmp, code, n=130):
        rows = []
        for i in range(n):
            rows.append({"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}",
                         "open": 10.0, "close": 10.0, "high": 10.2, "low": 9.8,
                         "volume": 1000.0})
        rows[-1]["date"] = "2026-12-30"
        fp = Path(tmp) / f"{code}.json"
        fp.write_text(json.dumps({"date": "2026-12-30", "rows": rows}), encoding="utf-8")

    def test_main_wave_688_成交额按手乘100(self):
        amt = mw._amount_of_row({"volume": 1000.0}, "688561", 10.0)
        self.assertEqual(amt, 1_000_000.0)
        amt2 = mw._amount_of_row({"volume": 1000.0}, "600313", 10.0)
        self.assertEqual(amt2, 1_000_000.0)

    def test_main_wave_688_volume统一乘100成股(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_cache(tmp, "688561")
            data = mw.load_stock_rows("688561", "2026-12-30", daily_dir=tmp)
            self.assertIsNotNone(data)
            self.assertAlmostEqual(float(data["volume"][-1]), 100000.0)
            self.assertAlmostEqual(float(data["amount"][-1]), 1_000_000.0)

    def test_sector_rotation_688_成交额按手乘100(self):
        amt = sr._amount_of_row({"volume": 1000.0}, "688561", 10.0)
        self.assertEqual(amt, 1_000_000.0)

    def test_来源守卫_不再按板块假设688成交量是股(self):
        src_root = _ROOT
        mw_src = (src_root / "strategies/main_wave.py").read_text(encoding="utf-8")
        sr_src = (src_root / "strategies/sector_rotation_ma5.py").read_text(encoding="utf-8")
        ss_src = (src_root / "core/sector_structure.py").read_text(encoding="utf-8")
        tp_src = (src_root / "core/market_data/tencent_provider.py").read_text(encoding="utf-8")
        self.assertNotIn('startswith(("688", "689")) else 100.0', mw_src)
        self.assertNotIn('startswith(("688", "689")) else 100.0', sr_src)
        self.assertNotIn("0.01 if", ss_src)
        # quote_daily_bar 必须把腾讯 f[6]（688=股）经 _vol_div 归一到手
        i = tp_src.index("def quote_daily_bar")
        seg = tp_src[i:i + 1800]
        self.assertIn("_vol_div(symbol)", seg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
