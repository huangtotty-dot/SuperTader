# -*- coding: utf-8 -*-
"""阶段 4 并行对比、故障演练、切换与退役门禁（全离线临时目录）。"""
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.data_kernel.contracts import sha256_bytes, sha256_file  # noqa: E402
from core.data_kernel.parallel import (  # noqa: E402
    ParallelObservation, ParallelStore, RetirementProof, record_eod_parallel)
from core.data_kernel.store import SnapshotStore  # noqa: E402
from core import eod_research_chain as Chain  # noqa: E402


class TestParallelStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ParallelStore(self.root)
        self.day = "2026-12-24"

    def tearDown(self):
        self.tmp.cleanup()

    def _observation(self, day=None, input_version="v1", output_version=None,
                     allowed=True, side="old"):
        output_version = output_version or input_version
        return ParallelObservation(
            dataset_id="eod.research", trade_date=day or self.day,
            input_hash=sha256_bytes(input_version.encode("utf-8")),
            metrics={"output": output_version, "coverage": 1.0},
            signals={"signal": f"signal-{output_version}"},
            gate={"allowed": allowed, "status": "succeeded" if allowed else "blocked"},
            revision=f"{side}-{input_version}-{output_version}")

    def _pair(self, day=None, input_version="v1", old_output=None, new_output=None,
              allowed=True):
        return (
            self._observation(day, input_version, old_output, allowed, "old"),
            self._observation(day, input_version, new_output, allowed, "new"),
        )

    def _record_five_days(self):
        days = ("2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24")
        for i, day in enumerate(days):
            self.store.record(*self._pair(day, input_version=f"input-{i}"))
        return days

    def test_same_observation_is_content_addressed_and_idempotent(self):
        old, new = self._pair()
        first = self.store.record(old, new)
        fp = (self.store.control / "comparisons" / "eod.research" / self.day /
              f"{first['comparison_id']}.json")
        before = fp.read_bytes()
        second = self.store.record(old, new)
        self.assertEqual(first["comparison_id"], second["comparison_id"])
        self.assertEqual(fp.read_bytes(), before)
        self.assertEqual(len(list(fp.parent.glob("*.json"))), 1)
        self.assertEqual(first["matches"], {name: True for name in
                                            ("input_hash", "metrics", "signals", "gate")})
        acceptance = self.store.evaluate_parallel("eod.research")
        self.assertEqual(acceptance["qualified_days"], [self.day])
        self.assertFalse(acceptance["parallel_ready"])

    def test_late_mismatched_revision_revokes_day_not_counted_from_old_success(self):
        self.store.record(*self._pair(input_version="v1"))
        self.store.record(*self._pair(input_version="v2", old_output="old-v2",
                                      new_output="new-v2"))
        got = self.store.evaluate_parallel("eod.research")
        self.assertEqual(got["qualified_days"], [])
        self.assertEqual(got["mismatch_days"], [self.day])
        self.assertEqual(got["revoked_days"], [self.day])
        self.assertFalse(got["current_days"][self.day]["matches"]["metrics"])
        versions = list((self.store.control / "comparisons" / "eod.research" /
                         self.day).glob("*.json"))
        self.assertEqual(len(versions), 2)

    def test_weekend_is_rejected_and_never_counts(self):
        with self.assertRaisesRegex(ValueError, "not_trading_day:2026-12-20"):
            self.store.record(*self._pair("2026-12-20"))
        self.assertEqual(self.store.evaluate_parallel("eod.research")["qualified_day_count"], 0)

    def test_matched_double_block_is_audited_but_not_a_qualified_day(self):
        comparison = self.store.record(*self._pair(allowed=False))
        self.assertEqual(comparison["disposition"], "matched_blocked")
        self.assertFalse(comparison["qualified"])
        got = self.store.evaluate_parallel("eod.research")
        self.assertEqual(got["matched_blocked_days"], [self.day])
        self.assertEqual(got["qualified_day_count"], 0)
        self.assertFalse(got["parallel_ready"])

    def test_audit_failure_revokes_previous_qualified_current(self):
        self.store.record(*self._pair())
        self.store.record_failure("eod.research", self.day, RuntimeError("comparison unavailable"))
        current = self.store.load_current("eod.research", self.day)
        self.assertEqual(current["disposition"], "audit_error")
        got = self.store.evaluate_parallel("eod.research")
        self.assertEqual(got["qualified_day_count"], 0)
        self.assertEqual(got["invalid_days"], [self.day])
        self.assertEqual(got["revoked_days"], [self.day])

    def test_strict_json_and_five_day_minimum_cannot_be_weakened(self):
        bad = ParallelObservation(
            dataset_id="eod.research", trade_date=self.day,
            input_hash=sha256_bytes(b"finite"), metrics={"value": 1.0}, signals={},
            gate={"allowed": True}, revision="finite")
        self.assertEqual(bad.metrics["value"], 1.0)
        with self.assertRaises(ValueError):
            ParallelObservation(
                dataset_id="eod.research", trade_date=self.day,
                input_hash=sha256_bytes(b"nan"), metrics={"value": math.nan}, signals={},
                gate={"allowed": True}, revision="nan")
        with self.assertRaisesRegex(ValueError, "at_least_5"):
            self.store.evaluate_parallel("eod.research", required_days=4)

    def test_five_days_and_real_fault_drill_gate_cutover_and_retirement_separately(self):
        days = self._record_five_days()
        parallel = self.store.evaluate_parallel("eod.research")
        self.assertEqual(parallel["qualified_days"], list(days))
        self.assertTrue(parallel["parallel_ready"])
        before_drill = self.store.evaluate_cutover("eod.research")
        self.assertFalse(before_drill["cutover_ready"])
        self.assertTrue(any("fault_drill" in reason for reason in before_drill["reasons"]))

        drill = self.store.run_fault_drill("eod.research", self.day)
        self.assertTrue(drill["passed"], drill)
        self.assertEqual(set(drill["checks"]), {
            "input_change_creates_revision", "crash_before_current_preserves_old",
            "upstream_artifact_mutation_blocks", "partition_anomaly_default_blocks"})
        self.assertTrue(all(drill["checks"].values()), drill)
        self.assertEqual(drill["details"]["current_after_crash"], drill["details"]["new_revision"])
        self.assertNotEqual(drill["details"]["old_revision"], drill["details"]["new_revision"])
        self.assertTrue(self.store.evaluate_cutover("eod.research")["cutover_ready"])

        no_proof = self.store.evaluate_retirement("eod.research", None)
        self.assertFalse(no_proof["retirement_ready"])
        self.assertIn("retirement_proof_missing", no_proof["reasons"])
        self.assertFalse(no_proof["automatic_deletion_performed"])

        from core.data_kernel.access_registry import DATASET_ACCESS_REGISTRY
        access = DATASET_ACCESS_REGISTRY["eod.research"]
        incomplete = RetirementProof(
            "eod.research", reader_evidence={}, legacy_writer_evidence={},
            date_idempotency_removed=False, date_idempotency_evidence="pending")
        self.assertFalse(self.store.evaluate_retirement("eod.research", incomplete)["retirement_ready"])
        proof = RetirementProof(
            "eod.research",
            reader_evidence={name: {"switched": True, "evidence": "test: reader verified"}
                             for name in access.consumers},
            legacy_writer_evidence={name: {"retired": True, "evidence": "test: writer verified"}
                                    for name in access.legacy_write_paths},
            date_idempotency_removed=True,
            date_idempotency_evidence="test: static audit and regression passed")
        retired = self.store.evaluate_retirement("eod.research", proof)
        self.assertTrue(retired["retirement_ready"], retired["reasons"])
        self.assertFalse(retired["automatic_deletion_performed"])
        not_switched = RetirementProof(
            "eod.research",
            reader_evidence={name: {"switched": False, "evidence": "test: still legacy"}
                             for name in access.consumers},
            legacy_writer_evidence=proof.legacy_writer_evidence,
            date_idempotency_removed=True,
            date_idempotency_evidence=proof.date_idempotency_evidence)
        blocked = self.store.evaluate_retirement("eod.research", not_switched)
        self.assertFalse(blocked["retirement_ready"])
        self.assertTrue(any(reason.startswith("production_reader_not_switched:")
                            for reason in blocked["reasons"]))

    def test_corrupt_current_pointer_can_be_repaired_only_by_immutable_comparison(self):
        comparison = self.store.record(*self._pair())
        current = self.store.control / "current" / "eod.research" / f"{self.day}.json"
        current.write_text("not json", encoding="utf-8")
        with self.assertRaises(Exception):
            self.store.load_current("eod.research", self.day)
        restored = self.store.record(*self._pair())
        self.assertEqual(restored["comparison_id"], comparison["comparison_id"])
        self.assertTrue(self.store.load_current("eod.research", self.day)["qualified"])


class TestEodParallelAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.day = "2026-12-04"
        fp = self.root / "t_io" / "cache" / "breadth_daily.json"
        fp.parent.mkdir(parents=True)
        fp.write_text(json.dumps({
            "schema": 1, "as_of": self.day, "includes_as_of": True,
            "built_at": "2026-12-04 16:53:59",
            "series": {self.day: [1200, 1200, 100, 2500]},
        }), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, composite_status="ready"):
        composite = mock.Mock(return_value={
            "status": "partial_na" if composite_status != "ready" else "ready",
            "target_status": composite_status})
        hypothesis = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        return Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis)

    def test_success_comparison_is_qualified_and_never_rewrites_versioned_report(self):
        report = self._run()
        self.assertEqual(report["status"], "succeeded")
        store = ParallelStore(self.root)
        first = store.load_current("eod.research", self.day)
        self.assertTrue(first["qualified"], first)
        self.assertEqual(first["disposition"], "qualified")
        self.assertTrue(all(first["matches"].values()))

        manifest = SnapshotStore(self.root).load_current("eod.research", self.day)
        artifact = next(a for a in manifest.artifacts if a.path.endswith("/report.json"))
        report_fp = self.root / artifact.path
        report_hash = sha256_file(report_fp)
        legacy_fp = self.root / Chain.OUT_REL / f"chain_{self.day}.json"
        legacy_hash = sha256_file(legacy_fp)
        second = record_eod_parallel(self.root, self.day)
        self.assertEqual(second["comparison_id"], first["comparison_id"])
        self.assertEqual(sha256_file(report_fp), report_hash)
        self.assertEqual(sha256_file(legacy_fp), legacy_hash)
        self.assertFalse(any("parallel" in a.path for a in manifest.artifacts))

    def test_partial_na_is_matched_double_block_without_exemption(self):
        report = self._run(composite_status="na")
        self.assertEqual(report["status"], "partial_na")
        comparison = ParallelStore(self.root).load_current("eod.research", self.day)
        self.assertEqual(comparison["disposition"], "matched_blocked")
        self.assertFalse(comparison["old"]["gate"]["allowed"])
        self.assertFalse(comparison["new"]["gate"]["allowed"])
        acceptance = ParallelStore(self.root).evaluate_parallel("eod.research")
        self.assertEqual(acceptance["matched_blocked_days"], [self.day])
        self.assertEqual(acceptance["qualified_day_count"], 0)

    def test_audit_failure_does_not_change_official_success_but_revokes_qualification(self):
        with mock.patch.object(Chain, "_observe_parallel", side_effect=RuntimeError("audit down")):
            report = self._run()
        self.assertEqual(report["status"], "succeeded")
        self.assertEqual(report["data_status"], "ready")
        store = ParallelStore(self.root)
        current = store.load_current("eod.research", self.day)
        self.assertEqual(current["disposition"], "audit_error")
        self.assertIn("audit down", current["error"])
        self.assertEqual(store.evaluate_parallel("eod.research")["qualified_day_count"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
