# -*- coding: utf-8 -*-
"""全板块清理共享纯函数的边界测试。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "data_cleaning"))
from category_cleanup_lib_20261129 import (  # noqa: E402
    apply_category_overrides, group_pairs, rebuild_record_pairs,
    synchronize_concept_metadata,
)
from curate_semiconductor_hierarchy_20261129 import active_pairs  # noqa: E402


class CategoryCleanupLibTest(unittest.TestCase):
    def test_01_group_pairs_deduplicates_without_cross_product(self):
        pairs = [("机器人", "本体与整机"), ("机器人", "本体与整机"),
                 ("机器人", ""), ("半导体", "芯片设计-存储芯片")]
        self.assertEqual({"机器人": ["本体与整机"], "半导体": ["芯片设计-存储芯片"]},
                         dict(group_pairs(pairs)))

    def test_02_confirmed_overrides_do_not_touch_other_boards(self):
        pairs = [("AI应用", "AI影视短剧"), ("云计算", "云服务"),
                 ("半导体", "半导体分销与供应链-授权分销与供应链")]
        cleaned = apply_category_overrides("000607", pairs)
        self.assertNotIn("AI应用", dict(group_pairs(cleaned)))
        self.assertIn(("云计算", "云服务"), cleaned)
        self.assertIn(("半导体", "半导体分销与供应链-授权分销与供应链"), cleaned)

    def test_03_rebuild_round_trip_preserves_exact_pairs(self):
        expected = [("物理AI", "物理AI_传感器"),
                    ("半导体", "芯片设计-传感器与MEMS"),
                    ("同花顺中特估100", "成分股")]
        rec = {"code": "demo", "concept_reason": {"物理AI_传感器": "理由"}}
        rebuild_record_pairs(rec, expected)
        self.assertEqual(expected, active_pairs(rec))
        self.assertEqual("理由", rec["concept_reason"]["物理AI_传感器"])

    def test_04_metadata_cleanup_keeps_concept_used_by_another_board(self):
        before = [("板块甲", "共享概念"), ("板块乙", "共享概念")]
        after = [("板块乙", "共享概念")]
        rec = {"concept_reason": {"共享概念": "有效理由"},
               "concept_desc": {"共享概念": "有效释义"}}
        synchronize_concept_metadata(rec, "未登记股票", before, after)
        self.assertEqual("有效理由", rec["concept_reason"]["共享概念"])
        self.assertEqual("有效释义", rec["concept_desc"]["共享概念"])

    def test_05_parent_description_survives_old_slot_cleanup(self):
        before = [("半导体", "封装测试")]
        after = [("半导体", "封装测试-封装代工"), ("消费电子", "消费电子制造服务")]
        rec = {"concept_reason": {"封装测试": "旧理由"},
               "concept_desc": {"封装测试": "集成电路封装与测试服务"}}
        synchronize_concept_metadata(rec, "000021", before, after)
        self.assertEqual("集成电路封装与测试服务", rec["concept_desc"]["封装测试"])


if __name__ == "__main__":
    unittest.main()
