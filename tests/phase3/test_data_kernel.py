# -*- coding: utf-8 -*-
"""数据控制面契约、版本提交、故障恢复与独立日历（全离线临时目录）。"""
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.data_kernel.calendar import TradingCalendar
from core.data_kernel.contracts import (Artifact, ContractError, DataRequirement,
                                        InputRef, QualityStatus, canonical_json,
                                        params_fingerprint)
from core.data_kernel.coordinator import RunCoordinator
from core.data_kernel.store import ManifestError, SnapshotStore, atomic_json


class TestTradingCalendar(unittest.TestCase):
    def test_official_holiday_does_not_depend_on_index_cache(self):
        cal = TradingCalendar(ROOT / "core" / "data_kernel" / "trading_calendar.json")
        got = cal.latest_completed(datetime(2026, 10, 1, 16, 0))
        self.assertEqual(got.isoformat(), "2026-09-30")
        self.assertEqual(cal.latest_completed(datetime(2026, 10, 8, 16, 0)).isoformat(),
                         "2026-10-08")
        self.assertFalse(cal.is_trading_day("2026-10-01"))
        self.assertTrue(cal.is_trading_day("2026-12-24"))

    def test_before_close_uses_previous_session_and_explicit_closed_day_fails(self):
        cal = TradingCalendar()
        self.assertEqual(cal.latest_completed(datetime(2026, 12, 24, 14, 59)).isoformat(),
                         "2026-12-23")
        got = cal.resolve("2026-10-01")
        self.assertFalse(got["calendar_verified"])
        self.assertEqual(got["calendar_reason"], "not_trading_day:2026-10-01")


class TestSnapshotStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = SnapshotStore(self.root)
        self.fp = self.root / "data" / "index.json"
        self.fp.parent.mkdir(parents=True)
        self.fp.write_text('{"date":"2026-12-24","close":1}', encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _manifest(self, **kw):
        values = dict(dataset_id="market.index_eod", trade_date="2026-12-24",
                      run_id="r1", source="gm", artifact_paths=[self.fp],
                      quality_status=QualityStatus.READY, coverage=1.0,
                      checks={"target_date_valid": True}, params={"schema": 1})
        values.update(kw)
        return self.store.build_manifest(**values)

    def test_ready_requires_exact_target_and_registered_checks(self):
        manifest = self.store.publish(self._manifest())
        got = self.store.resolve(DataRequirement("market.index_eod", "2026-12-24"))
        self.assertTrue(got.allowed, got.reasons)
        self.assertEqual(got.revision, manifest.revision)

    def test_old_data_end_and_failed_check_never_ready(self):
        with self.assertRaises(ContractError):
            self._manifest(quality_status=QualityStatus.READY,
                           checks={"target_date_valid": False})
        stale = self.store.publish(self._manifest(
            data_end="2026-12-23", quality_status=QualityStatus.STALE,
            checks={"target_date_valid": False}))
        got = self.store.resolve(DataRequirement("market.index_eod", "2026-12-24"))
        self.assertFalse(got.allowed)
        self.assertIn("stale_data_end:2026-12-23!=2026-12-24", got.reasons)
        self.assertEqual(stale.data_end, "2026-12-23")

    def test_artifact_mutation_invalidates_published_manifest(self):
        self.store.publish(self._manifest())
        self.fp.write_text('{"date":"2026-12-24","close":999}', encoding="utf-8")
        got = self.store.resolve(DataRequirement("market.index_eod", "2026-12-24"))
        self.assertFalse(got.allowed)
        self.assertIn("manifest_unavailable:ManifestError", got.reasons)
        with self.assertRaises(ManifestError):
            self.store.load_current("market.index_eod", "2026-12-24")

    def test_new_input_manifest_changes_run_key_and_revision(self):
        parent = self.store.publish(self._manifest())
        ref = InputRef.from_manifest(parent)
        m1 = self._manifest(run_id="r2", inputs=(ref,))
        m2 = self._manifest(run_id="r3", inputs=())
        self.assertNotEqual(m1.run_key, m2.run_key)
        self.assertNotEqual(m1.revision, m2.revision)

    def test_crash_before_current_switch_preserves_previous_complete_version(self):
        v1 = self.store.publish(self._manifest(run_id="v1"))
        fp2 = self.root / "data" / "index-v2.json"
        fp2.write_text('{"date":"2026-12-24","close":2}', encoding="utf-8")
        v2 = self._manifest(run_id="v2", artifact_paths=[fp2])
        current = self.store._current_path(v2.dataset_id, v2.trade_date)
        real_atomic = atomic_json
        def crash_at_pointer(path, payload):
            if Path(path) == current:
                raise OSError("injected_crash_before_current")
            return real_atomic(path, payload)
        with mock.patch("core.data_kernel.store.atomic_json", side_effect=crash_at_pointer):
            with self.assertRaises(OSError):
                self.store.publish(v2)
        current_v1 = self.store.load_current(v1.dataset_id, v1.trade_date)
        self.assertEqual(current_v1.revision, v1.revision)
        self.assertTrue(self.store._manifest_path(v2).exists(), "崩溃前 Manifest 可保留，但不能成为 current")

    def test_nan_is_rejected_at_contract_boundary(self):
        with self.assertRaises(ValueError):
            canonical_json({"x": math.nan})
        with self.assertRaises(ContractError):
            self._manifest(coverage=math.nan)


class TestRunCoordinator(unittest.TestCase):
    def test_lease_recovery_retry_and_input_idempotency(self):
        with tempfile.TemporaryDirectory() as td:
            coord = RunCoordinator(Path(td))
            ph = params_fingerprint({"v": 1})
            req = coord.request(dataset_id="ic.monitor", trade_date="2026-12-24",
                                params_hash=ph, code_version="test")
            again = coord.request(dataset_id="ic.monitor", trade_date="2026-12-24",
                                  params_hash=ph, code_version="test")
            self.assertEqual(req["run_key"], again["run_key"])
            run = coord.begin(req["run_key"], "worker-a", lease_seconds=5, now_ts=100)
            self.assertIsNotNone(run)
            self.assertIsNone(coord.begin(req["run_key"], "worker-b", now_ts=101))
            expired = coord.reconcile_expired(now_ts=106)
            self.assertEqual(len(expired), 1)
            self.assertEqual(expired[0]["status"], "interrupted")
            resumed = coord.begin(req["run_key"], "worker-b", now_ts=106)
            self.assertEqual(resumed["attempts"], 2)
            done = coord.finish(resumed["run_id"], "worker-b", True, now_ts=107)
            self.assertEqual(done["status"], "succeeded")
            self.assertEqual(coord.begin(req["run_key"], "worker-c", now_ts=108)["status"],
                             "succeeded")


class TestAccessAndTestIsolation(unittest.TestCase):
    def test_every_dataset_has_verified_direct_access_registration(self):
        from core.data_kernel.access_registry import (DATASET_ACCESS_REGISTRY,
                                                      validate_access_registry)
        from core.data_kernel.registry import DATASET_REGISTRY
        self.assertEqual(validate_access_registry(DATASET_REGISTRY), [])
        self.assertEqual(DATASET_ACCESS_REGISTRY["ic.monitor"].authority,
                         "manifest_authority")
        self.assertEqual(DATASET_ACCESS_REGISTRY["eod.research"].authority,
                         "manifest_publish_only")
        self.assertEqual(DATASET_ACCESS_REGISTRY["market.breadth"].authority,
                         "legacy_pending")

    def test_production_tree_guard_detects_create_modify_delete(self):
        from core.data_kernel.test_isolation import (ProductionTreeGuard,
                                                      capture_production_tree,
                                                      diff_production_tree)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fp = root / "t_io" / "cache" / "x.json"
            fp.parent.mkdir(parents=True)
            fp.write_text("1", encoding="utf-8")
            before = capture_production_tree(root)
            fp.write_text("22", encoding="utf-8")
            (root / "t_io" / "new.json").write_text("x", encoding="utf-8")
            (root / ".agent_tmp").mkdir()
            (root / ".agent_tmp" / "ok.txt").write_text("ignored", encoding="utf-8")
            diff = diff_production_tree(before, capture_production_tree(root))
            self.assertEqual(diff["created"], ["t_io/new.json"])
            self.assertEqual(diff["modified"], ["t_io/cache/x.json"])
            fp.unlink()
            after = diff_production_tree(before, capture_production_tree(root))
            self.assertEqual(after["deleted"], ["t_io/cache/x.json"])
            with ProductionTreeGuard(root) as guard:
                fp.write_text("restored", encoding="utf-8")
            self.assertFalse(guard.clean)
            self.assertEqual(guard.violations["created"], ["t_io/cache/x.json"])

    def test_external_runtime_exception_is_exact_not_a_log_directory_whitelist(self):
        from core.data_kernel.test_isolation import capture_production_tree, diff_production_tree
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            before = capture_production_tree(root)
            for rel in ("t_io/state/quote_bus.json", "t_io/state/quote_bus.json.tmp.284",
                        "t_io/logs/other.log"):
                fp = root / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text("x", encoding="utf-8")
            diff = diff_production_tree(before, capture_production_tree(root))
            self.assertEqual(diff["external_concurrent"],
                             ["t_io/state/quote_bus.json", "t_io/state/quote_bus.json.tmp.284"])
            self.assertEqual(diff["created"], ["t_io/logs/other.log"])


class TestDataBatch(unittest.TestCase):
    def test_ready_batch_and_registered_source_compatibility(self):
        from core.data_kernel.batch import DataBatch, resolve_partitions
        from core.data_kernel.contracts import QualityStatus
        batch = DataBatch(dataset_id="market.quote.realtime", requested=("600001",),
                          values={"600001": {"price": 11.0}}, source="tencent")
        self.assertEqual(batch.quality_status, QualityStatus.READY)
        self.assertEqual(batch.coverage, 1.0)
        self.assertTrue(resolve_partitions(batch).allowed)
        with self.assertRaises(ContractError):
            DataBatch(dataset_id="market.quote.realtime", requested=("600001",),
                      values={}, source="gm")

    def test_stale_and_auto_missing_never_enter_eligible_values(self):
        from core.data_kernel.batch import DataBatch, PartitionPolicy, resolve_partitions
        from core.data_kernel.contracts import NAReason, PartitionIssue, QualityStatus
        batch = DataBatch(
            dataset_id="market.quote.realtime", requested=("fresh", "stale", "missing"),
            values={"fresh": 1, "stale": 2}, source="tencent",
            issues=(PartitionIssue("stale", NAReason.STALE, source="tencent"),))
        self.assertEqual(batch.quality_status, QualityStatus.PARTIAL)
        self.assertEqual(batch.value_coverage, 2 / 3)
        self.assertEqual(batch.coverage, 1 / 3)
        self.assertEqual(batch.eligible_values, {"fresh": 1})
        self.assertEqual({x.reason for x in batch.issues},
                         {NAReason.STALE, NAReason.MISSING_PARTITION})
        self.assertFalse(resolve_partitions(batch).allowed, "默认不允许部分批次")
        policy = PartitionPolicy(allow_partial=True, isolatable_reasons=(
            NAReason.STALE, NAReason.MISSING_PARTITION))
        got = resolve_partitions(batch, policy)
        self.assertTrue(got.allowed)
        self.assertEqual(got.values, {"fresh": 1})
        self.assertEqual(set(got.isolated), {"stale", "missing"})
        unproven = PartitionPolicy(
            allow_partial=True,
            isolatable_reasons=(NAReason.STALE, NAReason.MISSING_PARTITION),
            isolation_proofs=())
        self.assertFalse(resolve_partitions(batch, unproven).allowed)

    def test_unknown_or_global_issue_blocks_whole_batch(self):
        from core.data_kernel.batch import BATCH_PARTITION, DataBatch, PartitionPolicy, resolve_partitions
        from core.data_kernel.contracts import NAReason, PartitionIssue, QualityStatus
        for issue in (PartitionIssue("600001", NAReason.INTERNAL_ERROR),
                      PartitionIssue(BATCH_PARTITION, NAReason.INVALID_SCHEMA)):
            with self.subTest(issue=issue):
                batch = DataBatch(dataset_id="market.quote.realtime", requested=("600001",),
                                  values={"600001": 1}, source="tencent", issues=(issue,))
                policy = PartitionPolicy(allow_partial=True,
                                         isolatable_reasons=tuple(NAReason))
                got = resolve_partitions(batch, policy)
                self.assertFalse(got.allowed)
                self.assertEqual(got.values, {})
                if issue.partition == BATCH_PARTITION:
                    self.assertEqual(batch.quality_status, QualityStatus.INVALID)

    def test_batch_rejects_inconsistent_identity_and_non_finite_metadata(self):
        from core.data_kernel.batch import DataBatch
        cases = (
            dict(requested=("600001", "600001"), values={}, source="tencent"),
            dict(requested=("600001",), values={"600002": 1}, source="tencent"),
            dict(requested=("600001",), values={}, source="tencent",
                 metadata={"bad": math.nan}),
        )
        for kw in cases:
            with self.subTest(kw=kw), self.assertRaises(ContractError):
                DataBatch(dataset_id="market.quote.realtime", **kw)


class TestDataDag(unittest.TestCase):
    def test_stable_topology_and_dependency_blockers(self):
        from core.data_kernel.dag import DagNode, dependency_blockers, validate_dag
        dag = validate_dag((
            DagNode("root"),
            DagNode("shadow", ("root",), critical=False, group="shadow"),
            DagNode("core", ("root",)),
            DagNode("final", ("core", "shadow")),
        ))
        self.assertEqual([node.name for node in dag], ["root", "shadow", "core", "final"])
        self.assertEqual(dependency_blockers(dag[-1], {"root", "shadow"}), ("core",))
        self.assertEqual(dependency_blockers(dag[-1], {"root", "shadow", "core"}), ())

    def test_unknown_duplicate_and_cycle_fail_closed(self):
        from core.data_kernel.dag import DagNode, validate_dag
        cases = (
            (DagNode("a", ("missing",)),),
            (DagNode("a"), DagNode("a")),
            (DagNode("a", ("b",)), DagNode("b", ("a",))),
        )
        for nodes in cases:
            with self.subTest(nodes=nodes), self.assertRaises(ValueError):
                validate_dag(nodes)


if __name__ == "__main__":
    unittest.main()
