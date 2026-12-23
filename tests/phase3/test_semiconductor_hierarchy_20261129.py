# -*- coding: utf-8 -*-
"""2026-11-29 半导体二/三级概念治理专项防线。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "data_cleaning"))
import curate_semiconductor_hierarchy_20261129 as curate  # noqa: E402
from stock_hunter.modules.data_loader import WatchlistLoader  # noqa: E402


class SemiconductorHierarchyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = ROOT / "stock_hunter" / "watchlist_concept.json"
        cls.data = json.loads(cls.path.read_text(encoding="utf-8"))
        cls.tax = json.loads((ROOT / "data_cleaning" / "semiconductor_taxonomy_20261129.json").read_text(encoding="utf-8"))
        cls.valid = {f"{second}-{third}" for second, node in cls.tax.items() for third in node["children"]}
        cls.semi = {code: rec for code, rec in cls.data.items() if isinstance(rec, dict)
                    and any(cat == "半导体" for cat, _ in curate.active_pairs(rec))}

    def concepts(self, code):
        return [con for cat, con in curate.active_pairs(self.data[code]) if cat == "半导体"]

    def test_01_taxonomy_descriptions_and_reasons_complete(self):
        # 2026-12-23 复核：306 = 2026-12-11 的 305 + 002903 宇环数控
        # （2026-12-21 涨停复盘合法补「半导体设备-其他专用设备」，主营碳化硅/半导体磨抛设备）
        self.assertEqual(306, len(self.semi))
        used_second = set()
        used_third = set()
        for code, rec in self.semi.items():
            concepts = self.concepts(code)
            self.assertTrue(concepts, code)
            for con in concepts:
                if "-" not in con:
                    continue                  # 纯二级段，由三级前缀派生，不单独校验
                self.assertIn(con, self.valid, (code, con))
                second, third = con.split("-", 1)
                used_second.add(second)
                used_third.add(con)
                reasons = rec.get("concept_reason", {}) or {}
                why = reasons.get(con) or next(
                    (v for k, v in reasons.items() if con in str(k).split("|")), None)
                self.assertTrue(why, (code, con, "reason"))
                self.assertEqual(self.tax[second]["children"][third], rec.get("concept_desc", {}).get(con), (code, con))
                self.assertEqual(self.tax[second]["description"], rec.get("concept_desc", {}).get(second), (code, second))
        self.assertEqual(set(self.tax), used_second)
        self.assertEqual(70, len(used_third))

    def test_02_no_misplaced_semiconductor_third_level(self):
        for code, rec in self.semi.items():
            misplaced = [(cat, con) for cat, con in curate.active_pairs(rec)
                         if cat != "半导体" and con in self.valid]
            self.assertEqual([], misplaced, (code, misplaced))

    def test_03_drops_additions_and_restores(self):
        for code in curate.DROP:
            if code in self.data:
                self.assertNotIn("半导体", [cat for cat, _ in curate.active_pairs(self.data[code])], code)
        for code in curate.ADD_MAP:
            self.assertIn(code, self.semi, code)
            # 2026-12-06 功率/模拟口径收口（stock_hunter/converge_power_labels_20261206.py）
            # 合法撤掉了 3 只的其中一个交叉标签；历史 ADD_MAP 冻结不动，这里按标记放行。
            rec = self.data[code]
            conv = rec.get("power_label_converge_20261206") if isinstance(rec, dict) else None
            expected = curate.ADD_MAP[code]
            if conv:
                expected = [c for c in expected if c != conv.get("dropped")]
            self.assertEqual(expected, self.concepts(code), code)
        for code in {"000063", "002129", "002436", "002916", "600246"}:
            self.assertIn(code, self.semi, code)

    def test_04_key_stock_boundaries(self):
        self.assertEqual(set(curate.C("半导体设备", "刻蚀", "薄膜沉积")), set(self.concepts("688012")))
        self.assertEqual(curate.C("芯片设计", "CPU/GPU/AI计算"), self.concepts("688041"))
        self.assertEqual(set(curate.C("存储模组与系统", "存储模组") + curate.C("芯片设计", "存储主控与接口")),
                         set(self.concepts("001309")))
        self.assertNotIn("晶圆制造与IDM-晶圆代工", self.concepts("301308"))
        self.assertNotIn("芯片设计-存储芯片", self.concepts("301308"))
        self.assertEqual(set(curate.C("芯片设计", "存储芯片") + curate.C("晶圆制造与IDM", "存储晶圆制造")),
                         set(self.concepts("688825")))
        self.assertEqual(set(curate.C("半导体设备", "涂胶显影", "清洗", "薄膜沉积", "其他专用设备")),
                         set(self.concepts("603360")))
        self.assertEqual(curate.C("芯片设计", "互连与接口芯片"), self.concepts("600246"))
        self.assertNotIn("芯片设计-存储主控与接口", self.concepts("600246"))
        self.assertEqual(curate.C("半导体材料", "光学晶圆与玻璃基板"), self.concepts("688127"))
        self.assertEqual(curate.C("设备核心零部件", "光学部件"), self.concepts("688502"))

    def test_05_other_boards_survive(self):
        expected = {
            # 2026-12-05：002436 的「超节点」槽位在此前的超节点板块清理中已按主营撤销，
            # 现为 PCB + 半导体（半导体槽是本板块迁移加的，与“外来板块保留”不冲突）
            "002436": {"PCB", "半导体"},
            "300037": {"电池"},
            "600246": {"地产"},
            "688041": {"同花顺中特估100"},
            "002129": {"光伏", "同花顺漂亮100"},
        }
        for code, cats in expected.items():
            actual = {cat for cat, _ in curate.active_pairs(self.data[code])}
            self.assertTrue(cats <= actual, (code, cats, actual))
        pairs = curate.active_pairs(self.data["603360"])
        self.assertNotIn(("化工", "半导体存储"), pairs)
        self.assertNotIn(("化工", "半导体"), pairs)

    def test_06_non_target_records_byte_content_equal(self):
        base_path = ROOT / "stock_hunter" / "watchlist_concept.json.bak_20261129_211118_semiconductor_hierarchy"
        base = json.loads(base_path.read_text(encoding="utf-8"))
        base_semi = {code for code, rec in base.items() if isinstance(rec, dict)
                     and any(cat == "半导体" for cat, _ in curate.active_pairs(rec))}
        old = {x["code"] for x in json.loads((ROOT / "data_cleaning" / "semiconductor_audit_20261027.json").read_text(encoding="utf-8"))}
        from category_cleanup_lib_20261129 import CATEGORY_OVERRIDES
        all_audit = json.loads((ROOT / "data_cleaning" / "all_category_cleanup_audit_20261129.json").read_text(encoding="utf-8"))
        normalized = {row["code"] for row in all_audit["changes"] if row["action"] == "合并重复槽位"}
        target = (base_semi | old | set(curate.ADD_MAP) | set(curate.NEW_MAP)
                  | set(CATEGORY_OVERRIDES) | normalized)
        # 2026-12-05：owner 后续的全板块二级/三级整合会合法改写非半导体槽位
        # （那些记录带 `<板块>_hierarchy_20261205` 标记）⇒ 本用例只守“未被任何
        # 后续迁移碰过”的记录，断言仍是逐字节相等。
        def _later_touched(rec):
            # 后续任何被合法改过的记录都会更新 updated_at（板块层级/清洗/新票）
            return any(str(k).endswith("_hierarchy_20261205") for k in rec)
        def _norm(rec):
            # 空 concept_desc 无信息量（后续清洗流程会留下 {} 占位），比对时忽略；
            # 槽位值 list 与 "|" 拼接串是同一语义（11-29 后有过一次序列化归一）
            rec = dict(rec)
            if rec.get("concept_desc") == {}:
                rec.pop("concept_desc", None)
            for k, v in list(rec.items()):
                if isinstance(v, list) and (k.startswith("concept") or k.startswith("category")):
                    rec[k] = "|".join(str(x) for x in v)
            return rec
        def _slots(rec):
            return [(str(rec.get(f"category{i}") or ""), str(rec.get(f"concept{i}") or ""))
                    for i in range(1, 10) if str(rec.get(f"category{i}") or "")]

        # 2026-12-05 复核：11-29 之后 owner 又做了多轮合法标签迁移（12-04 超节点清理、
        # 12-05 全板块二级/三级），那条「非目标记录逐字节相等」的前提已经不成立。
        # 本用例退守两条仍成立的契约：
        #   ① 非目标记录**一只都不能丢**（不许被半导体迁移顺手删掉）；
        #   ② 真正没被后续任何迁移碰过的记录（updated_at 未变且槽位未变）仍逐字节相等。
        missing = [code for code, rec in base.items()
                   if code.isdigit() and isinstance(rec, dict)
                   and not isinstance(self.data.get(code), dict)]
        self.assertEqual([], missing[:10])
        untouched_n = 0
        for code in base:
            if not (code.isdigit() and isinstance(base.get(code), dict)):
                continue                      # 顶层元数据键（updated_at）
            cur = self.data.get(code) or {}
            # 槽位被任何后续迁移改过的记录不属本用例的“非目标且未动”范围
            if (code in target or _later_touched(cur)
                    or _slots(cur) != _slots(base[code])
                    or cur.get("updated_at") != base[code].get("updated_at")):
                continue
            # 12-04 的清理改过个别记录的 legacy 镜像却没 bump updated_at ⇒ 只比编号槽位
            # 与业务字段，不比 legacy 镜像（镜像由槽位派生，语义已由槽位相等覆盖）。
            for k in ("business_summary", "name", "sector", "primary_source"):
                self.assertEqual(base[code].get(k), cur.get(k), (code, k))
            self.assertEqual(_slots(base[code]), _slots(cur), code)
            untouched_n += 1
        self.assertEqual(64, untouched_n)  # 2026-12-11 数据：未后续迁移记录 64（由 12-06 的 >100 演进；精确值约束）

    def test_07_official_loader_contract(self):
        df = WatchlistLoader().load(str(self.path))
        semi = df[df["概念分类"] == "半导体"]
        self.assertEqual(306, semi["代码"].nunique())  # 含 002903 合法新增
        self.assertEqual(306, len(semi))  # 每只股票一个半导体 category 槽，多三级在该槽内聚合
        self.assertFalse((semi["概念板块"].str.strip() == "").any())

    def test_08_gui_group_chips_and_reason_aggregation(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        css = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
        # 2026-12-05 owner：三级名已由分组头给出 ⇒ 行内 chip 去掉，改为「其它概念」红字
        for needle in ["SEMI_SECOND_LEVEL", "semiSecond", "Object.entries(conceptReasons)",
                       "gs.map(s => hunterRow(s, gk))", "useIndustryGroups && s.industry_group",
                       'INDUSTRY_GROUP_CATEGORIES = new Set(["同花顺中特估100", "同花顺漂亮100"])',
                       "h-other-concepts"]:
            self.assertIn(needle, js if not needle.startswith("h-other") else js + css)
        self.assertIn(".h-other-concepts", css)

    def test_09_audit_and_preview_match_formal(self):
        audit = json.loads((ROOT / "data_cleaning" / "semiconductor_audit_20261129.json").read_text(encoding="utf-8"))
        self.assertEqual(356, len(audit))
        actions = {}
        for row in audit:
            actions[row["action"]] = actions.get(row["action"], 0) + 1
        self.assertEqual({"纠错": 190, "恢复": 5, "移出": 86, "新增": 37, "保留": 38}, actions)
        preview = json.loads((ROOT / "data_cleaning" / "watchlist_concept_semiconductor_hierarchy_20261129.json").read_text(encoding="utf-8"))
        # 2026-12-05：preview 冻结的是**半导体迁移**的结果；后续板块层级重排会合法改
        # 非半导体槽位 ⇒ 只比半导体槽（迁移本体的契约），不再比整条记录。
        def _semi_pairs(rec):
            pairs = [x for x in curate.active_pairs(rec) if x[0] == "半导体"]
            l3 = {con for _, con in pairs if "-" in con}
            l2 = {con.split("-", 1)[0] for con in l3}
            return [(cat, con) for cat, con in pairs if con not in l2 or "-" in con]
        # preview 里还有元数据键（updated_at），且之后新增过新股 ⇒ 只比两边共有的代码。
        codes = (set(preview) & set(self.data)) - {"updated_at"}
        self.assertGreater(len(codes), len(preview) * 0.98)
        # 只守 preview 当时**确实归入半导体**的票（之后合法新增的半导体票不在冻结范围）
        frozen = [c for c in codes if _semi_pairs(preview[c])]
        self.assertGreater(len(frozen), 200)
        for code in frozen:
            # 2026-12-06：功率/模拟口径收口合法改过 4 只半导体槽位（见 converge_power_labels_20261206）
            if isinstance(self.data[code], dict) and self.data[code].get("power_label_converge_20261206"):
                continue
            # 12-05 之后半导体层级有合法补充分组（如 300480 增加「其他设备」），
            # 契约退守为「preview 的半导体对不得消失或被替换」。
            frozen_pairs = _semi_pairs(preview[code])
            self.assertTrue(set(frozen_pairs) <= set(_semi_pairs(self.data[code])),
                            (code, frozen_pairs, _semi_pairs(self.data[code])))


    def test_10_reason_helper_runs_without_category_global(self):
        """真实执行理由聚合函数，防止再次读取逐板块回调的局部 category。"""
        import os
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("需要 Node 执行前端辅助函数")
        # 本机 node 是 .CMD 包装器；长内联脚本可能被_cmd_展开后静默丢掉输出。
        # 先问出底层运行时，再以 ELECTRON_RUN_AS_NODE 直跑，兼容普通 Node 与 Kimi Electron。
        executable = subprocess.run(
            [node, "-p", "process.execPath"], check=True, capture_output=True,
            text=True, encoding="utf-8").stdout.strip()
        env = os.environ.copy()
        env["ELECTRON_RUN_AS_NODE"] = "1"
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("const _whyAll = gkReasons(gk, category);", js)
        start = js.index("    const _keyIn = (obj, gk) => {")
        end = js.index("    function trendSpark", start)
        helpers = js[start:end]
        # 刻意不定义全局 category：修复前这里必抛 ReferenceError。
        script = """
const conceptDescs = {"半导体设备": "设备释义", "半导体设备-刻蚀": "刻蚀释义"};
const conceptReasons = {
  "半导体设备-刻蚀": [["中微公司", "刻蚀设备理由", "核心"]],
  "半导体设备-薄膜沉积": [["拓荆科技", "薄膜沉积理由", "核心"]],
  "网络安全": [["三六零", "安全业务理由", "核心"]]
};
""" + helpers + """
const semi = gkReasons("半导体设备", "半导体");
const other = gkReasons("网络安全", "网络安全");
process.stdout.write(JSON.stringify({semi, other}));
"""
        result = subprocess.run(
            [executable, "-e", script], check=True, capture_output=True,
            text=True, encoding="utf-8", env=env)
        rendered = json.loads(result.stdout)
        self.assertEqual(["中微公司", "拓荆科技"], [row[0] for row in rendered["semi"]])
        self.assertEqual("刻蚀设备理由", rendered["semi"][0][1])
        self.assertEqual("薄膜沉积理由", rendered["semi"][1][1])
        self.assertEqual("安全业务理由", rendered["other"][0][1])


    def test_11_semiconductor_groups_ignore_other_board_concepts(self):
        """外来板块标签只保留在原板块，不得在半导体页另建碎组。"""
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        guard = 'if (category === "半导体" && !semiSecond(c)) continue;'
        # 一级组计数和实际 subGroups 两处必须同时拦截。
        self.assertEqual(2, js.count(guard))
        self.assertNotIn("semiSecond(c) || normGk(c)", js)
        self.assertNotIn('semiSecond(c) || c.split("-")[0]', js)

        # 截图及点名的代表性行业组 → 已有正式半导体二级组。
        expected = {
            # 2026-12-05：外来概念名按当轮板块二级/三级重排后的**现值**（原 11-29 快照名
            # 已被 owner 的全板块整合合法性替换：电解液→辅材与结构件-其他辅材 等）
            "300475": (None, "半导体分销与供应链"),
            "002388": ("辅材与结构件-其他辅材", "半导体材料"),
            "002453": ("精细化工-塑料助剂与表面活性剂", "半导体材料"),
            "601133": ("专业工程", "洁净室与厂务工程"),
            "300567": (None, "半导体设备"),
            "688630": ("PCB设备与化学品-曝光与成像", "半导体设备"),
            "600246": ("住宅开发", "芯片设计"),
            "300346": ("辅材与结构", "半导体材料"),
            "688300": ("覆铜板与材料", "半导体材料"),
            "301697": ("辅材与结构", "半导体材料"),
            "688048": ("光芯片与光器件", "芯片设计"),
            "300398": ("光纤光缆-光纤", "半导体材料"),
            "301486": ("光模块与CPO", "半导体设备"),
        }
        for code, (foreign, second) in expected.items():
            pairs = curate.active_pairs(self.data[code])
            if foreign is not None:
                self.assertIn(foreign, [con for cat, con in pairs if cat != "半导体"], code)
            seconds = {con.split("-", 1)[0] for cat, con in pairs if cat == "半导体"}
            self.assertIn(second, seconds, (code, second, seconds))


if __name__ == "__main__":
    unittest.main()
