# -*- coding: utf-8 -*-
"""EOD 研究链顺序、新鲜度与 NA 闭锁（全离线、临时目录）。"""
import json
import os
import threading
import time
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import eod_research_chain as Chain  # noqa: E402
from core import eod_tasks as Tasks  # noqa: E402


class TestEodResearchChain(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.day = "2026-12-04"

    def tearDown(self):
        self._tmp.cleanup()

    def _breadth(self, *, as_of=None, includes=True, coverage=2500, end=None):
        as_of = as_of or self.day
        end = end or self.day
        payload = {
            "schema": 1, "as_of": as_of, "includes_as_of": includes,
            "built_at": "2026-12-04 16:53:59",
            "series": {"2026-12-03": [1200, 1200, 100, 2500],
                       end: [1200, 1200, 100, coverage]},
        }
        fp = self.root / "t_io" / "cache" / "breadth_daily.json"
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps(payload), encoding="utf-8")
        return payload

    def test_freshness_requires_exact_eod_target(self):
        self._breadth()
        got = Chain.breadth_freshness(self.day, self.root)
        self.assertEqual(got["status"], "ready")
        self.assertEqual(got["coverage"], 2500)

    def test_ready_chain_runs_composite_then_hypothesis_and_skips_unprovided_recap(self):
        self._breadth()
        calls = []

        def composite(day, root):
            calls.append("composite")
            return {"status": "ready", "target_status": "ready", "as_of": day}

        def shadow(day, root):
            calls.append("h6_shadow_plan")
            return {"status": "ready", "as_of": day, "production_gate": False}

        def exit_eod(day, root):
            calls.append("osc_exit_eod_audit")
            return {"completed": True, "trigger": "eod_audit", "target": {"status": "ok"}}

        def regime_eod(day, root):
            calls.append("osc_decision_regime_eod")
            return {"status": "appended", "record": {"gate_enabled": True}}

        def hypothesis(day, root):
            calls.append("hypothesis")
            return {"status": "ready", "target_status": "ready", "as_of": day}

        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            shadow_runner=shadow, osc_exit_eod_runner=exit_eod,
            osc_regime_eod_runner=regime_eod)
        self.assertEqual(calls, ["composite", "h6_shadow_plan", "osc_exit_eod_audit",
                                 "osc_decision_regime_eod", "hypothesis"])
        self.assertEqual(report["status"], "succeeded")
        self.assertEqual(report["data_status"], "ready")
        self.assertEqual(report["steps"][-1]["name"], "sector_ingest")
        self.assertEqual(report["steps"][-1]["status"], "not_requested")
        self.assertIn("osc_exit_eod_audit", report["sequence"])
        self.assertIn("osc_decision_regime_eod", report["sequence"])
        self.assertIn("run_id", report)
        self.assertEqual(report["trigger"], "manual_cache_validation")
        self.assertEqual(report["callback_status"], "ready")
        self.assertEqual(report["breadth"]["series_end"], self.day)
        self.assertTrue(report["breadth"]["includes_as_of"])
        self.assertEqual(report["breadth"]["coverage"], 2500)
        attempts = list((self.root / Chain.OUT_REL / "attempts" / self.day).glob("*.json"))
        self.assertEqual(len(attempts), 1)
        latest = json.loads((self.root / Chain.OUT_REL / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["as_of"], self.day)

    def test_dag_metadata_separates_core_and_shadow_dependencies(self):
        self._breadth()
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=mock.Mock(return_value={"status": "ready", "target_status": "ready"}),
            hypothesis_runner=mock.Mock(return_value={"status": "ready", "target_status": "ready"}))
        nodes = {node["name"]: node for node in report["dag"]}
        self.assertEqual(report["dag_schema"], 1)
        self.assertEqual(report["sequence"], list(nodes))
        self.assertEqual(nodes["hypothesis"]["requires"], ["composite"])
        self.assertEqual(nodes["osc_sentiment_entry_shadow"]["requires"], ["composite"])
        self.assertEqual(nodes["osc_cash_buffer_shadow"]["requires"], ["breadth"])
        self.assertEqual(nodes["osc_decision_regime_eod"]["requires"], ["breadth"])
        self.assertEqual(nodes["sector_rotation_tp20_shadow"]["requires"], ["breadth"])
        self.assertEqual(nodes["sector_rotation_strong_weak40_shadow"]["requires"], ["breadth"])
        for name in ("composite", "hypothesis", "sector_ingest"):
            self.assertTrue(nodes[name]["critical"])
        for name in ("h6_shadow_plan", "osc_accel_shadow", "osc_fundamental_shadow",
                     "osc_sentiment_entry_shadow", "osc_cash_buffer_shadow",
                     "osc_exit_eod_audit", "osc_decision_regime_eod",
                     "sector_rotation_tp20_shadow",
                     "sector_rotation_strong_weak40_shadow"):
            self.assertFalse(nodes[name]["critical"])
            self.assertEqual(nodes[name]["group"], "shadow")

    def test_non_finite_success_is_failed_and_attempt_chain_are_strict_json(self):
        self._breadth()
        composite = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hypothesis = mock.Mock(return_value={
            "status": "ready", "target_status": "ready", "bad_metric": float("nan")})
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["data_status"], "failed")
        self.assertEqual(report["error"], "non_finite_json_payload")
        self.assertEqual(report["requested_status"], "succeeded")
        self.assertIn("$.steps", " ".join(report["json_audit"]["non_finite_paths"]))
        paths = [self.root / Chain.OUT_REL / f"chain_{self.day}.json",
                 self.root / Chain.OUT_REL / "latest.json"]
        paths += list((self.root / Chain.OUT_REL / "attempts" / self.day).glob("*.json"))
        self.assertEqual(len(paths), 3)
        for fp in paths:
            raw = fp.read_text(encoding="utf-8")
            self.assertNotIn("NaN", raw)
            saved = json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(
                AssertionError(f"non-standard JSON constant: {value}")))
            self.assertEqual(saved["status"], "failed")

    def test_attempt_and_final_write_errors_are_not_silent(self):
        report = {"as_of": self.day, "run_id": "write-failure", "status": "failed"}
        for label, fn in (("attempt", lambda: Chain._write_attempt(self.root, report)),
                          ("final", lambda: Chain._persist_report(self.root, report))):
            with self.subTest(label=label), \
                    mock.patch("scripts.ops.rebuild_composite_temp.atomic_json",
                               side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    fn()

    def test_nested_infinity_marks_failure_with_exact_path(self):
        report = {"status": "succeeded", "data_status": "ready",
                  "steps": [{"detail": {"values": [1.0, float("inf")]}}]}
        out = Chain._strict_final_report(report)
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["requested_status"], "succeeded")
        self.assertEqual(out["json_audit"]["non_finite_paths"],
                         ["$.steps[0].detail.values[1]"])
        self.assertIsNone(out["steps"][0]["detail"]["values"][1])

    def test_new_eod_sidecars_are_failure_isolated_and_na_does_not_pass_as_success(self):
        self._breadth()
        composite = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hypothesis = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            shadow_runner=mock.Mock(return_value={"status": "no_action"}),
            osc_exit_eod_runner=mock.Mock(side_effect=RuntimeError("offline S0 failure")),
            osc_regime_eod_runner=mock.Mock(return_value={"status": "premarket_missing"}))
        self.assertEqual(report["status"], "succeeded")
        self.assertNotIn("error", report)
        hypothesis.assert_called_once()
        steps = {step["name"]: step for step in report["steps"]}
        self.assertEqual(steps["osc_exit_eod_audit"]["status"], "failed")
        self.assertEqual(steps["osc_decision_regime_eod"]["status"], "premarket_missing")

    def test_osc_exit_eod_defaults_to_isolated_sidecar(self):
        with mock.patch("core.osc_exit_shadow.eod_audit",
                        return_value={"completed": True}) as eod:
            result = Chain._osc_exit_eod(self.day, self.root)
        self.assertTrue(result["completed"])
        expected = self.root / "t_io" / "validation" / "osc_exit_high" / "eod_audit"
        eod.assert_called_once_with(self.day, root=str(self.root), out_dir=str(expected))
        self.assertNotEqual(Path(eod.call_args.kwargs["out_dir"]),
                            expected.parent / "shadow")

    def test_shadow_no_action_keeps_original_chain_success(self):
        self._breadth()
        composite = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hypothesis = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        shadow = mock.Mock(return_value={"status": "no_action",
                                         "reason": "source_sent_ma_na"})
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, shadow_runner=shadow,
            hypothesis_runner=hypothesis)
        self.assertEqual(report["status"], "succeeded")
        step = next(s for s in report["steps"] if s["name"] == "h6_shadow_plan")
        self.assertEqual(step["status"], "no_action")
        hypothesis.assert_called_once()

    def test_fundamental_shadow_failure_isolated_and_sequence_declared(self):
        self._breadth()
        composite = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hypothesis = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            osc_fundamental_shadow_runner=mock.Mock(side_effect=RuntimeError("fund shadow boom")))
        self.assertEqual(report["status"], "succeeded")
        self.assertNotIn("error", report)
        self.assertIn("osc_fundamental_shadow", report["sequence"])
        step = next(s for s in report["steps"] if s["name"] == "osc_fundamental_shadow")
        self.assertEqual(step["status"], "failed")
        hypothesis.assert_called_once()

    def test_sentiment_entry_shadow_failure_isolated_and_sequence_declared(self):
        self._breadth()
        composite = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hypothesis = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        runner = mock.Mock(side_effect=RuntimeError("sentiment shadow boom"))
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            osc_sentiment_entry_shadow_runner=runner)
        self.assertEqual(report["status"], "succeeded")
        self.assertNotIn("error", report)
        self.assertIn("osc_sentiment_entry_shadow", report["sequence"])
        self.assertLess(report["sequence"].index("osc_fundamental_shadow"),
                        report["sequence"].index("osc_sentiment_entry_shadow"))
        step = next(s for s in report["steps"] if s["name"] == "osc_sentiment_entry_shadow")
        self.assertEqual(step["status"], "failed")
        runner.assert_called_once_with(self.day, self.root)
        hypothesis.assert_called_once()

    def test_cash_buffer_shadow_failure_isolated_and_sequence_declared(self):
        self._breadth()
        composite = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hypothesis = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        runner = mock.Mock(side_effect=RuntimeError("cash buffer shadow boom"))
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            osc_cash_buffer_shadow_runner=runner)
        self.assertEqual(report["status"], "succeeded")
        self.assertNotIn("error", report)
        self.assertIn("osc_cash_buffer_shadow", report["sequence"])
        self.assertLess(report["sequence"].index("osc_sentiment_entry_shadow"),
                        report["sequence"].index("osc_cash_buffer_shadow"))
        step = next(s for s in report["steps"] if s["name"] == "osc_cash_buffer_shadow")
        self.assertEqual(step["status"], "failed")
        runner.assert_called_once_with(self.day, self.root)
        hypothesis.assert_called_once()

    def test_sector_rotation_tp20_shadow_failure_isolated_and_sequence_declared(self):
        self._breadth()
        composite = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hypothesis = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        runner = mock.Mock(side_effect=RuntimeError("tp20 shadow boom"))
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            sector_rotation_tp20_shadow_runner=runner)
        self.assertEqual(report["status"], "succeeded")
        self.assertNotIn("error", report)
        self.assertIn("sector_rotation_tp20_shadow", report["sequence"])
        self.assertLess(report["sequence"].index("osc_decision_regime_eod"),
                        report["sequence"].index("sector_rotation_tp20_shadow"))
        step = next(s for s in report["steps"] if s["name"] == "sector_rotation_tp20_shadow")
        self.assertEqual(step["status"], "failed")
        runner.assert_called_once_with(self.day, self.root)
        hypothesis.assert_called_once()

    def test_sector_rotation_strong_weak40_shadow_failure_isolated_and_sequence_declared(self):
        self._breadth()
        composite = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hypothesis = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        runner = mock.Mock(side_effect=RuntimeError("strong weak40 shadow boom"))
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            sector_rotation_strong_weak40_shadow_runner=runner)
        self.assertEqual(report["status"], "succeeded")
        self.assertNotIn("error", report)
        self.assertIn("sector_rotation_strong_weak40_shadow", report["sequence"])
        self.assertLess(report["sequence"].index("sector_rotation_tp20_shadow"),
                        report["sequence"].index("sector_rotation_strong_weak40_shadow"))
        step = next(s for s in report["steps"] if s["name"] == "sector_rotation_strong_weak40_shadow")
        self.assertEqual(step["status"], "failed")
        runner.assert_called_once_with(self.day, self.root)
        hypothesis.assert_called_once()

    def test_shadow_failure_isolated_and_never_changes_research_status(self):
        self._breadth()
        calls = []
        composite = mock.Mock(return_value={"status": "ready", "target_status": "ready"})

        def failed_shadow(day, root):
            calls.append("shadow")
            raise RuntimeError("shadow write exploded")

        hypothesis = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, shadow_runner=failed_shadow,
            hypothesis_runner=hypothesis)
        self.assertEqual(calls, ["shadow"])
        hypothesis.assert_called_once()
        self.assertEqual(report["status"], "succeeded")
        step = next(s for s in report["steps"] if s["name"] == "h6_shadow_plan")
        self.assertEqual(step["status"], "failed")
        self.assertNotIn("error", report)

    def test_composite_failure_blocks_only_dependents_and_preserves_independent_audit(self):
        self._breadth()
        composite = mock.Mock(side_effect=RuntimeError("composite failed"))
        shadow = mock.Mock()
        hypothesis = mock.Mock()
        exit_eod = mock.Mock()
        regime_eod = mock.Mock(return_value={"status": "no_action"})
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, shadow_runner=shadow,
            hypothesis_runner=hypothesis, osc_exit_eod_runner=exit_eod,
            osc_regime_eod_runner=regime_eod)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["error"], "composite_failed")
        shadow.assert_not_called()
        hypothesis.assert_not_called()
        exit_eod.assert_not_called()
        # regime 只依赖 EOD/breadth，不被无关的 composite 故障抹去审计。
        regime_eod.assert_called_once()
        steps = {step["name"]: step for step in report["steps"]}
        self.assertEqual(steps["hypothesis"]["status"], "not_run")
        self.assertEqual(steps["hypothesis"]["blocked_by"], ["composite"])
        self.assertEqual(steps["osc_decision_regime_eod"]["status"], "no_action")
        self.assertFalse((self.root / "t_io" / "validation" /
                          "h6_postpeak_shadow" / "plans").exists())

    def test_stale_breadth_blocks_all_later_runners(self):
        self._breadth(includes=False)
        composite = mock.Mock()
        hypothesis = mock.Mock()
        shadow = mock.Mock()
        exit_eod = mock.Mock()
        regime_eod = mock.Mock()
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            shadow_runner=shadow, osc_exit_eod_runner=exit_eod,
            osc_regime_eod_runner=regime_eod)
        self.assertEqual(report["status"], "blocked_stale")
        self.assertEqual(report["error"], "breadth_not_fresh")
        composite.assert_not_called()
        shadow.assert_not_called()
        hypothesis.assert_not_called()
        exit_eod.assert_not_called()
        regime_eod.assert_not_called()
        steps = {step["name"]: step for step in report["steps"]}
        self.assertEqual(steps["composite"]["status"], "not_run")
        self.assertEqual(steps["composite"]["blocked_by"], ["breadth"])
        self.assertEqual(steps["sector_ingest"]["status"], "not_run")
        self.assertEqual(steps["sector_ingest"]["blocked_by"], ["hypothesis"])

    def test_target_na_is_partial_and_never_backfilled(self):
        self._breadth()
        composite = mock.Mock(return_value={
            "status": "partial_na", "target_status": "na", "target": None})
        hypothesis = mock.Mock(return_value={
            "status": "ready", "target_status": "ready"})
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis)
        composite.assert_called_once()
        hypothesis.assert_called_once()
        self.assertEqual(report["status"], "partial_na")
        self.assertEqual(report["data_status"], "partial_na")

    def test_failed_callback_blocks_even_if_an_old_cache_looks_fresh(self):
        self._breadth()
        composite = mock.Mock()
        report = Chain.run_after_breadth(
            self.day, {"status": "failed", "error": "cache_write_failed"}, self.root,
            composite_runner=composite, hypothesis_runner=mock.Mock())
        self.assertEqual(report["status"], "blocked_stale")
        composite.assert_not_called()


class TestEodInputFingerprintCache(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.day = "2026-12-04"
        self.fp = self.root / "t_io" / "cache" / "daily_kline" / "600000.json"
        self.fp.parent.mkdir(parents=True, exist_ok=True)
        self.fp.write_text('{"v":1}', encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_unchanged_bulk_file_reuses_hash(self):
        from core.data_kernel.contracts import sha256_file
        first = Chain.eod_input_fingerprint(self.day, self.root)
        with mock.patch("core.data_kernel.contracts.sha256_file", wraps=sha256_file) as hashed:
            second = Chain.eod_input_fingerprint(self.day, self.root)
        hashed.assert_not_called()
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(second["hash_index"]["hits"], 1)
        bulk = next(row for row in second["files"] if row["path"].endswith("600000.json"))
        self.assertIsNotNone(bulk["size_bytes"])

    def test_bulk_content_or_mtime_change_rehashes_and_changes_version(self):
        from core.data_kernel.contracts import sha256_file
        first = Chain.eod_input_fingerprint(self.day, self.root)
        stat = self.fp.stat()
        self.fp.write_text('{"v":2}', encoding="utf-8")  # 同 size，不能仅按文件长度复用。
        os.utime(self.fp, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000))
        with mock.patch("core.data_kernel.contracts.sha256_file", wraps=sha256_file) as hashed:
            second = Chain.eod_input_fingerprint(self.day, self.root)
        hashed.assert_called_once_with(self.fp)
        self.assertNotEqual(first["sha256"], second["sha256"])
        self.assertEqual(second["hash_index"]["rehashed"], 1)

    def test_corrupt_index_recomputes_but_does_not_change_content_version(self):
        first = Chain.eod_input_fingerprint(self.day, self.root)
        index_fp = self.root / "t_io" / "data_control" / "fingerprint_cache" / "eod_inputs.json"
        index_fp.write_text("not json", encoding="utf-8")
        second = Chain.eod_input_fingerprint(self.day, self.root)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(second["hash_index"]["status"], "rebuilt")
        self.assertEqual(second["hash_index"]["rehashed"], 1)

    def test_file_mutating_during_hash_fails_closed_and_is_not_cached(self):
        from core.data_kernel import contracts
        real_hash = contracts.sha256_file

        def changing_hash(fp):
            digest = real_hash(fp)
            self.fp.write_text('{"v":3}', encoding="utf-8")
            return digest

        with mock.patch("core.data_kernel.contracts.sha256_file", side_effect=changing_hash):
            with self.assertRaisesRegex(RuntimeError, "changed_during_hash"):
                Chain.eod_input_fingerprint(self.day, self.root)
        from core.data_kernel.fingerprint_cache import FileHashIndex
        self.assertEqual(FileHashIndex(self.root)._entries, {})


class TestAttemptsWaitingAndIdempotency(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.day = "2026-12-04"
        fp = self.root / "t_io" / "cache" / "breadth_daily.json"
        fp.parent.mkdir(parents=True, exist_ok=True)
        self.breadth_fp = fp

    def tearDown(self):
        self._tmp.cleanup()

    def _breadth(self, ready=True):
        payload = {
            "schema": 1, "as_of": self.day, "includes_as_of": ready,
            "built_at": "2026-12-04 16:53:59",
            "series": {self.day: [1200, 1200, 100, 2500]},
        }
        self.breadth_fp.write_text(json.dumps(payload), encoding="utf-8")

    def test_blocked_attempt_preserved_after_later_success(self):
        self._breadth(ready=False)
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        r1 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp)
        self.assertEqual(r1["status"], "blocked_stale")
        self.assertEqual(r1["data_status"], "blocked_stale")
        self.assertEqual(r1["breadth"]["includes_as_of"], False)
        comp.assert_not_called()
        self._breadth(ready=True)
        r2 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp,
                                     trigger="auto_breadth_callback")
        self.assertEqual(r2["status"], "succeeded")
        self.assertNotEqual(r1["run_id"], r2["run_id"])
        self.assertEqual(r2["trigger"], "auto_breadth_callback")
        attempts = sorted((self.root / Chain.OUT_REL / "attempts" / self.day).glob("*.json"))
        self.assertEqual(len(attempts), 2)
        statuses = sorted(json.loads(p.read_text(encoding="utf-8"))["status"] for p in attempts)
        self.assertEqual(statuses, ["blocked_stale", "succeeded"])
        self.assertEqual(comp.call_count, 1)
        self.assertEqual(hyp.call_count, 1)

    def test_duplicate_success_callback_does_not_rerun(self):
        self._breadth()
        calls = []
        def comp(day, root):
            calls.append("comp")
            return {"status": "ready", "target_status": "ready", "as_of": day}
        def hyp(day, root):
            calls.append("hyp")
            return {"status": "ready", "target_status": "ready", "as_of": day}
        r1 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp)
        chain_fp = self.root / Chain.OUT_REL / f"chain_{self.day}.json"
        before = chain_fp.read_text(encoding="utf-8")
        # 同一市场内容只改变构建/回调时间，并改变 trigger，仍属于同一输入版本。
        payload = json.loads(self.breadth_fp.read_text(encoding="utf-8"))
        payload["built_at"] = "2026-12-04 17:20:00"
        self.breadth_fp.write_text(json.dumps(payload), encoding="utf-8")
        r2 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp,
                                     trigger="auto_breadth_callback")
        self.assertTrue(r2.get("reused_existing_success"))
        self.assertEqual(r2["run_id"], r1["run_id"])
        self.assertEqual(calls, ["comp", "hyp"])
        self.assertEqual(chain_fp.read_text(encoding="utf-8"), before)
        attempts = sorted((self.root / Chain.OUT_REL / "attempts" / self.day).glob("*.json"))
        self.assertEqual(len(attempts), 2)
        statuses = sorted(json.loads(p.read_text(encoding="utf-8"))["status"] for p in attempts)
        self.assertEqual(statuses, ["duplicate_skipped", "succeeded"])

    def test_breadth_content_change_publishes_new_revision_and_preserves_old(self):
        from core.data_kernel.contracts import DataRequirement
        from core.data_kernel.store import SnapshotStore
        self._breadth()
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        r1 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp)
        store = SnapshotStore(self.root)
        current1 = store.load_current("eod.research", self.day)
        self.assertEqual(current1.revision, r1["data_revision"])

        payload = json.loads(self.breadth_fp.read_text(encoding="utf-8"))
        payload["series"][self.day][0] += 1
        self.breadth_fp.write_text(json.dumps(payload), encoding="utf-8")
        r2 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp,
                                     trigger="auto_breadth_callback")
        self.assertFalse(r2.get("reused_existing_success", False))
        self.assertNotEqual(r1["input_fingerprint"]["sha256"],
                            r2["input_fingerprint"]["sha256"])
        self.assertNotEqual(r1["data_revision"], r2["data_revision"])
        self.assertEqual(comp.call_count, 2)
        self.assertEqual(hyp.call_count, 2)
        current2 = store.load_current("eod.research", self.day)
        self.assertEqual(current2.revision, r2["data_revision"])
        old_manifest = (store.control / "manifests" / "eod.research" / self.day /
                        current1.revision / "manifest.json")
        self.assertTrue(old_manifest.is_file())
        old_report = Path(self.root / r1["input_snapshot_path"]).parent / "report.json"
        self.assertEqual(json.loads(old_report.read_text(encoding="utf-8"))["run_id"],
                         r1["run_id"])
        self.assertTrue(store.resolve(DataRequirement("eod.research", self.day)).allowed)

    def test_late_decision_changes_input_version_and_reruns(self):
        self._breadth()
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        r1 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp)
        decision = self.root / "t_io" / "state" / "weak_strong_book" / f"decision_{self.day}.json"
        decision.parent.mkdir(parents=True, exist_ok=True)
        decision.write_text(json.dumps({"date": self.day, "stocks": []}), encoding="utf-8")
        r2 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp)
        self.assertFalse(r2.get("reused_existing_success", False))
        self.assertEqual(comp.call_count, 2)
        self.assertNotEqual(r1["data_revision"], r2["data_revision"])
        inputs1 = json.loads((self.root / r1["input_snapshot_path"])
                             .read_text(encoding="utf-8"))["input"]["files"]
        inputs2 = json.loads((self.root / r2["input_snapshot_path"])
                             .read_text(encoding="utf-8"))["input"]["files"]
        rel = f"t_io/state/weak_strong_book/decision_{self.day}.json"
        self.assertFalse(next(x for x in inputs1 if x["path"] == rel)["present"])
        self.assertTrue(next(x for x in inputs2 if x["path"] == rel)["present"])

    def test_crash_before_current_switch_keeps_old_complete_version(self):
        self._breadth()
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        r1 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp)
        from core.data_kernel.store import SnapshotStore
        store = SnapshotStore(self.root)
        current1 = store.load_current("eod.research", self.day)
        payload = json.loads(self.breadth_fp.read_text(encoding="utf-8"))
        payload["series"][self.day][1] += 1
        self.breadth_fp.write_text(json.dumps(payload), encoding="utf-8")
        with mock.patch("core.data_kernel.store.SnapshotStore.publish",
                        side_effect=RuntimeError("simulated_crash_before_pointer")):
            with self.assertRaisesRegex(RuntimeError, "simulated_crash_before_pointer"):
                Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                        composite_runner=comp, hypothesis_runner=hyp)
        current_after = store.load_current("eod.research", self.day)
        self.assertEqual(current_after.sha256(), current1.sha256())
        legacy = json.loads((self.root / Chain.OUT_REL / f"chain_{self.day}.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(legacy["run_id"], r1["run_id"])
        attempts = [json.loads(fp.read_text(encoding="utf-8")) for fp in
                    (self.root / Chain.OUT_REL / "attempts" / self.day).glob("*.json")]
        unpublished = [x for x in attempts if x.get("publication_status") == "computed_unpublished"]
        self.assertEqual(len(unpublished), 1)
        self.assertNotEqual(unpublished[0]["run_id"], r1["run_id"])

    def test_crash_after_current_switch_does_not_reuse_stale_legacy_report(self):
        from core.data_kernel.store import SnapshotStore
        self._breadth()
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        r1 = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                     composite_runner=comp, hypothesis_runner=hyp)
        # 相同输入强制重跑：只有 revision 一致性检查能识别 current 已切换。
        with mock.patch("core.eod_research_chain._persist_report",
                        side_effect=OSError("simulated_crash_after_current_switch")):
            with self.assertRaisesRegex(OSError, "simulated_crash_after_current_switch"):
                Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                        composite_runner=comp, hypothesis_runner=hyp,
                                        force=True)
        legacy_fp = self.root / Chain.OUT_REL / f"chain_{self.day}.json"
        legacy = json.loads(legacy_fp.read_text(encoding="utf-8"))
        self.assertEqual(legacy["run_id"], r1["run_id"])
        self.assertNotEqual(SnapshotStore(self.root).load_current(
            "eod.research", self.day).revision, r1["data_revision"])

        # 输入指纹相同，但报告和 data_revision 仍是旧的；不得复用旧 run_id。
        self.assertEqual(legacy["input_fingerprint"]["sha256"],
                         Chain.eod_input_fingerprint(self.day, self.root)["sha256"])
        recovered = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                            composite_runner=comp, hypothesis_runner=hyp)
        self.assertFalse(recovered.get("reused_existing_success", False))
        self.assertNotEqual(recovered["run_id"], r1["run_id"])
        self.assertEqual(comp.call_count, 3)
        self.assertEqual(hyp.call_count, 3)

    def test_corrupt_legacy_json_type_is_recomputed_not_attribute_error(self):
        self._breadth()
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        out = self.root / Chain.OUT_REL
        out.mkdir(parents=True, exist_ok=True)
        (out / f"chain_{self.day}.json").write_text("[]", encoding="utf-8")
        report = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                         composite_runner=comp, hypothesis_runner=hyp)
        self.assertEqual(report["status"], "succeeded")
        comp.assert_called_once()

    def test_input_mutation_during_run_is_failed_not_published_as_ready(self):
        from core.data_kernel.contracts import DataRequirement
        from core.data_kernel.store import SnapshotStore
        self._breadth()
        hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})

        def mutating_composite(day, root):
            payload = json.loads(self.breadth_fp.read_text(encoding="utf-8"))
            payload["series"][day][2] += 1
            self.breadth_fp.write_text(json.dumps(payload), encoding="utf-8")
            return {"status": "ready", "target_status": "ready"}

        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=mutating_composite, hypothesis_runner=hyp)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["requested_status"], "succeeded")
        self.assertEqual(report["error"], "inputs_changed_during_run")
        self.assertFalse(report["inputs_stable"])
        decision = SnapshotStore(self.root).resolve(DataRequirement("eod.research", self.day))
        self.assertFalse(decision.allowed)
        self.assertIn("declared_check_failed:inputs_stable", decision.reasons)

        # 初始快照必须保持不变，最终快照单独记录真实变化，失败版本不可被后续成功覆盖。
        version_dir = Chain._version_dir(self.root, self.day, report["run_id"])
        initial = json.loads((version_dir / "inputs.json").read_text(encoding="utf-8"))
        final = json.loads((version_dir / "inputs_final.json").read_text(encoding="utf-8"))
        diff = json.loads((version_dir / "input_diff.json").read_text(encoding="utf-8"))
        self.assertNotEqual(initial["input"]["sha256"], final["input"]["sha256"])
        self.assertEqual(initial["input"]["file_count"], final["input"]["file_count"])
        self.assertEqual([row["path"] for row in diff["hash_changed"]],
                         ["t_io/cache/breadth_daily.json"])
        self.assertGreater(diff["unchanged_count"], 0)
        self.assertIsNone(diff["error"])
        failed_initial_bytes = (version_dir / "inputs.json").read_bytes()
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        recovered = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=comp, hypothesis_runner=hyp)
        self.assertEqual(recovered["status"], "succeeded")
        self.assertEqual((version_dir / "inputs.json").read_bytes(), failed_initial_bytes)
        attempts = list((self.root / Chain.OUT_REL / "attempts" / self.day).glob("*.json"))
        self.assertEqual(len(attempts), 2)

    def test_input_diff_records_added_removed_and_unchanged(self):
        initial = {"code_version": "v1", "files": [
            {"path": "changed.json", "present": True, "sha256": "old"},
            {"path": "removed.json", "present": True, "sha256": "removed"},
            {"path": "same.json", "present": True, "sha256": "same"},
            {"path": "still_missing.json", "present": False, "sha256": None}]}
        final = {"code_version": "v2", "files": [
            {"path": "changed.json", "present": True, "sha256": "new"},
            {"path": "removed.json", "present": False, "sha256": None},
            {"path": "same.json", "present": True, "sha256": "same"},
            {"path": "still_missing.json", "present": False, "sha256": None},
            {"path": "added.json", "present": True, "sha256": "added"}]}
        diff = Chain._input_snapshot_diff(initial, final)
        self.assertEqual([r["path"] for r in diff["added"]], ["added.json"])
        self.assertEqual([r["path"] for r in diff["removed"]], ["removed.json"])
        self.assertEqual(diff["hash_changed"], [{"path": "changed.json",
                                                "before_sha256": "old", "after_sha256": "new"}])
        self.assertEqual(diff["unchanged_count"], 2)
        self.assertEqual(diff["change_count"], 3)
        self.assertTrue(diff["code_version_changed"])

    def test_final_fingerprint_failure_is_not_backfilled_from_initial(self):
        from core.data_kernel.store import SnapshotStore
        self._breadth()
        initial = Chain.eod_input_fingerprint(self.day, self.root)
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        with mock.patch.object(Chain, "eod_input_fingerprint",
                               side_effect=[initial, OSError("final_hash_failed")]):
            report = Chain.run_after_breadth(
                self.day, {"status": "ready"}, self.root,
                composite_runner=comp, hypothesis_runner=hyp)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["error"], "final_input_fingerprint_unavailable")
        self.assertFalse(report["inputs_stable"])
        self.assertIsNone(report["final_input_fingerprint"]["sha256"])
        version_dir = Chain._version_dir(self.root, self.day, report["run_id"])
        initial_record = json.loads((version_dir / "inputs.json").read_text(encoding="utf-8"))
        final_record = json.loads((version_dir / "inputs_final.json").read_text(encoding="utf-8"))
        diff = json.loads((version_dir / "input_diff.json").read_text(encoding="utf-8"))
        self.assertEqual(initial_record["input"]["sha256"], initial["sha256"])
        self.assertIsNone(final_record["input"])
        self.assertEqual(final_record["status"], "unavailable")
        self.assertIn("final_hash_failed", final_record["error"])
        self.assertEqual(diff["status"], "unavailable")
        self.assertIsNone(diff["change_count"])
        manifest = SnapshotStore(self.root).load_current("eod.research", self.day)
        self.assertEqual(len(manifest.artifacts), 4)
        self.assertFalse(manifest.checks["inputs_stable"])

    def test_active_old_lock_is_not_preempted(self):
        self._breadth()
        fp = Chain._chain_lock_path(self.root, self.day)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps({"pid": os.getpid(), "run_id": "active-old",
                                  "created_at": 1, "heartbeat": 1}), encoding="utf-8")
        os.utime(fp, (time.time() - 3600, time.time() - 3600))
        r = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                    composite_runner=mock.Mock(), hypothesis_runner=mock.Mock())
        self.assertEqual(r["status"], "busy_concurrent_skipped")
        self.assertIn('"run_id": "active-old"', fp.read_text(encoding="utf-8").replace(" ", " "))

    def test_dead_lock_is_recovered_and_release_checks_token(self):
        self._breadth()
        fp = Chain._chain_lock_path(self.root, self.day)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps({"pid": 999999, "run_id": "dead",
                                  "created_at": 1, "heartbeat": 1}), encoding="utf-8")
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        with mock.patch.object(Chain, "_pid_alive", side_effect=lambda pid: int(pid) == os.getpid()):
            r = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                        composite_runner=comp, hypothesis_runner=hyp)
        self.assertEqual(r["status"], "succeeded")
        self.assertFalse(fp.exists())
        # 持锁 token 不匹配时不得误删新持锁方的锁
        fp.write_text(json.dumps({"pid": os.getpid(), "run_id": "new-owner",
                                  "heartbeat": time.time()}), encoding="utf-8")
        Chain._release_chain_lock({"path": str(fp), "pid": os.getpid(), "run_id": "old-owner"})
        self.assertTrue(fp.exists())
        Chain._release_chain_lock({"path": str(fp), "pid": os.getpid(), "run_id": "new-owner"})
        self.assertFalse(fp.exists())

    def test_double_reclaimer_only_one_acquires(self):
        fp = Chain._chain_lock_path(self.root, self.day)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps({"pid": 999999, "run_id": "dead",
                                  "created_at": 1, "heartbeat": 1}), encoding="utf-8")
        barrier = threading.Barrier(2)
        results = []

        def worker(rid):
            barrier.wait()
            tok = Chain._acquire_chain_lock(self.root, self.day, rid)
            results.append(tok)
            if tok:
                time.sleep(0.3)
                Chain._release_chain_lock(tok)

        # 始终视为死进程：只有 OS 级排他锁能保证双回收方仅一方成功
        with mock.patch.object(Chain, "_pid_alive", return_value=False):
            ths = [threading.Thread(target=worker, args=(f"r{i}",)) for i in range(2)]
            for t in ths:
                t.start()
            for t in ths:
                t.join(timeout=5)
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(1 for x in results if x is not None), 1)

    def test_heartbeat_updates_lock_payload(self):
        fp = self._root_tmp() / "locks" / "x.lock"
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps({"pid": os.getpid(), "run_id": "hb",
                                  "heartbeat": 1.0}), encoding="utf-8")
        stop, th = Chain._start_chain_heartbeat(
            {"path": str(fp), "pid": os.getpid(), "run_id": "hb"}, interval=0.25)
        time.sleep(0.55)
        stop.set()
        th.join(timeout=1.0)
        info = json.loads(fp.read_text(encoding="utf-8"))
        self.assertGreater(info["heartbeat"], 1.0)

    def _root_tmp(self):
        return Path(self._tmp.name)

    def test_concurrent_lock_blocks_overwrite(self):
        self._breadth()
        lock = Chain._chain_lock_path(self.root, self.day)
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("other", encoding="utf-8")
        comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        r = Chain.run_after_breadth(self.day, {"status": "ready"}, self.root,
                                    composite_runner=comp, hypothesis_runner=mock.Mock())
        self.assertEqual(r["status"], "busy_concurrent_skipped")
        comp.assert_not_called()
        self.assertFalse((self.root / Chain.OUT_REL / f"chain_{self.day}.json").exists())

    def test_waiting_state_markers_and_cli_does_not_drive_chain(self):
        from core import eod_tasks as Tasks
        import io
        from contextlib import redirect_stdout
        # 修复运行中（跨进程标记）→ CLI 只输出 pending，不创建最终 chain/attempt
        rp = self.root / "t_io" / "logs" / f"repair_today_bar_{self.day.replace('-', '')}.running.json"
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps({"date": self.day, "pid": 1}), encoding="utf-8")
        w = Chain.waiting_state(self.day, self.root)
        self.assertEqual(w["reason"], "today_bar_repair_running_cross_process")
        old_root = Chain.ROOT
        buf = io.StringIO()
        try:
            Chain.ROOT = self.root
            with mock.patch.object(Tasks, "_today_bar_repair_state", {"date": "", "status": "idle"}), \
                    redirect_stdout(buf):
                rc = Chain.main(["--date", self.day])
        finally:
            Chain.ROOT = old_root
        self.assertEqual(rc, 0)
        self.assertIn('"status": "pending"', buf.getvalue())
        self.assertFalse((self.root / Chain.OUT_REL / f"chain_{self.day}.json").exists())
        rp.unlink()
        # breadth 运行标记同样触发 waiting
        bm = Path(str(self.breadth_fp) + ".running")
        bm.write_text("{}", encoding="utf-8")
        w2 = Chain.waiting_state(self.day, self.root)
        self.assertEqual(w2["reason"], "breadth_eod_running_cross_process")
        bm.unlink()
        self.assertIsNone(Chain.waiting_state(self.day, self.root))


class TestRepairBreadthCallback(unittest.TestCase):
    def test_repair_hook_runs_research_only_from_breadth_completion_callback(self):
        day = "2026-12-04"
        with mock.patch.dict(Tasks._today_bar_repair_state, clear=True), \
                mock.patch("core.breadth_daily.refresh_eod", return_value=False) as refresh:
            queued = Tasks._refresh_breadth_after_repair(day)
            self.assertEqual(queued["status"], "queued_after_running")
            self.assertEqual(queued["research_chain"], "callback_registered")
            self.assertNotIn("research_eod", Tasks._today_bar_repair_state)
            callback = refresh.call_args.kwargs["on_complete"]
            with mock.patch("core.eod_research_chain.run_after_breadth", return_value={
                    "status": "succeeded", "data_status": "ready",
                    "finished_at": "2026-12-04T16:55:00"}) as run:
                callback({"status": "ready", "includes_as_of": True})
            run.assert_called_once_with(day, breadth_result={
                "status": "ready", "includes_as_of": True},
                trigger="auto_breadth_callback")
            self.assertEqual(Tasks._today_bar_repair_state["research_eod"]["status"],
                             "succeeded")


if __name__ == "__main__":
    unittest.main(verbosity=2)
