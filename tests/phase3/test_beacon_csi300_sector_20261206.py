# -*- coding: utf-8 -*-
"""风向标「沪深300 按板块分类显示」（2026-12-06 owner：「沪深300按照板块分类显示」）。

契约：
  ① 后端给沪深300 成分行带 `sector`（一级板块），来源 `gui._sector_map()`——
     取第 1 个**非指数/机构**的 category{1..9}，过 `_SECTOR_MERGES`；没板块的用
     legacy 行业名经 `_SECTOR_LEGACY_MAP` 映射（仅展示用，不改数据）；仍未命中 → 其他（未归类）。
     ⚠️ 不能用 `_concept_board()`：它取"主板块"，工商银行会整组挂在「同花顺中特估100」下。
  ② 前端只对沪深300 卡按 `sector` 分组——每个板块一个**独立方格**（`il-sector-box`，
     组头组名＋只数；>10 只的格内部双列），方格按只数降序，
     组内保持后端「当日涨幅降序」；其余指数卡（含中证1000 的 seg 分组）不受影响。

运行：python -m unittest tests.phase3.test_beacon_csi300_sector_20261206
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TestSectorMap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gui
        cls.gui = gui
        cls.map = gui._sector_map()

    def test_样本股落进板块而不是指数板块(self):
        self.assertEqual(self.map.get("600519"), "大消费")   # 贵州茅台
        self.assertEqual(self.map.get("601398"), "金融")     # 工商银行（旧口径会挂中特估100）
        self.assertEqual(self.map.get("600036"), "金融")     # 招商银行
        self.assertEqual(self.map.get("300750"), "电池")     # 宁德时代

    def test_沪深300成分几乎全覆盖(self):
        from core.index_membership import members_of
        hs = members_of("沪深300")
        self.assertGreaterEqual(len(hs), 300)
        miss = [c for c in hs if self.map.get(c) == "其他（未归类）"]
        self.assertLessEqual(len(miss), 5, miss)             # 兜底桶要小；超了说明映射漏了行业

    def test_组名不含指数板块(self):
        from core.index_membership import members_of
        hs = members_of("沪深300")
        bad = {self.map.get(c) for c in hs} & set(self.gui._SECTOR_EXCLUDE)
        self.assertEqual(set(), bad)

    def test_旧行业名经展示映射归位(self):
        # 只有指数槽位的大票：legacy 行业名 → 板块名（仅展示，不改数据）
        self.assertEqual(self.map.get("002594"), "汽车")     # 比亚迪（乘用车）
        self.assertEqual(self.map.get("000333"), "大消费")   # 美的集团（白色家电）
        self.assertEqual(self.map.get("601318"), "金融")     # 中国平安（保险业）


class TestWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.py = (ROOT / "gui.py").read_text(encoding="utf-8")
        cls.js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")

    def test_后端行带sector且来自_sector_map(self):
        s = self.py.index('sectors.append({"name": "沪深300"')
        block = self.py[max(0, s - 1600):s]
        self.assertIn('"sector": _bmap.get(c) or "其他（未归类）"', block)
        self.assertIn("_bmap = _sector_map()", block)
        self.assertNotIn("_bmap = _concept_board()", block)

    def test_前端按sector分组且只对沪深300(self):
        i = self.js.index("const _bySector =")
        block = self.js[i:i + 2200]
        self.assertIn("_secNames.has(name) && rows.some(r => r && r.sector)", self.js[i:i + 140])
        self.assertIn("il-sector-box", block)                 # 每个板块一个方格
        self.assertIn("il-sector-rows", block)
        # 2026-12-06 owner 追加：「当日涨幅 5日涨幅 总市值信息消失了」⇒ 框内行必须仍是
        # 完整四列（rowHtml 带 il-mc / il-c5 / il-pct），不能退回只列名字。
        self.assertIn("arr.map(rowHtml)", block)
        self.assertIn("按板块分类", self.js)
        # 组排序：只数降序 → 名称
        self.assertIn("b[1].length - a[1].length", block)


class TestOtherIndexCards(unittest.TestCase):
    """2026-12-06 owner：「上证50 和 科创50 做同样的操作」——这三张指数卡都按板块分小框。"""

    @classmethod
    def setUpClass(cls):
        cls.py = (ROOT / "gui.py").read_text(encoding="utf-8")
        cls.js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")

    def test_后端给三张指数卡补sector(self):
        self.assertIn('if _nm not in ("沪深300", "上证50", "科创50"):', self.py)
        self.assertIn('_r["sector"] = _smap.get(str(_r.get("code")))', self.py)

    def test_前端分格名单含上证50科创50(self):
        self.assertIn('const _secNames = new Set(["沪深300", "上证50", "科创50"]);', self.js)
        # 分格卡要整行宽度，否则 148px 的小框在窄格子里挤成一列
        self.assertIn("const big = n > 60 || _bySector;", self.js)

    def test_load_index_leaders_行带sector(self):
        import gui
        from core import index_leaders as il

        def _skip_rebuild():
            # get_cached 持锁调度，桩内不能重复获取同一把非重入锁。
            il._state["running"] = False

        # 本用例只验证 sector 映射；名单与 MACD 标记均可读现有缓存，不启动生产重建。
        with mock.patch.object(il, "_kick_build", side_effect=_skip_rebuild), \
             mock.patch.object(gui, "_il_marks_kick", return_value=None):
            pay = gui.Api().load_index_leaders()
        items = pay.get("items") or {}
        if "上证50" not in items:          # 名单还没建好（后台单飞在建）⇒ 本用例不可判
            self.skipTest("index_leaders 名单尚未就绪")
        for nm in ("沪深300", "上证50", "科创50"):
            rows = items.get(nm) or []
            self.assertTrue(rows, nm)
            self.assertEqual(len(rows), sum(1 for r in rows if r.get("sector")), nm)


if __name__ == "__main__":
    unittest.main(verbosity=2)
