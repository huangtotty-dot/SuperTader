# -*- coding: utf-8 -*-
"""OSC 自动盘控制台可观测性单测（2026-12-21）。

覆盖：
  C1 纯格式化（倒计时/金额/下一动作/状态行/启动计划）
  C2 调度表与启动总览（开关/参数/时间表顺序）
  C3 自适应状态行节拍（动作窗每 bar / 静默每5分钟 / 状态变化立即输出）
  C4 预筛进度回调（真实 premarket_candidates + hooks.prepare 转发）
  C5 交易结果人读摘要与午休/收盘阶段提示
全部离线，不联网、不下单、不改账本。
"""
import csv
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "execution" / "auto")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from oversold_gap_confirm import console_status as CS  # noqa: E402
from oversold_gap_confirm import hooks, prescreen  # noqa: E402


class _RT:
    def __init__(self, params=None, book_dir=""):
        self.book_dir = str(book_dir)
        self.params = {
            "osc_enabled": True, "osc_sell_enabled": True,
            "osc_backfill_enabled": True, "osc_preplace_probe_enabled": True,
            "osc_full_hold_shadow_enabled": True, "osc_pack_v2": "1",
            "osc_top_n": 4, "osc_single_budget": 100000.0,
            "osc_daily_budget": 400000.0, "osc_cash_headroom": 0.95,
            "osc_backfill_first_hhmm": 1008, "osc_backfill_interval_min": 6,
            "osc_backfill_rounds": 2, "osc_backfill_deadline_hhmm": 1020,
            "osc_morning_sell_time_hhmm": 1000, "osc_sell_time_hhmm": 1450,
            "osc_exit_shadow_time_hhmm": 1457,
        }
        self.params.update(params or {})
        self.logs = []
        self.audits = []

    def param(self, key, default=None):
        return self.params.get(key, default)

    def is_live(self, context):
        return True

    def audit(self, rec):
        self.audits.append(rec)

    def log(self, msg):
        self.logs.append(str(msg))


class _Ctx:
    def __init__(self, cctx=None):
        self.account = "TEST-ACCOUNT"
        if cctx is not None:
            self._osc_console_ctx = cctx


class TestConsoleFormat(unittest.TestCase):
    def test_format_helpers(self):
        self.assertEqual(CS.fmt_hhmm(dt.time(9, 31)), "09:31")
        self.assertEqual(CS.fmt_duration(5), "5秒")
        self.assertEqual(CS.fmt_duration(65), "1分05秒")
        self.assertEqual(CS.fmt_duration(3725), "1小时02分")
        self.assertEqual(CS.fmt_money(12345.6), "1.23万")
        self.assertEqual(CS.fmt_money(999.4), "999")
        self.assertEqual(CS.fmt_money(None), "--")
        self.assertEqual(CS.fmt_money(float("nan")), "--")

    def test_next_action_countdown_and_pending_after_time(self):
        now = dt.datetime(2026, 12, 21, 9, 50, 0)
        actions = CS.sort_actions([
            CS.make_action(dt.time(10, 0), "买侧", False, "buy"),
            CS.make_action(dt.time(9, 31), "预筛检查", True, "prepare"),
        ])
        text, action = CS.next_action(actions, now)
        self.assertEqual(action["key"], "buy")
        self.assertIn("10:00 买侧", text)
        self.assertIn("还有10分00秒", text)
        late = dt.datetime(2026, 12, 21, 10, 1, 0)
        text2, _ = CS.next_action(actions, late)
        self.assertIn("已到点/待处理", text2)
        done = [dict(a, done=True) for a in actions]
        self.assertEqual(CS.next_action(done, now)[0], "今日时点任务已完成")

    def test_status_line_rendering(self):
        now = dt.datetime(2026, 12, 21, 13, 42, 10)
        line = CS.render_status_line(
            now, phase="持仓监控", positions=6, pending=1, spares=2,
            done_text="预筛已 早盘卖已 买侧已 补单0/2 收盘卖待",
            next_text="14:50 收盘卖（还有1小时07分）", cash=123456.0,
            watcher_alive=True, bar_count=18, account_positions=7, regime="range")
        for token in ("13:42:10 [状态]", "阶段:持仓监控", "策略持仓6 挂单1 候补2",
                      "账户持仓7", "现金:12.35万", "watcher:正常", "bar:18只",
                      "大盘:range", "下一动作:14:50 收盘卖", "进度:预筛已"):
            self.assertIn(token, line)

    def test_buy_sell_human_summary_no_json_blob(self):
        buy = hooks._console_buy_summary(
            {"picks": [{"code": "600001"}], "buys": [{"filled_qty": 500}]},
            {"buys_planned": 1, "buys_placed": 1, "rejected_count": 0,
             "cancelled_count": 0, "expired_count": 0, "deferred_count": 0,
             "cash_before": 123456.0})
        self.assertIn("选中 1只", buy)
        self.assertIn("成交 500股", buy)
        self.assertNotIn("{", buy)
        sell = hooks._console_sell_summary(
            "10:00 早盘冲高卖",
            {"sells_planned": 7, "sells_placed": 1, "sells_filled": 0,
             "rejected_count": 0, "cancelled_count": 0, "order_expired_count": 0,
             "error_count": 0, "pop_count": 1, "stop_count": 0,
             "horizon_expired_count": 0, "open_before": 7, "open_after": 7,
             "notional_placed": 2315.0})
        self.assertIn("计划 7只", sell)
        self.assertIn("触发pop 1", sell)
        self.assertIn("持仓 7→7", sell)
        self.assertNotIn("{", sell)


class TestConsoleScheduleAndStartup(unittest.TestCase):
    def setUp(self):
        hooks.reset_day("2026-12-21")
        hooks._STATE["prepare"] = True
        self.rt = _RT()
        self._p = mock.patch.object(hooks, "sell_codes", return_value=["600001", "600002"])
        self._p.start()
        self.addCleanup(self._p.stop)
        self.addCleanup(hooks.reset_day, "2026-12-21")

    def test_schedule_contains_today_timeline(self):
        acts = hooks._console_schedule(self.rt)
        keys = [a["key"] for a in acts]
        self.assertEqual(keys[:3], ["prepare", "probe_plan", "full_hold_plan"])
        self.assertIn("morning", keys)
        self.assertIn("buy", keys)
        self.assertEqual([k for k in keys if k.startswith("backfill")],
                         ["backfill0", "backfill1"])
        self.assertEqual(keys[-2:], ["sell", "shadow_final"])
        times = [a["hhmm"] for a in acts]
        self.assertEqual(times[:3], ["09:31", "09:31", "09:31"])
        self.assertIn("10:08", times)
        self.assertIn("10:14", times)
        self.assertIn("14:50", times)

    def test_startup_lines_show_switches_params_and_ordered_plan(self):
        lines = hooks.console_startup_lines(
            self.rt, dt.datetime(2026, 12, 21, 9, 25), "2026-12-21",
            context=_Ctx({"watcher_alive": True, "log_file": "E:/x/strategy.log"}),
            symbols_n=18)
        text = "\n".join(lines)
        self.assertIn("今日运行计划 2026-12-21", text)
        self.assertIn("模式:LIVE", text)
        self.assertIn("订阅:18只", text)
        self.assertIn("策略持仓:2只", text)
        self.assertIn("买侧=开", text)
        self.assertIn("补单=开(2轮)", text)
        self.assertIn("早盘卖目标=-0.50%", text)
        self.assertIn("watcher:正常", text)
        self.assertIn("09:31", text)
        self.assertIn("10:20", text)
        self.assertIn("14:50", text)
        self.assertLess(text.index("10:20"), text.index("14:50"),
                        "补单截止应排在 14:50 收盘卖之前")

    def test_disabled_strategy_prints_off_notice(self):
        hooks._STATE["console_opened"] = False
        rt = _RT({"osc_enabled": False})
        lines = hooks.console_startup_lines(rt, dt.datetime(2026, 12, 21, 9, 25),
                                            "2026-12-21", context=_Ctx())
        self.assertEqual(len(lines), 1)
        self.assertIn("策略开关关闭", lines[0])


class TestConsoleStatusCadence(unittest.TestCase):
    def setUp(self):
        hooks.reset_day("2026-12-21")
        hooks._STATE["prepare"] = True
        self.rt = _RT()
        self.ctx = _Ctx({"cash": 123456.0, "watcher_alive": True, "bar_symbols": 18,
                         "regime": "range", "account_positions": 7})
        self._p = mock.patch.object(hooks, "sell_codes", return_value=["600001", "600002"])
        self._p.start()
        self.addCleanup(self._p.stop)
        self.addCleanup(hooks.reset_day, "2026-12-21")

    def _tick(self, hh, mm, ss=0):
        now = dt.datetime(2026, 12, 21, hh, mm, ss)
        hooks._console_tick(self.rt, self.ctx, now, "2026-12-21", now.time(), True)

    def test_active_window_every_bar_quiet_every_5min_and_state_change(self):
        self._tick(9, 35)
        self._tick(9, 36)
        self.assertEqual(len(self.rt.logs), 2, "09:30-10:20 动作窗应每根bar输出")
        self.assertIn("[状态]", self.rt.logs[0])
        self.assertIn("阶段:早盘监控", self.rt.logs[0])
        self.assertIn("策略持仓2 挂单0 候补0", self.rt.logs[0])
        self.assertIn("现金:12.35万", self.rt.logs[0])
        self.assertIn("watcher:正常", self.rt.logs[0])
        self.assertIn("下一动作:10:00 早盘冲高卖", self.rt.logs[0])

        hooks.reset_day("2026-12-21")
        hooks._STATE["prepare"] = True
        hooks._STATE["morning"] = True
        hooks._STATE["buy"] = True
        self.rt.logs.clear()
        self._tick(10, 25)
        self.assertEqual(len(self.rt.logs), 1, "静默窗口进入新5分钟桶应输出")
        self.assertIn("阶段:持仓监控", self.rt.logs[-1])
        self._tick(10, 26)
        self.assertEqual(len(self.rt.logs), 1, "同5分钟桶且状态未变不重复刷屏")
        self._tick(10, 30)
        self.assertEqual(len(self.rt.logs), 2, "跨5分钟桶应再次输出")
        hooks._STATE["pending"] = [{"code": "600001"}]
        self._tick(10, 31)
        self.assertEqual(len(self.rt.logs), 3, "状态变化应立即输出")
        self.assertIn("挂单1", self.rt.logs[-1])

    def test_console_tick_no_output_when_disabled_or_inactive(self):
        rt = _RT({"osc_enabled": False})
        now = dt.datetime(2026, 12, 21, 9, 35)
        hooks._console_tick(rt, self.ctx, now, "2026-12-21", now.time(), True)
        self.assertEqual(rt.logs, [])

    def test_on_bar_prints_console_open_and_status_without_trading(self):
        hooks._STATE["morning"] = True
        hooks._STATE["buy"] = True
        hooks._STATE["sell"] = True
        with mock.patch.object(hooks, "try_morning_sell") as ms, \
                mock.patch.object(hooks, "try_buy") as tb, \
                mock.patch.object(hooks, "try_sell") as ts, \
                mock.patch.object(hooks, "try_cash_relay", return_value=0):
            now = dt.datetime(2026, 12, 21, 10, 25)
            hooks.on_bar(self.rt, self.ctx, now, "2026-12-21", now.time())
        ms.assert_not_called()
        tb.assert_not_called()
        ts.assert_not_called()
        self.assertTrue(any("进入连续竞价监控" in line for line in self.rt.logs))
        self.assertTrue(any("[状态]" in line and "策略持仓2" in line for line in self.rt.logs))


class _ProgressSandbox(unittest.TestCase):
    CAL = ["2026-12-%02d" % (d + 1) for d in range(25)]
    TODAY = "2026-12-28"

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="osc_console_")
        fp = os.path.join(self._tmp, "industry_map.csv")
        with open(fp, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["代码", "名称", "行业名称"])
            w.writerows([("600101", "半导一", "半导体"), ("600102", "半导二", "半导体"),
                         ("600103", "半导三", "半导体"), ("600100", "半导超跌", "半导体")])
        self._old = (prescreen._INDUSTRY_MAP_FP, prescreen.sym2board_map,
                     prescreen._calendar_trading_days)
        prescreen._INDUSTRY_MAP_FP = fp
        prescreen.sym2board_map = lambda: {}
        prescreen._calendar_trading_days = lambda: list(self.CAL)
        self.addCleanup(self._restore)
        self.addCleanup(hooks.reset_day, self.TODAY)

    def _restore(self):
        (prescreen._INDUSTRY_MAP_FP, prescreen.sym2board_map,
         prescreen._calendar_trading_days) = self._old

    def _frame(self, closes):
        return pd.DataFrame({"date": self.CAL[:len(closes)], "close": closes})

    def _provider(self):
        up = [10.0 + 0.1 * i for i in range(25)]
        up[-1] = up[-2] * 1.10
        down = [20.0 - 0.1 * i for i in range(25)]
        frame = self._frame

        class _P:
            def daily_many(self, codes, days=40):
                data = {"600101": frame(up), "600102": frame(up),
                        "600103": frame(up), "600100": frame(down)}
                return {c: data[c] for c in codes if c in data}
        return _P()

    def test_real_prescreen_emits_progress_and_finishes(self):
        msgs = []
        stats = {}
        out = prescreen.premarket_candidates(
            1, self.TODAY, provider=self._provider(), full_market=True,
            stats=stats, progress=msgs.append)
        self.assertIn("600100", out)
        text = "\n".join(msgs)
        self.assertIn("[OSC][进度] 预筛: 宇宙 4 只", text)
        self.assertIn("日线 4/4", text)
        self.assertIn("昨收新鲜度", text)
        self.assertIn("热门板块", text)
        self.assertEqual(stats.get("fresh"), 4)

    def test_hooks_prepare_forwards_progress_to_rt_log(self):
        rt = _RT(book_dir=self._tmp)
        captured = []

        def fake_premarket(top_n, date=None, provider=None, full_market=True,
                           stats=None, progress=None):
            if progress:
                progress("[OSC][进度] 预筛: 测试进度 1/1")
            return {"600001": {"prev_close": 9.0, "ma20": 10.0,
                               "board": "测试", "name": "测试"}}

        with mock.patch.object(hooks.prescreen, "premarket_candidates",
                               side_effect=fake_premarket):
            hooks.prepare(rt, None, None, self.TODAY)
        self.assertTrue(any("[OSC][进度] 预筛: 测试进度" in line for line in rt.logs))


class TestConsoleSessionMarkers(unittest.TestCase):
    def test_lunch_close_resume_lines(self):
        rt = _RT()
        now = dt.datetime(2026, 12, 21, 11, 31)
        with mock.patch.object(hooks, "sell_codes", return_value=["600001"]):
            lunch = hooks.console_session_line(rt, now, "2026-12-21", "lunch")
            close = hooks.console_session_line(rt, now, "2026-12-21", "close")
            resume = hooks.console_session_line(rt, now, "2026-12-21", "resume")
        self.assertIn("午间休市", lunch)
        self.assertIn("收盘", close)
        self.assertIn("策略持仓 1 只", close)
        self.assertIn("恢复盘中监控", resume)
        self.assertEqual(hooks.console_session_line(_RT({"osc_enabled": False}),
                                                    now, "2026-12-21", "lunch"), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
