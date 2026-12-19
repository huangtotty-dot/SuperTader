# -*- coding: utf-8 -*-
"""银行板块全A补充 + 酒类合并（2026-12-05）的静态防线。

owner 两次指令：
  · 「银行股明显数量太少，请继续查询进行补充」→ A 股 42 家上市银行全部进金融/银行，
    三级拆成 国有大型银行 6 / 股份制银行 9 / 城商行 17 / 农商行 10；
  · 「大消费里面的『白酒』和『酒类』属于一个概念，需要合并」→ 酒类是白酒的严格子集
    （5 只全部同时带白酒），只保留「食品饮料-白酒」。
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

WL_PATH = Path(_ROOT) / "stock_hunter" / "watchlist_concept.json"
GLOBAL_DESC = Path(_ROOT) / "config" / "concept_desc.json"

BANK_GROUPS = {
    "国有大型银行": "601398 601939 601288 601988 601328 601658".split(),
    "股份制银行": "600036 601166 600000 601998 600016 601818 600015 000001 601916".split(),
    "城商行": "601169 600926 002142 600919 601229 601009 601838 601577 002948 "
             "601665 600928 002936 601963 601997 601187 001227 002966".split(),
    "农商行": "601077 002958 600908 601860 601128 002839 603323 002807 601528 601825".split(),
}
ALL_BANKS = [c for cs in BANK_GROUPS.values() for c in cs]
OLD_L3 = {"银行-国有与股份制银行", "银行-城农商行"}


def _slots(rec):
    out = []
    for k in range(1, 10):
        cat = str(rec.get(f"category{k}") or "").strip()
        if cat:
            out.append((k, cat, str(rec.get(f"concept{k}") or "").strip()))
    return out


class TestBankBoard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(WL_PATH.read_text(encoding="utf-8"))

    def test_01_42只银行全在金融槽且三级正确(self):
        self.assertEqual(42, len(set(ALL_BANKS)), "分组表自身不能重复")
        l3_of = {c: l3 for l3, cs in BANK_GROUPS.items() for c in cs}
        for code in ALL_BANKS:
            rec = self.data.get(code)
            self.assertIsInstance(rec, dict, code)
            fin = [s for s in _slots(rec) if s[1] == "金融"]
            self.assertEqual(1, len(fin), f"{code} 金融槽数")
            _, _, concept = fin[0]
            want = f"银行|银行-{l3_of[code]}"
            self.assertEqual(want, concept, f"{code} {rec.get('name')}")

    def test_02_每组只数与旧三级退场(self):
        counts = {}
        for code in ALL_BANKS:
            _, _, concept = [s for s in _slots(self.data[code]) if s[1] == "金融"][0]
            counts[concept] = counts.get(concept, 0) + 1
        self.assertEqual({f"银行|银行-{k}": len(v) for k, v in BANK_GROUPS.items()}, counts)
        for code, rec in self.data.items():
            if not isinstance(rec, dict):
                continue
            for _, cat, concept in _slots(rec):
                for t in concept.split("|"):
                    self.assertNotIn(t.strip(), OLD_L3, f"{code} 残留旧三级 {t}")

    def test_03_解释与理由齐全(self):
        descs = json.loads(GLOBAL_DESC.read_text(encoding="utf-8"))
        for k in ["银行"] + [f"银行-{x}" for x in BANK_GROUPS]:
            self.assertTrue(str(descs.get(k) or "").strip(), k)
        # 逐只：三级 concept 必须有理由；旧三级 desc 键要清掉
        for code in ALL_BANKS:
            rec = self.data[code]
            fin = [s for s in _slots(rec) if s[1] == "金融"][0]
            l3 = [t for t in fin[2].split("|") if t.startswith("银行-")][0]
            reasons = rec.get("concept_reason") or {}
            self.assertTrue(str(reasons.get(l3) or "").strip(), (code, l3))
            desc = rec.get("concept_desc") or {}
            self.assertFalse(OLD_L3 & set(desc), code)

    def test_04_主板块未被改(self):
        """只增不改：33 只原本无槽位的银行由金融占槽1；其余 9 只主板块必须保持原样。"""
        primary_after = {c: s[2] for c in ALL_BANKS
                         for s in _slots(self.data[c]) if s[0] == 1}
        for code in ("601398", "601939", "601288", "601328", "600036"):
            self.assertTrue(primary_after[code].startswith(("同花顺", "成分股")),
                            (code, primary_after[code]))
        for code in ("601988", "601998", "600928", "002958"):
            self.assertTrue(primary_after[code].startswith("银行|"), (code, primary_after[code]))

    def test_05_酒类已并入白酒(self):
        hit = 0
        hit_codes = set()
        for code, rec in self.data.items():
            if not isinstance(rec, dict):
                continue
            for _, cat, concept in _slots(rec):
                self.assertNotIn("食品饮料-酒类", concept.split("|"), f"{code} 残留酒类")
                # 2026-12-11 消费二级收敛后当前槽位为「白酒|白酒-白酒」（旧「食品饮料-白酒」仍在 legacy 字段）
                toks = [t.strip() for t in concept.split("|")]
                if cat == "大消费" and ("白酒" in toks or "白酒-白酒" in toks):
                    hit += 1
                    hit_codes.add(code)
                break
        self.assertEqual(20, hit)          # 2026-12-11 数据：白酒 20 只（含原酒类 5 只）
        # 原「酒类」5 只全部已并入白酒
        self.assertTrue({"000596", "000799", "000995", "600702", "600779"} <= hit_codes)
        descs = json.loads(GLOBAL_DESC.read_text(encoding="utf-8"))
        self.assertNotIn("食品饮料-酒类", descs)
        self.assertIn("食品饮料-白酒", descs)


if __name__ == "__main__":
    unittest.main()
