# -*- coding: utf-8 -*-
"""站上5日线：当前轮 + 上一轮总天数（2026-12-04 owner）。"""
import inspect
import os
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402


class TestMa5StreakPrev(unittest.TestCase):
    def test_backend_has_prev(self):
        self.assertTrue(hasattr(gui.Api, "_ma5_streak_prev"))
        src = inspect.getsource(gui.Api._ma5_streak_info)
        self.assertIn("上一轮", src)
        self.assertIn("_MA5_STREAK_CACHE", src)
        self.assertIn("prev_break", src)

    def test_frontend_column(self):
        js = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function ma5PrevHtml", js)
        self.assertIn("ma5_streak_prev", js)
        self.assertIn("ma5PrevBreakHtml", js)
        self.assertIn("ma5CurBreakHtml", js)
        self.assertIn("ma5_streak_break", js)
        self.assertIn("ma5_streak_prev_break", js)
        self.assertIn("上一轮", js)


if __name__ == "__main__":
    unittest.main()
