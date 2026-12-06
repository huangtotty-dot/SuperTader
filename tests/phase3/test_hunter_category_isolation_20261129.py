# -*- coding: utf-8 -*-
"""2026-11-29 选股猎手跨板块概念隔离防线。"""
import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd
from pandas.testing import assert_frame_equal

from stock_hunter.modules.data_loader import WatchlistLoader, category_concept_map

ROOT = Path(__file__).resolve().parents[2]


class HunterCategoryIsolationTest(unittest.TestCase):
    def test_01_synthetic_map_deduplicates_and_skips_empty_values(self):
        df = pd.DataFrame([
            {"概念分类": "半导体", "代码": "300475",
             "概念板块": ["材料-A", "材料-A", "", None, float("nan")]},
            {"概念分类": "半导体", "代码": "300475", "概念板块": "材料-B|材料-A"},
            {"概念分类": "消费电子", "代码": "300475", "概念板块": ("其他电子Ⅱ",)},
            {"概念分类": "消费电子", "代码": "300475", "概念板块": float("nan")},
            {"概念分类": "半导体", "代码": "", "概念板块": "无代码不得入池"},
            {"概念分类": " ", "代码": "000001", "概念板块": "无板块不得入池"},
        ])
        original = df.copy(deep=True)
        mapped = category_concept_map(df)
        self.assertEqual(["材料-A", "材料-B"], mapped["半导体"]["300475"])
        self.assertEqual(["其他电子Ⅱ"], mapped["消费电子"]["300475"])
        self.assertNotIn("无代码不得入池", str(mapped))
        self.assertNotIn("无板块不得入池", str(mapped))
        self.assertEqual({}, category_concept_map(None))
        self.assertEqual({}, category_concept_map(pd.DataFrame()))
        assert_frame_equal(original, df)

    def test_02_loader_merge_keeps_category_concept_pairs(self):
        raw = {
            "000001": {
                "name": "合成标的甲",
                "category1": "煤化工", "concept1": "煤制油",
                "category2": "半导体", "concept2": "半导体材料-封装材料",
            },
            "000002": {
                "name": "合成标的乙", "category": "消费电子",
                "concept": ["其他电子Ⅱ", "其他电子Ⅱ"],
            },
        }
        # 临时输入必须留在工作区，并在测试结束后自动清理。
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".tmp_category_isolation_") as tmp:
            path = Path(tmp) / "watchlist.json"
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            df = WatchlistLoader().load(str(path))
        mapped = category_concept_map(df)
        self.assertEqual(["煤制油"], mapped["化工"]["000001"])
        self.assertNotIn("煤化工", mapped)
        self.assertEqual(["半导体材料-封装材料"], mapped["半导体"]["000001"])
        self.assertEqual(["其他电子Ⅱ"], mapped["消费电子"]["000002"])

    def test_03_real_watchlist_representative_stocks_do_not_cross_boards(self):
        path = ROOT / "stock_hunter" / "watchlist_concept.json"
        cfg = json.loads((ROOT / "stock_hunter" / "config.json").read_text(encoding="utf-8"))
        df = WatchlistLoader(category_merge=cfg.get("category_merge")).load(str(path))
        mapped = category_concept_map(df)
        expected = {
            "300475": {
                "半导体": ["半导体分销与供应链-授权分销与供应链",
                           "存储模组与系统-存储模组", "存储模组与系统-企业级SSD与存储系统"],
            },
            "002388": {
                "电池": ["辅材与结构件", "辅材与结构件-其他辅材"],
                "半导体": ["半导体材料-封装材料"],
            },
            "601133": {
                "地产": ["专业工程", "专业工程-洁净室与专业工程"],
                "半导体": ["洁净室与厂务工程-洁净室工程"],
            },
            "002916": {
                "PCB": ["高多层与服务器板", "IC载板", "PCB设计与SMT",
                        "高多层与服务器板-高多层板", "IC载板-封装基板", "PCB设计与SMT-SMT"],
                "半导体": ["IC载板-IC封装基板"],
            },
        }
        for code, boards in expected.items():
            for category, concepts in boards.items():
                with self.subTest(code=code, category=category):
                    self.assertEqual(concepts, mapped.get(category, {}).get(code))

    def test_04_live_and_history_paths_share_exact_mapping(self):
        source = (ROOT / "gui.py").read_text(encoding="utf-8")
        self.assertNotIn("_concept_concepts(_wl_info)", source)
        self.assertNotIn("sector in p or p in sector", source)
        self.assertIn("category_concepts = category_concept_map(df_pool)", source)
        self.assertIn("_category_concepts = category_concept_map(_wl_df)", source)
        self.assertIn('_con_live = "|".join(category_concepts.get(category, {}).get(code) or [])', source)
        self.assertIn("for code, concepts in _category_concepts.get(sector, {}).items():", source)

    def test_05_industry_groups_only_apply_to_two_index_boards(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn(
            'const INDUSTRY_GROUP_CATEGORIES = new Set(["同花顺中特估100", "同花顺漂亮100"]);', js)
        self.assertIn("const useIndustryGroups = INDUSTRY_GROUP_CATEGORIES.has(category);", js)
        self.assertEqual(2, js.count("useIndustryGroups && s.industry_group"))
        self.assertNotIn('category !== "半导体" && s.industry_group', js)
        self.assertIn("const useIndustry = useIndustryGroups && s.industry_group;", js)

    def test_06_multi_concepts_and_duplicate_slots_are_aggregated(self):
        raw = {
            "000003": {"name": "多概念", "category1": "PCB",
                       "concept1": ["PCB-高多层与服务器板", "PCB-HDI"]},
            "000004": {"name": "重复槽位", "category1": "有色金属", "concept1": "铜",
                       "category2": "有色金属", "concept2": "黄金"},
            "000005": {"name": "复合槽位", "category1": "PCB|机器人",
                       "concept1": "PCB-HDI|本体与整机"},
            "000006": {"name": "旧字段多概念", "category": "PCB",
                       "concept": "PCB-HDI|PCB-IC载板"},
        }
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".tmp_category_multi_") as tmp:
            path = Path(tmp) / "watchlist.json"
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            df = WatchlistLoader().load(str(path))
        mapped = category_concept_map(df)
        self.assertEqual(["PCB-高多层与服务器板", "PCB-HDI"], mapped["PCB"]["000003"])
        self.assertEqual(["铜", "黄金"], mapped["有色金属"]["000004"])
        self.assertEqual(1, len(df[df["代码"] == "000004"]))
        self.assertEqual(["PCB-HDI"], mapped["PCB"]["000005"])
        self.assertEqual(["本体与整机"], mapped["机器人"]["000005"])
        self.assertEqual(["PCB-HDI", "PCB-IC载板"], mapped["PCB"]["000006"])


if __name__ == "__main__":
    unittest.main()
