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
        self.assertIn("_all && rows.some(r => r && r.sector)", self.js[i:i + 120])
        self.assertIn("il-sector-box", block)                 # 每个板块一个方格
        self.assertIn("il-sector-rows", block)
        self.assertIn("cols2", block)                         # 大组内部双列
        self.assertIn("按板块分类", self.js)
        # 组排序：只数降序 → 名称
        self.assertIn("b[1].length - a[1].length", block)


if __name__ == "__main__":
    unittest.main(verbosity=2)
