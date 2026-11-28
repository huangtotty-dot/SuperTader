# -*- coding: utf-8 -*-
"""箱体震荡评定额度（core.box_osc）离线单测（2026-11-28）。

守三件事：
  ① 实时扫描与历史统计同源 —— gui 与 core.box_osc_hist 都调 `evaluate()`；
  ② 实证门槛生效：跨度 <90 天、振幅 <5% 或 >20%、磨盘 <55 天、|斜率| >0.2%/日 必须 None；
  ③ 评分/分档边界：score_of 与 tier_of 与口径表一致（A≥90 / B≥80 / C）。

箱体识别器本身由 `_detect_boxes` 的既有测试覆盖；这里把 `_box_for/_cons_bars` 打桩，
只测**门槛与评分**这一层（避免构造能骗过真实检测器的合成帧）。
"""
import os
import sys
import unittest
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pandas as pd  # noqa: E402

import core.box_osc as BO  # noqa: E402
import core.scanners as SC  # noqa: E402


def _frame(last=10.0, n=160):
    """收盘在 9.8/10.2 之间小幅波动（箱体边界由打桩给出，故只需合理数列）。"""
    px = [9.8 if i % 2 else 10.2 for i in range(n)]
    px[-1] = last
    return pd.DataFrame({"date": [f"2026-01-{(i % 28) + 1:02d}" for i in range(n)],
                         "open": px, "high": [p + 0.03 for p in px],
                         "low": [p - 0.03 for p in px], "close": px,
                         "volume": [1000.0] * n})


_BOX = {"high": 10.60, "low": 9.40, "width": 12.0, "days": 100}


class TestEvaluateGates(unittest.TestCase):
    def _eval(self, box=None, cons=60, df=None):
        b = dict(_BOX if box is None else box)
        with mock.patch.object(SC, "_box_for", lambda *a, **kw: b), \
                mock.patch.object(SC, "_cons_bars", lambda *a, **kw: cons):
            return BO.evaluate(df if df is not None else _frame())

    def test_标准长箱体命中(self):
        m = self._eval()
        self.assertIsNotNone(m, "100 天跨度、12% 振幅、磨盘 60、平坦——应命中")
        self.assertIn(m["tier"], ("A", "B", "C"))
        self.assertGreaterEqual(m["days"], BO.MIN_BOX_DAYS)
        self.assertTrue(0 < m["score"] <= 100)

    def test_跨度不足90天剔除(self):
        self.assertIsNone(self._eval(box={**_BOX, "days": 89}))

    def test_死箱振幅小于5剔除(self):
        self.assertIsNone(self._eval(box={**_BOX, "width": 4.9}))

    def test_宽箱振幅大于20剔除(self):
        self.assertIsNone(self._eval(box={**_BOX, "width": 20.5}))

    def test_磨盘不足55天剔除(self):
        self.assertIsNone(self._eval(cons=54))

    def test_斜率过陡剔除(self):
        df = _frame(n=160)
        for i in range(150, 160):
            df.loc[i, "close"] = 9.9 + 0.02 * i       # 尾段持续抬升 ⇒ 斜率超 0.2%/日
        self.assertIsNone(self._eval(df=df))

    def test_位置贴上沿剔除(self):
        self.assertIsNone(self._eval(df=_frame(last=10.55)))


class TestScoreTable(unittest.TestCase):
    def test_评分单调性(self):
        base = BO.score_of(100, 12.5, 60, 0.0)
        self.assertGreater(base, BO.score_of(100, 12.5, 30, 0.0), "磨盘越多分越高")
        self.assertGreater(base, BO.score_of(100, 20.0, 60, 0.0), "振幅 12.5% 优于 20%")
        self.assertGreater(base, BO.score_of(100, 12.5, 60, 0.18), "越平越好")

    def test_分档边界(self):
        self.assertEqual(BO.tier_of(90), "A")
        self.assertEqual(BO.tier_of(89.9), "B")
        self.assertEqual(BO.tier_of(80), "B")
        self.assertEqual(BO.tier_of(79.9), "C")

    def test_单一真源(self):
        """gui 与历史统计必须都调 core.box_osc.evaluate（静态断言，防口径漂移）。"""
        gui_src = open(os.path.join(_ROOT, "gui.py"), encoding="utf-8").read()
        hist_src = open(os.path.join(_ROOT, "core", "box_osc_hist.py"), encoding="utf-8").read()
        self.assertIn("from core.box_osc import evaluate", gui_src)
        self.assertIn("from core.box_osc import evaluate", hist_src)


if __name__ == "__main__":
    unittest.main()
