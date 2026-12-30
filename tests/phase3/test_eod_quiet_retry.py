# -*- coding: utf-8 -*-
"""任务书 D（2026-12-30）：EOD 输入运行中变化失败 → 写入静默后自然重试；失败 run 保留。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import eod_research_chain as Chain  # noqa: E402
from core import sector_rotation_tp20_shadow as TP20  # noqa: E402


def _snap(sha):
    return {"sha256": sha, "code_version": "code-v1", "file_count": 1,
            "files": [{"path": "t_io/cache/daily_kline/000001.json", "present": True,
                       "sha256": sha, "normalization": None}],
            "hash_index": {"status": "unavailable"}}


class TestEodQuietRetry(unittest.TestCase):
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
        self.comp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        self.hyp = mock.Mock(return_value={"status": "ready", "target_status": "ready"})
        self.tp20 = mock.Mock(return_value={"status": "ok", "as_of": self.day})
        self.sw40 = mock.Mock(return_value={"status": "no_action"})
        self.t = [0.0]

    def tearDown(self):
        self.tmp.cleanup()

    def _kw(self):
        return dict(breadth_result={"status": "ready"}, root=self.root,
                    composite_runner=self.comp, hypothesis_runner=self.hyp,
                    sector_rotation_tp20_shadow_runner=self.tp20,
                    sector_rotation_strong_weak40_shadow_runner=self.sw40,
                    trigger="test_callback")

    def test_inputs_changed_failed_preserved_then_quiet_retry_succeeds_new_run_id(self):
        seq = [_snap("A"), _snap("B"), _snap("C"), _snap("C")]
        calls = {"i": 0}

        def fake_fp(day, root, extra_paths=()):
            i = calls["i"]
            calls["i"] += 1
            return seq[min(i, len(seq) - 1)]

        with mock.patch.object(Chain, "eod_input_fingerprint", side_effect=fake_fp):
            out = Chain.run_after_breadth_with_quiet_retry(
                self.day, quiet_sec=3.0, poll_sec=1.0, max_wait_sec=30.0, max_retries=2,
                now_fn=lambda: self.t[0],
                sleep_fn=lambda s: self.t.__setitem__(0, self.t[0] + s),
                fingerprint_fn=lambda day, root, extra_paths=(): _snap("C"),
                waiting_fn=lambda day, root: None, **self._kw())
        attempts = out.get("retry_audit", {}).get("attempts") or []
        run_ids = [a.get("run_id") for a in attempts if isinstance(a, dict) and a.get("run_id")]
        self.assertEqual(len(run_ids), 2, attempts)
        first_id, final_id = run_ids[0], run_ids[1]
        self.assertNotEqual(first_id, final_id, "重试必须产生新 run_id")
        self.assertIn(first_id, out["retry_audit"].get("previous_failed_run_ids", []))
        self.assertEqual(out.get("run_id"), final_id)
        self.assertEqual(out.get("status"), "succeeded")
        self.assertEqual(out.get("data_status"), "ready")
        self.assertTrue(out.get("inputs_stable"))
        self.assertEqual(self.comp.call_count, 2)
        # 失败旧 run 的版本目录/report/input_diff 原样保留
        vdir = self.root / Chain.OUT_REL / "versions" / self.day
        first_dir = vdir / first_id
        final_dir = vdir / final_id
        self.assertTrue((first_dir / "report.json").exists())
        self.assertTrue((first_dir / "input_diff.json").exists())
        self.assertTrue((final_dir / "report.json").exists())
        first_rep = json.loads((first_dir / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(first_rep.get("status"), "failed")
        self.assertEqual(first_rep.get("error"), "inputs_changed_during_run")
        self.assertFalse(first_rep.get("inputs_stable"))
        final_rep = json.loads((final_dir / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(final_rep.get("status"), "succeeded")
        self.assertTrue(final_rep.get("inputs_stable"))
        # 两次尝试均留存 attempts（新 run 可追踪）
        adir = self.root / Chain.OUT_REL / "attempts" / self.day
        self.assertTrue((adir / f"{first_id}.json").exists())
        self.assertTrue((adir / f"{final_id}.json").exists())

    def test_stable_input_succeeds_first_time_and_duplicate_is_idempotent(self):
        calls = {"n": 0}

        def fake_fp(day, root, extra_paths=()):
            calls["n"] += 1
            return _snap("STABLE")
        with mock.patch.object(Chain, "eod_input_fingerprint", side_effect=fake_fp):
            out = Chain.run_after_breadth_with_quiet_retry(
                self.day, quiet_sec=1, poll_sec=1, max_wait_sec=5, max_retries=2, **self._kw())
        self.assertEqual(out.get("status"), "succeeded")
        self.assertTrue(out.get("inputs_stable"))
        self.assertEqual(out.get("retry_audit", {}).get("retries"), 0)
        self.assertEqual(self.comp.call_count, 1)
        first_run = out.get("run_id")
        # 同输入再次触发：复用成功、不新增版本、不重复执行节点
        with mock.patch.object(Chain, "eod_input_fingerprint", side_effect=fake_fp):
            out2 = Chain.run_after_breadth_with_quiet_retry(
                self.day, quiet_sec=1, poll_sec=1, max_wait_sec=5, max_retries=2, **self._kw())
        self.assertEqual(out2.get("status"), "succeeded")
        self.assertTrue(out2.get("reused_existing_success"))
        self.assertEqual(out2.get("run_id"), first_run)
        self.assertEqual(self.comp.call_count, 1)
        adir = self.root / Chain.OUT_REL / "attempts" / self.day
        att = [json.loads(p.read_text(encoding="utf-8"))
               for p in sorted(adir.glob("*.json"))]
        self.assertTrue(any(a.get("status") == "duplicate_skipped" for a in att), att)

    def test_concurrent_lock_returns_busy_and_preserves_attempt(self):
        token = Chain._acquire_chain_lock(self.root, self.day, "lock-holder")
        self.assertIsNotNone(token)
        try:
            with mock.patch.object(Chain, "eod_input_fingerprint", return_value=_snap("S")):
                out = Chain.run_after_breadth(self.day, **self._kw())
        finally:
            Chain._release_chain_lock(token)
        self.assertEqual(out.get("status"), "busy_concurrent_skipped")
        self.assertEqual(out.get("data_status"), "busy")
        self.assertEqual(self.comp.call_count, 0)

    def test_wait_for_inputs_quiet_respects_waiting_state_and_changing_hash(self):
        seq = iter([None, None, {"reason": "today_bar_repair_running"}, None, None, None, None])
        hashes = iter(["h1", "h2", "h2", "h2", "h3", "h3", "h3"])
        def wait_fn(day, root):
            try:
                return next(seq)
            except StopIteration:
                return None
        def fp_fn(day, root, extra_paths=()):
            try:
                return _snap(next(hashes))
            except StopIteration:
                return _snap("h3")
        t = [0.0]
        res = Chain.wait_for_inputs_quiet(
            self.day, self.root, quiet_sec=2.0, poll_sec=1.0, max_wait_sec=30.0,
            now_fn=lambda: t[0], sleep_fn=lambda s: t.__setitem__(0, t[0] + s),
            fingerprint_fn=fp_fn, waiting_fn=wait_fn)
        self.assertTrue(res.get("quiet"), res)
        self.assertGreaterEqual(res.get("elapsed_sec", 0), 2.0)


class TestQuietWindowStateMachine(unittest.TestCase):
    """F3/F4 正式回归：running / 无效指纹后必须重新累计完整 quiet 窗口。"""

    def _run(self, waits, fps, quiet=3.0, poll=1.0, max_wait=20.0):
        t = [0.0]
        wi, fi = iter(waits), iter(fps)

        def wait_fn(day, root):
            try:
                return next(wi)
            except StopIteration:
                return None

        def fp_fn(day, root, extra_paths=()):
            try:
                v = next(fi)
            except StopIteration:
                v = "H"
            if isinstance(v, Exception):
                raise v
            if isinstance(v, dict):
                return v
            return _snap(v)

        return Chain.wait_for_inputs_quiet(
            "2026-12-30", Path("unused"), quiet_sec=quiet, poll_sec=poll,
            max_wait_sec=max_wait, now_fn=lambda: t[0],
            sleep_fn=lambda sec: t.__setitem__(0, t[0] + float(sec)),
            fingerprint_fn=fp_fn, waiting_fn=wait_fn)

    def test_running_then_same_hash_restarts_full_quiet_window(self):
        out = self._run([None, {"reason": "today_bar_repair_running"}, None, None, None],
                        ["H", "H", "H", "H", "H"], quiet=3.0, poll=1.0, max_wait=8.0)
        self.assertTrue(out.get("quiet"), out)
        self.assertEqual(out.get("elapsed_sec"), 7.0)

    def test_multiple_running_and_hash_change_after_resume(self):
        waits = [None, {"reason": "r1"}, None, None, {"reason": "r2"}, None, None, None, None]
        fps = ["H", "H", "H", "H", "H2", "H2", "H2", "H2", "H2"]
        out = self._run(waits, fps, quiet=3.0, poll=1.0, max_wait=30.0)
        self.assertTrue(out.get("quiet"), out)
        self.assertEqual(out.get("sha256"), "H2")

    def test_always_running_times_out_without_quiet(self):
        waits = [{"reason": "today_bar_repair_running"}] * 30
        out = self._run(waits, ["H"] * 30, quiet=3.0, poll=1.0, max_wait=8.0)
        self.assertFalse(out.get("quiet"))
        self.assertEqual(out.get("reason"), "max_wait_exceeded")
        self.assertGreaterEqual(out.get("elapsed_sec"), 8.0)
        self.assertIsNone(out.get("sha256"))

    def test_fingerprint_exception_after_timing_restarts_full_quiet(self):
        out = self._run([None] * 9, ["H", "H", OSError("changing"), "H", "H", "H", "H"],
                        quiet=3.0, poll=1.0, max_wait=20.0)
        self.assertTrue(out.get("quiet"), out)
        self.assertEqual(out.get("elapsed_sec"), 6.0)

    def test_missing_sha256_after_timing_restarts_full_quiet(self):
        out = self._run([None] * 9, ["H", "H", {"sha256": None}, "H", "H", "H", "H"],
                        quiet=3.0, poll=1.0, max_wait=20.0)
        self.assertTrue(out.get("quiet"), out)
        self.assertEqual(out.get("elapsed_sec"), 6.0)

    def test_continuous_fingerprint_errors_timeout(self):
        out = self._run([None] * 20, [OSError("boom")] * 20, quiet=3.0, poll=1.0, max_wait=5.0)
        self.assertFalse(out.get("quiet"), out)
        self.assertEqual(out.get("reason"), "max_wait_exceeded")
        self.assertIsNone(out.get("sha256"))


class TestTp20RecordIdempotent(unittest.TestCase):
    def test_tp20_record_not_duplicated_on_retry(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cal = root / TP20.CAL_REL
            cal.parent.mkdir(parents=True, exist_ok=True)
            days = ["2026-12-24", "2026-12-25", "2026-12-28"]
            cal.write_text(json.dumps({"rows": [{"date": d} for d in days]}), encoding="utf-8")
            led = root / TP20.STATE_REL / "slot_ledger.json"
            led.parent.mkdir(parents=True, exist_ok=True)
            led.write_text(json.dumps({"entries": []}), encoding="utf-8")
            day = "2026-12-28"
            first = TP20.record_day(day, root=root)
            self.assertEqual(first.get("status"), "ok")
            rec_fp = root / TP20.OUT_REL / "records" / f"{day}.json"
            self.assertTrue(rec_fp.exists())
            before = rec_fp.read_bytes()
            second = TP20.record_day(day, root=root)
            self.assertTrue(second.get("idempotent"), second)
            self.assertFalse(second.get("written"))
            self.assertEqual(rec_fp.read_bytes(), before, "重试不得改写/重复写入自然样本")
            recs = sorted((root / TP20.OUT_REL / "records").glob("*.json"))
            self.assertEqual([p.name for p in recs], [f"{day}.json"])


if __name__ == "__main__":
    unittest.main()
