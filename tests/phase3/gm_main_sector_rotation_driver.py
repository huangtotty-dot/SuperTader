# -*- coding: utf-8 -*-
"""板块轮动掘金入口（gm_main_sector_rotation）的**离线段驱动**。

由 `test_gm_main_sector_rotation` 以独立子进程调用（文件名不是 test_*.py ⇒ 不被
unittest discovery 收录）：

  · 在导入真实策略模块前把 `gm` / `gm.api` 换成进程内假件（不依赖宿主解释器
    是否安装 GM SDK，也不把假件留在全量回归共享进程的 `sys.modules` 中）；
  · 业务用例（解析、代码/symbol 转换、5 槽 × 20% 上限、整手、先卖后买、
    跳过已持仓、pending 防重复消费）在子进程内用 unittest 真执行；
  · 未授权真实 GM 调用（order_volume/current/subscribe/run/...）默认抛错并计数；
  · SUPERTRADER_ROOT / DEFAULT_ROOT / pending / slot_ledger / events 全部落在
    独立 TemporaryDirectory 沙箱，结束后显式关闭 `_SDK_POOL` 并清理沙箱；
  · 最后输出一行 `RESULT <json>` 供父测试断言（含退出码/线程/沙箱清理证据）。

不下单、不连终端、不写生产目录（`t_io/state/sector_rotation_ma5/`）。
"""
from __future__ import print_function

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = os.environ.get("SMOKE_ROOT") or r"E:\superTrader"
TMP = tempfile.mkdtemp(prefix="gm_srot_smoke_")

# 沙箱根：模块 import 时读取 SUPERTRADER_ROOT 生成 DEFAULT_ROOT / _ROOT_DIR。
# 真实仓根另行显式加到 sys.path，供 strategies.sector_rotation_ma5 正常导入。
os.environ["SUPERTRADER_ROOT"] = TMP

# ── 进程内假 gm.api（必须先于策略模块导入）──
gm_pkg = types.ModuleType("gm")
gm_api = types.ModuleType("gm.api")
gm_pkg.__path__ = []
gm_pkg.api = gm_api
for _k, _v in {
    "MODE_LIVE": 1, "MODE_BACKTEST": 2,
    "OrderSide_Buy": 1, "OrderSide_Sell": 2,
    "OrderType_Limit": 2, "OrderType_Market": 1,
    "PositionEffect_Open": 1, "PositionEffect_Close": 2,
    "PositionSide_Long": 1,
}.items():
    setattr(gm_api, _k, _v)

_unauthorized = []


def _fail_closed(name):
    def _f(*args, **kwargs):
        _unauthorized.append({"fn": name, "nargs": len(args),
                              "kwargs": sorted(str(k) for k in kwargs)})
        raise AssertionError("unauthorized real GM SDK call in offline test: %s" % name)
    return _f


for _name in ("order_volume", "current", "subscribe", "run", "get_instruments",
              "history_n", "history", "get_orders", "order_cancel", "order_cancel_all",
              "get_position", "get_cash", "set_token", "set_serv_addr", "schedule", "timer"):
    setattr(gm_api, _name, _fail_closed(_name))

sys.modules["gm"] = gm_pkg
sys.modules["gm.api"] = gm_api
sys.path.insert(0, ROOT)

from execution.auto import gm_main_sector_rotation as M  # noqa: E402

DEFAULT_ROOT_IN_SANDBOX = str(M.DEFAULT_ROOT) == str(Path(TMP))


class TestParsing(unittest.TestCase):
    def test_parse_positions_and_cash(self):
        pos = M.parse_positions([
            {"symbol": "SHSE.600001", "volume": 200, "available": 100, "vwap": 10.0},
            {"symbol": "SZSE.000002", "volume": 0, "available": 0, "vwap": 5.0},
            {"symbol": "SZSE.300003", "volume": 100, "available": 100, "vwap": 20.0},
        ])
        self.assertEqual(set(pos), {"600001", "300003"})
        self.assertEqual(pos["600001"]["available"], 100)
        cash = M.parse_cash({"available": 5000, "nav": None})
        self.assertEqual(cash["available"], 5000)
        self.assertIsNone(cash["nav"])
        total = M.compute_total_capital(cash, pos, {"600001": 12.0, "300003": 20.0})
        self.assertAlmostEqual(total, 5000 + 200 * 12.0 + 100 * 20.0)
        self.assertEqual(M.compute_total_capital({"available": 1, "nav": 123456}, pos, {}), 123456)

    def test_code_symbol_roundtrip(self):
        self.assertEqual(M._code_to_gm("600001"), "SHSE.600001")
        self.assertEqual(M._code_to_gm("300001"), "SZSE.300001")
        self.assertEqual(M._gm_to_code("SHSE.600001"), "600001")


class TestOpenExecution(unittest.TestCase):
    def setUp(self):
        self.root = Path(TMP)
        self.today = "2026-12-28"
        state = self.root / M.STATE_REL
        if state.exists():
            shutil.rmtree(state, ignore_errors=True)
        # pending: 1 sell + 6 buys
        pending = {
            "generated_on": "2026-12-25", "consumed_on": None,
            "sell": ["600001"],
            "buy": [{"code": f"60010{i}", "board_rank": 1, "ret1": 9.0 + i * 0.1}
                    for i in range(1, 7)],
        }
        state.mkdir(parents=True, exist_ok=True)
        (state / "pending.json").write_text(
            json.dumps(pending, ensure_ascii=False), encoding="utf-8")
        # 交易主流程测试不推真实飞书：成交通知单独在 core.sector_rotation_alert 单测覆盖
        self.alert_calls = []
        self._alert_patch = mock.patch.object(
            M, "_notify_trade_alert",
            lambda rows, **kw: (self.alert_calls.append((rows, kw)), {"sent": False, "reason": "test_stub"})[1])
        self._alert_patch.start()
        self.addCleanup(self._alert_patch.stop)

    def test_open_orders_5_slots_and_20pct_cap(self):
        calls, subs = [], []
        acct = mock.Mock()
        acct.cash.return_value = {"available": 1_000_000.0, "nav": 1_000_000.0}
        acct.positions.return_value = [
            {"symbol": "SHSE.600001", "volume": 1000, "available": 1000, "vwap": 10.0},
            {"symbol": "SHSE.600101", "volume": 1000, "available": 1000, "vwap": 10.0},
        ]

        class Ctx:
            def __init__(self):
                self.account = lambda: acct
                self.now = datetime(2026, 12, 28, 9, 31)

        ctx = Ctx()

        def fake_order_volume(**kw):
            calls.append(kw)
            return [{"id": "oid-%d" % len(calls), "status": 3,
                     "volume": kw.get("volume"), "filled_volume": kw.get("volume")}]

        def fake_current(symbols=None):
            return [{"symbol": s, "price": 10.0} for s in (symbols or [])]

        def fake_subscribe(**kw):
            subs.append(kw)

        with mock.patch.object(M, "order_volume", side_effect=fake_order_volume), \
             mock.patch.object(M, "current", side_effect=fake_current), \
             mock.patch.object(M, "subscribe", side_effect=fake_subscribe), \
             mock.patch.object(M, "DEFAULT_ROOT", self.root):
            res = M.execute_open_orders(ctx, ctx.now)

        self.assertTrue(res.get("ok"))
        # 已有 1 只持仓（600101 在候选里，应跳过）→ 空槽 4 个；卖出 600001 1 笔 + 买入 3 笔
        sells = [c for c in calls if c["side"] == M.OrderSide_Sell]
        buys = [c for c in calls if c["side"] == M.OrderSide_Buy]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["volume"], 1000)          # available 1000
        # 卖出 600001 后持仓仅 600101（占 1 槽，且候选跳过）→ 空 4 槽买 600102..600105
        self.assertEqual(len(buys), 4)
        # 先卖后买：首笔应为卖出，且所有卖出都在买入之前
        self.assertEqual(calls[0]["side"], M.OrderSide_Sell, "先卖后买：首笔必须是卖出")
        self.assertTrue(all(i < calls.index(buys[0]) for i, c in enumerate(calls)
                            if c["side"] == M.OrderSide_Sell), "卖出必须全部先于买入")
        self.assertTrue(all(c["volume"] % 100 == 0 for c in buys))
        ledger = json.loads((self.root / M.STATE_REL / "slot_ledger.json").read_text(encoding="utf-8"))
        entries = [e for e in ledger["entries"] if e["date"] == self.today]
        self.assertEqual(len(entries), 4)
        for e in entries:
            self.assertLessEqual(e["pct_of_total"], 20.0)
            self.assertLessEqual(e["total_cost"], e["budget_cap_20pct"] + 1e-6)
            self.assertNotEqual(e["code"], "600001")        # 卖出票不买
            self.assertEqual(e["qty"] % 100, 0)
        self.assertLessEqual(len(entries), M.MAX_SLOTS - 1)
        # pending 标记已消费，重复调用不重复下单
        p = json.loads((self.root / M.STATE_REL / "pending.json").read_text(encoding="utf-8"))
        self.assertEqual(p["consumed_on"], self.today)
        with mock.patch.object(M, "order_volume", side_effect=fake_order_volume), \
             mock.patch.object(M, "current", side_effect=fake_current), \
             mock.patch.object(M, "subscribe", side_effect=fake_subscribe), \
             mock.patch.object(M, "DEFAULT_ROOT", self.root):
            res2 = M.execute_open_orders(ctx, ctx.now)
        self.assertEqual(res2.get("skipped"), "already_consumed")


class _FakeCtx:
    def __init__(self, now, disabled=False):
        self.now = now
        self.mode = M.MODE_LIVE
        self._srot_disabled = disabled
        self._srot_scan_done_today = None
        self._srot_scan_tried = set()
        self._srot_executed_today = None
        self._srot_date = None
        self._srot_first_bar_date = None
        self._srot_last_status = None
        self._srot_sold_today = set()
        self._srot_intraday_pending = set()
        self.account = lambda: None


def _read_events(root):
    fp = Path(root) / M.STATE_REL / "events.jsonl"
    if not fp.exists():
        return []
    out = []
    for line in fp.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


class TestScheduling(unittest.TestCase):
    def setUp(self):
        self.root = Path(TMP) / ("sched_" + self._testMethodName)
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_init_registers_all_four_schedule_slots(self):
        calls = []
        ctx = _FakeCtx(datetime(2026, 12, 28, 9, 30))
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
             mock.patch.object(M, "subscribe"), \
             mock.patch.object(M, "_start_heartbeat"), \
             mock.patch.object(M, "schedule", side_effect=lambda **kw: calls.append(kw)):
            M.init(ctx)
        self.assertEqual([c.get("time_rule") for c in calls],
                         ["15:35:00", "16:05:00", "16:35:00", "17:05:00"])
        evs = _read_events(self.root)
        regs = [e for e in evs if e.get("event") == "schedule_registered"]
        self.assertEqual([e.get("slot") for e in regs], ["15:35", "16:05", "16:35", "17:05"])
        self.assertEqual([e.get("event") for e in evs].count("schedule_error"), 0)
        self.assertTrue(all(e.get("strategy_id") == M.STRATEGY_ID for e in regs))

    def test_init_partial_schedule_failure_records_registered_and_failed(self):
        calls = []
        state = {"n": 0}
        ctx = _FakeCtx(datetime(2026, 12, 28, 9, 30))

        def fake_schedule(**kw):
            state["n"] += 1
            if state["n"] == 2:
                raise RuntimeError("slot register boom")
            calls.append(kw)

        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
             mock.patch.object(M, "subscribe"), \
             mock.patch.object(M, "_start_heartbeat"), \
             mock.patch.object(M, "schedule", side_effect=fake_schedule):
            M.init(ctx)
        self.assertEqual(len(calls), 3, "中间失败后仍应继续注册其余槽位")
        evs = _read_events(self.root)
        regs = [e for e in evs if e.get("event") == "schedule_registered"]
        errs = [e for e in evs if e.get("event") == "schedule_error"]
        self.assertEqual([e.get("slot") for e in regs], ["15:35", "16:35", "17:05"])
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0].get("slot"), "16:05")
        self.assertEqual(errs[0].get("time_rule"), "16:05:00")
        self.assertEqual(errs[0].get("error_type"), "RuntimeError")
        self.assertIn("slot register boom", errs[0].get("error", ""))

    def test_init_repairs_stale_pending_before_open(self):
        """2026-12-30：开盘前重启策略 → 按当前代码重扫上一收盘日重建 pending。"""
        state = self.root / M.STATE_REL
        state.mkdir(parents=True, exist_ok=True)
        (state / "pending.json").write_text(json.dumps({
            "generated_on": "2026-12-28", "consumed_on": None, "buy": [], "sell": [],
        }, ensure_ascii=False), encoding="utf-8")
        (state / "scan_latest.json").write_text(json.dumps({
            "as_of": "2026-12-28", "generated_at": "2026-12-28 16:05:00",
        }, ensure_ascii=False), encoding="utf-8")
        calls = []
        ctx = _FakeCtx(datetime(2026, 12, 29, 9, 5))
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
             mock.patch.object(M, "subscribe"), \
             mock.patch.object(M, "_start_heartbeat"), \
             mock.patch.object(M, "schedule"), \
             mock.patch.object(M, "run_daily_scan",
                               side_effect=lambda c, now: calls.append(now) or {"ok": True}):
            M.init(ctx)
        self.assertEqual(calls, [datetime(2026, 12, 28, 15, 35)])
        evs = _read_events(self.root)
        rep = [e for e in evs if e.get("event") == "startup_pending_repair"]
        self.assertEqual(len(rep), 1)
        self.assertEqual(rep[0].get("scan_as_of"), "2026-12-28")
        self.assertTrue(rep[0].get("ok"))

        # 已消费当日 pending / 已过买入窗口 / 非交易日 → 不修复
        for now, consumed in (
                (datetime(2026, 12, 29, 9, 5), "2026-12-29"),
                (datetime(2026, 12, 29, 9, 5), "2026-12-28"),
                (datetime(2026, 12, 29, 9, 50), None),
                (datetime(2026, 12, 27, 9, 5), None)):
            calls.clear()
            (state / "pending.json").write_text(json.dumps({
                "generated_on": "2026-12-28", "consumed_on": consumed, "buy": [], "sell": [],
            }, ensure_ascii=False), encoding="utf-8")
            ctx2 = _FakeCtx(now)
            with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
                 mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
                 mock.patch.object(M, "subscribe"), \
                 mock.patch.object(M, "_start_heartbeat"), \
                 mock.patch.object(M, "schedule"), \
                 mock.patch.object(M, "run_daily_scan",
                                   side_effect=lambda c, n: calls.append(n) or {"ok": True}):
                M.init(ctx2)
            self.assertEqual(calls, [], "now=%s consumed=%s 不应触发修复" % (now, consumed))


class TestTradeAlertHook(unittest.TestCase):
    """2026-12-30：实际成交回调（status=3）推飞书成交通知（实际量价）。"""

    def setUp(self):
        self.root = Path(TMP) / ("alert_" + self._testMethodName)
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
        state = self.root / M.STATE_REL
        state.mkdir(parents=True, exist_ok=True)
        (state / "pending.json").write_text(json.dumps({
            "generated_on": "2026-12-29", "consumed_on": "2026-12-30",
            "buy": [{"code": "601665", "name": "齐鲁银行", "board": "金融",
                     "strategy": "defense_weak", "slot_no": 1}],
            "sell": [], "sell_reasons": {},
        }, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_order_filled_pushes_trade_alert_with_actual_price(self):
        calls = []

        class Ctx:
            now = datetime(2026, 12, 30, 9, 30, 59)

        order = {"symbol": "SHSE.601665", "side": M.OrderSide_Buy, "status": 3,
                 "volume": 13800, "filled_vwap": 7.07, "id": "oid-1"}
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "subscribe"), \
             mock.patch.object(M, "_notify_trade_alert",
                               side_effect=lambda rows, **kw: calls.append((rows, kw)) or {"sent": True}):
            M.on_order_status(Ctx(), order)
        self.assertEqual(len(calls), 1)
        rows, kw = calls[0]
        self.assertEqual(rows[0]["code"], "601665")
        self.assertEqual(rows[0]["name"], "齐鲁银行")
        self.assertEqual(rows[0]["board"], "金融")
        self.assertEqual(rows[0]["strategy"], "defense_weak")
        self.assertEqual(rows[0]["side"], "BUY")
        self.assertEqual(rows[0]["qty"], 13800)
        self.assertEqual(rows[0]["price"], 7.07)
        self.assertEqual(kw.get("date"), "2026-12-30")
        self.assertEqual(kw.get("executed_at"), "09:30:59")
        self.assertEqual(kw.get("source"), "订单成交")

    def test_partial_or_pending_status_no_alert(self):
        calls = []

        class Ctx:
            now = datetime(2026, 12, 30, 9, 30, 59)

        order = {"symbol": "SHSE.601665", "side": M.OrderSide_Buy, "status": 1,
                 "volume": 13800, "filled_vwap": 0, "id": "oid-1"}
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "subscribe"), \
             mock.patch.object(M, "_notify_trade_alert",
                               side_effect=lambda rows, **kw: calls.append((rows, kw)) or {"sent": True}):
            M.on_order_status(Ctx(), order)
        self.assertEqual(calls, [])


class TestWeakOffenseRuntime(unittest.TestCase):
    """2026-12-30 v1.13：弱势区进攻保守仓位（weak_offense）执行与恢复清仓。"""

    def setUp(self):
        self.root = Path(TMP) / ("weakoff_" + self._testMethodName)
        shutil.rmtree(self.root, ignore_errors=True)
        (self.root / M.STATE_REL).mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_execute_weak_offense_separate_5pct_budget(self):
        state = self.root / M.STATE_REL
        pending = {
            "generated_on": "2026-12-25", "consumed_on": None, "sell": [], "sell_reasons": {},
            "buy": [{"code": "600019", "name": "测试弱区进攻", "board": "A", "board_rank": 1,
                     "ret1": 9.0, "strategy": "weak_offense", "weak_offense": True,
                     "relaxed_only": True, "core": False}],
        }
        (state / "pending.json").write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
        calls = []

        def fake_order_volume(**kw):
            calls.append(kw)
            return [{"id": "oid-1", "status": 3, "volume": kw.get("volume")}]

        acct = mock.Mock()
        acct.cash.return_value = {"available": 1_000_000.0, "nav": 1_000_000.0}
        acct.positions.return_value = []

        class Ctx:
            now = datetime(2026, 12, 28, 9, 31)
            account = lambda self: acct

        ctx = Ctx()
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "order_volume", side_effect=fake_order_volume), \
             mock.patch.object(M, "current", side_effect=lambda symbols=None: [
                 {"symbol": s, "price": 10.0} for s in (symbols or [])]), \
             mock.patch.object(M, "subscribe"), \
             mock.patch.object(M, "_notify_trade_alert", return_value={"sent": False, "reason": "test"}):
            res = M.execute_open_orders(ctx, ctx.now)
        self.assertTrue(res.get("ok"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["symbol"], "SHSE.600019")
        qty = int(calls[0]["volume"])
        self.assertGreater(qty, 0)
        self.assertEqual(qty % 100, 0)
        # 5% 单独预算：含费成本 <= 总资金 * 5%
        self.assertLessEqual(qty * round(10.0 * 1.02, 2) * (1 + 0.0000954), 50000.0 + 0.01)
        ledger = json.loads((state / "slot_ledger.json").read_text(encoding="utf-8"))
        ent = [e for e in ledger["entries"] if e["code"] == "600019"][0]
        self.assertEqual(ent["strategy"], "weak_offense")
        self.assertAlmostEqual(ent["budget_cap_20pct"], 50000.0, places=2)
        self.assertLessEqual(ent["total_cost"], 50000.0 + 0.01)

    def test_daily_scan_weak_offense_recover_sell_on_comp40(self):
        state = self.root / M.STATE_REL
        (state / "slot_ledger.json").write_text(json.dumps({"entries": [
            {"date": "2026-12-25", "code": "600019", "slot": 1, "qty": 1000,
             "strategy": "weak_offense", "board": "A"}]}, ensure_ascii=False), encoding="utf-8")
        snap = {"ok": True, "positions": {"600019": {"qty": 1000, "available": 1000}},
                "cash": {"available": 900000.0, "nav": 1000000.0}}
        res = {"as_of": "2026-12-28", "version": "sector-rotation-ma5-v1.13",
               "signals": [], "top_boards": [], "diagnostics": {"weak_paused": False},
               "sentiment": {"comp": 50.0, "zone": "stable", "weak_paused": False},
               "offensive_signals": [], "launch_signals": [], "sentiment_blocked_signals": [],
               "weak_offense_signals": []}

        class Ctx:
            now = datetime(2026, 12, 28, 15, 35)
            account = lambda self: None

        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "run_scan", return_value=res), \
             mock.patch.object(M, "_account_snapshot", return_value=snap):
            out = M.run_daily_scan(Ctx(), datetime(2026, 12, 28, 15, 35))
        self.assertTrue(out.get("ok"))
        pending = json.loads((state / "pending.json").read_text(encoding="utf-8"))
        self.assertIn("600019", pending["sell"])
        self.assertEqual(pending["sell_reasons"]["600019"], "weak_offense_recover_comp_ge_40")
        self.assertTrue(pending["weak_offense"]["enabled"])
        self.assertEqual(pending["weak_offense"]["max_positions"], 1)
        self.assertAlmostEqual(pending["weak_offense"]["slot_pct"], 0.05)


class TestSchedScanCallbacks(unittest.TestCase):
    def setUp(self):
        self.root = Path(TMP) / ("sched_scan_" + self._testMethodName)
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_sched_scan_enters_calls_once_and_finishes(self):
        ctx = _FakeCtx(datetime(2026, 12, 28, 15, 35))
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "run_daily_scan", return_value={"ok": True, "signals": 2,
                                                                   "pending_sell": ["600001"]}) as scan:
            M._sched_scan(ctx)
        self.assertEqual(scan.call_count, 1)
        self.assertEqual(ctx._srot_scan_done_today, "2026-12-28")
        evs = _read_events(self.root)
        enter = [e for e in evs if e.get("event") == "sched_scan_enter"]
        finish = [e for e in evs if e.get("event") == "sched_scan_finish"]
        self.assertEqual(len(enter), 1)
        self.assertEqual(enter[0].get("slot"), "15:35")
        self.assertEqual(enter[0].get("today"), "2026-12-28")
        self.assertEqual(len(finish), 1)
        self.assertTrue(finish[0].get("ok"))
        self.assertEqual(finish[0].get("reason"), "ok")
        self.assertEqual(finish[0].get("cache_as_of"), "2026-12-28")
        self.assertIn("elapsed_ms", finish[0])

    def test_sched_scan_disabled_skip(self):
        ctx = _FakeCtx(datetime(2026, 12, 28, 15, 35), disabled=True)
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "run_daily_scan") as scan:
            M._sched_scan(ctx)
        self.assertEqual(scan.call_count, 0)
        evs = _read_events(self.root)
        skip = [e for e in evs if e.get("event") == "sched_scan_skip"]
        self.assertEqual(len(skip), 1)
        self.assertEqual(skip[0].get("reason"), "disabled")
        self.assertFalse([e for e in evs if e.get("event") == "sched_scan_finish"])

    def test_sched_scan_already_done_skip(self):
        ctx = _FakeCtx(datetime(2026, 12, 28, 16, 5))
        ctx._srot_scan_done_today = "2026-12-28"
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "run_daily_scan") as scan:
            M._sched_scan(ctx)
        self.assertEqual(scan.call_count, 0)
        evs = _read_events(self.root)
        skip = [e for e in evs if e.get("event") == "sched_scan_skip"]
        self.assertEqual(len(skip), 1)
        self.assertEqual(skip[0].get("reason"), "already_done")
        self.assertEqual(skip[0].get("slot"), "16:05")

    def test_sched_scan_exception_records_error_type(self):
        ctx = _FakeCtx(datetime(2026, 12, 28, 16, 35))
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "run_daily_scan", side_effect=RuntimeError("boom scan")):
            M._sched_scan(ctx)
        evs = _read_events(self.root)
        err = [e for e in evs if e.get("event") == "sched_scan_error"]
        self.assertEqual(len(err), 1)
        self.assertEqual(err[0].get("error_type"), "RuntimeError")
        self.assertIn("boom scan", err[0].get("error", ""))
        self.assertEqual(err[0].get("slot"), "16:35")
        self.assertIsNone(ctx._srot_scan_done_today)


class TestRunDailyScanResults(unittest.TestCase):
    def setUp(self):
        self.root = Path(TMP) / ("scan_" + self._testMethodName)
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
        self.ctx = _FakeCtx(datetime(2026, 12, 28, 15, 35))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_scan_ok_writes_pending_and_scan_latest_with_diagnostics(self):
        res = {"as_of": "2026-12-28", "signals": [{"code": "600001"}],
               "top_boards": [{"board": "医药"}], "diagnostics": {"n_final": 1},
               "sentiment": {"comp": 50.0, "zone": "stable"}, "version": "test-v"}
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
             mock.patch.object(M, "run_scan", return_value=res):
            out = M.run_daily_scan(self.ctx, self.ctx.now)
        self.assertTrue(out.get("ok"))
        sdir = self.root / M.STATE_REL
        self.assertTrue((sdir / "pending.json").exists())
        self.assertTrue((sdir / "scan_latest.json").exists())
        latest = json.loads((sdir / "scan_latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest.get("as_of"), "2026-12-28")
        evs = _read_events(self.root)
        ok = [e for e in evs if e.get("event") == "scan_ok"]
        self.assertEqual(len(ok), 1)
        self.assertEqual(ok[0].get("reason"), "ok")
        self.assertEqual(ok[0].get("cache_as_of"), "2026-12-28")
        self.assertEqual(ok[0].get("diagnostics"), {"n_final": 1})

    def test_scan_latest_persists_reference_fields_without_mixing_orders(self):
        """2026-12-29 回归：scan_latest 必须原样持久化 launch/offensive/fail_reasons；
        pending.buy 只能来自防御正式 signals，参考候选不得混入下单队列。"""
        res = {
            "as_of": "2026-12-28", "version": "sector-rotation-ma5-v1.12",
            "signals": [{"code": "601398", "strategy": "defense_weak", "defense": True}],
            "offensive_signals": [{"code": "600019", "ret1": 9.5, "board_rank": 1}],
            "launch_signals": [{
                "code": "600019", "ret1": 6.0, "board_rank": 1, "stage": "launch",
                "fail_reasons": ["触发: 板块当日涨幅 1.51% < 2%",
                                 "精选: 个股当日涨幅 6.00% < 8%"],
            }],
            "top_boards": [{"board": "医药"}],
            "diagnostics": {"n_final": 1, "weak_paused": True,
                            "n_offensive": 1, "n_launch": 1},
            "sentiment": {"comp": 25.0, "zone": "weak", "weak_paused": True},
        }
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
             mock.patch.object(M, "run_scan", return_value=res):
            out = M.run_daily_scan(self.ctx, self.ctx.now)
        self.assertTrue(out.get("ok"))
        sdir = self.root / M.STATE_REL
        latest = json.loads((sdir / "scan_latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest.get("offensive_signals"), res["offensive_signals"])
        self.assertEqual(latest.get("launch_signals"), res["launch_signals"])
        self.assertEqual(latest["launch_signals"][0]["fail_reasons"],
                         res["launch_signals"][0]["fail_reasons"])
        self.assertNotIn("config", latest)
        pending = json.loads((sdir / "pending.json").read_text(encoding="utf-8"))
        self.assertEqual([x["code"] for x in pending["buy"]], ["601398"],
                         "pending.buy 只能取正式 signals，不能混入 offensive/launch")
        self.assertEqual(pending["buy"][0]["strategy"], "defense_weak")

    def test_scan_ok_writes_history_archive_and_index(self):
        """2026-12-29：每次收盘扫描按日期归档 history/{date}.json + index.json（供 UI 选日期复盘）。"""
        res = {"as_of": "2026-12-28", "signals": [{"code": "600001"}],
               "top_boards": [{"board": "医药"}], "diagnostics": {"n_final": 1},
               "sentiment": {"comp": 50.0, "zone": "stable"}, "version": "test-v",
               "offensive_signals": [], "launch_signals": [],
               "sentiment_blocked_signals": []}
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
             mock.patch.object(M, "run_scan", return_value=res):
            out = M.run_daily_scan(self.ctx, self.ctx.now)
        self.assertTrue(out.get("ok"))
        hdir = self.root / M.STATE_REL / "history"
        day = json.loads((hdir / "2026-12-28.json").read_text(encoding="utf-8"))
        self.assertEqual(day.get("schema"), "sector-rotation-history.v1")
        self.assertEqual(day.get("date"), "2026-12-28")
        self.assertEqual(day["scan"]["top_boards"], [{"board": "医药"}])
        self.assertNotIn("config", day["scan"])
        self.assertEqual([x["code"] for x in day["pending"]["buy"]], ["600001"])
        idx = json.loads((hdir / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(idx.get("dates"), ["2026-12-28"])
        self.assertEqual(idx.get("latest"), "2026-12-28")

    def test_scan_slot_plan_preview_marks_selected_and_unfilled(self):
        """2026-12-29：扫描时用账户快照预测 5 槽分配，标注哪几只占槽、其余为什么没占上。"""
        res = {"as_of": "2026-12-28",
               "signals": [{"code": f"60000{i}", "board": f"B{i}"} for i in range(1, 7)],
               "top_boards": [{"board": "医药"}], "diagnostics": {"n_final": 6},
               "sentiment": {"comp": 50.0, "zone": "stable"}, "version": "test-v",
               "offensive_signals": [], "launch_signals": [],
               "sentiment_blocked_signals": []}
        snap = {"ok": True, "positions": {},
                "cash": {"available": 1_000_000.0, "nav": 1_000_000.0}}
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value=snap), \
             mock.patch.object(M, "_last_close_for_plan", return_value=10.0), \
             mock.patch.object(M, "run_scan", return_value=res):
            out = M.run_daily_scan(self.ctx, self.ctx.now)
        self.assertTrue(out.get("ok"))
        sdir = self.root / M.STATE_REL
        pending = json.loads((sdir / "pending.json").read_text(encoding="utf-8"))
        sp = pending.get("slot_plan") or {}
        self.assertTrue(sp.get("available"))
        self.assertEqual([o["code"] for o in sp["orders"]],
                         ["600001", "600002", "600003", "600004", "600005"])
        self.assertEqual([o["slot"] for o in sp["orders"]], [1, 2, 3, 4, 5])
        audit = sp["audit"]
        self.assertTrue(audit["600001"]["selected"])
        self.assertEqual(audit["600001"]["slot"], 1)
        self.assertFalse(audit["600006"]["selected"])
        self.assertEqual(audit["600006"]["status"], "slots_full")
        self.assertIn("槽位已满", audit["600006"]["reason"])
        buys = pending["buy"]
        self.assertTrue(buys[0]["slot_selected"])
        self.assertEqual(buys[0]["slot_no"], 1)
        self.assertEqual(buys[0]["slot_plan_scope"], "actual")
        self.assertFalse(buys[5]["slot_selected"])
        self.assertIn("槽位已满", buys[5]["slot_reason"])
        latest = json.loads((sdir / "scan_latest.json").read_text(encoding="utf-8"))
        self.assertTrue((latest.get("slot_plan") or {}).get("available"))
        hist = json.loads((sdir / "history" / "2026-12-28.json").read_text(encoding="utf-8"))
        self.assertTrue((hist["scan"].get("slot_plan") or {}).get("available"))

    def test_scan_slot_plan_hypothetical_for_sentiment_blocked(self):
        """弱势区仅情绪不过的候选：按 comp>=40 口径预测若情绪通过时的占槽标签。"""
        res = {"as_of": "2026-12-28", "signals": [],
               "top_boards": [{"board": "光通信"}], "diagnostics": {"n_final": 0, "weak_paused": True},
               "sentiment": {"comp": 25.0, "zone": "weak", "weak_paused": True},
               "version": "test-v", "offensive_signals": [], "launch_signals": [],
               "sentiment_blocked_signals": [
                   {"code": "301165", "ret1": 12.34, "board_rank": 1,
                    "pct_ret60_in_board": 0.38, "pct_ret20_in_board": 0.22,
                    "blocked_by_sentiment": True, "selected": False},
                   {"code": "688618", "ret1": 9.1, "board_rank": 1,
                    "pct_ret60_in_board": 0.37, "pct_ret20_in_board": 0.45,
                    "blocked_by_sentiment": True, "selected": False},
               ]}
        snap = {"ok": True, "positions": {},
                "cash": {"available": 500_000.0, "nav": 500_000.0}}
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value=snap), \
             mock.patch.object(M, "_last_close_for_plan", return_value=10.0), \
             mock.patch.object(M, "run_scan", return_value=res):
            out = M.run_daily_scan(self.ctx, self.ctx.now)
        self.assertTrue(out.get("ok"))
        sdir = self.root / M.STATE_REL
        latest = json.loads((sdir / "scan_latest.json").read_text(encoding="utf-8"))
        hyp = latest.get("slot_plan_hypothetical") or {}
        self.assertTrue(hyp.get("available"))
        self.assertEqual(hyp.get("scope"), "hypothetical_comp_ok")
        self.assertEqual([o["code"] for o in hyp.get("orders") or []], ["301165", "688618"])
        rows = {s["code"]: s for s in latest["sentiment_blocked_signals"]}
        self.assertTrue(rows["301165"]["slot_selected"])
        self.assertEqual(rows["301165"]["slot_no"], 1)
        self.assertEqual(rows["301165"]["slot_plan_scope"], "hypothetical_comp_ok")
        self.assertEqual(rows["688618"]["slot_no"], 2)

    def test_scan_business_failure_no_pending(self):
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
             mock.patch.object(M, "run_scan", side_effect=RuntimeError("bad scan")):
            out = M.run_daily_scan(self.ctx, self.ctx.now)
        self.assertFalse(out.get("ok"))
        self.assertEqual(out.get("reason"), "scan_error")
        sdir = self.root / M.STATE_REL
        self.assertFalse((sdir / "pending.json").exists())
        self.assertFalse((sdir / "scan_latest.json").exists())
        evs = _read_events(self.root)
        err = [e for e in evs if e.get("event") == "scan_error"]
        self.assertEqual(len(err), 1)
        self.assertEqual(err[0].get("reason"), "scan_error")
        self.assertEqual(err[0].get("error_type"), "RuntimeError")

    def test_scan_stale_no_pending_and_diagnostics(self):
        stale = {"as_of": "2026-12-25", "signals": [{"code": "600001"}],
                 "diagnostics": {"n_features": 100, "n_final": 0}}
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
             mock.patch.object(M, "run_scan", return_value=stale):
            out = M.run_daily_scan(self.ctx, self.ctx.now)
        self.assertFalse(out.get("ok"))
        self.assertEqual(out.get("reason"), "cache_stale")
        self.assertEqual(out.get("cache_as_of"), "2026-12-25")
        sdir = self.root / M.STATE_REL
        self.assertFalse((sdir / "pending.json").exists())
        self.assertFalse((sdir / "scan_latest.json").exists())
        evs = _read_events(self.root)
        st = [e for e in evs if e.get("event") == "scan_stale"]
        self.assertEqual(len(st), 1)
        self.assertEqual(st[0].get("reason"), "cache_stale")
        self.assertEqual(st[0].get("cache_as_of"), "2026-12-25")
        self.assertEqual(st[0].get("diagnostics"), {"n_features": 100, "n_final": 0})

    def test_on_bar_fallback_stale_dedupes_same_slot(self):
        with mock.patch.object(M, "DEFAULT_ROOT", self.root), \
             mock.patch.object(M, "_account_snapshot", return_value={"ok": False}), \
             mock.patch.object(M, "run_daily_scan", return_value={"ok": False,
                                                                   "reason": "cache_stale"}) as scan:
            M.on_bar(self.ctx, [])
            M.on_bar(self.ctx, [])
        self.assertEqual(scan.call_count, 1, "同一槽位兜底不得重复扫描")


class _Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.outcomes = {}

    def _mark(self, test, status, detail=""):
        self.outcomes[test.id()] = {"status": status, "detail": detail[:1200]}

    def addSuccess(self, test):
        super().addSuccess(test)
        self._mark(test, "pass")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._mark(test, "fail", self._exc_info_to_string(err, test))

    def addError(self, test, err):
        super().addError(test, err)
        self._mark(test, "error", self._exc_info_to_string(err, test))

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._mark(test, "skip", str(reason))


def _sandbox_files():
    out = []
    for base, _dirs, files in os.walk(TMP):
        for fn in sorted(files):
            fp = Path(base) / fn
            try:
                st = fp.stat()
                out.append({"rel": fp.relative_to(TMP).as_posix(), "size": st.st_size})
            except OSError:
                pass
    return sorted(out, key=lambda x: x["rel"])


def main():
    base_threads = {t.ident for t in threading.enumerate()}
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for cls in (TestParsing, TestOpenExecution, TestScheduling,
                TestTradeAlertHook, TestWeakOffenseRuntime,
                TestSchedScanCallbacks, TestRunDailyScanResults):
        suite.addTests(loader.loadTestsFromTestCase(cls))
    result = _Result()
    buf = io.StringIO()
    atexit_error = None
    try:
        with contextlib.redirect_stdout(buf):
            suite.run(result)
    except Exception as exc:  # pragma: no cover - surfaced in RESULT
        atexit_error = "%s: %s" % (type(exc).__name__, exc)

    # 沙箱内证据（在清理前采样）
    state_dir = Path(TMP) / M.STATE_REL
    sandbox = {"root": TMP, "files": _sandbox_files(), "state_dir_exists": state_dir.is_dir()}
    try:
        pending = json.loads((state_dir / "pending.json").read_text(encoding="utf-8"))
        sandbox["pending_consumed_on"] = pending.get("consumed_on")
        sandbox["pending_execution"] = pending.get("execution")
    except Exception as exc:
        sandbox["pending_error"] = "%s: %s" % (type(exc).__name__, exc)
    try:
        ledger = json.loads((state_dir / "slot_ledger.json").read_text(encoding="utf-8"))
        sandbox["ledger_entries"] = ledger.get("entries")
    except Exception as exc:
        sandbox["ledger_error"] = "%s: %s" % (type(exc).__name__, exc)
    try:
        sandbox["events_lines"] = len(
            (state_dir / "events.jsonl").read_text(encoding="utf-8").splitlines())
    except Exception as exc:
        sandbox["events_error"] = "%s: %s" % (type(exc).__name__, exc)

    # 显式关闭模块导入时创建的 SDK 线程池（非 daemon 线程会阻止进程退出）
    pool_shutdown = False
    pool_err = ""
    try:
        M._SDK_POOL.shutdown(wait=True)
        pool_shutdown = True
    except Exception as exc:
        pool_err = "%s: %s" % (type(exc).__name__, exc)

    alive = sorted({t.name for t in threading.enumerate()
                    if t.ident not in base_threads and t.is_alive()})
    pool_alive = [t.name for t in threading.enumerate()
                  if t.is_alive() and t.name.startswith("srot-gm-sdk")]

    # 清理沙箱
    cleaned = False
    try:
        shutil.rmtree(TMP, ignore_errors=False)
        cleaned = not os.path.exists(TMP)
    except Exception:
        cleaned = not os.path.exists(TMP)

    out = {
        "tests_run": result.testsRun,
        "outcomes": result.outcomes,
        "all_passed": bool(result.testsRun and not result.failures
                           and not result.errors and not result.skipped),
        "gm_api_is_fake": sys.modules.get("gm.api") is gm_api,
        "gm_pkg_is_fake": sys.modules.get("gm") is gm_pkg,
        "real_gm_sdk_imported": bool(getattr(sys.modules.get("gm"), "__file__", None)),
        "module_file": getattr(M, "__file__", None),
        "default_root_in_sandbox": DEFAULT_ROOT_IN_SANDBOX,
        "unauthorized_calls": _unauthorized,
        "unauthorized_count": len(_unauthorized),
        "sandbox": sandbox,
        "sandbox_cleaned": cleaned,
        "sandbox_exists_after": os.path.exists(TMP),
        "sdk_pool_shutdown": pool_shutdown,
        "sdk_pool_shutdown_error": pool_err,
        "threads_alive_after": alive,
        "sdk_pool_threads_alive_after": pool_alive,
        "stdout_tail": buf.getvalue()[-1200:],
        "exception": atexit_error,
    }
    print("RESULT " + json.dumps(out, ensure_ascii=False, default=str))
    return 0 if (out["all_passed"] and not _unauthorized and cleaned
                 and pool_shutdown and not alive and not atexit_error) else 1


if __name__ == "__main__":
    raise SystemExit(main())
