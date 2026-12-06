# -*- coding: utf-8 -*-
"""K线配色对齐同花顺（2026-12-06，owner：「K线图的显示效果 包括使用颜色 要无限度的逼近同花顺」）。

取色口径 = 同花顺 PC 截图（古井贡酒 000596 日线，1751×1030）逐像素采样：
  · 画布底色 #1c1d21、网格线 #323337、坐标轴灰 #3c3d42
  · 蜡烛：阳线红实心 #ff3d3d、阴线**白空心**（fill=画布色 #1c1d21，边框 #ffffff）
  · 均线：MA5 白 / MA13 黄 #ffd000 / MA21 品红 #ef39b2 / MA34 绿 #16c060 /
          MA55 蓝 #2b8ed6 / MA89 紫 #8f6fda / MA144 淡紫 #a8b4e6 / MA233 橙红 #ff5c3c
  · 量柱：跟蜡烛一致（红实心 / 白空心）；量窗均线 MA5 黄、MA10 白
  · MACD：DIF 白 / DEA 黄 / 柱正红负白；RSI6 黄 / RSI12 绿 / RSI24 蓝

这是**纯视觉**改动，无纯函数 ⇒ 只做静态钉色测试（防止以后被无意识地改回旧配色）。
⚠️ 三处蜡烛必须同步：主图 / dayModal 分钟图 / 九宫格多窗口。
"""
import re
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_HTML = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")


class TestKlinePalette(unittest.TestCase):
    def test_三处蜡烛都用同花顺配色(self):
        # 主图 / dayModal 分钟图 / 九宫格 三处 candlestick 的 itemStyle
        self.assertEqual(_JS.count('color: "#ff3d3d", color0: "#1c1d21"'), 3,
                         "阳线红实心 / 阴线白空心（fill=画布色）三处必须一致")
        self.assertEqual(_JS.count('borderColor: "#ff3d3d", borderColor0: "#ffffff"'), 3)

    def test_旧蜡烛体色已清除(self):
        self.assertNotIn('color: "#ef3b3a", color0: "#168d4f"', _JS)
        self.assertNotIn('color: "#f85149", color0:', _JS)
        self.assertNotIn('color0: "#3fb950"', _JS)

    def test_图表底色同花顺深灰(self):
        # 5 处 option 级 backgroundColor + dayModal 容器 div
        self.assertGreaterEqual(_JS.count('backgroundColor: "#1c1d21"'), 5)
        self.assertIn('background:#1c1d21', _JS)  # dayModal 容器 div
        self.assertNotIn('backgroundColor: "#000020"', _JS, "旧深蓝画布必须清干净")

    def test_均线调色板(self):
        self.assertIn(
            'const MA_COLORS = ["#ffffff", "#ffd000", "#ef39b2", "#16c060", '
            '"#2b8ed6", "#8f6fda", "#a8b4e6"];', _JS)
        self.assertIn('const MA365_COLOR = "#ff5c3c"', _JS)   # 233 年线=橙红
        self.assertIn('const MA144_COLOR = "#a8b4e6"', _JS)
        # 均线全实线（同花顺没有虚线/点线均线）
        self.assertNotIn('lineStyle: _isYear ? { width: 2, color: _color, type: "dashed" }', _JS)

    def test_MACD与RSI配色(self):
        self.assertIn('lineStyle: { color: "#ffffff", width: 1.4 }', _JS)   # 主图 DIF 白
        self.assertIn('lineStyle: { color: "#ffd000", width: 1.4 }', _JS)   # 主图 DEA 黄
        self.assertIn('color: "#0acc5a" } },', _JS)                          # 九宫格 RSI12 绿
        self.assertIn('color: "#2b8ed6" } },', _JS)                          # 九宫格 RSI24 蓝

    def test_量柱跟蜡烛一致(self):
        # 九宫格量柱（主图那份是按 o[1]>=o[0] 逐根着色的对象展开）
        self.assertIn('? { color: "#ff3d3d", borderColor: "#ff3d3d", borderWidth: 1 }', _JS)
        self.assertIn('{ color: "#1c1d21", borderColor: "#ffffff", borderWidth: 1 }', _JS)

    def test_蜡烛加粗(self):
        # 主图 / dayModal 分钟图 / 九宫格 三处蜡烛更粗 + 缩小类目间隙
        self.assertIn('barMaxWidth: 18, barCategoryGap: "8%"', _JS)   # 主图
        self.assertIn('barMaxWidth: 14, barCategoryGap: "8%"', _JS)   # dayModal
        self.assertIn('barMaxWidth: 12, barCategoryGap: "10%"', _JS)  # 九宫格

    def test_版本串一致(self):
        m = re.search(r'app\.js\?v=(\d{8}[a-z])', _HTML)
        self.assertTrue(m, "index.html 缺 app.js?v= 版本串")
        self.assertIn(f"app_boot_{m.group(1)}", _JS, "app.js 的 app_boot_ 版本必须与 index.html 对齐")


if __name__ == "__main__":
    unittest.main(verbosity=2)
