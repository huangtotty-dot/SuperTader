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

    def test_01_只补一个槽且可解析(self):
        self.assertGreater(len(self.marked), 1900)
        for code, rec in self.marked.items():
            filled = [k for k in range(1, 10)
                      if str(rec.get(f"category{k}") or "").strip()
                      and str(rec.get(f"concept{k}") or "") == rec[MARK]]
            self.assertEqual(1, len(filled), code)
            k = filled[0]
            cat = str(rec[f"category{k}"])
            concept = str(rec[f"concept{k}"])
            head = concept.split("|")[0]
            if cat == "半导体":      # 半导体走 SEMI_SECOND_LEVEL 特判层级
                semi = json.loads((Path(_ROOT) / "data_cleaning"
                                   / "semiconductor_taxonomy_20261129.json")
                                  .read_text(encoding="utf-8"))
                self.assertIn(head, semi, (code, cat, concept))
            else:
                self.assertIn(head, gui.HIER_L2.get(cat, set()), (code, cat, concept))
            if "|" in concept:
                l2, l3 = concept.split("|", 1)
                self.assertTrue(l3.startswith(l2 + "-"), (code, concept))
            self.assertTrue(str((rec.get("concept_reason") or {}).get(concept) or "").strip(),
                            code)
            self.assertTrue((rec.get("concept_desc") or {}).get(head), code)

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
        # 前端版本串必须已 bump（WebView2 缓存）
        idx = Path(_ROOT, "web", "index.html").read_text(encoding="utf-8")
        self.assertIn("app.js?v=20261205z4", idx)

    def test_03_待定批次不许被偷偷塞进板块(self):
        """两轮之后只剩 3 只实在查不到主营的（盛龙/展芯/天宸）——它们必须保持无槽位。"""
        pend = json.loads(PENDING.read_text(encoding="utf-8"))
        self.assertEqual({"001257", "301707", "600620"},
                         {row["code"] for row in pend})
        for row in pend:
            rec = self.data.get(row["code"]) or {}
            self.assertNotIn(MARK, rec, row["code"])
            self.assertFalse(any(str(rec.get(f"category{k}") or "").strip()
                                 for k in range(1, 10)), row["code"])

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
