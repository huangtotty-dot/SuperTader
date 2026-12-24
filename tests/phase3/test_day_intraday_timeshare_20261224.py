# -*- coding: utf-8 -*-
"""双击日K弹窗 = 分时图 + 当天/昨天量能对比（2026-12-24 owner）。

原实现是「该日 5 分钟 K 线 + MACD」；owner 明确：弹出的应该是分时图（1 分钟价格线/均价线），
配合当天和昨天的量能变化，而不是 5 分钟图。

钉住：
  · 后端 load_day_intraday 返回 1 分钟序列 + 前一交易日同分钟序列（prev_*）；
  · 前端 openDayIntraday 不再画 candlestick，画分时/均价/累计较昨日放量缩量；
  · _min1_series 只保留连续竞价、算累计均价；tushare volume（股）归一成手。
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
_HTML = (Path(_ROOT) / "web" / "index.html").read_text(encoding="utf-8")
_GUI = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")


class TestDayIntradayStatic(unittest.TestCase):
    def test_弹窗渲染是分时图不是蜡烛(self):
        i = _JS.index("async function openDayIntraday(")
        j = _JS.index("/* 2026-10-26 owner：「加一个手动刷新", i)
        blk = _JS[i:j]
        self.assertNotIn("candlestick", blk, "弹窗不应再画 K 线蜡烛")
        self.assertNotIn("MACD", blk, "分时弹窗不再画 MACD")
        for k in ("分时", "均价", "prev_amounts", "累计较昨日", "累计放量", "累计缩量"):
            self.assertIn(k, blk)
        self.assertIn('load_day_intraday", code, date', blk)
        # 2026-12-24 owner：「分时图中显示日线的均线」⇒ 用 d.ma 画主图同周期水平线
        self.assertIn("日线均线（该日）", blk)
        self.assertIn("maShown", blk)
        self.assertIn("MA_PERIODS", blk)
        self.assertIn("markLine", blk)
        # yAxis 顺序 = [0 价格, 1 涨跌幅%, 2 量能]；量能窗 series 必须绑 yAxisIndex 2
        # （2026-12-24 实报：误绑 1 ⇒ xAxis(网格1) 与 yAxis(网格0) 不同网格，ECharts
        #  报 Cannot read properties of undefined (reading 'type')）
        self.assertIn("xAxisIndex: 1, yAxisIndex: 2", blk)
        self.assertNotIn("xAxisIndex: 1, yAxisIndex: 1", blk)

    def test_页面帮助已改为分时图(self):
        self.assertIn("分时图", _HTML)
        self.assertIn("昨日同分钟", _HTML)
        self.assertNotIn("5 分钟分时图", _HTML)

    def test_后端用1分钟链而非5分钟(self):
        i = _GUI.index("    def _min1_days_tencent(")
        j = _GUI.index("    def load_stock_chart(", i)
        blk = _GUI[i:j]
        self.assertIn('minute_kline(code, "m1", 640)', blk)
        self.assertIn('_fetch_min_bars_day(ts_code, "1min", day)', blk)
        self.assertIn("_CHART_MA_PERIODS", blk)
        self.assertNotIn("5min", blk)
        self.assertNotIn("_fetch_min_bars_day(_ts, \"5min\"", blk)


class TestMin1Series(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gui
        cls.Api = gui.Api

    def _df(self, rows):
        import pandas as pd
        return pd.DataFrame(rows)

    def test_只保留连续竞价并算累计均价(self):
        df = self._df([
            {"time": "2026-12-24 09:15:00", "close": 99.0, "volume": 1000, "amount": 1e6},
            {"time": "2026-12-24 09:30:00", "close": 10.0, "volume": 100, "amount": 100000.0},
            {"time": "2026-12-24 09:31:00", "close": 11.0, "volume": 300, "amount": 330000.0},
            {"time": "2026-12-24 12:00:00", "close": 50.0, "volume": 999, "amount": 1e7},
            {"time": "2026-12-24 13:01:00", "close": 12.0, "volume": 100, "amount": 120000.0},
            {"time": "2026-12-24 15:00:00", "close": 12.5, "volume": 200, "amount": 250000.0},
            {"time": "2026-12-24 15:26:00", "close": 13.0, "volume": 200, "amount": 260000.0},
        ])
        s = self.Api._min1_series(df, "2026-12-24")
        self.assertEqual(s["dates"], ["09:30", "09:31", "13:01", "15:00"])
        self.assertEqual(s["prices"], [10.0, 11.0, 12.0, 12.5])
        self.assertEqual(s["volumes"], [100.0, 300.0, 100.0, 200.0])
        # 累计额 / 累计股数：100000/10000=10；430000/40000=10.75；550000/50000=11；800000/70000≈11.4286
        self.assertEqual(s["avg_prices"], [10.0, 10.75, 11.0, 11.429])

    def test_缺amount时按典型价估算(self):
        df = self._df([
            {"time": "2026-12-24 09:30:00", "close": 10.0, "volume": 100},
            {"time": "2026-12-24 09:31:00", "close": 10.2, "volume": 200},
        ])
        s = self.Api._min1_series(df, "2026-12-24")
        self.assertEqual(len(s["dates"]), 2)
        self.assertAlmostEqual(s["amounts"][0], 100000.0, places=2)
        self.assertAlmostEqual(s["amounts"][1], 204000.0, places=2)
        self.assertAlmostEqual(s["avg_prices"][-1], (100000 + 204000) / 30000, places=3)


class TestLoadDayIntradayContract(unittest.TestCase):
    def test_返回当日与昨日分时(self):
        import gui
        import pandas as pd

        def fake_min1(self, code, day, tx_days=None):
            if day == "2026-12-24":
                return pd.DataFrame([
                    {"time": "2026-12-24 09:30:00", "close": 10.5, "volume": 100, "amount": 105000.0},
                    {"time": "2026-12-24 09:31:00", "close": 10.8, "volume": 200, "amount": 216000.0},
                ]), "tencent"
            if day == "2026-12-23":
                return pd.DataFrame([
                    {"time": "2026-12-23 09:30:00", "close": 10.0, "volume": 150, "amount": 150000.0},
                    {"time": "2026-12-23 09:31:00", "close": 10.4, "volume": 100, "amount": 104000.0},
                ]), "tushare"
            return None, ""

        daily = {"rows": [{"date": "2026-12-23", "close": 10.4},
                          {"date": "2026-12-24", "close": 10.8}]}

        def fake_load(p, default=None):
            if str(p).replace("\\", "/").endswith("watchlist_concept.json"):
                return {"002432": {"name": "九安医疗"}}
            return daily

        api = gui.Api()
        with patch.object(gui.Api, "_min1_days_tencent", lambda self, code: {}), \
             patch.object(gui.Api, "_min1_day_df", fake_min1), \
             patch.object(gui, "_load_json", fake_load):
            r = api.load_day_intraday("002432", "2026-12-24")
        self.assertTrue(r["available"], r.get("error"))
        self.assertEqual(r["name"], "九安医疗")
        self.assertEqual(r["dates"], ["09:30", "09:31"])
        self.assertEqual(r["prices"], [10.5, 10.8])
        self.assertEqual(r["source"], "tencent")
        self.assertEqual(r["prev_date"], "2026-12-23")
        self.assertEqual(r["prev_dates"], ["09:30", "09:31"])
        self.assertEqual(r["prev_amounts"], [150000.0, 104000.0])
        self.assertEqual(r["prev_source"], "tushare")
        self.assertEqual(r["prev_close"], 10.4)
        self.assertIn("ma", r)
        self.assertIn("5", r["ma"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
