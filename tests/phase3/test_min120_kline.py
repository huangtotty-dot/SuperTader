# -*- coding: utf-8 -*-
"""120 分钟 K 线（2026-12-02 owner）。

后端无原生 120min 源 ⇒ 由 60min 两根按交易时段合成（09:30 / 13:00 各一根）。
守：合成边界/OHLC/量、主图与多窗口的周期清单/按钮/label 都不漏。
"""
import os
import sys
import unittest
from pathlib import Path

import pandas as pd

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402

JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
HTML = (Path(_ROOT) / "web" / "index.html").read_text(encoding="utf-8")


class TestResample120(unittest.TestCase):
    def test_两根合成_边界与聚合(self):
        df = pd.DataFrame({
            "time": pd.to_datetime(["2026-12-02 09:30", "2026-12-02 10:30",
                                    "2026-12-02 13:00", "2026-12-02 14:00"]),
            "open": [10, 11, 20, 21], "high": [11, 12, 21, 22],
            "low": [9, 10, 19, 20], "close": [10.5, 11.5, 20.5, 21.5],
            "volume": [100, 200, 300, 400],
        })
        out = gui._resample_min_bars(df, 120)
        self.assertEqual(len(out), 2, "一天两根：09:30 / 13:00")
        hhmm = [t.strftime("%H:%M") for t in pd.to_datetime(out["time"])]
        self.assertEqual(hhmm, ["09:30", "13:00"])
        self.assertEqual(list(out["open"]), [10.0, 20.0])
        self.assertEqual(list(out["close"]), [11.5, 21.5])
        self.assertEqual(list(out["high"]), [12.0, 22.0])
        self.assertEqual(list(out["low"]), [9.0, 19.0])
        self.assertEqual(list(out["volume"]), [300.0, 700.0])

    def test_空帧返回空(self):
        self.assertTrue(gui._resample_min_bars(pd.DataFrame(), 120).empty)


class TestPeriodWiring(unittest.TestCase):
    def test_后端周期表(self):
        self.assertIn("min120", gui._MIN_PERIODS)
        self.assertEqual(gui._MIN_PERIOD_FREQ["min120"], "120min")
        self.assertEqual(gui._MIN_PERIOD_MINUTES["min120"], 120)
        self.assertIn("min120", gui.Api._MW_PERIODS)

    def test_前端按钮与清单(self):
        self.assertIn('"min120"', JS)
        self.assertIn('data-period="min120"', HTML)
        self.assertIn("mwPermin120", HTML)
        self.assertIn('min120: "120分"', JS)


if __name__ == "__main__":
    unittest.main()
