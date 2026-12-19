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


class TestEmSource(unittest.TestCase):
    """东财数据中心解析（2026-12-06：新浪分页给不全，改东财主源）。"""

    def test_分页与过滤(self):
        pages = {1: {"result": {"pages": 2, "data": [{"SECURITY_CODE": "600519"},
                                                    {"SECURITY_CODE": "000858"}]}},
                 2: {"result": {"pages": 2, "data": [{"SECURITY_CODE": "300750"},
                                                    {"SECURITY_CODE": "BAD"}]}}}
        seen = []

        def fake_get(host, path, timeout=12.0, encoding="utf-8"):
            self.assertIn("datacenter-web.eastmoney.com", host)
            seen.append(path)
            page = int(path.split("pageNumber=")[1].split("&")[0])
            return json.dumps(pages[page])

        with mock.patch.object(im, "_get", fake_get):
            got = im._em_members("000300")
        self.assertEqual(got, {"600519", "000858", "300750"})
        self.assertEqual(len(seen), 2, "必须翻到 pages 为止")

    def test_东财空则回退新浪(self):
        with mock.patch.object(im, "_em_members", return_value=set()), \
                mock.patch.object(im, "_sina_members_soft",
                                  side_effect=lambda idx: {"920725"} if idx == "899050" else set()):
            d = im._build_members()
        self.assertEqual(d["members"].get("920725"), ["北证50"])


class Test指数成分反查(unittest.TestCase):
    def test_members_of(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        fp = os.path.join(self._tmp.name, "m.json")
        with open(fp, "w", encoding="utf-8") as f:
            json.dump({"members": {"600519": ["沪深300", "上证50"],
                                   "000858": ["沪深300"],
                                   "920725": ["北证50"]}}, f)
        with mock.patch.object(im, "_FP", fp), \
                mock.patch.object(im, "_mem", {"mtime": None, "members": {}}):
            self.assertEqual(im.members_of("沪深300"), ["000858", "600519"])
            self.assertEqual(im.members_of("北证50"), ["920725"])
            self.assertEqual(im.members_of("中证500"), [])


class Test风向标沪深300卡(unittest.TestCase):
    """2026-12-06 owner：「市场风向标中补充沪深300中的全部成分股」——单独一张指数卡，
    行不按龙头/中军过滤（全部列出），不带排名。"""

    def test_骨架追加指数卡(self):
        src = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
        i = src.index("def _beacon_skeleton")
        body = src[i:i + 20000]
        self.assertIn('_idx_members("沪深300")', body)
        self.assertIn('"kind": "index"', body)
        # 指数卡必须是 sectors.append 的最后一步（排在最后，不挤乱前10/变化告警）
        self.assertLess(body.index('"kind": "index"'),
                        body.index("return _day, sectors, list(dict.fromkeys(all_codes))"))

    def test_前端指数卡不排名(self):
        app = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('sec.kind === "index"', app)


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
