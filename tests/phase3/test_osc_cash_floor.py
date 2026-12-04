# -*- coding: utf-8 -*-
"""候选㊾：早盘卖单现金恢复目标绝不能虚增买入预算。

旧 cash_floor 参数仅为兼容调用保留，语义等同 cash_target：真实 available 达到目标
才放行；预算与 summary.cash_before 始终取最后一次真实账户读数。全部使用临时目录。
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = Path(__file__).resolve().parents[2]
_AUTO = _ROOT / "execution" / "auto"
for _p in (str(_ROOT), str(_AUTO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from oversold_gap_confirm import executor as ex                     # noqa: E402
from tests.phase3.test_osc_backfill_shift import FakeGateway        # noqa: E402


def _bar(close, low, vwap):
    return {"open": close, "high": close, "low": low, "close": close,
            "amount": vwap * 1000, "volume": 1000}


CODES = ["A00001", "B00002", "C00003"]
PREV = {c: 200.0 for c in CODES}
MA20 = {c: 220.0 for c in CODES}
BARS = {"A00001": _bar(close=214.0, low=205.0, vwap=210.0),
        "B00002": _bar(close=11.5, low=10.1, vwap=11.4),
        "C00003": _bar(close=11.5, low=10.1, vwap=11.4)}


def _run(gw, cash_target, td, require=False):
    return ex.run_buy_exec(
        gw, "2026-12-03", PREV, MA20, BARS,
        board={c: "半导体" for c in CODES}, book_dir=td,
        dry_run=True, sleep_fn=lambda *_: None, log=lambda *_: None,
        names={c: "测试股" for c in CODES},
        prescreen_meta={"universe": "full_market", "board_top_n": 5},
        cash_floor=cash_target, require_cash_target=require,
        params={"cash_recovery_poll_rounds": 3,
                "cash_recovery_poll_sleep_sec": 0.0})


class _ScriptedCashGateway(FakeGateway):
    def __init__(self, values):
        initial = 0.0 if isinstance(values[-1], Exception) else float(values[-1])
        super().__init__(cash=initial, place_status="submitted")
        self.values = list(values)
        self.reads = 0

    def get_cash(self):
        value = self.values[min(self.reads, len(self.values) - 1)]
        self.reads += 1
        if isinstance(value, Exception):
            raise value
        return value


class TestOscCashTarget(unittest.TestCase):
    def test_no_target_keeps_legacy_real_cash_behavior(self):
        gw = FakeGateway(cash=5456.53, place_status="submitted")
        with tempfile.TemporaryDirectory() as td:
            fills = _run(gw, None, td)
            buys = {b["code"]: b for b in fills["buys"]}
            self.assertEqual(buys["A00001"]["qty_placed"], 0)
            self.assertIn("below_min_lot", str(buys["A00001"].get("defer_reason")))
            self.assertEqual(fills["summary"]["cash_before"], 5456.53)
            self.assertNotIn("cash_floor", fills["summary"])

    def test_stale_cash_and_legacy_floor_never_inflate_budget(self):
        """低真实现金 + 旧 floor=188878：必须零 BUY，而不是按目标买 400 股。"""
        gw = FakeGateway(cash=5456.53, place_status="submitted")
        with tempfile.TemporaryDirectory() as td:
            fills = _run(gw, 188878.0, td)
            self.assertEqual(fills["buys"], [])
            self.assertEqual(gw.placed, [])
            s = fills["summary"]
            self.assertEqual(s["skip_reason"], "cash_recovery_timeout")
            self.assertEqual(s["cash_before"], 5456.53)
            self.assertEqual(s["cash_available"], 5456.53)
            self.assertEqual(s["cash_target"], 188878.0)
            self.assertFalse(s["cash_target_confirmed"])
            self.assertFalse(s["cash_floor_applied"])

    def test_fresh_real_cash_reaching_target_allows_buy(self):
        gw = FakeGateway(cash=188878.0, place_status="submitted")
        with tempfile.TemporaryDirectory() as td:
            fills = _run(gw, 188878.0, td)
            buys = {b["code"]: b for b in fills["buys"]}
            self.assertGreaterEqual(buys["A00001"]["qty_placed"], 100)
            s = fills["summary"]
            self.assertTrue(s["cash_target_confirmed"])
            self.assertFalse(s["cash_floor_applied"])
            self.assertEqual(s["cash_before"], 188878.0)
            self.assertEqual(s["cash_available"], 188878.0)

    def test_bounded_wait_uses_latest_real_available(self):
        gw = _ScriptedCashGateway([5456.53, 100000.0, 188878.0])
        with tempfile.TemporaryDirectory() as td:
            fills = _run(gw, 188878.0, td)
            self.assertEqual(gw.reads, 3)
            self.assertGreaterEqual(fills["summary"]["buys_placed"], 1)
            self.assertEqual(fills["summary"]["cash_before"], 188878.0)

    def test_target_below_real_cash_does_not_change_budget(self):
        gw = FakeGateway(cash=5456.53, place_status="submitted")
        with tempfile.TemporaryDirectory() as td:
            fills = _run(gw, 1000.0, td)
            buys = {b["code"]: b for b in fills["buys"]}
            self.assertEqual(buys["A00001"]["qty_placed"], 0)
            self.assertFalse(fills["summary"]["cash_floor_applied"])
            self.assertEqual(fills["summary"]["cash_before"], 5456.53)

    def test_required_target_missing_and_read_failure_are_zero_buy(self):
        with tempfile.TemporaryDirectory() as td:
            missing = _run(FakeGateway(cash=188878.0), None, td, require=True)
            self.assertEqual(missing["buys"], [])
            self.assertEqual(missing["summary"]["skip_reason"], "cash_target_unavailable")
        with tempfile.TemporaryDirectory() as td:
            gw = _ScriptedCashGateway([RuntimeError("account unavailable")])
            failed = _run(gw, 188878.0, td)
            self.assertEqual(failed["buys"], [])
            self.assertEqual(gw.placed, [])
            self.assertEqual(failed["summary"]["skip_reason"], "cash_read_failed")


if __name__ == "__main__":
    unittest.main()
