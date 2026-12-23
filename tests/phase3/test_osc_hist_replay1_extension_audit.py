# -*- coding: utf-8 -*-
"""OSC HIST-REPLAY-1 扩展预注册与数据预审（阶段 A）测试。"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "experiment" / "osc_hist_replay1_extension_audit_20261218.py"
BASELINE_DIR = ROOT / "t_io" / "validation" / "osc_hist_replay1" / "hist1_20261218_005"


def _load_audit_module():
    spec = importlib.util.spec_from_file_location("osc_ext_audit_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _run_script(out_base: Path, audit_id: str, root: Path = ROOT) -> subprocess.CompletedProcess:
    cmd = [
        sys.executable, str(SCRIPT), "--root", str(root),
        "--out-base", str(out_base), "--audit-id", audit_id,
    ]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)


def _build_frozen_audit_root(dst: Path, cutoff: str = "2026-12-18") -> Path:
    """冻结 2026-12-18 审计时点输入：过滤掉之后滚动产生的 prescreen/decision/trace。"""
    dst = Path(dst)
    for rel in ("core/osc_hist_replay1.py", "core/osc_gap_pit1_close.py",
                "scripts/experiment/osc_hist_replay1_20261217.py",
                "scripts/experiment/osc_hist_replay1_gm_check_20261217.py",
                "scripts/experiment/gap_range_ordering_w50.py",
                "doc/research/2026-12-17_OSC_HIST-REPLAY-1_历史重建回测预注册.md"):
        src = ROOT / rel
        if src.exists():
            out = dst / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, out)
    base_src = ROOT / "t_io" / "validation" / "osc_hist_replay1" / "hist1_20261218_005"
    if base_src.exists():
        shutil.copytree(base_src, dst / base_src.relative_to(ROOT))
    wb = ROOT / "t_io" / "state" / "weak_strong_book"
    wb_out = dst / "t_io" / "state" / "weak_strong_book"
    wb_out.mkdir(parents=True, exist_ok=True)
    pat = re.compile(r"^(prescreen|decision|day_state|exec_report)_(\d{4}-\d{2}-\d{2})\.json$")
    if wb.exists():
        for fp in sorted(wb.iterdir()):
            m = pat.match(fp.name)
            if m and fp.is_file() and m.group(2) <= cutoff:
                shutil.copy2(fp, wb_out / fp.name)
    traces_src = ROOT / "t_io" / "traces"
    traces_out = dst / "t_io" / "traces"
    traces_out.mkdir(parents=True, exist_ok=True)
    if traces_src.exists():
        for fp in sorted(traces_src.glob("decision_trace_*.jsonl")):
            m = re.fullmatch(r"decision_trace_(\d{4}-\d{2}-\d{2})\.jsonl", fp.name)
            if m and m.group(1) <= cutoff:
                shutil.copy2(fp, traces_out / fp.name)
    gs_src = ROOT / "t_io" / "validation" / "gate_samples" / "2026-12-18.json"
    if gs_src.exists():
        gs_out = dst / "t_io" / "validation" / "gate_samples"
        gs_out.mkdir(parents=True, exist_ok=True)
        shutil.copy2(gs_src, gs_out / "2026-12-18.json")
    # 供 baseline input-difference 观察（只读）
    for rel in ("t_io/cache/daily_kline/index_sh000001.json",
                "t_io/logs/auto_backtrace.jsonl"):
        src = ROOT / rel
        if src.exists():
            out = dst / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, out)
    return dst


def _tree_bytes(out_dir: Path) -> dict:
    out = {}
    for p in sorted(out_dir.rglob("*")):
        if p.is_file():
            out[p.relative_to(out_dir).as_posix()] = p.read_bytes()
    return out


def _valid_decision_fixture():
    date = "2026-12-18"
    pre = {
        "date": date, "generated_at": date + " 09:49:40",
        "ok": True, "universe": "full_market", "candidates_n": 1,
        "candidates": {"000001": {"prev_close": 10.0, "ma20": 11.0,
                                  "board": "银行", "name": "测试"}},
    }
    dec = {
        "date": date, "generated_at": date + " 10:00:06",
        "strategy": "oversold_gap_confirm", "universe": "full_market",
        "stocks": [{
            "code": "000001", "name": "测试", "board": "银行",
            "reason": "ok", "gap": 0.02, "price": 10.2,
            "low": 10.0, "close": 10.2, "vwap": 10.1,
            "prev_close": 10.0, "ma20": 11.0,
            "gates": {"weak": True, "g1": True, "g2": True, "g3": True},
        }],
    }
    return pre, dec


class OscHistReplay1ExtensionAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_audit_module()
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp_path = Path(cls._tmp.name)
        cls.baseline_before = cls.mod._dir_aggregate_hash(BASELINE_DIR)
        cls.fixture_root = _build_frozen_audit_root(cls.tmp_path / "frozen_root")
        cls.out_base = cls.tmp_path / "fixture_out"
        proc = _run_script(cls.out_base, "fixture", root=cls.fixture_root)
        if proc.returncode != 0:
            raise AssertionError("audit script failed: " + proc.stderr + proc.stdout)
        cls.out_dir = cls.out_base / "fixture"
        cls.summary = json.loads((cls.out_dir / "summary.json").read_text(encoding="utf-8"))
        cls.proposed = json.loads(
            (cls.out_dir / "proposed_date_freeze.json").read_text(encoding="utf-8"))
        cls.data_summary = json.loads(
            (cls.out_dir / "data_audit_summary.json").read_text(encoding="utf-8"))
        with (cls.out_dir / "extension_date_audit.csv").open(encoding="utf-8") as f:
            cls.date_rows = list(csv.DictReader(f))
        with (cls.out_dir / "source_inventory.csv").open(encoding="utf-8") as f:
            cls.inventory_rows = list(csv.DictReader(f))
        with (cls.out_dir / "exclusions.csv").open(encoding="utf-8") as f:
            cls.exclusions = list(csv.DictReader(f))
        cls.row_1218 = next(r for r in cls.date_rows if r["date"] == "2026-12-18")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_01_no_earlier_files_never_fabricates_b0(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "t_io" / "state" / "weak_strong_book").mkdir(parents=True)
            (root / "t_io" / "traces").mkdir(parents=True)
            (root / "t_io" / "validation" / "gate_samples").mkdir(parents=True)
            discovered = self.mod.discover_outside_main_dates(root)
            self.assertEqual(discovered, [])
        self.assertEqual(self.proposed["B0_dates"], [])
        self.assertEqual(self.proposed["extension_time_blocks"]["B0"]["dates"], [])
        self.assertEqual(self.mod.classify_block("2026-10-14"), "B0")
        earlier = [r for r in self.inventory_rows
                   if r["source_family"] == "workspace_archived_prescreen"
                   and r["event_date"] < "2026-10-19"]
        self.assertEqual(earlier, [])
        self.assertEqual(self.data_summary["earlier_than_main_archived_prescreen_count"], 0)

    def test_02_git_recovery_requires_commit_path_hash_and_method(self):
        valid = {
            "commit": "abcdef1234567890abcdef1234567890abcdef12",
            "original_path": "t_io/state/weak_strong_book/decision_2026-10-14.json",
            "blob_sha256": "a" * 64,
            "recovery_method": "git show <commit>:<path> > independent_dir",
        }
        self.assertTrue(self.mod.validate_git_recovery(valid)["ok"])
        for key in ("commit", "original_path", "blob_sha256", "recovery_method"):
            bad = dict(valid)
            bad.pop(key)
            res = self.mod.validate_git_recovery(bad)
            self.assertFalse(res["ok"], key)
            self.assertTrue(res["errors"], key)
        bad_hash = dict(valid, blob_sha256="not-a-sha")
        self.assertFalse(self.mod.validate_git_recovery(bad_hash)["ok"])
        rec_manifest = json.loads(
            (self.out_dir / "recovered_source_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(rec_manifest["recovered_sources"], [])
        self.assertEqual(self.data_summary["git_history_archived_decision_matches"], 0)
        self.assertEqual(self.data_summary["backup_scan_outside_main_decision_matches"], 0)

    def test_03_picks_spares_only_cannot_rebuild_main_pool(self):
        dec = {
            "date": "2026-12-18", "generated_at": "2026-12-18 10:00:06",
            "picks": [{"code": "000001", "reason": "ok"}],
            "spares": [{"code": "000002", "reason": "ok"}],
        }
        pre = {"date": "2026-12-18", "generated_at": "2026-12-18 09:49:40",
               "ok": True, "universe": "full_market", "candidates_n": 2,
               "candidates": {"000001": {}, "000002": {}}}
        res = self.mod.rebuild_reason_ok_pool(dec)
        self.assertFalse(res["ok"])
        self.assertIn("complete_evaluated_stock_set_missing", res["errors"])
        self.assertEqual(res["rows"], [])
        comp = self.mod.validate_decision_completeness(dec, pre, "2026-12-18")
        self.assertFalse(comp["ok"])
        self.assertIn("complete_evaluated_stock_set_missing", comp["errors"])
        self.assertFalse(comp["required_fields_complete"])
        # 实际 2026-12-18 具有 96 条完整评估行集合，池可由 stocks 重建但字段不全
        self.assertTrue(self.data_summary["date_details"]["2026-12-18"]["pool_rebuildable"])
        self.assertEqual(self.data_summary["date_details"]["2026-12-18"]["pool_rows_n"], 15)

    def test_04_generated_at_late_or_date_mismatch_fail_closed(self):
        pre, dec = _valid_decision_fixture()
        ok = self.mod.validate_decision_completeness(dec, pre, "2026-12-18")
        self.assertTrue(ok["ok"], ok)
        late = dict(dec, generated_at="2026-12-18 10:31:00")
        late_res = self.mod.validate_decision_completeness(late, pre, "2026-12-18")
        self.assertFalse(late_res["ok"])
        self.assertIn("decision_generated_at_not_10am", late_res["errors"])
        self.assertFalse(late_res["pit_timing_ok"])
        mismatch = dict(dec, date="2026-12-17")
        mm_res = self.mod.validate_decision_completeness(mismatch, pre, "2026-12-18")
        self.assertFalse(mm_res["ok"])
        self.assertIn("decision_date_mismatch", mm_res["errors"])
        pre_late = dict(pre, generated_at="2026-12-18 09:59:59")
        pre_ok = self.mod.validate_decision_completeness(dec, pre_late, "2026-12-18")
        self.assertTrue(pre_ok["ok"], pre_ok)
        pre_10 = dict(pre, generated_at="2026-12-18 10:00:00")
        self.assertFalse(self.mod.validate_decision_completeness(dec, pre_10, "2026-12-18")["ok"])
        self.assertEqual(self.row_1218["pit_timing_ok"], "true")

    def test_05_reconstructed_pool_never_enters_main_g1_candidates(self):
        rows = [
            {"date": "2026-09-01", "main_channel_candidate": True,
             "reconstructed_pool_candidate": True},
            {"date": "2026-12-18", "main_channel_candidate": True,
             "reconstructed_pool_candidate": False},
            {"date": "2026-10-14", "main_channel_candidate": False,
             "reconstructed_pool_candidate": False},
        ]
        self.assertEqual(self.mod.select_main_channel_candidates(rows), ["2026-12-18"])
        self.assertEqual(self.proposed["proposed_main_dates"], [])
        self.assertEqual(self.data_summary["reconstructed_pool_candidates_count"], 0)
        self.assertFalse(self.proposed["originals_preserved"] is False)

    def test_06_open_censored_not_zero_return_or_closed_candidate(self):
        st = self.mod.derive_data_status(entry_complete=True, exit_formed=False)
        self.assertEqual(st["data_status"], "open_censored")
        self.assertTrue(st["open_censored"])
        self.assertFalse(st["closed_eligible"])
        self.assertNotIn("return", json.dumps(st))
        st2 = self.mod.derive_data_status(entry_complete=False, exit_formed=False)
        self.assertEqual(st2["entry_data_status"], "insufficient")
        self.assertEqual(st2["exit_data_status"], "open_censored")
        self.assertEqual(self.row_1218["data_status"], "open_censored")
        self.assertEqual(self.row_1218["open_censored"], "true")
        self.assertEqual(self.row_1218["closed_eligible"], "false")
        self.assertEqual(self.row_1218["proposed_main_date"], "false")
        self.assertNotIn("2026-12-18", self.proposed["proposed_main_dates"])
        self.assertNotIn("2026-12-18", self.proposed["S4_dates"])
        self.assertEqual(self.data_summary["open_censored_count"], 1)
        pool_path = self.out_dir / "qualified_pool" / "2026-12-18.csv"
        with pool_path.open(encoding="utf-8") as f:
            reader = csv.DictReader(f)
            header = reader.fieldnames
            pool_rows = list(reader)
        self.assertEqual(len(pool_rows), 15)
        self.assertFalse(any("return" in (h or "").lower() or "mdd" in (h or "").lower()
                             for h in (header or [])))

    def test_07_all_qualified_dates_enter_sorted_without_filtering(self):
        proposed = self.mod.build_proposed_freeze(
            self.mod.ORIGINAL_005_DATES,
            ["2026-12-20", "2026-10-16", "2026-12-18", "2026-10-16"],
            open_censored_new_dates=["2026-12-18"],
        )
        self.assertEqual(proposed["proposed_main_dates"],
                         ["2026-10-16", "2026-12-18", "2026-12-20"])
        self.assertEqual(proposed["B0_dates"], ["2026-10-16"])
        self.assertEqual(proposed["S4_dates"], ["2026-12-18", "2026-12-20"])
        self.assertEqual(proposed["expected_merged_days"], 20)
        self.assertEqual(proposed["expected_merged_closed_days"], 19)
        self.assertEqual(proposed["expected_merged_open_censored_days"], 1)
        self.assertEqual(proposed["original_005_dates"], self.mod.ORIGINAL_005_DATES)
        self.assertEqual(self.mod._assert_no_banned_keys(proposed, "p"), [])
        self.assertEqual(self.proposed["expected_merged_days"], 17)
        self.assertEqual(self.proposed["qualified_new_dates_count"], 0)

    def test_08_original_005_hashes_and_site_unchanged(self):
        for rel, expected in self.mod.BASELINE_CODE_HASHES.items():
            self.assertEqual(_sha256(ROOT / rel), expected, rel)
        self.assertEqual(_sha256(ROOT / self.mod.PREREG_REL), self.mod.PREREG_HASH)
        self.assertTrue(self.summary["baseline_005"]["code_hashes_all_match"])
        self.assertTrue(self.summary["baseline_005"]["prereg"]["match"])
        self.assertTrue(self.summary["baseline_005"]["baseline_005_paired_dates_match"])
        self.assertTrue(self.summary["baseline_005"]["baseline_dir_unchanged"])
        self.assertEqual(self.summary["baseline_005"]["baseline_dir_aggregate_sha256"],
                         self.baseline_before)
        self.assertEqual(self.mod._dir_aggregate_hash(BASELINE_DIR), self.baseline_before)
        self.assertEqual(self.summary["baseline_005"]["baseline_005_paired_days"], 17)
        self.assertEqual(self.summary["baseline_005"]["baseline_005_summary_status"],
                         "INCONCLUSIVE_EXTEND_HISTORY")

    def test_09_two_fresh_processes_outputs_and_digest_identical(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            p1 = _run_script(base / "o1", "dup_a", root=self.fixture_root)
            p2 = _run_script(base / "o2", "dup_b", root=self.fixture_root)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            d1 = _tree_bytes(base / "o1" / "dup_a")
            d2 = _tree_bytes(base / "o2" / "dup_b")
            self.assertEqual(sorted(d1), sorted(d2))
            self.assertEqual(d1, d2)
            digest1 = d1["deterministic_digest.txt"].decode("utf-8").strip()
            digest2 = d2["deterministic_digest.txt"].decode("utf-8").strip()
            self.assertEqual(digest1, digest2)
            self.assertEqual(len(digest1), 64)
            for rel in ("source_inventory.csv", "extension_date_audit.csv",
                        "exclusions.csv", "recovered_source_manifest.json",
                        "proposed_date_freeze.json", "data_audit_summary.json",
                        "summary.json", "decision.md", "qualified_pool/2026-12-18.csv"):
                self.assertIn(rel, d1)

    def test_10_no_trades_equity_or_performance_files_generated(self):
        files = sorted(p.relative_to(self.out_dir).as_posix()
                       for p in self.out_dir.rglob("*") if p.is_file())
        banned_names = ("trades", "equity", "paired_cohort_returns", "metrics",
                        "returns", "cohort_daily")
        for rel in files:
            low = rel.lower()
            self.assertFalse(any(b in low for b in banned_names), rel)
        self.assertNotIn("2026-12-18.csv", [Path(x).name for x in files
                                            if "qualified_pool" in x and "trades" in x])
        self.assertFalse(self.summary["performance_executed"])
        self.assertIsNone(self.summary["performance"])
        self.assertFalse(self.summary["trades_generated"])
        self.assertFalse(self.summary["equity_generated"])
        self.assertFalse(self.summary["returns_computed"])
        self.assertFalse(self.summary["stage_b_authorized"])
        self.assertEqual(self.mod._assert_no_banned_keys(self.proposed, "proposed"), [])
        self.assertEqual(self.summary["status"], "BLOCKED_DATA")
        self.assertNotIn("REJECT_HISTORICAL", json.dumps(self.summary, ensure_ascii=False))
        self.assertNotIn("HISTORICAL_PASS_TO_PAPER",
                         json.dumps(self.summary, ensure_ascii=False))

    def test_11_source_inventory_and_2026_12_18_blocking_details(self):
        self.assertEqual(self.data_summary["source_inventory_rows"], 89)
        self.assertEqual(self.data_summary["audited_dates_n"], 6)
        self.assertEqual(self.data_summary["outside_main_decision_dates"], ["2026-12-18"])
        self.assertEqual(self.data_summary["qualified_main_candidates_count"], 0)
        self.assertEqual(self.data_summary["blocked_dates"], ["2026-12-18"])
        self.assertEqual(self.row_1218["block"], "S4")
        self.assertEqual(self.row_1218["required_fields_complete"], "false")
        self.assertEqual(self.row_1218["main_channel_candidate"], "false")
        self.assertEqual(self.row_1218["entry_10am_bars_available"], "0")
        self.assertEqual(self.row_1218["entry_10am_bars_required"], "15")
        self.assertEqual(self.row_1218["entry_gate_sample_gm_bars_available"], "15")
        self.assertEqual(self.row_1218["exit_data_status"], "open_censored")
        self.assertIn("ok_rows_missing_required_decision_fields",
                      self.row_1218["exclusion_reasons"])
        reasons = [r["reason_code"] for r in self.exclusions]
        self.assertIn("exit_open_censored", reasons)
        self.assertIn("entry_minute_data_insufficient", reasons)
        self.assertIn("trace_schema_not_archived_osc_decision", reasons)
        self.assertIn("gate_sample_not_main_channel_archived_decision", reasons)
        with (ROOT / "t_io" / "state" / "weak_strong_book"
              / "decision_2026-12-18.json").open("rb") as f:
            actual_sha = hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(self.row_1218["decision_sha256"], actual_sha)


if __name__ == "__main__":
    unittest.main()
