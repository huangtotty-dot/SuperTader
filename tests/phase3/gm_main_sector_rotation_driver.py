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
    for cls in (TestParsing, TestOpenExecution):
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
