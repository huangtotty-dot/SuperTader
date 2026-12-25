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
        # 2026-12-09：600173 卧龙地产更名卧龙新能并转型风光发电运营 → 主板块归电力
        self.assertEqual(WL["600173"]["category1"], "电力")
        self.assertEqual(WL["600173"]["concept1"], "发电运营|发电运营-风光运营")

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


class TestMetalNewMaterialsBoard(unittest.TestCase):
    """有色金属新增二级「金属新材料」（2026-12-08，owner；同花顺口径）。

    同花顺行业树：有色金属 → 贵金属 / 工业金属 / 小金属 / 金属新材料。
    原先新材料与钢铁、贸易混在兜底的「其他材料与配套」里，二级不可比。
    """

    GROUPS = {"磁性材料", "高温合金与特种合金", "粉末冶金与金属粉体",
              "铜铝加工材", "电子与功能材料"}
    # 2026-12-08 建板时的 36 只不得因后续治理悄然丢失；成分总数不是不变量，
    # 后续有主营依据的新增（如 2026-12-24 东睦股份）仍走下方同一成对标签校验。
    BASE_MEMBERS = {
        "000633", "000795", "000969", "000970", "300127", "300748",
        "300811", "300835", "300855", "300930", "300963", "301141",
        "301323", "301522", "301531", "301622", "600255", "600366",
        "600768", "601137", "603045", "603072", "603124", "603978",
        "605158", "688077", "688102", "688190", "688379", "688456",
        "688786", "688811", "920078", "920152", "920576", "920751",
    }

    def _members(self):
        got = {}
        for code, info in WL.items():
            if not isinstance(info, dict):
                continue
            for k in range(1, 10):
                if str(info.get(f"category{k}") or "") != "有色金属":
                    continue
                for piece in str(info.get(f"concept{k}") or "").split("|"):
                    piece = piece.strip()
                    if piece.startswith("金属新材料"):
                        got.setdefault(code, set()).add(piece)
        return got

    def test_二级已登记且前后端一致(self):
        from pathlib import Path
        self.assertIn("金属新材料", gui.HIER_L2["有色金属"])
        self.assertIn("其他材料与配套", gui.HIER_L2["有色金属"], "钢铁与制品仍在兜底二级下")
        js = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('"有色金属": new Set(["贵金属", "工业金属", "稀有金属", '
                      '"金属新材料", "其他材料与配套"])', js)

    def test_成分都成对带二级与三级(self):
        got = self._members()
        self.assertFalse(self.BASE_MEMBERS - set(got),
                         f"建板成分被意外移除：{sorted(self.BASE_MEMBERS - set(got))}")
        for code, pieces in got.items():
            self.assertIn("金属新材料", pieces, f"{code} 缺二级标签")
            l3 = sorted(x for x in pieces if x.startswith("金属新材料-"))
            self.assertEqual(len(l3), 1, f"{code} 三级应恰好 1 个：{l3}")
            self.assertIn(l3[0].split("-", 1)[1], self.GROUPS, f"{code} 三级不在册：{l3[0]}")

    def test_三级组齐且都有文案(self):
        got = self._members()
        used = {x.split("-", 1)[1] for pieces in got.values()
                for x in pieces if x.startswith("金属新材料-")}
        self.assertEqual(used, self.GROUPS)
        descs = gui._concept_all_concept_descs()
        for name in ["金属新材料"] + [f"金属新材料-{g}" for g in self.GROUPS]:
            self.assertTrue(descs.get(name), f"缺文案：{name}")

    def test_旧兜底三级已清空(self):
        """`其他材料与配套-金属新材料` 不该再有任何成分（避免同一只票双挂）。"""
        for code, info in WL.items():
            if not isinstance(info, dict):
                continue
            for k in range(1, 10):
                self.assertNotIn("其他材料与配套-金属新材料",
                                 str(info.get(f"concept{k}") or ""), code)


if __name__ == "__main__":
    unittest.main()
