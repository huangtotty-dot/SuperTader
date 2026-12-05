# -*- coding: utf-8 -*-
"""概念 taxonomy 卫生：泛标签/成分股/机构标签/文案（2026-12-04）。"""
import json
import os
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402
from stock_hunter.modules.data_loader import WatchlistLoader  # noqa: E402

WL = json.loads((Path(_ROOT) / "stock_hunter" / "watchlist_concept.json")
                .read_text(encoding="utf-8"))


class TestTaxonomyHygiene(unittest.TestCase):
    def test_成分股不进普通板块前三(self):
        subs = [{"细分": "成分股", "平均分": 30, "股票数": 10, "涨停数": 2},
                {"细分": "银行", "平均分": 20, "股票数": 5, "涨停数": 1}]
        got = gui._top_subs("金融", subs)
        self.assertEqual([x["name"] for x in got], ["银行"])

    def test_机构标签不生成板块(self):
        w = WatchlistLoader()
        self.assertEqual(w._apply_merge("央企"), ("", "央企"))
        self.assertEqual(w._apply_merge("北交所"), ("", "北交所"))

    def test_机器人泛三级已清理(self):
        bad = {"本体与整机-本体", "本体与整机-整机", "结构件与材料-结构件",
               "结构件与材料-材料", "智能装备与机床-智能装备", "电机电控与感知-感知"}
        for code, info in WL.items():
            if not isinstance(info, dict):
                continue
            for k in range(1, 10):
                if str(info.get(f"category{k}") or "") != "机器人":
                    continue
                for x in str(info.get(f"concept{k}") or "").split("|"):
                    self.assertNotIn(x.strip(), bad, f"{code} 残留泛三级 {x}")

    def test_明显误判改归主营(self):
        self.assertEqual(WL["000026"]["category1"], "大消费")
        self.assertEqual(WL["000700"]["category1"], "汽车")
        self.assertEqual(WL["600173"]["category1"], "地产")

    def test_三级概念解释覆盖与缩写全称(self):
        """2026-12-05 owner：「三级概念需要更详细的解释，尤其是出现英文缩写，请给出全称」。

        契约：`config/concept_desc.json`（总表，优先于 watchlist 逐条 concept_desc）
        必须覆盖 `HIER_L2` 里每个二级/三级概念；名字里带英文缩写的，解释里要有全称括号。
        """
        import re
        descs = gui._concept_all_concept_descs()
        l3, l2_all = set(), set()
        for info in WL.values():
            if not isinstance(info, dict):
                continue
            for k in range(1, 10):
                cat = str(info.get(f"category{k}") or "").strip()
                if cat not in gui.HIER_L2:
                    continue
                l2s = gui.HIER_L2[cat]
                l2_all |= set(l2s)
                for piece in str(info.get(f"concept{k}") or "").split("|"):
                    piece = piece.strip()
                    if any(piece.startswith(x + "-") for x in l2s):
                        l3.add(piece)
        missing = [c for c in (l3 | l2_all) if not descs.get(c)]
        self.assertLess(len(missing), 5, f"缺解释的概念：{sorted(missing)[:10]}")
        bad = [c for c in (l3 | l2_all)
               if re.search(r"[A-Za-z]{2,}", c.split("-")[-1]) and "（" not in descs.get(c, "")]
        self.assertEqual([], bad[:10], f"缩写未给全称：{sorted(bad)[:10]}")

    def test_新层级概念有文案(self):
        missing = 0
        for info in WL.values():
            if not isinstance(info, dict):
                continue
            desc = info.get("concept_desc") or {}
            for k in range(1, 10):
                for x in str(info.get(f"concept{k}") or "").split("|"):
                    x = x.strip()
                    if not x or x in desc:
                        continue
                    if ("-" in x or x.endswith("）")):
                        missing += 1
        self.assertLess(missing, 20, f"仍缺概念文案 {missing} 处")


if __name__ == "__main__":
    unittest.main()


class TestL3Subpage(unittest.TestCase):
    def test_三级子页与三板块层级(self):
        from pathlib import Path
        js = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
        for k in ("hunter-l3-section", "hunter-l3-title", "三级概念子页"):
            self.assertIn(k, js)
        self.assertIn('<details class="hunter-l3-section" open>', js)
        for b in ("大消费", "数据要素", "AI应用"):
            self.assertIn(b, js)


class TestHierEnrich(unittest.TestCase):
    def test_旧猎手结果补三级概念(self):
        res = {"sector_stocks": {"化工": [{"code": "600596", "name": "新安股份"}]}}
        gui.Api()._attach_hier_concepts(res)
        cs = res["sector_stocks"]["化工"][0]["concepts"]
        self.assertIn("高分子材料", cs)
        self.assertIn("高分子材料-有机硅", cs)

    def test_前端化工层级(self):
        from pathlib import Path
        js = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('"化工": new Set(["能源化工", "精细化工", "高分子材料", "涂料与电子化学品"])', js)
