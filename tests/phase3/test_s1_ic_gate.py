# -*- coding: utf-8 -*-
"""S1／IC 同版本闭包和生产调权硬门禁（全部使用临时假产物）。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.data_kernel.contracts import DataRequirement
from core.data_kernel.s1_ic import NAV_NAME, publish_s1_ic_snapshot
from core.data_kernel.store import SnapshotStore


class TestS1ICVersionGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.panel = self.root / "t_io" / "validation" / "xsection" / "panel"
        self.results = self.root / "t_io" / "validation" / "factor_mining" / "s0_account" / "results"
        self.ic_out = self.root / "t_io" / "validation" / "factor_mining" / "results" / "ic_monitor"
        (self.panel / "shards").mkdir(parents=True)
        self.results.mkdir(parents=True)
        self.ic_out.mkdir(parents=True)
        (self.results / "s1_nav").mkdir()
        self.factor_snapshot = self.root / "t_io" / "validation" / "factor_mining" / "results" / "factors_filtered.parquet"
        self.factor_snapshot.parent.mkdir(parents=True, exist_ok=True)
        self.paths = [self.panel / "shards" / "shard_0000.parquet",
                      self.panel / "universe.parquet", self.factor_snapshot,
                      self.results / "scores.parquet", self.results / "pivots.pkl",
                      self.results / "s1_hygiene_mask.pkl",
                      self.results / "s1_nav" / NAV_NAME,
                      self.results / "s1_hygiene_daily.csv",
                      self.ic_out / "ic_daily_h5.csv", self.ic_out / "roll60_ic.csv"]
        for i, fp in enumerate(self.paths):
            fp.write_bytes(f"test-artifact-{i}".encode())
        self.status_fp = self.ic_out / "monitor_status.json"
        self.status = self._status("2026-12-24", "2026-12-24")
        self._write_status(self.status)
        self.report = self._report("2026-12-24", "2026-12-24")

    def tearDown(self):
        self.tmp.cleanup()

    def _status(self, expected, panel_end):
        return {"as_of": expected, "expected_panel_end": expected, "panel_end": panel_end,
                "data_status": "ready", "calendar": {"verified": True},
                "params": {"h": 5},
                "factors": {"GAP": {"status": "告警", "candidate_weight_mult": 0.5,
                                    "suggested_weight_mult": None},
                            "REV10": {"status": "正常", "candidate_weight_mult": 1.0,
                                      "suggested_weight_mult": None}},
                "overall": {"any_alarm": True, "alarm_factors": ["GAP"], "warn_factors": [],
                            "production_weight_change_allowed": False, "action": "candidate"}}

    def _report(self, factor_end, gm_latest):
        return {"probe": {"gm_latest_eob": gm_latest}, "backup": {"cutoff": "2026-11-27"},
                "fetch": {"completion": {"complete": True, "total_symbols": 2,
                                         "completed_symbols": 2, "failed_symbols": [],
                                         "unverified_nodata_symbols": []}},
                "factors": {"max_date": factor_end, "snapshot": str(self.factor_snapshot)},
                "verify": {"scores_check": {"row_count_match": True},
                           "verdict": {"exact_pass": False, "practical_pass": True}}}

    def _write_status(self, status):
        self.status_fp.write_text(json.dumps(status), encoding="utf-8")

    def _publish(self, scores_end="2026-12-24", nav_end="2026-12-24"):
        return publish_s1_ic_snapshot(root=self.root, report=self.report, status=self.status,
                                      run_id="test-run", scores_end=scores_end, nav_end=nav_end,
                                      code_version="test")

    def test_complete_version_closure_allows_advice(self):
        got = self._publish()
        self.assertTrue(got["allowed"], got["decision"])
        self.assertTrue(got["status"]["overall"]["production_weight_change_allowed"])
        self.assertEqual(got["status"]["factors"]["GAP"]["suggested_weight_mult"], 0.5)
        store = SnapshotStore(self.root)
        decision = store.resolve(DataRequirement("ic.monitor", "2026-12-24"))
        self.assertTrue(decision.allowed, decision.reasons)
        self.assertEqual(decision.revision, got["revisions"]["ic"])

    def test_source_not_settled_revokes_weights_and_records_stale_version(self):
        self.status = self._status("2026-12-24", "2026-12-23")
        self._write_status(self.status)
        self.report = self._report("2026-12-23", "2026-12-23")
        got = self._publish(scores_end="2026-12-23", nav_end="2026-12-23")
        self.assertFalse(got["allowed"])
        self.assertEqual(got["status"]["data_status"], "data_gate_blocked")
        self.assertFalse(got["status"]["overall"]["production_weight_change_allowed"])
        self.assertTrue(all(x["suggested_weight_mult"] is None
                            for x in got["status"]["factors"].values()))
        self.assertIn("stale_data_end:2026-12-23!=2026-12-24", got["decision"]["reasons"])

    def test_scores_or_nav_parity_failure_never_allows_production(self):
        self.report["verify"]["scores_check"]["row_count_match"] = False
        self.report["verify"]["verdict"] = {"exact_pass": False, "practical_pass": False}
        got = self._publish()
        self.assertFalse(got["allowed"])
        self.assertIn("check_failed:scores_baseline_rows", got["decision"]["reasons"])
        self.assertIn("check_failed:nav_parity", got["decision"]["reasons"])
        self.assertFalse(got["status"]["overall"]["production_weight_change_allowed"])

    def test_upstream_mutation_invalidates_whole_ic_closure(self):
        got = self._publish()
        self.assertTrue(got["allowed"])
        (self.panel / "shards" / "shard_0000.parquet").write_bytes(b"mutated-outside-publisher")
        decision = SnapshotStore(self.root).resolve(DataRequirement("ic.monitor", "2026-12-24"))
        self.assertFalse(decision.allowed)
        self.assertIn("manifest_unavailable:ManifestError", decision.reasons)


if __name__ == "__main__":
    unittest.main()
