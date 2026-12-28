# -*- coding: utf-8 -*-
"""2026-11-29 全板块清理后的数据质量闸门。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "data_cleaning"))
from category_cleanup_lib_20261129 import (  # noqa: E402
    CATEGORY_OVERRIDES, CATEGORY_REASONS,
)
from category_expectations_20261206 import EXPECT, EXTRA_REASONS  # noqa: E402
from curate_semiconductor_hierarchy_20261129 import active_pairs  # noqa: E402


class AllCategoryQualityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((ROOT / "stock_hunter" / "watchlist_concept.json").read_text(encoding="utf-8"))
        cls.pairs = {code: active_pairs(rec) for code, rec in cls.data.items() if isinstance(rec, dict)}

    def test_01_every_override_is_applied(self):
        """现行口径快照（EXPECT）：每条 11-29 决策换算成 L2/L3 后的槽位必须一致。

        迁移说明见 `data_cleaning/category_expectations_20261206.py`。
        """
        for code, spec in EXPECT.items():
            self.assertIn(code, self.data, code)
            groups = {}
            for cat, con in self.pairs.get(code, []):
                groups.setdefault(cat, []).append(con)
            for category, expected in spec.items():
                with self.subTest(code=code, category=category):
                    if expected is None:
                        self.assertNotIn(category, groups, (code, category))
                    else:
                        self.assertEqual(expected, groups.get(category), (code, category))

    def test_02_no_empty_concepts_in_scored_boards(self):
        allowed_empty = {"北交所", "央企"}
        bad = [(code, cat) for code, pairs in self.pairs.items() for cat, con in pairs
               if cat not in allowed_empty and not con]
        self.assertEqual([], bad)

    def test_03_robot_uses_only_reviewed_groups_and_has_reasons(self):
        # 12-04 层级化后概念是 `二级|二级-三级`，按二级归一后再校验分组白名单。
        allowed = {"核心零部件-传动", "电机电控与感知", "智能装备与机床", "结构件与材料", "本体与整机"}

        def _l2(con):
            # 12-04 层级化把「核心零部件-传动」拆成二级「核心零部件」+三级「传动…」，
            # 两种写法在存量数据里并存，统一归到已审分组名。
            if con == "核心零部件" or con.startswith("核心零部件-"):
                return "核心零部件-传动"
            for a in allowed:                     # 二级名自身可能含连字符
                if con == a or con.startswith(a + "-"):
                    return a
            return con.split("-")[0]

        for code, pairs in self.pairs.items():
            concepts = [con for cat, con in pairs if cat == "机器人"]
            if not concepts:
                continue
            l2s = {_l2(con) for con in concepts}
            self.assertTrue(l2s <= allowed, (code, concepts))
            reasons = self.data[code].get("concept_reason") or {}
            for concept in concepts:
                l2, l3 = _l2(concept), concept.split("-")[-1]
                hit = any(str(v).strip() for k, v in reasons.items()
                          if l2 in str(k) or l3 in str(k))
                self.assertTrue(hit, (code, concept, list(reasons)))

    def test_04_confirmed_regressions_do_not_return(self):
        self.assertNotIn("AI应用", [cat for cat, _ in self.pairs["000607"]])
        self.assertIn(("PCB", "PCB股权与产业投资"), self.pairs["300758"])
        self.assertNotIn(("PCB", "PCB上游材料（EX电子树脂）"), self.pairs["300758"])
        for code in ("688286", "688582"):
            self.assertIn(("物理AI", "传感器"), self.pairs[code])
            self.assertNotIn(("物理AI", "晶圆制造"), self.pairs[code])
        robot_bans = {"晶圆制造", "半导体设备", "专用设备", "通用设备", "自动化设备", "光学光电子", "其他电源设备Ⅱ"}
        for pairs in self.pairs.values():
            self.assertFalse(robot_bans & {con for cat, con in pairs if cat == "机器人"})

    def test_05_replacement_concepts_have_evidence(self):
        for code, spec in EXPECT.items():
            for category, concepts in spec.items():
                if concepts is None:
                    continue
                with self.subTest(code=code, category=category):
                    self.assertTrue(CATEGORY_REASONS.get((code, category)) or
                                    EXTRA_REASONS.get((code, category)), (code, category))
                    self.assertTrue(concepts, (code, category))
                    rec = self.data.get(code) or {}
                    reasons = rec.get("concept_reason") or {}
                    descs = rec.get("concept_desc") or {}
                    text = " ".join(str(x) for x in
                                    list(reasons.keys()) + list(reasons.values()) +
                                    list(descs.keys()))
                    for concept in concepts:
                        l2, l3 = concept.split("-")[0], concept.split("-")[-1]
                        self.assertTrue(l2 in text or l3 in text,
                                        (code, category, concept, text[:80]))

    def test_06_board_report_covers_every_current_board(self):
        report = json.loads((ROOT / "data_cleaning" / "all_category_cleanup_audit_20261129.json").read_text(encoding="utf-8"))
        rows = report["boards"]
        merge = {"创新药": "医药", "中药": "医药", "锂电池": "电池",
                 "算力金属": "有色金属", "煤化工": "化工",
                 # 12-04 超节点板块并入 PCB（审计档案里仍留旧行）
                 "超节点": "PCB",
                 # 12-11 冰雪经济并入大消费（审计档案里仍留旧行）
                 "冰雪经济": "大消费"}
        # 11-29 报表之后 owner 新建/拆出的板块（报表是历史快照，不追改）
        post_1129 = {"交运物流", "轻工制造", "通用机械", "环保与公用",
                     "华为产业链", "量子科技", "专业服务", "脑机接口", "工业母机"}
        current = {merge.get(cat, cat) for pairs in self.pairs.values() for cat, _ in pairs}
        current.add("未分类（非板块）")
        reported = {merge.get(row["category"], row["category"]) for row in rows}
        self.assertEqual(current - post_1129, reported)
        self.assertEqual(37, len(rows))
        self.assertFalse([row for row in rows if row["status"] == "待复核"])

    def test_07_official_loader_preserves_every_concept(self):
        from stock_hunter.modules.data_loader import WatchlistLoader, category_concept_map
        loader = WatchlistLoader()
        df = loader.load(str(ROOT / "stock_hunter" / "watchlist_concept.json"))
        mapped = category_concept_map(df)
        for code, pairs in self.pairs.items():
            expected = {}
            for raw_category, concept in pairs:
                if not concept:
                    continue
                category = loader.merge.get(raw_category, raw_category)
                expected.setdefault(category, set()).add(concept)
            for category, concepts in expected.items():
                actual = set(mapped.get(category, {}).get(code) or [])
                self.assertEqual(concepts, actual, (code, category, concepts, actual))


if __name__ == "__main__":
    unittest.main()
