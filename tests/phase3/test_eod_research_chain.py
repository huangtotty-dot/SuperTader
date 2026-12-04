# -*- coding: utf-8 -*-
"""EOD 研究链顺序、新鲜度与 NA 闭锁（全离线、临时目录）。"""
import json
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

        def hypothesis(day, root):
            calls.append("hypothesis")
            return {"status": "ready", "target_status": "ready", "as_of": day}

        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            shadow_runner=shadow)
        self.assertEqual(calls, ["composite", "h6_shadow_plan", "hypothesis"])
        self.assertEqual(report["status"], "succeeded")
        self.assertEqual(report["data_status"], "ready")
        self.assertEqual(report["steps"][-1]["name"], "sector_ingest")
        self.assertEqual(report["steps"][-1]["status"], "not_requested")
        latest = json.loads((self.root / Chain.OUT_REL / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["as_of"], self.day)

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

    def test_composite_failure_never_calls_shadow_or_hypothesis(self):
        self._breadth()
        composite = mock.Mock(side_effect=RuntimeError("composite failed"))
        shadow = mock.Mock()
        hypothesis = mock.Mock()
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, shadow_runner=shadow,
            hypothesis_runner=hypothesis)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["error"], "composite_failed")
        shadow.assert_not_called()
        hypothesis.assert_not_called()
        self.assertFalse((self.root / "t_io" / "validation" /
                          "h6_postpeak_shadow" / "plans").exists())

    def test_stale_breadth_blocks_all_later_runners(self):
        self._breadth(includes=False)
        composite = mock.Mock()
        hypothesis = mock.Mock()
        shadow = mock.Mock()
        report = Chain.run_after_breadth(
            self.day, {"status": "ready"}, self.root,
            composite_runner=composite, hypothesis_runner=hypothesis,
            shadow_runner=shadow)
        self.assertEqual(report["status"], "blocked_stale")
        self.assertEqual(report["error"], "breadth_not_fresh")
        composite.assert_not_called()
        shadow.assert_not_called()
        hypothesis.assert_not_called()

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
                "status": "ready", "includes_as_of": True})
            self.assertEqual(Tasks._today_bar_repair_state["research_eod"]["status"],
                             "succeeded")


if __name__ == "__main__":
    unittest.main(verbosity=2)
