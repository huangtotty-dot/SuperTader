# -*- coding: utf-8 -*-
"""gm_main `on_bar` 的四个时点钩子 —— **行为级**回归（2026-10-12，旧引擎整链删除后补）。

## 为什么需要它

2026-10-12 旧引擎/OPEN_ALIGN/OGR 整链删除后，`gm_main.on_bar` 只剩**一条**策略链：
    09:31 盘前超跌候选预筛 → 10:00 早盘冲高卖 → 10:00 买侧 → 14:50 止损/到期
另有与其并列的 `_writeback_holdings`（14:57 收盘回写）。

删那一千多行时唯一的护栏是**结构断言**（`test_legacy_chain_retired` 读源码判符号），
而结构断言证明不了"跑起来还认时间窗/还每天只放行一次/回测模式不放行"——
本文件补这一层：真 import gm_main（桩掉 gm.api）→ 真跑 `init` + `on_bar`。

## 口径（断言）

  T1 每日一次：同一交易日 09:31/10:00 各打两次，钩子只被放行一次
  T2 定序：10:00 的**早盘冲高卖先于买侧**（先回笼现金再买，codex/WS5 的刻意排序）
  T3 时间窗：15:05（>15:00 提前 return）与 12:00（午休）不放行任何钩子
  T4 跨日重置：次日（10-13）四个闸重新放行
  T5 模式闸：MODE_BACKTEST 下不放行（钩子全是 MODE_LIVE 专属）
  T6 无 SDK 副作用：桩掉的 `order_volume` 一旦被调用即断言失败 ⇒ 本测试同时证明
     「钩子被调用≠会下单」的那部分由钩子自身负责（本驱动里钩子被换成记录器）

运行：python -m unittest tests.phase3.test_gm_main_osc_hooks -v
（内部以**子进程**跑 `gm_main_hook_driver.py`：gm_main 顶部 `from gm.api import *` 必须桩掉，
  桩不进同进程，避免污染其它测试。）
"""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_AUTO = os.path.join(_ROOT, "execution", "auto")
if _AUTO not in sys.path:
    sys.path.insert(0, _AUTO)
from oversold_gap_confirm import hooks as OscHooks  # noqa: E402

_DRIVER = os.path.join(_ROOT, "tests", "phase3", "gm_main_hook_driver.py")
# 2026-10-12 策略归拢后：四个钩子在策略包 `oversold_gap_confirm.hooks` 内（宿主只调
# `osc.on_bar`）；`_writeback_holdings` 仍是宿主件。
_PREPARE, _BUY, _SELL, _MORNING, _WB = (
    "prepare", "try_buy", "try_sell", "try_morning_sell", "_writeback_holdings")


_CACHE = {}


def _run_driver() -> dict:
    """跑一次驱动（子进程隔离），结果进程内缓存 —— 两个 TestCase 共用，别跑两遍。"""
    if "r" in _CACHE:
        return _CACHE["r"]
    env = dict(os.environ)
    env["SMOKE_ROOT"] = _ROOT
    env["PYTHONIOENCODING"] = "utf-8"
    # ⚠️ 刻意**不设 PYTHONPATH**：设了会让「`sys.path.insert(0, ROOT)` 型导入副作用」变成
    #    无操作，从而掩盖 `_gm/` 副本被顶掉的故障（2026-10-12 真踩过）。裸环境才是严苛用例。
    env.pop("PYTHONPATH", None)
    proc = subprocess.run([sys.executable, _DRIVER], capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          env=env, timeout=180)
    line = next((ln for ln in (proc.stdout or "").splitlines()
                 if ln.startswith("RESULT ")), None)
    if line is None:
        raise AssertionError(
            "驱动未产出 RESULT 行（import/init 就炸了？）\n"
            f"rc={proc.returncode}\nSTDOUT:\n{(proc.stdout or '')[-3000:]}\n"
            f"STDERR:\n{(proc.stderr or '')[-3000:]}")
    _CACHE["r"] = json.loads(line[len("RESULT "):])
    return _CACHE["r"]


class TestGmMainOscHooks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = _run_driver()

    def _c(self, key):
        return self.r["cases"][key]

    def test_driver_saw_the_pool(self):
        self.assertGreater(self.r["stock_n"], 0, "STOCKS 池应可加载（config/auto_pool.py）")

    def test_t1_once_per_day(self):
        self.assertEqual(self._c("0931_first"), [_PREPARE])
        self.assertEqual(self._c("0931_second"), [], "同一交易日 09:31 只能放行一次")
        self.assertEqual(self._c("0932"), [])
        self.assertEqual(self._c("1000_first"), [_MORNING, _BUY])
        self.assertEqual(self._c("1000_second"), [], "同一交易日 10:00 只能放行一次")
        self.assertEqual(self._c("1450"), [_SELL])
        self.assertEqual(self._c("1457"), [_WB])

    def test_t2_morning_sell_precedes_buy(self):
        c = self._c("1000_first")
        self.assertEqual(c, [_MORNING, _BUY],
                         "10:00 早盘冲高卖必须先于买侧（先回笼现金再买）")

    def test_first_bar_at_1000_refreshes_regime_before_osc_hooks(self):
        c = self._c("late_1000")
        self.assertEqual(self.r.get("late_regime"), "uni_down")
        self.assertIn("regime_refresh", c)
        self.assertLess(c.index("regime_refresh"), c.index(_MORNING),
                        "首根 10:00 也必须先刷新 regime，再进卖→买")
        self.assertLess(c.index(_MORNING), c.index(_BUY))

    def test_same_round_board_context_preserves_regime_map_shape(self):
        board = self.r.get("late_board_regime") or {}
        self.assertTrue(board)
        self.assertTrue(all(isinstance(v, str) for v in board.values()),
                        "原 context.board_regime 仍必须是 {GM指数: regime字符串}")
        self.assertEqual(set(board), set(self.r.get("late_board_ctx_keys") or []),
                         "每个分板判定必须保存同轮 detect ctx 供拦截留痕")
        ctx = self.r.get("late_market_ctx") or {}
        self.assertEqual(ctx.get("requested_date"), "2026-10-14")
        self.assertEqual(ctx.get("index_symbol"), "SHSE.000001")
        self.assertEqual(ctx.get("regime"), "uni_down")
        self.assertEqual(ctx.get("effective_date"), "2026-10-13")
        self.assertEqual(ctx.get("expected_effective_date"), "2026-10-13")
        self.assertEqual(ctx.get("degraded"), [], "合法 morning=D-1 不得误标 stale")

    def test_refresh_failure_evicts_stale_cache_and_never_calls_detect(self):
        ctx = self.r.get("refresh_fail_ctx") or {}
        self.assertIn("index_refresh_empty", ctx.get("degraded") or [])
        self.assertFalse(self.r.get("refresh_fail_cache_present"))
        self.assertEqual(self.r.get("refresh_fail_detect_calls"), 0)
        self.assertNotIn("SHSE.000001", self.r.get("refresh_fail_board") or {})
        self.assertEqual(self._c("refresh_fail_1450"), [_SELL], "刷新失败不得阻断卖侧")
        audits = [a for a in self.r.get("regime_degraded_audits") or []
                  if a.get("requested_date") == "2026-10-16"]
        self.assertTrue(audits)
        self.assertIn("index_refresh_empty", audits[0].get("degraded") or [])

    def test_second_init_empty_or_exception_evicts_old_cache_and_readiness(self):
        for failure in ("empty", "exception"):
            with self.subTest(failure=failure):
                result = self.r.get("reinit_prefetch_%s" % failure) or {}
                self.assertTrue(result.get("first_cache_present"))
                self.assertTrue(result.get("first_ready"))
                self.assertFalse(result.get("second_cache_present"),
                                 "第二次 init 失败/为空不得保留第一次旧缓存")
                self.assertFalse(result.get("second_ready"),
                                 "第二次 init 必须按新缓存重算 GM_DATA_READY")

    def test_stale_effective_input_is_degraded_even_when_regime_uni_up(self):
        ctx = self.r.get("stale_input_ctx") or {}
        self.assertEqual(ctx.get("regime"), "uni_up")
        self.assertIn("stale_input", ctx.get("degraded") or [])
        self.assertEqual(ctx.get("effective_date"), "2026-10-14")
        self.assertEqual(ctx.get("expected_effective_date"), "2026-10-16")
        self.assertNotIn("SHSE.000001", self.r.get("stale_input_board") or {})
        self.assertEqual(self._c("stale_input_1450"), [_SELL], "旧输入不得阻断卖侧")
        audits = [a for a in self.r.get("regime_degraded_audits") or []
                  if a.get("requested_date") == "2026-10-19"]
        self.assertTrue(audits)
        self.assertIn("stale_input", audits[0].get("degraded") or [])

    def test_board_detect_exception_is_not_rewritten_to_range(self):
        board = self.r.get("board_error_regime") or {}
        self.assertNotIn("SZSE.399006", board,
                         "分板 detect 异常不得伪写 range 放行")
        ctx = self.r.get("board_error_ctx") or {}
        self.assertEqual(ctx.get("degraded"), ["detect_exception"])
        self.assertIsNone(ctx.get("regime"))

    def test_uni_down_does_not_block_sell_hooks(self):
        self.assertIn(_MORNING, self._c("late_1000"))
        self.assertEqual(self._c("late_1450"), [_SELL],
                         "uni_down 只熔断买侧，14:50 风控卖侧必须照常执行")

    def test_t3_out_of_window(self):
        self.assertEqual(self._c("1505_oow"), [], ">15:00 应提前 return")
        self.assertEqual(self._c("1200_lunch"), [], "午休窗口不应放行")

    def test_t4_next_day_rearms(self):
        self.assertEqual(self._c("d2_0931"), [_PREPARE], "跨日必须重新放行")
        self.assertEqual(self._c("d2_1000"), [_MORNING, _BUY])

    def test_t5_backtest_mode_blocked(self):
        self.assertEqual(self._c("bt_1000"), [],
                         "四个钩子都是 MODE_LIVE 专属（回测不得下模拟盘单）")

    def test_t7_data_source_reachable(self):
        """盘前预筛的数据源必须可用：宿主把仓根 append 进 sys.path（**不是 insert**）。

        2026-10-12 实测的真缺陷：GM 终端里 sys.path 只有 `execution/auto` 与 `_gm/` ⇒
        `import core` 失败 ⇒ 预筛 fail-closed ⇒ **当日永不下单**（且只在日志里躺一行）。
        本条同时守 `_gm/` 优先级（见 T6）：append 而不是 insert 是这两条能同时成立的唯一写法。
        """
        self.assertTrue(self.r.get("root_on_path"),
                        "gm_main 必须把仓根加进 sys.path（否则 core.* 不可导入）")
        self.assertIs(self.r.get("core_facade_importable"), True,
                      f"core.market_data.facade 不可导入 ⇒ 预筛必失败: "
                      f"{self.r.get('core_facade_importable')}")

    def test_t6_index_regime_still_resolves_to_gm_copy(self):
        """`analysis.index_regime` 必须仍是 `_gm/` 副本（gm_main 自带 fail-loud 守卫同款口径）。

        2026-10-12 真踩：任何在 init 之前 import、且会 `sys.path.insert(0, ROOT)` 的模块
        （旧 `oversold_gap_executor` 就是；归拢进策略包时该副作用已消除）
        """
        self.assertTrue(self.r.get("index_regime_from_gm"),
                        "analysis.index_regime 被顶成了仓根副本 ⇒ 生产会 fail-loud 起不来")


class TestGmMainStrategyLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = _run_driver()

    def test_init_writes_strategy_start_with_run_id(self):
        rows = self.r.get("strategy_start_audits") or []
        self.assertTrue(rows, "每次真实 init 后都应有 strategy_start")
        for row in rows:
            self.assertTrue(row.get("_run_id"))
            self.assertTrue(row.get("time"))
            self.assertIsInstance(row.get("pid"), int)
            self.assertIn(row.get("mode"), (1, 2))

    def test_init_shadow_refresh_is_only_offline_init_backfill(self):
        rows = self.r.get("shadow_refresh_calls") or []
        self.assertTrue(rows, "每次 init 都应经过统一 S0 读回核验入口")
        self.assertTrue(all(row.get("trigger") == "init_backfill" for row in rows))
        self.assertFalse(any(row.get("trigger") == "natural_bar" for row in rows),
                         "init 不得冒充自然 14:57/14:59 在线样本")

    def test_exit_paths_are_explicit_and_deduplicated_per_run(self):
        rows = self.r.get("strategy_exit_audits") or []
        by_run = {}
        for row in rows:
            by_run.setdefault(row.get("_run_id"), []).append(row)
        self.assertEqual(set(by_run), {"offline_callback_exit", "offline_run_return"})
        self.assertEqual(len(by_run["offline_callback_exit"]), 1,
                         "on_backtest_finished 后再 atexit 不得重复记退出")
        self.assertEqual(by_run["offline_callback_exit"][0].get("exit_path"),
                         "on_backtest_finished")
        self.assertEqual(len(by_run["offline_run_return"]), 1,
                         "run_return 后再 atexit 不得重复记退出")
        self.assertEqual(by_run["offline_run_return"][0].get("exit_path"), "run_return")
        self.assertTrue(all(row.get("time") and row.get("pid") for row in rows))


class TestGatewayChainEndToEnd(unittest.TestCase):
    """网关整链（P0/P1，2026-10-12）：真 SERVICES 注入 + 一票一策略硬锁，端到端。"""

    @classmethod
    def setUpClass(cls):
        cls.gw = _run_driver()["gw"]

    def test_book_owned_code_is_buyable(self):
        self.assertEqual(self.gw["own_book_code"], "submitted",
                         "自己账本持有的票必须买得进（锁只拦别人的）")

    def test_unclaimed_account_position_is_locked(self):
        r = self.gw["unclaimed_held"]
        self.assertEqual(r["status"], "rejected")
        self.assertIn("ownership_lock", r["message"])
        self.assertIn("unclaimed_account_position", r["message"])

    def test_locked_order_never_reaches_broker_nor_bridge(self):
        self.assertEqual(self.gw["broker_calls"], ["SHSE.600123", "SHSE.600345", "SHSE.600123"],
                         "被锁的 600234 一次都不能送到柜台")
        codes = [c for c, _t in self.gw["order_events"]]
        self.assertNotIn("600234", codes,
                         "被锁的单绝不能落 order 事件（否则孤儿闸误以为本策略下过单）")

    def test_order_events_tagged_with_strategy_id(self):
        self.assertTrue(self.gw["order_events"], "应有 order 事件")
        for _c, t in self.gw["order_events"]:
            self.assertEqual(t, "osc", "order_type 必须是策略 id（多策略归属靠它）")

    def test_sell_is_not_locked(self):
        self.assertEqual(self.gw["sell_owned"], "submitted",
                         "卖侧不设锁（各策略账本本就是卖侧真源）")


class TestSellTerminalPartialRollback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = os.path.join(_ROOT, "tests", "phase3",
                              "gm_main_sell_terminal_rollback_driver.py")
        env = dict(os.environ, SMOKE_ROOT=_ROOT, PYTHONIOENCODING="utf-8")
        env.pop("PYTHONPATH", None)
        # 单元回归不得刷新仓库内带时间戳的证据基线；手工审计仍可显式选择正式输出目录。
        cls._evidence_tmp = tempfile.TemporaryDirectory(prefix="w45_sell_terminal_evidence_")
        cls.addClassCleanup(cls._evidence_tmp.cleanup)
        proc = subprocess.run([sys.executable, driver,
                               "--output-dir", cls._evidence_tmp.name], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=120)
        line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), None)
        if proc.returncode != 0 or line is None:
            raise AssertionError("卖侧终态驱动失败\nSTDOUT:\n%s\nSTDERR:\n%s"
                                 % (proc.stdout, proc.stderr))
        cls.result = json.loads(line[len("RESULT "):])

    def _assert_terminal_case(self, raw, scenario):
        row = next(r for r in self.result["cases"]
                   if r["raw_status"] == raw and r["scenario"] == scenario)
        self.assertEqual((row["volume"], row["filled_volume"]), (1000, 400))
        self.assertEqual(row["position"], {"qty": 600, "available": 600, "t_qty": 600})
        self.assertEqual(row["osc_qty_after"], 600)
        self.assertEqual(row["osc_delta"], 400 if scenario == "submitted_zero" else 200)
        if scenario == "prior_fill_200":
            self.assertEqual(row["prior_fill_action"], "sell_reduced")
            self.assertEqual(row["osc_qty_before"], 800)
        sell, intent = row["sell"], row["intent"]
        terminal = "cancelled" if raw == 5 else "expired"
        self.assertEqual(sell["status"], terminal)
        self.assertEqual(sell["filled_qty"], 400)
        self.assertEqual(sell["qty_remaining"], 0)
        self.assertEqual(sell["filled_price"], self.result["expected"]["filled_vwap"])
        self.assertEqual(sell["fee_actual"], self.result["expected"]["filled_commission"])
        self.assertEqual(intent["status"], terminal)
        self.assertEqual(intent["filled_qty"], 400)
        self.assertEqual(intent["qty_remaining"], 0)
        self.assertEqual(intent["filled_price"], sell["filled_price"])
        self.assertEqual(intent["fee_actual"], sell["fee_actual"])
        audits = [r for r in self.result["rollback_audits"] if r.get("code") == row["code"]]
        self.assertEqual(len(audits), 2, "双审计文件各一条，重放不得新增")
        self.assertTrue(all(int(r["qty"]) == 600 for r in audits))

    def test_raw5_partial_fill_restores_only_600(self):
        for scenario in ("submitted_zero", "prior_fill_200"):
            with self.subTest(scenario=scenario):
                self._assert_terminal_case(5, scenario)

    def test_raw12_partial_fill_restores_only_600(self):
        for scenario in ("submitted_zero", "prior_fill_200"):
            with self.subTest(scenario=scenario):
                self._assert_terminal_case(12, scenario)

    def test_same_terminal_event_replay_is_fully_idempotent(self):
        for row in self.result["cases"]:
            with self.subTest(code=row["code"]):
                self.assertTrue(row["host_replay_idempotent"])
                self.assertTrue(row["reject_replay_idempotent"])
                self.assertEqual(row["reject_replay_action"], "skipped")
                self.assertEqual(row["reject_replay_reason"], "duplicate_key")

    def test_late_terminal_replay_preserves_600_and_original_terminal(self):
        self.assertTrue(self.result["checks"]["late_terminal_replay_never_double_counts"])
        for row in self.result["cases"]:
            with self.subTest(code=row["code"]):
                terminal = "cancelled" if row["raw_status"] == 5 else "expired"
                self.assertEqual(row["osc_qty_after"], 600)
                self.assertEqual(row["sell"]["status"], terminal)
                self.assertEqual(row["late_reject_action"], "sell_" + terminal)
                self.assertTrue(row["late_reject_terminal_replay"])
                self.assertTrue(row["late_replay_semantic_idempotent"])
                expected_exits = 2 if row["scenario"] == "prior_fill_200" else 1
                self.assertEqual(len(row["late_partial_exits"]), expected_exits)
                self.assertEqual(sum(int(exit["qty"]) for exit in row["late_partial_exits"]), 400)

    def test_cross_time_vwap_fee_correction_replays_only_osc(self):
        self.assertTrue(self.result["checks"]["cross_time_vwap_fee_correction_only_replays_osc"])
        expected = self.result["expected"]
        for row in self.result["cases"]:
            with self.subTest(code=row["code"]):
                terminal = "cancelled" if row["raw_status"] == 5 else "expired"
                sell, intent = row["correction_sell"], row["correction_intent"]
                self.assertEqual(row["correction_position"],
                                 {"qty": 600, "available": 600, "t_qty": 600})
                self.assertEqual(row["correction_osc_qty_after"], 600)
                self.assertEqual((sell["status"], sell["filled_qty"], sell["qty_remaining"]),
                                 (terminal, 400, 0))
                self.assertEqual(sell["filled_price"], expected["corrected_filled_vwap"])
                self.assertEqual(sell["fee_actual"], expected["corrected_filled_commission"])
                self.assertEqual(intent["status"], terminal)
                self.assertEqual(intent["filled_price"], sell["filled_price"])
                self.assertEqual(intent["fee_actual"], sell["fee_actual"])
                self.assertTrue(row["correction_partial_exits_unchanged"])
                self.assertTrue(row["correction_replay_idempotent"])
                self.assertEqual(row["order_terminal_write_count"], 1)
                audits = [r for r in self.result["rollback_audits"]
                          if r.get("code") == row["code"]]
                self.assertEqual(len(audits), 2, "价费修正不得新增 sell_rollback")
                self.assertTrue(all(int(r["qty"]) == 600 for r in audits))


class _ShadowOrderRuntime:
    """只供 on_bar 定序测试；无 GM、无网关、无真实通知。"""
    def __init__(self, book_dir, live=True):
        self.book_dir = str(book_dir)
        self.live = live
        self.logs = []
        self.risks = []

    def param(self, key, default=None):
        values = {"osc_enabled": True, "osc_sell_enabled": True,
                  "osc_preplace_probe_enabled": False}
        return values.get(key, default)

    def is_live(self, context):
        return self.live

    def log(self, message):
        self.logs.append(str(message))

    def risk(self, *args, **kwargs):
        self.risks.append((args, kwargs))


class TestH6ShadowHookOrder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.book = Path(self.tmp.name) / "osc_book"
        self.book.mkdir()
        OscHooks.reset_day("2026-12-04")
        OscHooks._STATE["prepare"] = True
        self.now = dt.datetime(2026, 12, 4, 10, 0)

    def tearDown(self):
        OscHooks.reset_day("2026-12-04")
        self.tmp.cleanup()

    def test_morning_sell_then_shadow_then_buy_and_shadow_failure_isolated(self):
        for shadow_fails in (False, True):
            with self.subTest(shadow_fails=shadow_fails):
                OscHooks.reset_day("2026-12-04")
                OscHooks._STATE["prepare"] = True
                case_book = self.book / ("failed" if shadow_fails else "normal")
                case_book.mkdir()
                rt = _ShadowOrderRuntime(case_book)
                calls = []

                def morning(*args):
                    calls.append("morning")

                def shadow(*args):
                    calls.append("shadow")
                    if shadow_fails:
                        raise RuntimeError("shadow only failure")

                def buy(*args):
                    calls.append("buy")

                with mock.patch.object(OscHooks, "try_morning_sell", side_effect=morning), \
                        mock.patch.object(OscHooks, "run_h6_postpeak_shadow", side_effect=shadow), \
                        mock.patch.object(OscHooks, "try_buy", side_effect=buy), \
                        mock.patch.object(OscHooks, "try_cash_relay", return_value=None):
                    OscHooks.on_bar(rt, object(), self.now, "2026-12-04", dt.time(10, 0))
                self.assertEqual(calls, ["morning", "shadow", "buy"])
                self.assertEqual(OscHooks._STATE["morning_cash"]["shadow_status"],
                                 "completed")
                if shadow_fails:
                    self.assertTrue(any("H6影子失败" in line for line in rt.logs))
                self.assertFalse((case_book / "positions.json").exists())

    def test_backtest_and_morning_pending_never_read_shadow_market_data(self):
        # 回测：整个 live 分发不进入。
        rt = _ShadowOrderRuntime(self.book, live=False)
        with mock.patch.object(OscHooks, "try_buy") as buy, \
                mock.patch.object(OscHooks, "run_h6_postpeak_shadow") as shadow:
            OscHooks.on_bar(rt, object(), self.now, "2026-12-04", dt.time(10, 0))
        buy.assert_not_called()
        shadow.assert_not_called()

        # live 但早盘卖失败：影子先于买侧返回 morning_pending，不取持仓/行情，买侧不被阻断。
        OscHooks.reset_day("2026-12-04")
        OscHooks._STATE["prepare"] = True
        rt = _ShadowOrderRuntime(self.book, live=True)
        calls = []
        with mock.patch.object(OscHooks, "try_morning_sell",
                               side_effect=RuntimeError("morning failed")), \
                mock.patch.object(OscHooks, "try_buy", side_effect=lambda *a: calls.append("buy")), \
                mock.patch.object(OscHooks, "try_cash_relay", return_value=None), \
                mock.patch("core.h6_postpeak_shadow.pending_action_codes") as pending:
            OscHooks.on_bar(rt, object(), self.now, "2026-12-04", dt.time(10, 0))
        self.assertEqual(calls, ["buy"])
        self.assertEqual(OscHooks._h6_morning_shadow_status(), "pending")
        pending.assert_not_called()
        self.assertFalse((self.book / "_h6_shadow_root").exists())

    def test_unknown_and_gaveup_status_are_explicitly_conservative(self):
        OscHooks._STATE["morning"] = True
        OscHooks._STATE["morning_cash"] = {"execution_started": True,
                                           "executor_returned": False}
        self.assertEqual(OscHooks._h6_morning_shadow_status(), "unknown")
        OscHooks._STATE["morning_cash"] = {"execution_started": True,
                                           "executor_returned": True}
        self.assertEqual(OscHooks._h6_morning_shadow_status(), "unknown",
                         "executor 已返回但待成交/现金同步缺失仍是 unknown")
        OscHooks._STATE["morning_cash"] = {"shadow_status": "gaveup"}
        self.assertEqual(OscHooks._h6_morning_shadow_status(), "gaveup")


if __name__ == "__main__":
    unittest.main(verbosity=2)
