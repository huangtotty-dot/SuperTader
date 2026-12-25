# -*- coding: utf-8 -*-
"""S1 日更完成状态与 IC 依赖闸（全离线，不写生产 panel/status）。"""
import json
import os
import threading
import time
from pathlib import Path
import sys
import tempfile
import unittest
import pandas as pd
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# S1 导入时会把 execution/auto/_gm 与 factor_mining 插到 sys.path 前端（生产脚本路径需求）；
# 测试进程内恢复原 sys.path，避免后续模块把 _gm/config、gm_bridge 误当顶层包（TEST_STATE_POLLUTION）。
_SYS_PATH_BEFORE_S1 = list(sys.path)
from scripts import s1_data_update as S1  # noqa: E402
sys.path[:] = _SYS_PATH_BEFORE_S1
from core import s1_daily_scheduler as Sch  # noqa: E402
from core.s1_daily_scheduler import ROOT  # noqa: E402


class TestStartupImport(unittest.TestCase):
    """2026-12-23 任务书 A：无 PYTHONPATH、非项目 cwd 的文件方式启动可导入 core。"""

    def test_runpy_from_non_project_cwd_without_pythonpath(self):
        import subprocess
        code = r"""
import os, runpy, sys
root, script = sys.argv[1], sys.argv[2]
os.environ.pop("PYTHONPATH", None)
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != os.path.abspath(root)]
ns = runpy.run_path(script)          # __name__ != "__main__" ⇒ 不得触发 main()
import core.os_file_lock as ol
assert hasattr(ol, "OSFileLock")
assert not any(m == "gm.api" or m.startswith("gm.") for m in sys.modules)
assert str(ns.get("ROOT")) and str(ns.get("ROOT")).lower() == os.path.abspath(root).lower()
print("IMPORT_OK")
"""
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run(
                [sys.executable, "-c", code, str(ROOT), str(ROOT / "scripts" / "s1_data_update.py")],
                cwd=td, env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("IMPORT_OK", r.stdout)

    def test_lock_failure_never_calls_probe(self):
        with mock.patch.object(S1, "_acquire_update_lock",
                               return_value={"ok": False, "reason": "update_lock_busy"}), \
             mock.patch.object(S1, "cmd_probe") as probe:
            with self.assertRaises(SystemExit):
                S1.cmd_all(SimpleNamespace(fetch_rounds=1))
        probe.assert_not_called()


class TestProgressCompletion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.incr = Path(self.tmp.name)
        self.patch = mock.patch.object(S1, "INCR", self.incr)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def _write(self, *records):
        S1.INCR.mkdir(parents=True, exist_ok=True)
        with S1._progress_path("shard_0000.parquet").open("w", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps(rec) + "\n")

    def test_fail_and_unverified_nodata_never_complete(self):
        self._write({"symbol": "SHSE.600000", "status": "fail"},
                    {"symbol": "SZSE.000001", "status": "nodata"},
                    {"symbol": "SHSE.600001", "status": "ok", "n_new": 0},
                    {"symbol": "SHSE.600002", "status": "no_data_expected"})
        self.assertEqual(S1._load_done("shard_0000.parquet"),
                         {"SHSE.600001", "SHSE.600002"})

    def test_latest_failure_revokes_earlier_success(self):
        self._write({"symbol": "SHSE.600000", "status": "ok"},
                    {"symbol": "SHSE.600000", "status": "fail", "err": "offline"})
        self.assertEqual(S1._load_done("shard_0000.parquet"), set())

    def test_later_success_can_repair_earlier_failure(self):
        self._write({"symbol": "SHSE.600000", "status": "fail"},
                    {"symbol": "SHSE.600000", "status": "ok", "n_new": 3})
        self.assertEqual(S1._load_done("shard_0000.parquet"), {"SHSE.600000"})


class TestAllStageGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._p = mock.patch.object(S1, "INCR", Path(self._tmp.name))
        self._p.start()

    def tearDown(self):
        self._p.stop()
        self._tmp.cleanup()

    def test_incomplete_fetch_blocks_all_downstream_stages(self):
        args = SimpleNamespace(fetch_rounds=2)
        completion = {"complete": False, "remaining": ["SHSE.600000"]}
        with mock.patch.object(S1, "cmd_probe"), \
                mock.patch.object(S1, "cmd_backup"), \
                mock.patch.object(S1, "cmd_universe"), \
                mock.patch.object(S1, "_block_ic_status"), \
                mock.patch.object(S1, "cmd_fetch", return_value=completion) as fetch, \
                mock.patch.object(S1, "_load_report", return_value={"fetch": {"completion": completion}}), \
                mock.patch.object(S1, "cmd_factors") as factors, \
                mock.patch.object(S1, "cmd_derived") as derived, \
                mock.patch.object(S1, "cmd_verify") as verify, \
                mock.patch.object(S1, "cmd_ic_refresh") as ic:
            with self.assertRaises(SystemExit):
                S1.cmd_all(args)
        self.assertEqual(fetch.call_count, 2)
        factors.assert_not_called()
        derived.assert_not_called()
        verify.assert_not_called()
        ic.assert_not_called()

    def test_double_reclaimer_update_lock_only_one_succeeds(self):
        (S1.INCR / "s1_update.lock").write_text(
            json.dumps({"pid": 999999, "owner": "dead"}), encoding="utf-8")
        barrier = threading.Barrier(2)
        outcomes = []

        def worker():
            barrier.wait()
            token = S1._acquire_update_lock("manual")
            outcomes.append(token)
            if token.get("ok"):
                time.sleep(0.3)
                S1._release_update_lock(token)

        with mock.patch.object(S1, "_pid_alive", return_value=False):
            ths = [threading.Thread(target=worker) for _ in range(2)]
            for t in ths:
                t.start()
            for t in ths:
                t.join(timeout=5)
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(sum(1 for x in outcomes if x.get("ok")), 1)

    def test_manual_all_refuses_when_auto_runner_lock_alive(self):
        (S1.INCR / "s1_daily_runner.lock").write_text(
            json.dumps({"pid": os.getpid(), "date": "2026-12-22"}), encoding="utf-8")
        with mock.patch.object(S1, "cmd_probe") as probe:
            with self.assertRaises(SystemExit):
                S1.cmd_all(SimpleNamespace(fetch_rounds=1))
        probe.assert_not_called()
        self.assertTrue((S1.INCR / "s1_daily_runner.lock").exists())
        (S1.INCR / "s1_daily_runner.lock").unlink()

    def test_complete_true_with_failed_symbols_still_blocks_downstream(self):
        args = SimpleNamespace(fetch_rounds=1)
        completion = {"complete": True, "remaining": [], "failed_symbols": ["SHSE.600000"],
                      "unverified_nodata_symbols": []}
        with mock.patch.object(S1, "cmd_probe"), \
                mock.patch.object(S1, "cmd_backup"), \
                mock.patch.object(S1, "cmd_universe"), \
                mock.patch.object(S1, "_block_ic_status"), \
                mock.patch.object(S1, "cmd_fetch", return_value=completion), \
                mock.patch.object(S1, "cmd_factors") as factors:
            with self.assertRaises(SystemExit):
                S1.cmd_all(args)
        factors.assert_not_called()

    def test_success_runs_ic_only_after_verify(self):
        args = SimpleNamespace(fetch_rounds=1)
        calls = []
        with mock.patch.object(S1, "cmd_probe", side_effect=lambda a: calls.append("probe")), \
                mock.patch.object(S1, "cmd_backup", side_effect=lambda a: calls.append("backup")), \
                mock.patch.object(S1, "cmd_universe", side_effect=lambda a: calls.append("universe")), \
                mock.patch.object(S1, "_block_ic_status", side_effect=lambda *a: calls.append("block")), \
                mock.patch.object(S1, "cmd_fetch", return_value={"complete": True, "remaining": []}), \
                mock.patch.object(S1, "cmd_factors", side_effect=lambda a: calls.append("factors")), \
                mock.patch.object(S1, "cmd_derived", side_effect=lambda a: calls.append("derived")), \
                mock.patch.object(S1, "cmd_verify", side_effect=lambda a: calls.append("verify")), \
                mock.patch.object(S1, "cmd_ic_refresh", side_effect=lambda a: calls.append("ic")):
            S1.cmd_all(args)
        self.assertEqual(calls, ["probe", "backup", "universe", "block",
                                 "factors", "derived", "verify", "ic"])

    def test_block_revokes_every_legacy_weight_and_current_alarm(self):
        with tempfile.TemporaryDirectory() as td:
            fm = Path(td)
            fp = fm / "results" / "ic_monitor" / "monitor_status.json"
            fp.parent.mkdir(parents=True)
            fp.write_text(json.dumps({
                "data_status": "ready", "panel_end": "2026-12-22",
                "factors": {"GAP": {"suggested_weight_mult": 0.5},
                            "REV10": {"suggested_weight_mult": 1.2}},
                "overall": {"any_alarm": True, "alarm_factors": ["GAP"],
                            "warn_factors": ["REV10"],
                            "production_weight_change_allowed": True},
            }), encoding="utf-8")
            with mock.patch.object(S1, "FM", fm):
                S1._block_ic_status("stale_panel", "目标日缺源数据", "2026-12-24")
            status = json.loads(fp.read_text(encoding="utf-8"))
            self.assertEqual(status["panel_end"], "2026-12-22", "不得伪造面板已推进")
            self.assertEqual(status["as_of"], "2026-12-24")
            self.assertEqual(status["data_status"], "stale_panel")
            self.assertTrue(all(v["suggested_weight_mult"] is None
                                for v in status["factors"].values()))
            self.assertFalse(status["overall"]["any_alarm"])
            self.assertEqual(status["overall"]["alarm_factors"], [])
            self.assertEqual(status["overall"]["warn_factors"], [])
            self.assertFalse(status["overall"]["production_weight_change_allowed"])

    def test_ic_failure_persists_blocked_status(self):
        with tempfile.TemporaryDirectory() as td:
            fm = Path(td)
            args = SimpleNamespace(ic_timeout=1)
            result = SimpleNamespace(returncode=1, stderr="SDK offline", stdout="")
            with mock.patch.object(S1, "FM", fm), \
                    mock.patch.object(S1, "REPORT", fm / "report.json"), \
                    mock.patch.object(S1, "_load_report", return_value={"factors": {"max_date": "2026-11-27"}}), \
                    mock.patch.object(S1, "_save_report"), \
                    mock.patch.object(S1.subprocess, "run", return_value=result):
                with self.assertRaises(SystemExit):
                    S1.cmd_ic_refresh(args)
            status = json.loads((fm / "results" / "ic_monitor" / "monitor_status.json")
                                .read_text(encoding="utf-8"))
            self.assertEqual(status["data_status"], "ic_refresh_failed")
            self.assertFalse(status["overall"]["production_weight_change_allowed"])
            self.assertIn("SDK offline", status["overall"]["action"])


class TestBackupDateFailFast(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.results = self.root / "results"
        self.incr = self.root / "incr"
        self.xsec = self.root / "xsec"
        self.panel = self.xsec / "panel"
        self.results.mkdir(parents=True)
        self.incr.mkdir(parents=True)
        self.panel.mkdir(parents=True)
        self._patches = [
            mock.patch.object(S1, "RESULTS", self.results),
            mock.patch.object(S1, "INCR", self.incr),
            mock.patch.object(S1, "XSEC", self.xsec),
            mock.patch.object(S1, "PANEL", self.panel),
            mock.patch.object(S1, "REPORT", self.incr / "update_report.json"),
            mock.patch.object(S1, "detect_cutoff", return_value=pd.Timestamp("2026-11-27")),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _write_results(self, scores_end, nav_end):
        pd.DataFrame({"symbol": ["SHSE.600000"], "date": [pd.Timestamp(scores_end)]}).to_parquet(
            self.results / "scores.parquet", index=False)
        (self.results / "s1_nav").mkdir(exist_ok=True)
        pd.DataFrame({"nav": [1.0]}, index=pd.DatetimeIndex([pd.Timestamp(nav_end)])).to_csv(
            self.results / "s1_nav" / "nav_s1_eq_N4_M8_H1_A.csv")

    def test_mismatched_backup_fails_fast_before_fetch_and_keeps_checkpoint(self):
        self._write_results("2026-10-09", "2026-10-09")
        prog = self.incr / "shard_0000.parquet.progress.jsonl"
        prog.write_text('{"symbol":"SHSE.600000","status":"ok"}\n', encoding="utf-8")
        with self.assertRaises(SystemExit):
            S1.cmd_backup(SimpleNamespace())
        self.assertTrue(prog.exists(), "备份不得删除可续跑断点")
        rep = json.loads((self.incr / "update_report.json").read_text(encoding="utf-8"))
        self.assertEqual(rep["backup"]["fail_fast"], "baseline_date_mismatch")
        self.assertEqual(rep["backup"]["actual"]["scores_max"], "2026-10-09")
        self.assertFalse(rep["backup"]["checkpoints"]["deleted"])

    def test_partial_shard_advance_resumes_from_valid_derived_baseline(self):
        self._write_results("2026-10-09", "2026-10-09")
        baseline = self.results / "baseline_2026-10-09"
        baseline.mkdir()
        (baseline / "scores.parquet").write_bytes(
            (self.results / "scores.parquet").read_bytes())
        (baseline / "nav_s1_eq_N4_M8_H1_A.csv").write_bytes(
            (self.results / "s1_nav" / "nav_s1_eq_N4_M8_H1_A.csv").read_bytes())
        S1.cmd_backup(SimpleNamespace())
        rep = json.loads((self.incr / "update_report.json").read_text(encoding="utf-8"))
        self.assertEqual(rep["backup"]["cutoff"], "2026-10-09")
        self.assertNotIn("fail_fast", rep["backup"])
        self.assertEqual(S1.detect_cutoff_for_factors(), pd.Timestamp("2026-10-09"))

    def test_matching_backup_records_actual_dates_and_archives_overlap(self):
        self._write_results("2026-11-27", "2026-11-27")
        (self.panel / "universe.parquet").write_bytes(b"x")
        (self.incr / "overlap_summary.jsonl").write_text('{"old":1}\n', encoding="utf-8")
        prog = self.incr / "shard_0000.parquet.progress.jsonl"
        prog.write_text('{"symbol":"SHSE.600000","status":"ok"}\n', encoding="utf-8")
        S1.cmd_backup(SimpleNamespace())
        rep = json.loads((self.incr / "update_report.json").read_text(encoding="utf-8"))
        self.assertEqual(rep["backup"]["actual"], {"scores_max": "2026-11-27",
                                                   "nav_max": "2026-11-27"})
        self.assertTrue(prog.exists())
        self.assertFalse((self.incr / "overlap_summary.jsonl").exists())
        archived = list((self.incr / "archive").glob("overlap_summary_*.jsonl"))
        self.assertEqual(len(archived), 1)


class TestS1DailyScheduler(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "scripts").mkdir(parents=True)
        (self.root / "scripts" / "s1_data_update.py").write_text("# stub\n", encoding="utf-8")
        self.incr = self.root / "t_io/validation/xsection/panel/_incr"
        self.day = "2026-12-22"
        self.panel_state = {"panel_end": "2026-11-27",
                            "ic": {"data_status": "stale_panel", "panel_end": "2026-11-27"}}
        self.blocked = []
        self.patches = [
            mock.patch.object(Sch, "panel_end_date", side_effect=lambda root=ROOT: self.panel_state["panel_end"]),
            mock.patch.object(Sch, "ic_status", side_effect=lambda root=ROOT: dict(self.panel_state["ic"])),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self._tmp.cleanup()

    def _fake_popen(self, rc=0, update=None):
        calls = []

        class P:
            pid = 4321
            def wait(inner):
                if update:
                    update(self.panel_state)
                return rc
        def fn(cmd, **kw):
            calls.append((cmd, kw))
            return P()
        return fn, calls

    def test_runner_alive_is_single_flight(self):
        self.incr.mkdir(parents=True)
        (self.incr / "s1_daily_runner.lock").write_text(
            json.dumps({"pid": os.getpid(), "date": self.day}), encoding="utf-8")
        called = []
        res = Sch.run_daily_update(root=self.root, as_of=self.day,
                                   popen_fn=lambda *a, **k: called.append(1))
        self.assertEqual(res["status"], "already_running")
        self.assertEqual(called, [])

    def test_double_reclaimer_runner_lock_only_one_succeeds(self):
        self.incr.mkdir(parents=True)
        (self.incr / "s1_daily_runner.lock").write_text(
            json.dumps({"pid": 999999, "date": self.day}), encoding="utf-8")
        barrier = threading.Barrier(2)
        holders = []

        def worker():
            barrier.wait()
            tok = Sch._acquire_runner_lock(self.incr, self.day)
            if tok:
                holders.append(tok)
                time.sleep(0.3)
                Sch._release_runner_lock(tok)

        with mock.patch.object(Sch, "pid_alive", return_value=False):
            ths = [threading.Thread(target=worker) for _ in range(2)]
            for t in ths:
                t.start()
            for t in ths:
                t.join(timeout=5)
        self.assertEqual(len(holders), 1)

    def test_stale_runner_lock_is_reclaimed_not_permanent_deadlock(self):
        self.incr.mkdir(parents=True)
        (self.incr / "s1_daily_runner.lock").write_text(
            json.dumps({"pid": 999999, "date": self.day}), encoding="utf-8")
        def upd(s):
            s["panel_end"] = self.day
            s["ic"] = {"data_status": "ready", "panel_end": self.day}
        fn, calls = self._fake_popen(rc=0, update=upd)
        with mock.patch.object(Sch, "pid_alive", return_value=False):
            res = Sch.run_daily_update(root=self.root, as_of=self.day, popen_fn=fn,
                                       block_fn=lambda root, msg: self.blocked.append(msg),
                                       gate_fn=lambda root, day: SimpleNamespace(allowed=True, reasons=[]))
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(len(calls), 1)
        self.assertFalse((self.incr / "s1_daily_runner.lock").exists())

    def test_manual_update_lock_blocks_auto(self):
        self.incr.mkdir(parents=True)
        (self.incr / "s1_update.lock").write_text(
            json.dumps({"pid": 999999, "owner": "manual"}), encoding="utf-8")
        with mock.patch.object(Sch, "pid_alive", return_value=True):
            res = Sch.run_daily_update(root=self.root, as_of=self.day,
                                       popen_fn=lambda *a, **k: None)
        self.assertEqual(res["status"], "manual_update_running")

    def test_start_is_not_success_and_requires_exit_panel_and_ic(self):
        self.incr.mkdir(parents=True)
        fn, calls = self._fake_popen(rc=0)  # 面板仍停在 11-27 → 失败
        res = Sch.run_daily_update(root=self.root, as_of=self.day, popen_fn=fn,
                                   block_fn=lambda root, msg: self.blocked.append(msg))
        self.assertEqual(res["status"], "failed")
        self.assertIn("panel_end", res["error"])
        self.assertEqual(len(calls), 1)
        self.assertTrue(self.blocked)
        self.assertIsNotNone(res["next_try"])
        self.assertFalse((self.incr / "s1_daily_runner.lock").exists())

    def test_success_requires_rc0_panel_end_and_ic_ready(self):
        self.incr.mkdir(parents=True)
        self.incr.mkdir(parents=True, exist_ok=True)
        def upd(s):
            s["panel_end"] = self.day
            s["ic"] = {"data_status": "ready", "panel_end": self.day}
        fn, calls = self._fake_popen(rc=0, update=upd)
        res = Sch.run_daily_update(root=self.root, as_of=self.day, popen_fn=fn,
                                   block_fn=lambda root, msg: self.blocked.append(msg),
                                   gate_fn=lambda root, day: SimpleNamespace(allowed=True, reasons=[]))
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["exit_code"], 0)
        self.assertEqual(res["panel_end"], self.day)
        self.assertEqual(res["child_pid"], 4321)
        self.assertIsNone(res["next_try"])
        self.assertFalse(self.blocked)
        state = json.loads((self.incr / "daily_runner_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["status"], "succeeded")
        self.assertFalse((self.incr / "s1_daily_runner.lock").exists())

    def test_failure_backoff_prevents_rapid_retry_then_retries(self):
        self.incr.mkdir(parents=True)
        fn, calls = self._fake_popen(rc=1)
        t0 = 1000000.0
        r1 = Sch.run_daily_update(root=self.root, as_of=self.day, popen_fn=fn,
                                  now_ts=t0, backoff_sec=600,
                                  block_fn=lambda root, msg: self.blocked.append(msg))
        self.assertEqual(r1["status"], "failed")
        self.assertEqual(len(calls), 1)
        r2 = Sch.run_daily_update(root=self.root, as_of=self.day, popen_fn=fn,
                                  now_ts=t0 + 100, backoff_sec=600,
                                  block_fn=lambda root, msg: self.blocked.append(msg))
        self.assertEqual(r2["status"], "backoff")
        self.assertEqual(len(calls), 1)
        r3 = Sch.run_daily_update(root=self.root, as_of=self.day, popen_fn=fn,
                                  now_ts=t0 + 700, backoff_sec=600,
                                  block_fn=lambda root, msg: self.blocked.append(msg))
        self.assertEqual(r3["status"], "failed")
        self.assertEqual(len(calls), 2)
        self.assertEqual(r3["attempts"], 2)

    def test_maybe_hook_only_spawns_in_window_and_throttles(self):
        from datetime import datetime
        self.incr.mkdir(parents=True)
        with mock.patch.object(Sch, "spawn_runner", return_value={"status": "spawned", "pid": 1}) as sp:
            r0 = Sch.maybe_start_daily_update(datetime(2026, 12, 19, 16, 0), root=self.root)
            self.assertEqual(r0["status"], "no_action")
            sp.assert_not_called()
            r1 = Sch.maybe_start_daily_update(datetime(2026, 12, 22, 15, 50), root=self.root)
            self.assertEqual(r1["status"], "spawned")
            r2 = Sch.maybe_start_daily_update(datetime(2026, 12, 22, 15, 51), root=self.root)
            self.assertEqual(r2["status"], "no_action")
            self.assertEqual(sp.call_count, 1)


class TestCliExitCode(unittest.TestCase):
    """2026-12-25：gm.api 的 atexit(os._exit(0)) 会把进程退出码吞成 0；
    run_cli 必须把 SystemExit 归一化为真实退出码，且字符串失败消息不丢。"""

    def _run(self, side_effect=None):
        with mock.patch.object(S1, "main", side_effect=side_effect):
            return S1.run_cli([])

    def test_normal_return_is_zero(self):
        self.assertEqual(self._run(), 0)

    def test_int_exit_code_passthrough(self):
        self.assertEqual(self._run(SystemExit(2)), 2)
        self.assertEqual(self._run(SystemExit(0)), 0)

    def test_none_exit_code_is_zero(self):
        self.assertEqual(self._run(SystemExit(None)), 0)

    def test_string_exit_code_is_one_and_message_printed(self):
        import io
        buf = io.StringIO()
        with mock.patch.object(sys, "stderr", buf):
            rc = self._run(SystemExit("[backup] boom"))
        self.assertEqual(rc, 1)
        self.assertIn("[backup] boom", buf.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
