# -*- coding: utf-8 -*-
"""2026-11-29 全板块清理后的数据质量闸门。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "data_cleaning"))
from category_cleanup_lib_20261129 import (  # noqa: E402
    CATEGORY_OVERRIDES, CATEGORY_REASONS, apply_category_overrides,
)
from curate_semiconductor_hierarchy_20261129 import active_pairs  # noqa: E402


class AllCategoryQualityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((ROOT / "stock_hunter" / "watchlist_concept.json").read_text(encoding="utf-8"))
        cls.pairs = {code: active_pairs(rec) for code, rec in cls.data.items() if isinstance(rec, dict)}

    def test_01_every_override_is_applied_and_idempotent(self):
        for code in CATEGORY_OVERRIDES:
            self.assertIn(code, self.data, code)
            once = apply_category_overrides(code, self.pairs[code])
            twice = apply_category_overrides(code, once)
            self.assertEqual(self.pairs[code], once, code)
            self.assertEqual(once, twice, code)

    def test_02_no_empty_concepts_in_scored_boards(self):
        allowed_empty = {"北交所", "央企"}
        bad = [(code, cat) for code, pairs in self.pairs.items() for cat, con in pairs
               if cat not in allowed_empty and not con]
        self.assertEqual([], bad)

    def test_03_robot_uses_only_reviewed_groups_and_has_reasons(self):
        allowed = {"核心零部件-传动", "电机电控与感知", "智能装备与机床", "结构件与材料", "本体与整机"}
        for code, pairs in self.pairs.items():
            concepts = [con for cat, con in pairs if cat == "机器人"]
            if not concepts:
                continue
            self.assertTrue(set(concepts) <= allowed, (code, concepts))
            reasons = self.data[code].get("concept_reason") or {}
            for concept in concepts:
                self.assertTrue(str(reasons.get(concept) or "").strip(), (code, concept))

    def test_04_confirmed_regressions_do_not_return(self):
        self.assertNotIn("AI应用", [cat for cat, _ in self.pairs["000607"]])
        self.assertIn(("PCB", "PCB股权与产业投资"), self.pairs["300758"])
        self.assertNotIn(("PCB", "PCB上游材料（EX电子树脂）"), self.pairs["300758"])
        for code in ("688286", "688582"):
            self.assertIn(("物理AI", "物理AI_传感器"), self.pairs[code])
            self.assertNotIn(("物理AI", "晶圆制造"), self.pairs[code])
        robot_bans = {"晶圆制造", "半导体设备", "专用设备", "通用设备", "自动化设备", "光学光电子", "其他电源设备Ⅱ"}
        for pairs in self.pairs.values():
            self.assertFalse(robot_bans & {con for cat, con in pairs if cat == "机器人"})

    def test_05_replacement_concepts_have_evidence(self):
        for code, overrides in CATEGORY_OVERRIDES.items():
            for category, replacement in overrides.items():
                if replacement is None:
                    continue
                self.assertTrue(CATEGORY_REASONS.get((code, category)), (code, category))
                concepts = [con for cat, con in self.pairs[code] if cat == category]
                self.assertTrue(concepts, (code, category))
                reasons = self.data[code].get("concept_reason") or {}
                for concept in concepts:
                    self.assertTrue(str(reasons.get(concept) or "").strip(), (code, category, concept))

    def test_06_board_report_covers_every_current_board(self):
        report = json.loads((ROOT / "data_cleaning" / "all_category_cleanup_audit_20261129.json").read_text(encoding="utf-8"))
        rows = report["boards"]
        merge = {"创新药": "医药", "中药": "医药", "锂电池": "电池",
                 "算力金属": "有色金属", "煤化工": "化工"}
        current = {merge.get(cat, cat) for pairs in self.pairs.values() for cat, _ in pairs}
        current.add("未分类（非板块）")
        self.assertEqual(current, {row["category"] for row in rows})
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
