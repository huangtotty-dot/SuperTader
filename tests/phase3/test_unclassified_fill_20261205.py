# -*- coding: utf-8 -*-
"""未分类个股归类（2026-12-05）的静态防线。

owner：「市场上还有2000多支没有分类，请帮我逐个查询进行分类」，同时要求
「有些股票不能硬塞进去一级板块，还需要仔细查询」。

契约：
  ① 脚本只给**原本没有任何板块槽位**的票补一个槽，且每只只补一个（标记
     `unclassified_fill_20261205`）；已有槽位/legacy 不动；
  ② 补进去的 concept 必须能被前端层次解析（`二级` 或 `二级|二级-三级`，二级名
     出现在 `HIER_L2[板块]` 里），否则会变成看不见的孤票；
  ③ 新增的六个二级组（电力：环保与水务/燃气与供热；大消费：交运物流/家居家具/
     造纸包装/教育传媒）必须**两端同时注册**（gui.py 与 web/app.js），且全站唯一；
  ④ 不能硬塞的那批（`unclassified_pending_*.json`：通用机械 79、检测认证 22 等）
     必须保持无槽位——等 owner 定新板块。
"""
import json
import os
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402
from stock_hunter.modules.data_loader import DEFAULT_CATEGORY_MERGE as MERGE  # noqa: E402

MARK = "unclassified_fill_20261205"
PENDING = Path(_ROOT) / "t_io" / "validation" / "unclassified" / "unclassified_pending_20261205.json"
WL = Path(_ROOT) / "stock_hunter" / "watchlist_concept.json"
APP_JS = Path(_ROOT) / "web" / "app.js"


class TestUnclassifiedFill(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(WL.read_text(encoding="utf-8"))
        cls.marked = {c: r for c, r in cls.data.items()
                      if isinstance(r, dict) and MARK in r}

    # 刻意例外（见 fix_300758_pcb_20261206.py）：300758 七彩化学的 PCB 槽位是
    # 「股权与产业投资」参股口径，不是产品二级，允许二级名不在 HIER_L2 里。
    EXEMPT = {("300758", "PCB", "PCB股权与产业投资")}

    def test_01_归位后的二级名都能解析(self):
        """MARK 是**历史留痕**：后续脚本改了 concept 不会回写它，所以不能拿它当等式
        （2026-12-08 复核：改动前的 HEAD 上已有 932 条对不上，这个断言早就红了）。
        真正要守的是——**当下每个槽位的二级名都能被前端层次解析**，否则就是孤票。"""
        self.assertGreater(len(self.marked), 1900)
        semi = json.loads((Path(_ROOT) / "data_cleaning"
                           / "semiconductor_taxonomy_20261129.json")
                          .read_text(encoding="utf-8"))
        for code, rec in self.marked.items():
            filled = [k for k in range(1, 10) if str(rec.get(f"category{k}") or "").strip()]
            self.assertTrue(filled, code)
            for k in filled:
                cat = str(rec[f"category{k}"])
                concept = str(rec.get(f"concept{k}") or "").strip()
                head = concept.split("|")[0].strip()
                if (code, cat, head) in self.EXEMPT:
                    continue
                # 合并板块（煤化工→化工、有机硅→化工…）按归并后的一级板块验
                cat2 = MERGE.get(cat, cat)
                if not cat2:
                    continue                       # 机构/市场标签，不生成板块
                if cat2 == "半导体":      # 半导体走 SEMI_SECOND_LEVEL 特判层级
                    self.assertIn(head, semi, (code, cat, concept))
                else:
                    self.assertIn(head, gui.HIER_L2.get(cat2, set()), (code, cat, concept))
                if "|" in concept:
                    l2, l3 = concept.split("|", 1)
                    self.assertTrue(l3.startswith(l2 + "-"), (code, concept))

    def test_02_六个新二级组两端注册且唯一(self):
        new = {"环保与公用": {"环保与水务", "燃气与供热"},
               "交运物流": {"交运物流"},
               "轻工制造": {"造纸包装", "家居家具"},
               "大消费": {"教育传媒"},
               "通用机械": {"重型与搬运装备", "泵阀与流体", "压缩与通风", "电梯与楼宇",
                        "基础件与工具"},
               "专业服务": {"检测与认证", "计量与技术服务", "人力与商务"}}
        # owner 2026-12-05：环保/燃气不挂在电力下、交运物流不挂在大消费下
        self.assertNotIn("环保与水务", gui.HIER_L2["电力"])
        self.assertNotIn("燃气与供热", gui.HIER_L2["电力"])
        self.assertNotIn("交运物流", gui.HIER_L2["大消费"])
        self.assertNotIn("造纸包装", gui.HIER_L2["大消费"])
        self.assertNotIn("家居家具", gui.HIER_L2["大消费"])
        js = APP_JS.read_text(encoding="utf-8")
        for board, l2s in new.items():
            self.assertTrue(l2s <= gui.HIER_L2[board], board)
            for l2 in l2s:
                self.assertIn(f'"{l2}"', js, l2)
        all_l2 = [x for s in gui.HIER_L2.values() for x in s]
        self.assertEqual(len(all_l2), len(set(all_l2)), "二级名必须全局唯一")
        # 前端版本串必须存在且是「日期+序号」形态（WebView2 按 URL 缓存 JS）；
        # 原先写死 20261205z6，之后每次合法 bump 都会把这个守卫刷成假红。
        import re
        idx = Path(_ROOT, "web", "index.html").read_text(encoding="utf-8")
        self.assertRegex(idx, r"app\.js\?v=\d{8}[a-z0-9]*")

    def test_03_待定批次只能由留痕脚本归位(self):
        """待定批次（盛龙/展芯/天宸）不许被本脚本悄悄塞进板块。

        2026-12-06 它们已由 `legacy318_fill_20261206` 正式归位（有色金属-钼 /
        半导体-模拟与电源管理 / 地产-住宅开发），所以现在的契约是：**要么仍无槽位，
        要么带后续脚本的留痕且二级名可解析**——不能是「无声无息多了一个板块」。"""
        pend = json.loads(PENDING.read_text(encoding="utf-8"))
        self.assertEqual({"001257", "301707", "600620"},
                         {row["code"] for row in pend})
        for row in pend:
            code = row["code"]
            rec = self.data.get(code) or {}
            self.assertNotIn(MARK, rec, code)
            slots = [k for k in range(1, 10) if str(rec.get(f"category{k}") or "").strip()]
            if not slots:
                continue
            self.assertTrue(any(k.endswith("_fill_20261206") for k in rec),
                            f"{code} 被无留痕地塞进板块")
            for k in slots:
                cat = str(rec[f"category{k}"])
                head = str(rec.get(f"concept{k}") or "").split("|")[0].strip()
                if cat == "半导体":
                    continue
                self.assertIn(head, gui.HIER_L2.get(cat, set()), (code, cat, head))

    def test_04_两个新板块有成员且有三級(self):
        for board, n_l2 in (("通用机械", 5), ("专业服务", 3)):
            members = [c for c, r in self.data.items() if isinstance(r, dict)
                       and any(str(r.get(f"category{k}") or "") == board
                               for k in range(1, 10))]
            self.assertGreaterEqual(len(members), 60 if board == "通用机械" else 20, board)
            l2s = set()
            for c in members:
                rec = self.data[c]
                for k in range(1, 10):
                    if str(rec.get(f"category{k}") or "") == board:
                        l2s.add(str(rec.get(f"concept{k}") or "").split("|")[0])
            self.assertEqual(n_l2, len(l2s), (board, l2s))


if __name__ == "__main__":
    unittest.main()
