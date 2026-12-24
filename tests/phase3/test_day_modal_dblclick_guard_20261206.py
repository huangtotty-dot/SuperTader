# -*- coding: utf-8 -*-
"""日内 5 分钟弹窗不要"自动弹"（2026-12-06 owner：「老是会自动弹窗5分钟线」）。

背景：`#dayModal` 只有一个开窗入口 —— document 级的 `dblclick` 监听。原实现只要
双击点落在 `#stockChart` **容器**里就弹：图例、dataZoom 滑块、左右坐标轴留白、
空白处全算命中 ⇒ 常规双击（图例/滑块/快速连点）就"自动"弹窗；非日 K 周期还要
再弹一个错误框（错误框本身也是弹窗）。

契约（静态钉住）：
  · 双击必须**真正落在某根日 K 上**才开窗：`_dblHitsCandle()` 先查主图 grid 矩形，
    再查该列 K 线的 [最低,最高] 像素带（±6px）；
  · 不命中 / 非日K / 换算失败 → **静默返回**，不再 `_dayModalError` 弹框；
  · 取不到 grid/坐标时 fail-open（返回 true），别把功能整死。
"""
import os
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")


def _dbl_block() -> str:
    # 页面上有多个 dblclick 监听（成交额浮窗等），按安装器的守卫键定位 K 线那个
    i = _JS.index("__chartDblClickInstalled")
    return _JS[i:i + 1600]


class TestDayModalDblClickGuard(unittest.TestCase):
    def test_只认落在K线上的双击(self):
        blk = _dbl_block()
        self.assertIn("_dblHitsCandle(", blk)
        self.assertIn("getBoundingClientRect()", blk)
        # grid 矩形 + K 线纵向像素带两道闸
        self.assertIn('getComponent("grid", 0)', _JS)
        self.assertIn("convertToPixel({ yAxisIndex: 0 }, bar[3])", _JS)
        self.assertIn("convertToPixel({ yAxisIndex: 0 }, bar[2])", _JS)

    def test_不命中时静默不再弹错误框(self):
        blk = _dbl_block()
        self.assertNotIn("_dayModalError(", blk, "双击未命中不该再弹错误框（那也是自动弹窗）")
        self.assertIn('if (stockChartPeriod !== "daily") return;', blk,
                      "非日K周期要静默忽略，不再弹「只有日K能看日内」")

    def test_fail_open保护(self):
        i = _JS.index("function _dblHitsCandle(")
        body = _JS[i:i + 2800]
        self.assertIn("return true", body, "取不到 grid/坐标时必须 fail-open")
        self.assertIn("Math.min(hi, lo)", body)

    def test_类目轴换像素只传标量x(self):
        """2026-12-24 实报：双击日K不出分时。根因是 {xAxisIndex:0} 传了 [x,y]（应传标量 x），
        ECharts 内部对数组做减法得 NaN，坐标带判定永远失败。钉住所有 xAxisIndex 调用点。"""
        import re
        bad = re.findall(r"convertFromPixel\(\{\s*xAxisIndex:\s*0\s*\},\s*\[", _JS)
        self.assertEqual(bad, [], "{xAxisIndex:0} 必须传标量 x，不能传 [x,y]")
        # 日K双击仍要具备轴指针悬停日兜底（像素换算失败时还能认那根K线）
        i = _JS.index("function _dblHitsCandle(")
        body = _JS[i:i + 2400]
        self.assertIn("_chartHoverDay", body)
        self.assertIn("convertFromPixel({ xAxisIndex: 0 }, x)", body)


if __name__ == "__main__":
    unittest.main()
