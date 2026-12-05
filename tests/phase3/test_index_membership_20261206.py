# -*- coding: utf-8 -*-
"""个股 → 所属指数 守卫（2026-12-06 owner：联动面板要列出所属指数）。

契约（`core/index_membership.py`）：
  · 档缺失/过期（7 天）⇒ **后台单飞**重建，js_api 线程零网络；
  · `indexes_of` 只认 6 位码，按 INDEXES 顺序返回（大盘 → 中小盘 → 板块指数）；
  · 档内容与读取解耦：测试用临时档，不依赖 t_io 真实数据。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core import index_membership as im  # noqa: E402


class TestIndexMembership(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.fp = os.path.join(self._tmp.name, "index_membership.json")
        self._patches = [mock.patch.object(im, "_FP", self.fp),
                         mock.patch.object(im, "_mem", {"mtime": None, "members": {}})]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def _write(self, members):
        with open(self.fp, "w", encoding="utf-8") as f:
            json.dump({"built_at": "2026-12-06 10:00:00",
                       "indexes": {n: 1 for n in members.values().__iter__().__next__() if False},
                       "members": members}, f, ensure_ascii=False)

    def test_多个指数按顺序列出(self):
        self._write({"600519": ["上证50", "沪深300"], "000858": ["深证成指", "沪深300"]})
        self.assertEqual(im.indexes_of("600519"), ["沪深300", "上证50"])   # INDEXES 顺序
        self.assertEqual(im.indexes_of("000858"), ["沪深300", "深证成指"])
        self.assertEqual(im.indexes_of("600000"), [])

    def test_非六位码直接空且不触发重建(self):
        with mock.patch.object(im, "_kick_build") as kb:
            self.assertEqual(im.indexes_of("sh000001"), [])
            self.assertEqual(im.indexes_of(""), [])
            kb.assert_not_called()

    def test_缺档后台重建而不是同步拉网络(self):
        with mock.patch.object(im, "_kick_build") as kb:
            self.assertEqual(im.indexes_of("600519"), [])
            kb.assert_called_once()

    def test_未知指数名被过滤(self):
        self._write({"600519": ["沪深300", "某不存在的指数"]})
        self.assertEqual(im.indexes_of("600519"), ["沪深300"])


class TestLinkedPannelWiring(unittest.TestCase):
    def test_联动接口带指数且零网络(self):
        src = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
        inv = src.index("def load_linked_stocks")
        body = src[inv:inv + 14000]
        self.assertIn('"indexes": _linked_indexes(base)', body)
        i = src.index("def _linked_indexes(code)")
        fn = src[i:i + 700]
        for bad in ("urlopen(", "requests.get(", "requests.post("):
            self.assertNotIn(bad, fn)

    def test_前端渲染指数(self):
        app = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("t.indexes", app)


if __name__ == "__main__":
    unittest.main()
