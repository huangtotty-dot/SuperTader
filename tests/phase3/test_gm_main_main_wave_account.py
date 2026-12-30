# -*- coding: utf-8 -*-
"""主升浪独立模拟账户：资金状态四态解析 + pending 防误消费（2026-12-29 任务书 C）。

全离线：注入进程内假 `gm.api`（不调用真实 GM），所有状态写入 TemporaryDirectory，
生产目录 t_io/state/main_wave 元数据在每条用例前后比对必须不变。
"""
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---- 进程内假 GM SDK（模块导入前安装；若宿主已装 gm 也强制覆盖为 stub）----
_gm_pkg = types.ModuleType("gm")
_gm_api = types.ModuleType("gm.api")
_gm_pkg.__path__ = []
_gm_pkg.api = _gm_api
for _k, _v in {
    "MODE_LIVE": 1, "MODE_BACKTEST": 2,
    "OrderSide_Buy": 1, "OrderSide_Sell": 2,
    "OrderType_Limit": 2, "OrderType_Market": 1,
    "PositionEffect_Open": 1, "PositionEffect_Close": 2,
    "PositionSide_Long": 1,
}.items():
    setattr(_gm_api, _k, _v)


def _noop(*a, **k):
    return []


for _name in ("order_volume", "current", "subscribe", "schedule", "run",
              "get_instruments", "history_n", "history", "get_orders",
              "order_cancel", "order_cancel_all", "get_position", "get_cash",
              "set_token", "set_serv_addr", "timer"):
    setattr(_gm_api, _name, _noop)
sys.modules["gm"] = _gm_pkg
sys.modules["gm.api"] = _gm_api

from execution.auto import gm_main_main_wave as M  # noqa: E402
from core import main_wave_ui as MWUI  # noqa: E402

_PROD_STATE = ROOT / "t_io" / "state" / "main_wave"


def _snapshot_prod_state():
    out = {}
    if _PROD_STATE.is_dir():
        for p in sorted(_PROD_STATE.rglob("*")):
            if p.is_file():
                st = p.stat()
                out[p.relative_to(ROOT).as_posix()] = (
                    int(st.st_mode), int(st.st_size), int(st.st_mtime_ns))
    return out


class _FakeAcct:
    def __init__(self, cash, positions=None):
        self._cash = cash
        self._positions = positions if positions is not None else []

    def cash(self):
        return self._cash

    def positions(self):
        return self._positions


class _Ctx:
    def __init__(self, acct, now):
        self._acct = acct
        self.account = lambda: self._acct
        self.now = now


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mw_acct_test_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._prod_before = _snapshot_prod_state()
        (self.root / M.STATE_REL).mkdir(parents=True, exist_ok=True)
        self._patches = []
        self._patch(M, "DEFAULT_ROOT", self.root)
        self._patch(M, "_sdk_call", lambda desc, fn, *a, **k: fn(*a, **k))

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self.assertEqual(self._prod_before, _snapshot_prod_state(),
                         "测试不得改写生产 t_io/state/main_wave/")

    def _patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self._patches.append(p)

    def _write_pending(self, pending):
        (self.root / M.STATE_REL / "pending.json").write_text(
            json.dumps(pending, ensure_ascii=False), encoding="utf-8")

    def _read_pending(self):
        return json.loads((self.root / M.STATE_REL / "pending.json").read_text(encoding="utf-8"))

    def _events(self):
        fp = self.root / M.STATE_REL / "events.jsonl"
        if not fp.exists():
            return []
        return [json.loads(x) for x in fp.read_text(encoding="utf-8").splitlines() if x.strip()]

    def _order_stub(self):
        calls = []

        def fake_order_volume(**kw):
            calls.append(kw)
            return [{"id": "oid-%d" % len(calls), "status": 3,
                     "volume": kw.get("volume")}]

        self._patch(M, "order_volume", fake_order_volume)
        return calls


class TestParseCashAndCapitalStatus(_Base):
    def test_01_数字与dict现金正常解析(self):
        self.assertEqual(M.parse_cash(123.45)["available"], 123.45)
        self.assertTrue(M.parse_cash(123.45)["schema_ok"])
        for key in ("available", "available_cash", "cash"):
            c = M.parse_cash({key: 5000, "nav": 6000})
            self.assertEqual(c["available"], 5000)
            self.assertEqual(c["nav"], 6000)
            self.assertTrue(c["schema_ok"])
        self.assertEqual(M.parse_cash({"available": 5000, "account_nav": 7000})["nav"], 7000)
        self.assertEqual(M.compute_total_capital({"available": 1, "nav": 123456}, {}, {}), 123456)
        self.assertIsNone(M.compute_total_capital({"available": None}, {}, {}),
                          "缺现金不得静默返回 0")

    def test_02_真实现金零_明确zero不是unknown(self):
        ctx = _Ctx(_FakeAcct({"available": 0.0, "nav": None}, []),
                   datetime(2026, 12, 29, 9, 31))
        snap = M._account_snapshot(ctx)
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["capital_status"], M.CAPITAL_ZERO)
        self.assertEqual(snap["capital_reason"], "total_capital_zero")
        self.assertEqual(snap["total_capital"], 0.0)
        self.assertFalse(snap["capital_ok"])

    def test_03_现金字段缺失识别unknown不fallback零(self):
        for raw in (None, {"foo": 123}, {"available": "bad"}, object()):
            ctx = _Ctx(_FakeAcct(raw, []), datetime(2026, 12, 29, 9, 31))
            snap = M._account_snapshot(ctx)
            self.assertTrue(snap["ok"])
            self.assertEqual(snap["capital_status"], M.CAPITAL_UNKNOWN, raw)
            self.assertFalse(snap["capital_ok"])
            self.assertIsNone(snap["total_capital"], "未知不得写成 0: %r" % (raw,))
            self.assertIsNone(snap["cash"]["available"])
            c = M.parse_cash(raw)
            self.assertIsNone(c["available"])
            self.assertFalse(c["schema_ok"])

    def test_04_未知dict与对象schema不当作真实零(self):
        for raw in ({"balance": 0}, {"available": {"nested": 0}}, object()):
            cash = M.parse_cash(raw)
            self.assertIsNone(cash["available"])
            self.assertFalse(cash["schema_ok"])
            status, reason = M._capital_status_of(cash, {}, {}, 0)
            self.assertEqual(status, M.CAPITAL_UNKNOWN)
            self.assertNotEqual(status, M.CAPITAL_ZERO)

    def test_05_无有效nav时现金加持仓市值(self):
        cash = M.parse_cash({"available": 5000, "nav": 0})
        self.assertIsNone(cash["nav"], "nav=0 不是有效净资产")
        pos = {"600001": {"qty": 200, "vwap": 10.0}}
        prices = {"600001": 12.0}
        self.assertAlmostEqual(M.compute_total_capital(cash, pos, prices), 7400.0)
        ctx = _Ctx(_FakeAcct({"available": 5000, "nav": 0},
                             [{"symbol": "SHSE.600001", "volume": 200, "vwap": 10.0}]),
                   datetime(2026, 12, 29, 9, 31))
        self._patch(M, "_get_prices", lambda syms: {"600001": 12.0})
        snap = M._account_snapshot(ctx)
        self.assertAlmostEqual(snap["total_capital"], 7400.0)
        self.assertEqual(snap["capital_status"], M.CAPITAL_OK)

    def test_06_持仓市值非零不得因现金零误判total零(self):
        ctx = _Ctx(_FakeAcct({"available": 0.0, "nav": None},
                             [{"symbol": "SHSE.600001", "volume": 100, "vwap": 10.0}]),
                   datetime(2026, 12, 29, 9, 31))
        self._patch(M, "_get_prices", lambda syms: {"600001": 12.0})
        snap = M._account_snapshot(ctx)
        self.assertAlmostEqual(snap["total_capital"], 1200.0)
        self.assertEqual(snap["capital_status"], M.CAPITAL_OK)
        self.assertTrue(snap["capital_ok"])
        self.assertEqual(snap["cash"]["available"], 0.0)


class TestExecutePendingSafety(_Base):
    NOW = datetime(2026, 12, 29, 9, 31)

    def test_08_待买_真实零资金不委托不消费pending(self):
        self._write_pending({
            "generated_on": "2026-12-29", "consumed_on": None,
            "buy": [{"code": "600002", "board": "医药"}], "sell": [],
        })
        calls = self._order_stub()
        ctx = _Ctx(_FakeAcct({"available": 0.0, "nav": None}, []), self.NOW)
        res = M.execute_open_orders(ctx, self.NOW)
        self.assertFalse(res.get("bought"))
        self.assertTrue(res.get("buy_aborted"))
        self.assertEqual(calls, [], "零资金不得发起买入委托")
        p = self._read_pending()
        self.assertIsNone(p.get("consumed_on"))
        self.assertEqual(p.get("buy"), [{"code": "600002", "board": "医药"}])
        self.assertNotIn("execution", p)
        evs = self._events()
        self.assertFalse(any(e.get("event") == "open_executed" for e in evs))
        abort = [e for e in evs if e.get("event") == "buy_abort_capital"]
        self.assertEqual(len(abort), 1)
        self.assertEqual(abort[0].get("capital_status"), M.CAPITAL_ZERO)
        self.assertEqual(abort[0].get("capital_reason"), "total_capital_zero")

    def test_09_待买_资金未知或查询失败不消费pending(self):
        self._write_pending({
            "generated_on": "2026-12-29", "consumed_on": None,
            "buy": [{"code": "600002"}], "sell": [],
        })
        calls = self._order_stub()
        # 未知 schema
        ctx = _Ctx(_FakeAcct({"unexpected": 0}, []), self.NOW)
        res = M.execute_open_orders(ctx, self.NOW)
        self.assertFalse(res.get("bought"))
        self.assertEqual(calls, [])
        p = self._read_pending()
        self.assertIsNone(p.get("consumed_on"))
        evs = self._events()
        abort = [e for e in evs if e.get("event") == "buy_abort_capital"]
        self.assertEqual(abort[-1].get("capital_status"), M.CAPITAL_UNKNOWN)
        self.assertFalse(any(e.get("event") == "open_executed" for e in evs))

        # 查询异常
        ctx_err = _Ctx(_FakeAcct({}, []), self.NOW)
        ctx_err.account = lambda: (_ for _ in ()).throw(RuntimeError("sdk down"))
        res2 = M.execute_open_orders(ctx_err, self.NOW)
        self.assertFalse(res2.get("ok"))
        self.assertEqual(res2.get("error"), "account_snapshot_failed")
        self.assertEqual(calls, [])
        self.assertIsNone(self._read_pending().get("consumed_on"))
        evs2 = self._events()
        err_ev = [e for e in evs2 if e.get("event") == "open_abort_account"]
        self.assertEqual(err_ev[-1].get("capital_status"), M.CAPITAL_ERROR)
        self.assertFalse(any(e.get("event") == "open_executed" for e in evs2))

    def test_10_纯卖队列在资金无效时仍卖出(self):
        # 资金无效两种：schema 未知（待计划卖出的持仓有 vwap），或现金 0 且持仓无法估值
        cases = [
            ({"unexpected": 1}, 10.0, M.CAPITAL_UNKNOWN, "available_missing"),
            ({"available": 0.0, "nav": None}, 0.0, M.CAPITAL_UNKNOWN, "positions_unvalued"),
        ]
        for raw_cash, vwap, expect_status, expect_reason in cases:
            with self.subTest(raw=raw_cash):
                # 重置沙箱状态文件
                (self.root / M.STATE_REL / "events.jsonl").unlink(missing_ok=True)
                (self.root / M.STATE_REL / "pending.json").unlink(missing_ok=True)
                self._write_pending({
                    "generated_on": "2026-12-29", "consumed_on": None,
                    "buy": [], "sell": ["600001"],
                })
                calls = self._order_stub()
                ctx = _Ctx(_FakeAcct(raw_cash,
                                     [{"symbol": "SHSE.600001", "volume": 1000,
                                       "available": 1000, "vwap": vwap}]), self.NOW)
                res = M.execute_open_orders(ctx, self.NOW)
                sells = [c for c in calls if c.get("side") == M.OrderSide_Sell]
                self.assertEqual(len(sells), 1, "纯卖队列不得被买入资金无效阻断")
                self.assertEqual(sells[0].get("volume"), 1000)
                self.assertEqual(res.get("sold"), ["600001"])
                self.assertEqual(res.get("capital_status"), expect_status)
                self.assertEqual(res.get("capital_reason"), expect_reason)
                self.assertFalse(res.get("capital_ok"))
                self.assertEqual(res.get("bought"), [])
                self.assertFalse(any(c.get("side") == M.OrderSide_Buy for c in calls))

    def test_10b_混合队列_卖腿成交_买腿中止且pending买保留(self):
        self._write_pending({
            "generated_on": "2026-12-29", "consumed_on": None,
            "buy": [{"code": "600002"}], "sell": ["600001"],
        })
        calls = self._order_stub()
        ctx = _Ctx(_FakeAcct({"unexpected": 1},
                             [{"symbol": "SHSE.600001", "volume": 500,
                               "available": 500, "vwap": 10.0}]), self.NOW)
        res = M.execute_open_orders(ctx, self.NOW)
        self.assertEqual(len([c for c in calls if c.get("side") == M.OrderSide_Sell]), 1)
        self.assertFalse(any(c.get("side") == M.OrderSide_Buy for c in calls))
        self.assertTrue(res.get("buy_aborted"))
        p = self._read_pending()
        self.assertIsNone(p.get("consumed_on"))
        self.assertEqual(p.get("buy"), [{"code": "600002"}])
        self.assertEqual(p.get("sell"), [], "已成交卖腿应从剩余 pending.sell 移除，重试不再重卖")
        evs = self._events()
        self.assertFalse(any(e.get("event") == "open_executed" for e in evs))
        self.assertTrue(any(e.get("event") == "buy_abort_capital" for e in evs))

    def test_11_资金恢复后pending可重试且不重复下单(self):
        self._write_pending({
            "generated_on": "2026-12-29", "consumed_on": None,
            "buy": [{"code": "600002"}], "sell": [],
        })
        calls = self._order_stub()
        self._patch(M, "_get_prices", lambda syms: {"600002": 10.0})
        ctx = _Ctx(_FakeAcct({"available": 0.0, "nav": None}, []), self.NOW)
        r1 = M.execute_open_orders(ctx, self.NOW)
        self.assertTrue(r1.get("buy_aborted"))
        self.assertEqual(calls, [])
        self.assertIsNone(self._read_pending().get("consumed_on"))

        # 资金恢复 → 同一 pending 重新接受检查并买入一次
        ctx._acct = _FakeAcct({"available": 1_000_000.0, "nav": None}, [])
        r2 = M.execute_open_orders(ctx, self.NOW)
        buys = [c for c in calls if c.get("side") == M.OrderSide_Buy]
        self.assertEqual(len(buys), 1)
        self.assertEqual(buys[0].get("symbol"), "SHSE.600002")
        self.assertEqual(len(r2.get("bought") or []), 1)
        self.assertEqual(self._read_pending().get("consumed_on"), "2026-12-29")
        # 再次调用：已消费，不重复下单
        r3 = M.execute_open_orders(ctx, self.NOW)
        self.assertEqual(r3.get("skipped"), "already_consumed")
        self.assertEqual(len([c for c in calls if c.get("side") == M.OrderSide_Buy]), 1)
        evs = self._events()
        self.assertEqual(sum(1 for e in evs if e.get("event") == "open_executed"), 1)

    def test_12_init与on_bar的live_status区分三种资金状态(self):
        self._patch(M, "_start_heartbeat", lambda ctx: None)
        self._patch(M, "run_daily_scan", lambda ctx, now: {"ok": False, "reason": "skip"})
        cases = [
            (_FakeAcct({"available": 0.0, "nav": None}, []),
             M.CAPITAL_ZERO, 0.0, True),
            (_FakeAcct({"unexpected": 1}, []),
             M.CAPITAL_UNKNOWN, None, True),
            ("ERROR", M.CAPITAL_ERROR, None, False),
        ]
        now = datetime(2026, 12, 29, 9, 0)
        for acct, status, total, acct_ok in cases:
            with self.subTest(status=status):
                class C:
                    pass
                ctx = C()
                ctx.now = now
                ctx.mode = M.MODE_LIVE
                ctx.account = (lambda: (_ for _ in ()).throw(RuntimeError("sdk down"))) \
                    if acct == "ERROR" else (lambda a=acct: a)
                M.init(ctx)
                ls = json.loads((self.root / M.STATE_REL / "live_status.json").read_text(encoding="utf-8"))
                self.assertEqual(ls.get("capital_status"), status)
                self.assertEqual(ls.get("capital_ok"), status == M.CAPITAL_OK)
                self.assertEqual(ls.get("account_ok"), acct_ok)
                self.assertEqual(ls.get("total_capital"), total)
                if status == M.CAPITAL_UNKNOWN:
                    self.assertIsNone(ls.get("total_capital"), "未知不得显示/写为 0")
                    self.assertTrue(ls.get("capital_reason"))

                # on_bar 路径（10:00 非买窗、非扫描时点）也写同一套状态语义
                ctx._mw_disabled = False
                ctx._mw_date = "2026-12-29"
                ctx._mw_executed_today = "2026-12-29"
                ctx._mw_scan_done_today = "2026-12-29"
                ctx._mw_scan_tried = set()
                ctx._mw_last_status = None
                ctx.now = datetime(2026, 12, 29, 10, 0)
                M.on_bar(ctx, [])
                ls2 = json.loads((self.root / M.STATE_REL / "live_status.json").read_text(encoding="utf-8"))
                self.assertEqual(ls2.get("capital_status"), status)
                self.assertEqual(ls2.get("total_capital"), total)

    def test_13_真实GM调用数为零(self):
        # 假 gm.api 在导入前已注入；本测试文件所有路径都应只走桩
        self.assertIs(sys.modules["gm.api"], _gm_api)
        self.assertFalse(hasattr(_gm_api, "__file__"))
        self.assertTrue(str(getattr(M, "__file__", "")).endswith("gm_main_main_wave.py"))


class TestOnBarCapitalRetry(_Base):
    """2026-12-29 验收 4.3：真实 on_bar 买入窗口内，安全中止后资金恢复必须可重试。"""
    T1 = datetime(2026, 12, 29, 9, 31)
    T2 = datetime(2026, 12, 29, 9, 32)
    T3 = datetime(2026, 12, 29, 9, 33)

    def _ctx(self, acct, now=None):
        c = _Ctx(acct, now or self.T1)
        c._mw_disabled = False
        c._mw_date = "2026-12-29"
        c._mw_executed_today = None
        c._mw_scan_done_today = "2026-12-29"
        c._mw_scan_tried = set()
        c._mw_last_status = now or self.T1
        return c

    def _buys(self, calls):
        return [c for c in calls if c.get("side") == M.OrderSide_Buy]

    def _sells(self, calls):
        return [c for c in calls if c.get("side") == M.OrderSide_Sell]

    def test_14_on_bar零资金中止后恢复重试恰好一次(self):
        self._write_pending({
            "generated_on": "2026-12-29", "consumed_on": None,
            "buy": [{"code": "600002"}], "sell": [],
        })
        calls = self._order_stub()
        self._patch(M, "_get_prices", lambda syms: {"600002": 10.0})
        ctx = self._ctx(_FakeAcct({"available": 0.0, "nav": None}, []))
        M.on_bar(ctx, [])
        self.assertEqual(len(self._buys(calls)), 0)
        self.assertIsNone(ctx._mw_executed_today, "安全中止后应复位当日待执行标记")
        self.assertIsNone(self._read_pending().get("consumed_on"))

        ctx._acct = _FakeAcct({"available": 1_000_000.0, "nav": None}, [])
        ctx.now = self.T2
        M.on_bar(ctx, [])
        buys = self._buys(calls)
        self.assertEqual(len(buys), 1, "资金恢复后应恰好买入 1 次")
        self.assertEqual(buys[0].get("symbol"), "SHSE.600002")
        p = self._read_pending()
        self.assertEqual(p.get("consumed_on"), "2026-12-29")
        self.assertEqual(ctx._mw_executed_today, "2026-12-29")

        ctx.now = self.T3
        M.on_bar(ctx, [])
        self.assertEqual(len(self._buys(calls)), 1, "后续 bar 不得重复买入")
        evs = self._events()
        self.assertEqual(sum(1 for e in evs if e.get("event") == "open_executed"), 1)
        self.assertEqual(sum(1 for e in evs if e.get("event") == "buy_abort_capital"), 1)
        self.assertEqual(sum(1 for e in evs if e.get("event") == "open_retry_allowed"), 1)

    def test_15_on_bar未知资金中止后恢复重试恰好一次(self):
        self._write_pending({
            "generated_on": "2026-12-29", "consumed_on": None,
            "buy": [{"code": "600002"}], "sell": [],
        })
        calls = self._order_stub()
        self._patch(M, "_get_prices", lambda syms: {"600002": 10.0})
        ctx = self._ctx(_FakeAcct({"unexpected": 1}, []))
        M.on_bar(ctx, [])
        self.assertEqual(len(self._buys(calls)), 0)
        self.assertIsNone(ctx._mw_executed_today)
        abort = [e for e in self._events() if e.get("event") == "buy_abort_capital"]
        self.assertEqual(abort[-1].get("capital_status"), M.CAPITAL_UNKNOWN)

        ctx._acct = _FakeAcct({"available": 1_000_000.0, "nav": None}, [])
        ctx.now = self.T2
        M.on_bar(ctx, [])
        self.assertEqual(len(self._buys(calls)), 1)
        self.assertEqual(self._read_pending().get("consumed_on"), "2026-12-29")
        ctx.now = self.T3
        M.on_bar(ctx, [])
        self.assertEqual(len(self._buys(calls)), 1)

    def test_16_on_bar账户快照失败后可安全重试(self):
        self._write_pending({
            "generated_on": "2026-12-29", "consumed_on": None,
            "buy": [{"code": "600002"}], "sell": [],
        })
        calls = self._order_stub()
        self._patch(M, "_get_prices", lambda syms: {"600002": 10.0})
        ctx = self._ctx(_FakeAcct({}, []))
        ctx.account = lambda: (_ for _ in ()).throw(RuntimeError("sdk down"))
        M.on_bar(ctx, [])
        self.assertEqual(calls, [])
        self.assertIsNone(ctx._mw_executed_today,
                          "账户快照在下单前失败，未发起任何委托，应允许窗口内重试")
        self.assertIsNone(self._read_pending().get("consumed_on"))

        ctx._acct = _FakeAcct({"available": 1_000_000.0, "nav": None}, [])
        ctx.account = lambda: ctx._acct
        ctx.now = self.T2
        M.on_bar(ctx, [])
        self.assertEqual(len(self._buys(calls)), 1)
        self.assertEqual(self._read_pending().get("consumed_on"), "2026-12-29")

    def test_17_on_bar混合队列恢复重试不重复卖出(self):
        self._write_pending({
            "generated_on": "2026-12-29", "consumed_on": None,
            "buy": [{"code": "600002"}], "sell": ["600001"],
        })
        calls = self._order_stub()
        self._patch(M, "_get_prices", lambda syms: {"600002": 10.0})
        ctx = self._ctx(_FakeAcct(
            {"unexpected": 1},
            [{"symbol": "SHSE.600001", "volume": 500, "available": 500, "vwap": 10.0}]))
        M.on_bar(ctx, [])
        self.assertEqual(len(self._sells(calls)), 1)
        self.assertEqual(len(self._buys(calls)), 0)
        self.assertIsNone(ctx._mw_executed_today)
        p = self._read_pending()
        self.assertIsNone(p.get("consumed_on"))
        self.assertEqual(p.get("sell"), [], "已成交卖腿已从 pending.sell 移除")
        self.assertEqual(p.get("buy"), [{"code": "600002"}])

        ctx._acct = _FakeAcct({"available": 1_000_000.0, "nav": None}, [])
        ctx.now = self.T2
        M.on_bar(ctx, [])
        self.assertEqual(len(self._sells(calls)), 1, "重试不得重复卖出")
        self.assertEqual(len(self._buys(calls)), 1)
        self.assertEqual(self._read_pending().get("consumed_on"), "2026-12-29")

    def test_18_on_bar未知异常保守中止不复位(self):
        self._write_pending({
            "generated_on": "2026-12-29", "consumed_on": None,
            "buy": [{"code": "600002"}], "sell": [],
        })
        calls = self._order_stub()
        _px = mock.patch.object(M, "execute_open_orders",
                                side_effect=RuntimeError("partial order unknown"))
        _px.start()
        self._patches.append(_px)
        ctx = self._ctx(_FakeAcct({"available": 1_000_000.0, "nav": None}, []))
        M.on_bar(ctx, [])
        self.assertEqual(ctx._mw_executed_today, "2026-12-29",
                         "未知异常可能已部分下单，不得盲目复位重复下单")
        self.assertEqual(calls, [])
        ctx.now = self.T2
        M.on_bar(ctx, [])
        self.assertEqual(calls, [], "保守中止后后续 bar 不再调用执行")
        self.assertIsNone(self._read_pending().get("consumed_on"))
        errs = [e for e in self._events() if e.get("event") == "open_exec_error"]
        self.assertEqual(len(errs), 1)


class TestMainWaveUiCapitalSemantics(unittest.TestCase):
    def _build(self, live):
        with tempfile.TemporaryDirectory(prefix="mw_ui_cap_") as td:
            root = Path(td)
            sd = root / MWUI.STATE_REL
            sd.mkdir(parents=True, exist_ok=True)
            (sd / "live_status.json").write_text(
                json.dumps(live, ensure_ascii=False), encoding="utf-8")
            return MWUI.build_view(root, now=datetime(2026, 12, 29, 16, 0))

    def test_zero未知错误与旧版零在UI层不混淆(self):
        base = {"ts": "2026-12-29 15:01:01", "phase": "x",
                "strategy_id": "f07270e0-0286-11f2-8941-98fa9b8df5e7"}
        z = self._build({**base, "account_ok": True, "capital_status": "zero",
                         "capital_reason": "total_capital_zero", "capital_ok": False,
                         "total_capital": 0.0, "cash": {"available": 0.0, "nav": None},
                         "positions": {}})
        self.assertEqual(z["account"]["capital_status"], "zero")
        self.assertEqual(z["account"]["total_capital"], 0.0)
        self.assertEqual(z["account"]["cash_available"], 0.0)
        self.assertFalse(z["account"]["capital_ok"])

        u = self._build({**base, "account_ok": True, "capital_status": "unknown",
                         "capital_reason": "available_missing", "capital_ok": False,
                         "total_capital": None, "cash": {"available": None, "nav": None},
                         "positions": {}})
        self.assertEqual(u["account"]["capital_status"], "unknown")
        self.assertIsNone(u["account"]["total_capital"], "未知不得显示成 0")
        self.assertIsNone(u["account"]["cash_available"])
        self.assertEqual(u["account"]["capital_reason"], "available_missing")

        e = self._build({**base, "account_ok": False, "capital_status": "error",
                         "capital_reason": "sdk boom", "capital_ok": False,
                         "total_capital": None, "cash": {"available": None, "nav": None},
                         "positions": {}})
        self.assertEqual(e["account"]["capital_status"], "error")
        self.assertIsNone(e["account"]["total_capital"])
        self.assertFalse(e["account"]["capital_ok"])

        # 旧版 live_status 没有 capital_status 且 total=0：不能冒充真实 0
        legacy = self._build({**base, "account_ok": True, "total_capital": 0.0,
                              "cash": {"available": 0.0, "nav": None}, "positions": {}})
        self.assertEqual(legacy["account"]["capital_status"], "unknown")
        self.assertIsNone(legacy["account"]["total_capital"])
        self.assertEqual(legacy["account"]["capital_reason"],
                         "legacy_status_without_capital_status")

    def test_UI文本区分状态(self):
        app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('acc.capital_status || "unknown"', app)
        self.assertIn("真实零资金（禁止买入）", app)
        self.assertIn("资金未知（禁止买入）", app)
        self.assertIn("账户读取失败", app)


class TestCompGateSwitch(_Base):
    """2026-12-29 owner：前向验证期间情绪打分卡点临时去掉；恢复开关后按原逻辑清仓。"""

    def _scan_res(self, *, gate_enabled, comp=22.2):
        stock = {"code": "002819", "name": "东方中科", "board": "半导体",
                 "buy_signal": True, "buy_qualified": True, "buy_status": "ready"}
        return {
            "as_of": "2026-12-29", "generated_at": "2026-12-29 15:36:00",
            "version": M.VERSION, "comp": comp, "comp_ok": bool(not gate_enabled or comp >= 45),
            "comp_gate_enabled": bool(gate_enabled),
            "gate": "comp<45 暂停新开仓（仅观察）" if gate_enabled else "情绪闸门已临时关闭（前向验证：comp<45 也可开仓）",
            "diagnostics": {"signal_n": 1}, "signals": ([stock] if (not gate_enabled or comp >= 45) else []),
            "followup": {"date": "2026-12-29", "stocks": [stock], "comp": comp,
                         "comp_ok": bool(not gate_enabled or comp >= 45),
                         "comp_gate_enabled": bool(gate_enabled)},
        }

    def test_闸门关闭时comp低也保留买单且不因情绪卖持仓(self):
        self._patch(M, "run_scan", lambda today, daily_dir=None: self._scan_res(gate_enabled=False))
        self._patch(M, "_account_snapshot", lambda ctx: {
            "ok": True, "positions": {"600001": {"qty": 100, "available": 100}}, "cash": {"available": 10000.0}})
        self._patch(M, "_closes_through", lambda code, today: [10.0] * 11)
        pushed = []
        with mock.patch("core.main_wave_alert.push_buy_signals",
                        side_effect=lambda *a, **k: pushed.append(k) or {"sent": False, "reason": "dry"}):
            out = M.run_daily_scan(None, datetime(2026, 12, 29, 15, 36))
        self.assertTrue(out["ok"])
        self.assertEqual(out["signals"], 1)
        self.assertEqual(out["pending_sell"], [])
        p = self._read_pending()
        self.assertEqual([s["code"] for s in p["buy"]], ["002819"])
        self.assertFalse(p["comp_gate_enabled"])
        self.assertTrue(p["comp_ok"])
        self.assertFalse(pushed[0]["gate_enabled"], "飞书应知道闸门已临时关闭")
        scan = json.loads((self.root / M.STATE_REL / "scan_latest.json").read_text(encoding="utf-8"))
        self.assertFalse(scan["comp_gate_enabled"])
        self.assertIn("闸门已临时关闭", scan["gate"])

    def test_恢复闸门后comp低于45按原逻辑次日清仓(self):
        self._patch(M, "run_scan", lambda today, daily_dir=None: self._scan_res(gate_enabled=True))
        self._patch(M, "_account_snapshot", lambda ctx: {
            "ok": True, "positions": {"600001": {"qty": 100, "available": 100}}, "cash": {"available": 10000.0}})
        self._patch(M, "_closes_through", lambda code, today: [10.0] * 11)
        with mock.patch("core.main_wave_alert.push_buy_signals",
                        return_value={"sent": False, "reason": "dry", "new_codes": []}):
            out = M.run_daily_scan(None, datetime(2026, 12, 29, 15, 36))
        self.assertEqual(out["pending_sell"], ["600001"])
        p = self._read_pending()
        self.assertEqual(p["sell_reasons"], {"600001": "comp_below_45"})
        self.assertEqual(p["buy"], [])


class TestStartupPendingRepair(_Base):
    """2026-12-30 owner：重启策略（开盘前/买入窗口内）按当前代码重扫上一收盘日重建 pending。"""

    def _ctx(self, now):
        c = _Ctx(_FakeAcct({"available": 500000.0, "nav": 500000.0}, []), now)
        c.mode = M.MODE_LIVE
        return c

    def _init(self, now, scan_calls, scan_impl=None):
        ctx = self._ctx(now)
        with mock.patch.object(M, "_start_heartbeat", lambda c: None), \
             mock.patch.object(M, "schedule"), \
             mock.patch.object(M, "subscribe"), \
             mock.patch.object(M, "run_daily_scan",
                               side_effect=scan_impl or (lambda c, n: scan_calls.append(n) or {"ok": True})):
            M.init(ctx)
        return ctx

    def test_开盘前重启按当前代码重扫上一收盘日重建pending(self):
        sdir = self.root / M.STATE_REL
        (sdir / "pending.json").write_text(json.dumps({
            "generated_on": "2026-12-29", "consumed_on": None, "buy": [], "sell": [],
        }, ensure_ascii=False), encoding="utf-8")
        (sdir / "scan_latest.json").write_text(json.dumps({
            "as_of": "2026-12-29", "generated_at": "2026-12-29 22:07:56",
        }, ensure_ascii=False), encoding="utf-8")
        calls = []

        def fake_scan(c, n):
            calls.append(n)
            (sdir / "pending.json").write_text(json.dumps({
                "generated_on": "2026-12-29", "consumed_on": None,
                "buy": [{"code": "002819", "name": "东方中科"}], "sell": [],
                "comp_gate_enabled": False,
            }, ensure_ascii=False), encoding="utf-8")
            return {"ok": True}

        self._init(datetime(2026, 12, 30, 9, 5), calls, fake_scan)
        self.assertEqual(calls, [datetime(2026, 12, 29, 15, 35)])
        p = self._read_pending()
        self.assertEqual([x["code"] for x in p["buy"]], ["002819"])
        evs = self._events()
        rep = [e for e in evs if e.get("event") == "startup_pending_repair"]
        self.assertEqual(len(rep), 1)
        self.assertEqual(rep[0].get("scan_as_of"), "2026-12-29")
        self.assertEqual(rep[0].get("old_buy_n"), 0)
        self.assertTrue(rep[0].get("ok"))

    def test_已消费或过买入窗口或周末不修复(self):
        sdir = self.root / M.STATE_REL
        (sdir / "scan_latest.json").write_text(json.dumps({"as_of": "2026-12-29"}), encoding="utf-8")
        cases = [
            (datetime(2026, 12, 30, 9, 5), "2026-12-30"),   # 当日已消费
            (datetime(2026, 12, 30, 9, 5), "2026-12-29"),   # 历史已消费（不得重复生成次日买单）
            (datetime(2026, 12, 30, 9, 50), None),          # 已过 09:45 买入窗口
            (datetime(2026, 12, 27, 9, 5), None),           # 周六
        ]
        for now, consumed in cases:
            calls = []
            (sdir / "pending.json").write_text(json.dumps({
                "generated_on": "2026-12-29", "consumed_on": consumed, "buy": [], "sell": [],
            }, ensure_ascii=False), encoding="utf-8")
            self._init(now, calls)
            self.assertEqual(calls, [], "now=%s consumed=%s 不应修复" % (now, consumed))


if __name__ == "__main__":
    unittest.main(verbosity=2)
