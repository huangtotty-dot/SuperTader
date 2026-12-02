# -*- coding: utf-8 -*-
"""2026-12-02 UI 收敛：概览仪表盘 / 大盘趋势下线 + 单账户逐股盈亏柱恢复。

owner：
  · 「概览仪表盘 tab 去掉 相关代码删掉」
  · 「大盘趋势取消 相关代码删掉」
  · 「这个柱状图消失了 这个要保留」（单账户时 key="" 过滤掉全部行）
"""
import os
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HTML = (Path(_ROOT) / "web" / "index.html").read_text(encoding="utf-8")
JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
PY = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")


class TestOverviewRemoved(unittest.TestCase):
    def test_概览tab与旧元素已删(self):
        for k in ("tab-overview", "概览仪表盘", "positionManagerBody",
                  "livePreview", "autoOverviewBody"):
            self.assertNotIn(k, HTML, f"概览页残留：{k}")
        for k in ("renderPositionManager", "load_position_manager",
                  "livePreview", "tabEch(", "tabClear("):
            self.assertNotIn(k, JS, f"概览 JS 残留：{k}")
        self.assertNotIn("def load_position_manager", PY)

    def test_默认落在图表分析(self):
        self.assertIn('<div class="sidebar-item active" data-tab="charts">', HTML)
        self.assertIn('<div class="tab-page active" id="tab-charts">', HTML)


class TestMarketTrendRemoved(unittest.TestCase):
    def test_大盘趋势与跨日S已删(self):
        for k in ("大盘趋势", "跨日 S 打分", "echMarketFull", "echMarket"):
            self.assertNotIn(k, HTML)
        for k in ("renderMarket(", "load_market_score", "echMarket"):
            self.assertNotIn(k, JS)
        self.assertNotIn("def load_market_score", PY)


class TestSingleAccountBars(unittest.TestCase):
    def test_单账户分组key用账户名(self):
        i = JS.index("const groups = acctsAll.length > 1")
        seg = JS[i:i + 700]
        self.assertIn("acctsAll[0] && acctsAll[0].account", seg,
                      "单账户时必须用账户名做 key，否则 stocks 过滤为空、柱状图消失")
        self.assertNotIn('key: ""', seg)


if __name__ == "__main__":
    unittest.main()
