# -*- coding: utf-8 -*-
"""OSC INTRADAY-RESIDUAL-1 PIT 板块成员补建与 G0-B 复验（P0）测试。"""
from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/experiment/osc_intraday_residual_1_pit_rebuild_20261218.py"
OUT = ROOT / "t_io/validation/osc_intraday_residual_1_pit_rebuild_20261218"
EXPECTED_CONFIG_SHA = "8ea516784846638f7314b4f269084ee36bae862426a313b8e2efedd184b0f4de"


def _load_mod():
    spec = importlib.util.spec_from_file_location("osc_pit_rebuild_test_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load_mod()


class TestFrozenAndPIT(unittest.TestCase):
    def test_current_or_later_members_cannot_change_frozen_entry_snapshot(self):
        entry_members = ["000002", "000001", "000001"]
        frozen = M.freeze_entry_members(entry_members, "2026-10-20")
        self.assertEqual(frozen, ("000001", "000002"))
        # 后续/当前名单变化（新增、删除、改名）不能改写已冻结元组
        entry_members.append("000003")
        current_later = {"000004": "新板块"}
        self.assertEqual(frozen, ("000001", "000002"))
        self.assertNotIn("000004", frozen)
        self.assertIsInstance(current_later, dict)
        with self.assertRaises(TypeError):
            frozen[0] = "999999"  # type: ignore[index]

    def test_source_without_pit_time_evidence_cannot_enter_formal(self):
        base = {"complete_membership": True, "taxonomy_synonym": True,
                "runtime_usage_evidence": True, "pit_time_valid": True}
        self.assertFalse(M.source_can_enter_formal(
            {**base, "available_time": "2026-10-20 09:31:00"}, "2026-10-20"))
        self.assertFalse(M.source_can_enter_formal(
            {**base, "available_time": "2026-10-20 15:06:32"}, "2026-10-20"))
        self.assertFalse(M.source_can_enter_formal(
            {**base, "available_time": None}, "2026-10-20"))
        self.assertFalse(M.source_can_enter_formal(
            {**base, "available_time": "2026-10-20 09:20:00",
              "runtime_usage_evidence": False}, "2026-10-20"))
        self.assertTrue(M.source_can_enter_formal(
            {**base, "available_time": "2026-10-20 09:20:00"}, "2026-10-20"))

    def test_snapshot_after_entry_cutoff_rejected_by_time_rule(self):
        self.assertTrue(M.source_time_allowed("2026-11-18 09:30:59", "2026-11-18"))
        self.assertFalse(M.source_time_allowed("2026-11-18 09:31:00", "2026-11-18"))
        self.assertFalse(M.source_time_allowed("2026-11-18", "2026-11-18"))
        self.assertFalse(M.source_time_allowed(None, "2026-11-18"))


class TestMembershipReconciliation(unittest.TestCase):
    def test_equal_count_different_code_set_still_fails(self):
        res = M.reconcile_members(["000001", "000002"], 2,
                                  declared_codes=["000001", "000003"])
        self.assertFalse(res["ok"])
        self.assertIn("code_set_mismatch", res["reasons"])
        ok = M.reconcile_members(["000001", "000002", "000002"], 2,
                                 declared_codes=["000001", "000002"])
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["unique_members"], 2)

    def test_missing_member_bar_or_duplicate_fails_frozen_coverage(self):
        members = ["000001", "000002"]
        clocks = ["09:35", "09:40", "10:00"]
        good = {
            "000001": {"clocks": clocks, "duplicate": False, "invalid": 0, "missing": False},
            "000002": {"clocks": clocks, "duplicate": False, "invalid": 0, "missing": False},
        }
        self.assertTrue(M.validate_required_minute_coverage(members, good, clocks)["ok"])
        # 少一个成员
        r1 = M.validate_required_minute_coverage(members, {"000001": good["000001"]}, clocks)
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["missing_members"], ["000002"])
        self.assertFalse(r1["missing_filled_zero"])
        self.assertEqual(r1["denominator_policy"], "full_frozen_member_set_no_shrink")
        # 少一根必要棒
        bad_bar = json.loads(json.dumps(good))
        bad_bar["000002"]["clocks"] = ["09:35", "09:40"]
        r2 = M.validate_required_minute_coverage(members, bad_bar, clocks)
        self.assertFalse(r2["ok"])
        self.assertIn("000002", r2["missing_bars"])
        # 重复棒
        dup = json.loads(json.dumps(good))
        dup["000001"]["duplicate"] = True
        r3 = M.validate_required_minute_coverage(members, dup, clocks)
        self.assertFalse(r3["ok"])
        self.assertIn("000001", r3["duplicates"])

    def test_missing_is_not_zero_and_warmup_not_safe(self):
        members = ["000001"]
        clocks = ["09:35", "09:40", "09:45"]
        rec = {"000001": {"clocks": ["09:35"], "duplicate": False,
                          "invalid": 0, "missing": False}}
        r = M.validate_required_minute_coverage(members, rec, clocks)
        self.assertFalse(r["ok"])
        self.assertEqual(r["complete_members"], 0)
        self.assertFalse(r["missing_filled_zero"])
        # warmup 不得当作安全/完整
        rec2 = {"000001": {"clocks": clocks, "duplicate": False,
                           "invalid": 0, "missing": False, "warmup": True}}
        r2 = M.validate_required_minute_coverage(members, rec2, clocks)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["warmup_only"], ["000001"])


class TestP0OutputsAndDeterminism(unittest.TestCase):
    def test_frozen_42_keys_and_config_unchanged(self):
        chk = M.frozen_config_check(ROOT)
        self.assertTrue(chk["config_hash_ok"])
        self.assertTrue(chk["core_config_hash_ok"])
        self.assertEqual(chk["config_semantic_sha256"], EXPECTED_CONFIG_SHA)
        self.assertTrue(chk["sample_ok"])
        self.assertEqual(chk["common_rows"], 42)
        self.assertEqual(chk["common_unique_keys"], 42)
        self.assertEqual(chk["pop_n"], 19)
        self.assertEqual(chk["nonpop_n"], 23)
        self.assertTrue(chk["fresh_all"])

    def test_p0_failure_stops_before_performance(self):
        self.assertEqual(M.decide_p0_status([{"recoverable": False}] * 42),
                         "UNRECOVERABLE_PIT")
        self.assertEqual(M.decide_p0_status([{"recoverable": True}] * 41),
                         "UNRECOVERABLE_PIT")
        if (OUT / "p0_summary.json").exists():
            s = json.loads((OUT / "p0_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s["status"], "UNRECOVERABLE_PIT")
            self.assertEqual(s["p0_counts"]["recoverable_samples"], 0)
            self.assertEqual(s["p0_counts"]["unrecoverable_samples"], 42)
            self.assertFalse(s["stop"]["p1_membership_rebuild_executed"])
            self.assertFalse(s["stop"]["p2_minute_fetch_executed"])
            self.assertEqual(s["stop"]["p2_minutes_fetched"], 0)
            self.assertFalse(s["stop"]["p3_g0b_recheck_executed"])
            self.assertFalse(s["stop"]["performance_executed"])
            self.assertIsNone(s["stop"]["performance"])
            self.assertFalse(s["authorization"]["formal_challenger_authorized"])
            self.assertFalse(s["authorization"]["production_change_authorized"])
            self.assertFalse(s["authorization"]["production_cache_modified"])
            # P0 停止后不得出现 P1/P2/P3 产物或任何收益表
            for name in ("membership.csv", "minute_manifest.json", "minute_failures.csv",
                         "member_minute_coverage.csv", "overlap_conflict_audit.json",
                         "g0b_recheck_by_sample.csv", "g0b_recheck_by_date.csv",
                         "g0b_recheck_summary.json", "pairs.csv", "exit_audit.csv",
                         "signals.csv"):
                self.assertFalse((OUT / name).exists(), name)

    def test_repeat_run_deterministic_digest(self):
        frozen = M.frozen_config_check(ROOT)
        args = {
            "status": "UNRECOVERABLE_PIT", "frozen": frozen,
            "p0_counts": {"recoverable_samples": 0, "unrecoverable_samples": 42},
            "p0_routes": {"A": "FAIL"},
            "sample_rows": [{"code": "000001", "entry_date": "2026-10-20",
                             "recoverable": False}],
            "inventory": [{"source_id": "x", "sha256": "abc"}],
        }
        d1 = M.deterministic_digest(**args)
        d2 = M.deterministic_digest(**args)
        self.assertEqual(d1, d2)
        self.assertEqual(len(d1), 64)
        if (OUT / "deterministic_digest.txt").exists():
            digest = (OUT / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
            self.assertEqual(len(digest), 64)
            self.assertTrue(all(c in "0123456789abcdef" for c in digest))


if __name__ == "__main__":
    unittest.main()
