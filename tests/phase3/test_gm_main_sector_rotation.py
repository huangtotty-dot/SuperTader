# -*- coding: utf-8 -*-
"""掘金新 ID 板块轮动入口：槽位/账户解析/开盘执行 单元测试（离线，mock GM 原语）。

2026-12-27 REGRESSION-ISOLATION：本文件不再在测试进程里直接 `import gm_main_sector_rotation`
（其顶部 `from gm.api import *` 在没有 GM SDK 的托管 Python 中会在 discovery/import 阶段失败）。
现改用 `gm_main_sector_rotation_driver.py`（非 test_*.py）在独立子进程中：
  · 安装进程内假 `gm` / `gm.api` 后再导入真实策略模块；
  · 真执行原业务断言（解析、代码／symbol 转换、5 槽×20% 上限、100 股整手、
    先卖后买、跳过已持仓、pending 防重复消费）；
  · 未授权真实 GM 调用默认抛错并计数（必须为 0）；
  · SUPERTRADER_ROOT / DEFAULT_ROOT / pending / slot_ledger / events 全部写入独立
    TemporaryDirectory 沙箱，子进程结束前关闭 `_SDK_POOL` 并清理沙箱；
  · 父测试断言子进程退出码、stdout/stderr、RESULT、沙箱文件、线程清理与生产目录元数据不变。
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_DRIVER = Path(__file__).resolve().parent / "gm_main_sector_rotation_driver.py"
_PROD_STATE = ROOT / "t_io" / "state" / "sector_rotation_ma5"
_CACHE = {}


def _snapshot_prod_state():
    out = {}
    if _PROD_STATE.is_dir():
        for p in sorted(_PROD_STATE.rglob("*")):
            if p.is_file():
                st = p.stat()
                out[p.relative_to(ROOT).as_posix()] = (int(st.st_mode), int(st.st_size),
                                                       int(st.st_mtime_ns))
    return out


def _run_driver():
    """启动一次性离线段子进程（结果按进程缓存，多个断言共用同一次执行）。"""
    if "r" in _CACHE:
        return _CACHE["r"]
    env = dict(os.environ)
    env["SMOKE_ROOT"] = str(ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONPATH", None)
    before = _snapshot_prod_state()
    entry = {"timeout": False, "before": before, "after": None,
             "returncode": None, "stdout": "", "stderr": "", "result": None}
    try:
        cp = subprocess.run(
            [sys.executable, "-W", "error::ResourceWarning", str(_DRIVER)],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180)
        entry["returncode"] = cp.returncode
        entry["stdout"] = cp.stdout or ""
        entry["stderr"] = cp.stderr or ""
    except subprocess.TimeoutExpired as exc:
        entry["timeout"] = True
        entry["stdout"] = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        entry["stderr"] = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
    entry["after"] = _snapshot_prod_state()
    for ln in entry["stdout"].splitlines():
        if ln.startswith("RESULT "):
            try:
                entry["result"] = json.loads(ln[len("RESULT "):])
            except Exception as exc:
                entry["result_error"] = "%s: %s" % (type(exc).__name__, exc)
            break
    _CACHE["r"] = entry
    return entry


def _diagnostics(entry):
    return ("driver timeout=%r returncode=%r\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (entry.get("timeout"), entry.get("returncode"),
               (entry.get("stdout") or "")[-3000:],
               (entry.get("stderr") or "")[-3000:]))


class _DriverCase(unittest.TestCase):
    def _result(self):
        entry = _run_driver()
        self.assertFalse(entry["timeout"], "驱动子进程超时(180s)\n" + _diagnostics(entry))
        self.assertEqual(entry["returncode"], 0,
                         "驱动子进程非零退出\n" + _diagnostics(entry))
        self.assertIsNotNone(entry["result"],
                             "驱动未输出 RESULT 行\n" + _diagnostics(entry))
        return entry["result"]

    def _assert_driver_case(self, suffix):
        res = self._result()
        self.assertTrue(res.get("all_passed"), "驱动内业务用例未全部通过: %r" % res.get("outcomes"))
        hits = {k: v for k, v in (res.get("outcomes") or {}).items()
                if k.endswith(suffix)}
        self.assertEqual(len(hits), 1, "缺少驱动用例 %s: %r" % (suffix, res.get("outcomes")))
        outcome = next(iter(hits.values()))
        self.assertEqual(outcome.get("status"), "pass",
                         "%s 失败: %s" % (suffix, outcome.get("detail")))


class TestParsing(_DriverCase):
    def test_parse_positions_and_cash(self):
        self._assert_driver_case("TestParsing.test_parse_positions_and_cash")

    def test_code_symbol_roundtrip(self):
        self._assert_driver_case("TestParsing.test_code_symbol_roundtrip")


class TestOpenExecution(_DriverCase):
    def test_open_orders_5_slots_and_20pct_cap(self):
        self._assert_driver_case("TestOpenExecution.test_open_orders_5_slots_and_20pct_cap")


class TestTradeAlertHook(_DriverCase):
    def test_order_filled_pushes_trade_alert_with_actual_price(self):
        self._assert_driver_case("TestTradeAlertHook.test_order_filled_pushes_trade_alert_with_actual_price")

    def test_partial_or_pending_status_no_alert(self):
        self._assert_driver_case("TestTradeAlertHook.test_partial_or_pending_status_no_alert")


class TestWeakOffenseRuntime(_DriverCase):
    def test_execute_weak_offense_separate_5pct_budget(self):
        self._assert_driver_case("TestWeakOffenseRuntime.test_execute_weak_offense_separate_5pct_budget")

    def test_daily_scan_weak_offense_recover_sell_on_comp40(self):
        self._assert_driver_case("TestWeakOffenseRuntime.test_daily_scan_weak_offense_recover_sell_on_comp40")

    def test_execute_defense_slot_full_records_explicit_reason(self):
        self._assert_driver_case("TestWeakOffenseRuntime.test_execute_defense_slot_full_records_explicit_reason")


class TestScheduling(_DriverCase):
    def test_init_registers_all_four_schedule_slots(self):
        self._assert_driver_case("TestScheduling.test_init_registers_all_four_schedule_slots")

    def test_init_partial_schedule_failure_records_registered_and_failed(self):
        self._assert_driver_case("TestScheduling.test_init_partial_schedule_failure_records_registered_and_failed")

    def test_init_repairs_stale_pending_before_open(self):
        self._assert_driver_case("TestScheduling.test_init_repairs_stale_pending_before_open")


class TestSchedule1515Boundary(_DriverCase):
    def test_init_boundary_paths(self):
        self._assert_driver_case("TestSchedule1515Boundary.test_init_boundary_paths")

    def test_sched_scan_1515_stale_then_1605_retry_no_repeat(self):
        self._assert_driver_case("TestSchedule1515Boundary.test_sched_scan_1515_stale_then_1605_retry_no_repeat")


class TestOrderFillLedgerIntegration(_DriverCase):
    def test_partial_duplicate_reject_and_sell_fee_idempotent(self):
        self._assert_driver_case("TestOrderFillLedgerIntegration.test_partial_duplicate_reject_and_sell_fee_idempotent")

    def test_late_lower_cumulative_partial_keeps_ledger_and_pending(self):
        self._assert_driver_case("TestOrderFillLedgerIntegration.test_late_lower_cumulative_partial_keeps_ledger_and_pending")


class TestScanInputGate(_DriverCase):
    def test_forming_refuse_no_publish_then_1605_success_then_already_done(self):
        self._assert_driver_case("TestScanInputGate.test_forming_refuse_no_publish_then_1605_success_then_already_done")

    def test_writer_running_at_begin_refuses_without_scan_or_write(self):
        self._assert_driver_case("TestScanInputGate.test_writer_running_at_begin_refuses_without_scan_or_write")

    def test_inputs_changed_during_scan_refuses_without_polluting_old_pending(self):
        self._assert_driver_case("TestScanInputGate.test_inputs_changed_during_scan_refuses_without_polluting_old_pending")


class TestSchedScanCallbacks(_DriverCase):
    def test_sched_scan_enters_calls_once_and_finishes(self):
        self._assert_driver_case("TestSchedScanCallbacks.test_sched_scan_enters_calls_once_and_finishes")

    def test_sched_scan_disabled_skip(self):
        self._assert_driver_case("TestSchedScanCallbacks.test_sched_scan_disabled_skip")

    def test_sched_scan_already_done_skip(self):
        self._assert_driver_case("TestSchedScanCallbacks.test_sched_scan_already_done_skip")

    def test_sched_scan_exception_records_error_type(self):
        self._assert_driver_case("TestSchedScanCallbacks.test_sched_scan_exception_records_error_type")


class TestRunDailyScanResults(_DriverCase):
    def test_scan_ok_writes_pending_and_scan_latest_with_diagnostics(self):
        self._assert_driver_case("TestRunDailyScanResults.test_scan_ok_writes_pending_and_scan_latest_with_diagnostics")

    def test_scan_latest_persists_reference_fields_without_mixing_orders(self):
        self._assert_driver_case("TestRunDailyScanResults.test_scan_latest_persists_reference_fields_without_mixing_orders")

    def test_scan_defense_candidate_full_list_and_slot_full(self):
        self._assert_driver_case("TestRunDailyScanResults.test_scan_defense_candidate_full_list_and_slot_full")

    def test_scan_business_failure_no_pending(self):
        self._assert_driver_case("TestRunDailyScanResults.test_scan_business_failure_no_pending")

    def test_scan_ok_writes_history_archive_and_index(self):
        self._assert_driver_case("TestRunDailyScanResults.test_scan_ok_writes_history_archive_and_index")

    def test_scan_slot_plan_preview_marks_selected_and_unfilled(self):
        self._assert_driver_case("TestRunDailyScanResults.test_scan_slot_plan_preview_marks_selected_and_unfilled")

    def test_scan_slot_plan_hypothetical_for_sentiment_blocked(self):
        self._assert_driver_case("TestRunDailyScanResults.test_scan_slot_plan_hypothetical_for_sentiment_blocked")

    def test_scan_stale_no_pending_and_diagnostics(self):
        self._assert_driver_case("TestRunDailyScanResults.test_scan_stale_no_pending_and_diagnostics")

    def test_on_bar_fallback_stale_dedupes_same_slot(self):
        self._assert_driver_case("TestRunDailyScanResults.test_on_bar_fallback_stale_dedupes_same_slot")


class TestDriverIsolation(_DriverCase):
    def test_fake_gm_import_and_no_unauthorized_sdk_calls(self):
        res = self._result()
        self.assertTrue(res.get("gm_api_is_fake"), "gm.api 必须由子进程内假件提供")
        self.assertTrue(res.get("gm_pkg_is_fake"), "gm 包必须由子进程内假件提供")
        self.assertFalse(res.get("real_gm_sdk_imported"),
                         "子进程不得导入宿主真实 GM SDK: %r" % res.get("module_file"))
        self.assertTrue(str(res.get("module_file") or "").endswith("gm_main_sector_rotation.py"))
        self.assertTrue(res.get("default_root_in_sandbox"),
                        "SUPERTRADER_ROOT/DEFAULT_ROOT 必须重定向到临时沙箱")
        self.assertEqual(res.get("unauthorized_count"), 0,
                         "出现未授权真实 GM 调用: %r" % res.get("unauthorized_calls"))
        self.assertEqual(res.get("unauthorized_calls"), [])
        # 原业务断言真实执行（3 条原用例 + 全部通过）
        self.assertEqual(res.get("tests_run"), 31)
        self.assertTrue(res.get("all_passed"), res.get("outcomes"))
        self.assertNotIn("execution.auto.gm_main_sector_rotation", sys.modules,
                         "父测试进程不得 import 策略模块（应只在子进程内）")

    def test_sandbox_state_only_and_production_metadata_unchanged(self):
        res = self._result()
        sb = res.get("sandbox") or {}
        files = [f["rel"] for f in sb.get("files") or []]
        for need in ("t_io/state/sector_rotation_ma5/pending.json",
                     "t_io/state/sector_rotation_ma5/slot_ledger.json",
                     "t_io/state/sector_rotation_ma5/events.jsonl"):
            self.assertIn(need, files, "沙箱内缺少 %s: %r" % (need, files))
        self.assertTrue(str(sb.get("root") or "").replace("\\", "/").split("/")[-1]
                        .startswith("gm_srot_smoke_"),
                        "沙箱根必须以 gm_srot_smoke_ 开头: %r" % sb.get("root"))
        self.assertEqual(sb.get("pending_consumed_on"), "2026-12-28")
        entries = sb.get("ledger_entries") or []
        self.assertEqual(len(entries), 4)
        for e in entries:
            self.assertEqual(e.get("date"), "2026-12-28")
            self.assertLessEqual(float(e.get("pct_of_total") or 0), 20.0)
            self.assertEqual(int(e.get("qty") or 0) % 100, 0)
        self.assertGreaterEqual(int(sb.get("events_lines") or 0), 1)
        self.assertTrue(res.get("sandbox_cleaned"), "子进程必须清理临时沙箱")
        self.assertFalse(res.get("sandbox_exists_after"))
        entry = _run_driver()
        self.assertEqual(entry["before"], entry["after"],
                         "生产 t_io/state/sector_rotation_ma5/ 元数据必须不变: before=%r after=%r"
                         % (entry["before"], entry["after"]))

    def test_cleanup_threads_sdk_pool_and_resource_warning(self):
        res = self._result()
        self.assertTrue(res.get("sdk_pool_shutdown"), res.get("sdk_pool_shutdown_error"))
        self.assertEqual(res.get("sdk_pool_shutdown_error"), "")
        self.assertEqual(res.get("threads_alive_after"), [],
                         "子进程遗留线程: %r" % res.get("threads_alive_after"))
        self.assertEqual(res.get("sdk_pool_threads_alive_after"), [])
        self.assertIsNone(res.get("exception"))
        entry = _run_driver()
        self.assertNotIn("ResourceWarning", entry["stderr"])
        self.assertNotIn("Traceback (most recent call last)", entry["stderr"])


if __name__ == "__main__":
    unittest.main()
