# -*- coding: utf-8 -*-
"""2026-12-23 工作包 C：卖侧影子研究版本冻结、分版与聚合隔离（全离线临时目录）。"""
import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import osc_exit_shadow as S  # noqa: E402


def _w(path, payload):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class _Fixture:
    def __init__(self, root):
        self.root = Path(root)
        book = self.root / "t_io" / "state" / "weak_strong_book"
        # 12-10 legacy probe + 12-21/12-23 current probes（含旧 +3% limit_px 干扰）
        _w(book / "preplace_probe_2026-12-10.json", {
            "date": "2026-12-10", "phase": "final", "target_pct": 0.03,
            "rows": [{"code": "600001", "entry_date": "2026-12-09",
                      "entry_price": 10.0, "qty": 100, "limit_px": 10.30,
                      "px_10am_ref": 10.05, "bar_high_to_10": 10.31}]})
        _w(book / "preplace_probe_2026-12-21.json", {
            "date": "2026-12-21", "phase": "final", "target_pct": 0.03,
            "rows": [{"code": "300310", "entry_date": "2026-12-18",
                      "entry_price": 4.57, "qty": 500, "limit_px": 4.71,
                      "px_10am_ref": 4.61, "bar_high_to_10": 4.63}]})
        _w(book / "preplace_probe_2026-12-22.json", {
            "date": "2026-12-22", "phase": "final", "target_pct": 0.03, "rows": []})
        _w(book / "preplace_probe_2026-12-23.json", {
            "date": "2026-12-23", "phase": "final", "target_pct": 0.03,
            "rows": [
                {"code": "000166", "entry_date": "2026-12-22", "entry_price": 4.27,
                 "qty": 23400, "limit_px": 4.40, "px_10am_ref": 4.25,
                 "bar_high_to_10": 4.26},
                {"code": "600518", "entry_date": "2026-12-22", "entry_price": 1.22,
                 "qty": 81900, "limit_px": 1.26, "px_10am_ref": 1.18,
                 "bar_high_to_10": 1.19}]})
        _w(book / "positions.json", {"open": {
            "000166": {"entry_date": "2026-12-22", "temp": 52.1},
            "600518": {"entry_date": "2026-12-22", "temp": 52.1},
        }, "closed": {}})
        _w(book / "sells_morning_2026-12-10.json", {"date": "2026-12-10", "sells": [
            {"code": "600001", "entry_date": "2026-12-09", "filled_price": 10.2,
             "filled_qty": 100, "reason": "pop_sell", "pop_target": 0.03,
             "fee_actual": 5.0}]})
        _w(book / "sells_morning_2026-12-21.json", {"date": "2026-12-21", "sells": [
            {"code": "300310", "entry_date": "2026-12-18",
             "filled_price": 4.599999904632568, "filled_qty": 500,
             "reason": "pop_sell", "pop_target": -0.005, "fee_actual": 5.0}]})
        _w(book / "sells_morning_2026-12-23.json", {"date": "2026-12-23", "sells": [
            {"code": "000166", "entry_date": "2026-12-22",
             "filled_price": 4.239999771118164, "filled_qty": 23400,
             "reason": "pop_sell", "pop_target": -0.005, "fee_actual": 120.05}]})
        _w(self.root / "t_io" / "cache" / "daily_kline" / "600518.json",
           {"rows": [{"date": "2026-12-23", "close": 1.18}]})
        _w(self.root / "t_io" / "index_regime" / "composite_temp.json", {})


class TestVersionBuildAndSummary(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _Fixture(self.root)
        base = self.root / "t_io" / "validation" / "osc_exit_high"
        self.legacy_dir = base / "shadow"
        self.current_dir = base / "shadow_prod_minus0p5"

    def tearDown(self):
        self._tmp.cleanup()

    def test_current_b_target_recalculated_not_old_probe_limit_px(self):
        legacy, st = S.build_date("2026-12-10", root=self.root, out_dir=self.legacy_dir,
                                  research_version=S.LEGACY_VERSION)
        self.assertEqual(st, "ok")
        # legacy 12-10 temp 缺失走 mid +3%，A 真实成交价不重算
        p0 = legacy["positions"][0]
        self.assertEqual(p0["research_version"], S.LEGACY_VERSION)
        self.assertAlmostEqual(p0["target_pct"], 0.03)
        self.assertAlmostEqual(p0["target_px"], 10.30)
        self.assertEqual(p0["a_rule_version"], S.LEGACY_VERSION)

        cur, st2 = S.build_date("2026-12-23", root=self.root, out_dir=self.current_dir,
                                research_version=S.CURRENT_VERSION)
        self.assertEqual(st2, "ok")
        self.assertEqual(cur["schema_version"], S.SCHEMA_VERSION)
        self.assertEqual(cur["research_version"], S.CURRENT_VERSION)
        self.assertEqual(cur["arm_rule_versions"], S.ARM_RULE_VERSIONS[S.CURRENT_VERSION])
        self.assertEqual(cur["rule_params"], S.CURRENT_RULE_PARAMS)
        self.assertTrue(cur.get("prod_config_hash"))
        self.assertTrue(cur.get("input_hashes"))
        for p in cur["positions"]:
            self.assertEqual(p["research_version"], S.CURRENT_VERSION)
            self.assertAlmostEqual(p["target_pct"], -0.005)
            self.assertEqual(p["b_rule_version"], S.CURRENT_VERSION)
        r166 = [p for p in cur["positions"] if p["code"] == "000166"][0]
        self.assertEqual(r166["target_px"], 4.25)      # 4.27*0.995=4.24865→4.25，不是旧 probe 4.40
        self.assertEqual(r166["b_status"], "filled_pre10")
        self.assertEqual(r166["b_price"], 4.25)
        self.assertAlmostEqual(r166["a_price"], 4.239999771118164)
        self.assertEqual(r166["a_rule_version"], S.CURRENT_VERSION)

    def test_current_refresh_isolated_dir_and_summary_counts(self):
        r = S.safe_refresh_window("2026-12-23", root=self.root, trigger="natural_bar")
        self.assertTrue(r["completed"])
        self.assertEqual(r["research_version"], S.CURRENT_VERSION)
        self.assertEqual(Path(r["out_dir"]), self.current_dir)
        self.assertTrue((self.current_dir / "2026-12-21.json").is_file())
        self.assertTrue((self.current_dir / "2026-12-23.json").is_file())
        self.assertFalse((self.legacy_dir / "2026-12-21.json").exists(),
                         "current 不得写入/覆盖 legacy shadow 目录")
        s = S.build_summary(root=self.root, out_dir=self.current_dir,
                            research_version=S.CURRENT_VERSION)
        self.assertFalse(s["comparable"])
        self.assertTrue(s["within_version_comparable"])
        self.assertFalse(s["cross_version_comparable"])
        self.assertEqual(s["research_version"], S.CURRENT_VERSION)
        self.assertEqual(s["positions"]["total"], 3)
        self.assertEqual(s["positions"]["settled"], 2)
        self.assertEqual(s["positions"]["open"], 1)
        self.assertGreater(s["paired"]["a_minus_c"]["n"], 0)
        # EOD 盘后审计也独立目录（不覆盖 legacy eod_audit）
        e = S.safe_refresh_window("2026-12-23", root=self.root, trigger="eod_audit")
        self.assertEqual(Path(e["out_dir"]).name, "eod_audit_prod_minus0p5")
        self.assertEqual(Path(e["audit_path"]).parent.name, "audit_prod_minus0p5")

    def test_mixed_and_unknown_versions_are_not_comparable(self):
        base = self.root / "t_io" / "validation" / "osc_exit_high"
        legacy, _ = S.build_date("2026-12-10", root=self.root, out_dir=base / "mixed",
                                 research_version=S.LEGACY_VERSION)
        cur, _ = S.build_date("2026-12-23", root=self.root, out_dir=base / "mixed",
                              research_version=S.CURRENT_VERSION)
        s = S.build_summary(root=self.root, out_dir=base / "mixed")
        self.assertFalse(s["comparable"])
        self.assertEqual(s["status"], "not_comparable/version_mixed")
        self.assertEqual(s["arms"]["a"], {"n": 0})
        self.assertNotIn("mean", s["arms"]["a"])
        self.assertNotIn("t", s["paired"]["a_minus_c"])
        self.assertIn(S.LEGACY_VERSION, s["versions_present"])
        self.assertIn(S.CURRENT_VERSION, s["versions_present"])

        # 无 research_version 且无 manifest 的未知文件 → 闭锁，不并入 current
        unk = copy.deepcopy(cur)
        unk.pop("research_version", None)
        _w(base / "mixed" / "2026-12-22.json", unk)
        s2 = S.build_summary(root=self.root, out_dir=base / "mixed",
                             research_version=S.CURRENT_VERSION)
        self.assertFalse(s2["comparable"])
        self.assertEqual(s2["status"], "not_comparable/version_mixed")
        self.assertTrue(s2["unknown_files"])
        self.assertEqual(s2["arms"]["a"], {"n": 0})

    def test_params_snapshot_missing_blocks(self):
        cur, _ = S.build_date("2026-12-23", root=self.root, out_dir=self.current_dir,
                              research_version=S.CURRENT_VERSION)
        bad = copy.deepcopy(cur)
        bad.pop("rule_params")
        _w(self.current_dir / "2026-12-23.json", bad)
        s = S.build_summary(root=self.root, out_dir=self.current_dir,
                            research_version=S.CURRENT_VERSION)
        self.assertFalse(s["comparable"])
        self.assertEqual(s["status"], "not_comparable/version_mixed")


    def test_prod_config_hash_matches_actual_files_and_recompute_is_metadata_only(self):
        # 放入三个生产真源文件（临时 fixture），验证产物动态记录真实文件哈希
        for rel, content in {
            "core/osc_exit_shadow.py": "SHADOW_CODE_V1\n",
            "execution/auto/oversold_gap_confirm/executor.py": "EXECUTOR_V1\n",
            "execution/auto/_gm/config/params.py": "PARAMS_V1\n",
        }.items():
            fp = self.root / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        out1 = self.root / "t_io" / "validation" / "osc_exit_high" / "a"
        out2 = self.root / "t_io" / "validation" / "osc_exit_high" / "b"
        p1, _ = S.build_date("2026-12-23", root=self.root, out_dir=out1,
                             research_version=S.CURRENT_VERSION)
        p2, _ = S.build_date("2026-12-23", root=self.root, out_dir=out2,
                             research_version=S.CURRENT_VERSION)
        for rel in ("core/osc_exit_shadow.py",
                    "execution/auto/oversold_gap_confirm/executor.py",
                    "execution/auto/_gm/config/params.py"):
            self.assertEqual(p1["prod_config_hash"]["files"][rel],
                             __import__("hashlib").sha256(
                                 (self.root / rel).read_bytes()).hexdigest())
        # 同一输入重算：仓位/绩效/输入哈希完全一致，允许变化的仅 generated_at/prod_config_hash
        self.assertEqual(p1["positions"], p2["positions"])
        self.assertEqual(p1["input_hashes"], p2["input_hashes"])
        self.assertEqual(p1["rule_params"], p2["rule_params"])
        self.assertEqual(p1["prod_config_hash"], p2["prod_config_hash"])
        # 三个 trigger 的 current 输出目录互不混写
        dirs = {t: Path(S.default_out_dir(self.root, trigger=t, date="2026-12-23",
                                          research_version=S.CURRENT_VERSION)).name
                for t in ("natural_bar", "init_backfill", "eod_audit")}
        self.assertEqual(len(set(dirs.values())), 3, dirs)

    def test_legacy_manifest_freeze_hash_and_old_summary_preserved(self):
        base = self.root / "t_io" / "validation" / "osc_exit_high"
        old_dir = base / "shadow"
        old_dir.mkdir(parents=True, exist_ok=True)
        old_payload = {"date": "2026-12-10", "generated_at": "2026-12-10 10:00:00",
                       "positions": [{"code": "600001", "entry_date": "2026-12-09",
                                      "entry_price": 10.0, "target_pct": 0.03,
                                      "a_settled": True, "a_net": 0.01,
                                      "b_status": "no_fill", "b_net": 0.01,
                                      "c_px": 10.0, "c_net": 0.009, "pop": True,
                                      "bucket": "na", "a_reason": "pop_sell"}]}
        _w(old_dir / "2026-12-10.json", old_payload)
        _w(old_dir / "shadow_summary.json", {"old": "legacy_summary_marker"})
        before = {p.name: _sha(p) for p in old_dir.glob("*.json")}
        man, mfp = S.write_version_manifest(self.root)
        self.assertTrue(Path(mfp).is_file())
        paths = [x["path"] for x in man["versions"][S.LEGACY_VERSION]["files"]]
        self.assertTrue(any(p.endswith("shadow/2026-12-10.json") for p in paths))
        self.assertTrue(any(p.endswith("shadow/shadow_summary.json") for p in paths))
        s = S.build_summary(root=self.root, out_dir=old_dir,
                            research_version=S.LEGACY_VERSION)
        self.assertFalse(s["comparable"])
        self.assertTrue(s["within_version_comparable"])
        self.assertEqual(s["research_version"], S.LEGACY_VERSION)
        self.assertEqual(s["positions"]["settled"], 1)
        after = {p.name: _sha(p) for p in old_dir.glob("*.json")
                 if p.name != "shadow_summary_legacy_tcombo_pop_v1.json"}
        self.assertEqual(before, after, "冻结 legacy 文件不得被读取汇总改写")
        self.assertTrue((old_dir / "shadow_summary_legacy_tcombo_pop_v1.json").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
