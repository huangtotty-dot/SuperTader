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


class TestHuaweiTaxonomy(unittest.TestCase):
    def test_二级三级渲染与半导体同款(self):
        for k in ("HW_SECOND_LEVEL", "hwSecond", "华为产业链", "h-other-concepts"):
            self.assertIn(k, JS)
        self.assertIn('HW_SECOND_LEVEL.has(category)', JS)
        self.assertIn('_hwCat && !hwSecond(c)', JS)


class TestSectorCardTopSubs(unittest.TestCase):
    def test_卡片显示二级前三(self):
        for k in ("top_subs", "hunter-sub-chip", "二级前三"):
            self.assertIn(k, JS)

    def test_冰雪经济并入大消费(self):
        py = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
        self.assertIn('"冰雪经济": "大消费"', py)
        dl = (Path(_ROOT) / "stock_hunter" / "modules" / "data_loader.py").read_text(encoding="utf-8")
        self.assertIn('"冰雪经济": "大消费"', dl)


class TestHierBoards(unittest.TestCase):
    def test_四板块层级渲染(self):
        for k in ("HIER_L2", '"PCB"', '"光通信"', '"液冷"', '"机器人"', "hierSecond"):
            self.assertIn(k, JS)
        self.assertIn("h-other-concepts", JS)


class TestSingleAccountBars(unittest.TestCase):
    def test_单账户分组key用账户名(self):
        i = JS.index("const groups = acctsAll.length > 1")
        seg = JS[i:i + 700]
        self.assertIn("acctsAll[0] && acctsAll[0].account", seg,
                      "单账户时必须用账户名做 key，否则 stocks 过滤为空、柱状图消失")
        self.assertNotIn('key: ""', seg)


if __name__ == "__main__":
    unittest.main()
