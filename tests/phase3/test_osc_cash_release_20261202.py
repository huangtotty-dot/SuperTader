# -*- coding: utf-8 -*-
"""2026-12-02 撤单资金解冻、早盘空卖留痕离线故障注入。全程不触生产账本/网络/柜台。"""
import datetime as dt
import json
import os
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

from framework.gateway import GmGateway                         # noqa: E402
from oversold_gap_confirm import backfill as bf                 # noqa: E402
from oversold_gap_confirm import executor as wse                # noqa: E402
from oversold_gap_confirm import hooks as osc_hooks             # noqa: E402


class StrictGateway:
    def __init__(self, snapshots, cancel_status=5, terminal_fills=None, cancel_ok=True):
        self.snapshots = list(snapshots)
        self.cancel_status = cancel_status
        self.terminal_fills = terminal_fills or {}
        self.cancel_ok = cancel_ok
        self.reads = 0
        self.cancelled = []
        self.placed = []

    def get_cash_snapshot(self):
        item = self.snapshots[min(self.reads, len(self.snapshots) - 1)]
        self.reads += 1
        if isinstance(item, Exception):
            raise item
        if isinstance(item, dict):
            return item
        return {"ok": True, "available": float(item), "source": "fake_strict"}

    def get_positions(self):
        return {}

    def cancel_order(self, order_id, code):
        if not self.cancel_ok:
            return {"ok": False, "order_id": order_id, "message": "injected_cancel_failure"}
        self.cancelled.append((order_id, code))
        return {"ok": True, "order_id": order_id, "message": ""}

    def poll_order(self, order_id, code):
        qty, px = self.terminal_fills.get(code, (0, None))
        status = {5: "cancelled", 6: "pending_cancel", 3: "filled", 12: "expired"}.get(
            self.cancel_status, "submitted")
        return {"order_id": order_id, "status": status, "raw_status": self.cancel_status,
                "filled_qty": qty, "filled_price": px, "message": "injected"}

    def place_order(self, code, side, qty, price, execution_limit_price=None):
        limit = execution_limit_price if execution_limit_price is not None else price
        self.placed.append({"code": code, "side": side, "qty": qty, "limit": limit})
        return {"order_id": "new-%s" % len(self.placed), "status": "filled",
                "filled_qty": qty, "filled_price": limit, "message": ""}


def make_fills(rows):
    return {"date": "2026-12-02", "buys": [
        {"code": code, "order_id": "o-" + code, "status": "submitted",
         "qty_placed": qty, "filled_qty": filled, "price": ref_price,
         "filled_price": (filled_price if filled else None),
         "filled_notional": (filled * filled_price if filled and filled_price else 0.0),
         "execution_limit_price": limit, "execution_ceiling_price": limit,
         "budget_price_kind": "reference_limit", "gap": 0.05}
        for code, qty, limit, ref_price, filled, filled_price in rows]}


def one_fill(code="603958", qty=1000, limit=10.0, ref=9.0, filled=0, filled_price=None):
    return make_fills([(code, qty, limit, ref, filled, filled_price)])


def run_round(gw, fills=None, code="605001", price=10.0):
    fills = fills if fills is not None else one_fill()
    prev_close = {code: 9.0}
    for rec in fills["buys"]:
        prev_close.setdefault(rec["code"], 9.0)
    quotes = {code: {"price": price, "vwap": price - 0.5, "ask_v": 500}}
    spares = [{"code": code, "gap": 0.04, "board": "半导体", "price": price}]
    return bf.run_backfill_exec(
        gw, "2026-12-02", fills, bf.pending_from_fills(fills), spares,
        prev_close, quotes, positions={},
        params={"single_budget": 100000.0, "daily_budget": 400000.0,
                "cash_headroom": 0.95, "order_poll_rounds": 1,
                "order_poll_sleep_sec": 0.0, "cash_release_poll_rounds": 3,
                "cash_release_poll_sleep_sec": 0.0},
        sleep_fn=lambda _s: None, log=lambda *_a: None)


class TestCashReleaseGate(unittest.TestCase):
    def test_1202_three_cancelled_orders_cash_not_released_no_200_share_buy(self):
        fills = make_fills([
            ("603958", 5900, 16.74, 16.0, 0, None),
            ("600198", 15100, 6.62, 6.5, 0, None),
            ("603215", 2300, 15.66, 15.5, 0, None),
        ])
        gw = StrictGateway([3147.2036])
        res = run_round(gw, fills)
        self.assertEqual(len(gw.cancelled), 3)
        self.assertEqual(gw.placed, [], "现金未恢复时，哪怕仍够 200 股也不得补买")
        self.assertEqual(res["placed"], [])
        self.assertEqual(res["note"], "cash_release_unconfirmed")
        self.assertAlmostEqual(res["cash_release"]["expected"], 234746.0)
        self.assertEqual(res["cash_budget"], 0.0)
        self.assertEqual(gw.reads, 4)  # 撤单前基线 + 三次有界恢复检查

    def test_delayed_release_uses_real_available_not_double_counted_expected(self):
        fills = make_fills([
            ("603958", 5900, 16.74, 16.0, 0, None),
            ("600198", 15100, 6.62, 6.5, 0, None),
            ("603215", 2300, 15.66, 15.5, 0, None),
        ])
        released = 3147.2036 + 234746.0
        gw = StrictGateway([3147.2036, 3147.2036, released])
        res = run_round(gw, fills)
        self.assertTrue(res["cash_release"]["confirmed"])
        self.assertEqual(res["cash_release"]["poll_attempts"], 2)
        self.assertAlmostEqual(res["cash_budget"], round(released, 2))
        self.assertLess(res["cash_budget"], 3147.2036 + 2 * 234746.0)
        self.assertEqual(len(gw.placed), 1)

    def test_poll_history_preserves_each_attempt_snapshot_and_error(self):
        """逐次留痕：失败、未恢复与确认恢复不能只保留最后一个现金读数。"""
        gw = StrictGateway([
            {"ok": True, "available": 1000.0, "source": "mock_gm",
             "snapshot_at": "2026-12-02 10:08:00"},
            {"ok": False, "error": "injected_read_failure"},
            {"ok": True, "available": 11000.0, "source": "mock_gm",
             "snapshot_at": "2026-12-02 10:08:04"},
        ])
        res = run_round(gw)
        polls = res["cash_release"]["polls"]
        self.assertEqual(len(polls), 2)
        self.assertEqual([p["attempt"] for p in polls], [1, 2])
        self.assertFalse(polls[0]["confirmed"])
        self.assertIsNone(polls[0]["available"])
        self.assertIn("injected_read_failure", polls[0]["error"])
        self.assertTrue(polls[1]["confirmed"])
        self.assertEqual(polls[1]["available"], 11000.0)
        self.assertEqual(polls[1]["snapshot_at"], "2026-12-02 10:08:04")
        self.assertEqual(polls[1]["source"], "mock_gm")
        for poll in polls:
            self.assertTrue(poll["time"])
            self.assertEqual(poll["required"], 11000.0)
            self.assertEqual(set(poll), {
                "attempt", "time", "available", "snapshot_at", "source",
                "required", "confirmed", "error"})
        self.assertTrue(res["cash_release"]["confirmed"])
        self.assertEqual(len(res["cash_release"]["read_errors"]), 1)

    def test_baseline_failure_means_no_cancel_and_no_buy(self):
        gw = StrictGateway([{"ok": False, "error": "injected_baseline_failure"}])
        res = run_round(gw)
        self.assertEqual(gw.cancelled, [])
        self.assertEqual(gw.placed, [])
        self.assertEqual(res["note"], "cash_release_unconfirmed")
        self.assertIsNone(res["cancel"])

    def test_post_cancel_read_failure_is_not_budget_exhausted(self):
        bad = {"ok": False, "error": "injected_cash_read_failure"}
        gw = StrictGateway([1000.0, bad, bad, bad])
        res = run_round(gw)
        self.assertEqual(gw.placed, [])
        self.assertEqual(res["note"], "cash_release_unconfirmed")
        self.assertEqual(len(res["cash_release"]["read_errors"]), 3)

    def test_status6_keeps_reserved_and_uses_only_actual_available(self):
        gw = StrictGateway([50000.0], cancel_status=6)
        res = run_round(gw)
        self.assertEqual(res["cancel"]["unconfirmed"], ["603958"])
        self.assertEqual(res["committed"]["603958"], 10000.0)
        self.assertEqual(res["reserved"]["603958"], 10000.0)
        self.assertEqual(res["cash_release"]["expected"], 0.0)
        self.assertEqual(res["cash_budget"], 50000.0)
        self.assertEqual(len(gw.placed), 1)

    def test_partial_fill_only_waits_for_remaining_release(self):
        fills = one_fill(qty=1000, limit=10.0, filled=200, filled_price=9.8)
        gw = StrictGateway([1000.0, 9000.0],
                           terminal_fills={"603958": (200, 9.8)})
        res = run_round(gw, fills)
        self.assertAlmostEqual(res["cash_release"]["expected"], 8000.0)
        self.assertAlmostEqual(res["cash_release"]["orders"][0]["qty_remaining"], 800)
        self.assertAlmostEqual(res["committed"]["603958"], 1960.0)
        self.assertTrue(res["cash_release"]["confirmed"])

    def test_status3_full_fill_race_has_no_phantom_release(self):
        gw = StrictGateway([100000.0], cancel_status=3,
                           terminal_fills={"603958": (1000, 10.0)})
        res = run_round(gw)
        self.assertEqual(res["cash_release"]["expected"], 0.0)
        self.assertEqual(res["committed"]["603958"], 10000.0)
        self.assertTrue(res["cash_release"]["confirmed"])
        self.assertEqual(len(res["cancel"]["filled"]), 1)

    def test_expected_release_uses_execution_limit_not_reference_price(self):
        fills = one_fill(qty=1000, limit=10.0, ref=9.0)
        gw = StrictGateway([0.0, 9000.0])
        res = run_round(gw, fills)
        self.assertEqual(gw.placed, [], "参考价 9 元不得冒充执行限价 10 元")
        self.assertEqual(res["note"], "cash_release_unconfirmed")
        self.assertEqual(res["cash_release"]["expected"], 10000.0)

    def test_merge_backfill_fills_preserves_cash_release(self):
        with tempfile.TemporaryDirectory(prefix="osc_cash_release_merge_") as td:
            fp = os.path.join(td, "fills_2026-12-02.json")
            with open(fp, "w", encoding="utf-8") as f:
                json.dump({"date": "2026-12-02", "mode": "dry", "buys": [], "summary": {}}, f)
            marker = {"baseline": 3147.2036, "expected": 234746.0,
                      "confirmed": False, "poll_attempts": 3}
            wse.merge_backfill_fills(td, "2026-12-02", 1,
                                     {"cash_release": marker, "placed": []}, placed=[])
            with open(fp, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["backfill_rounds"][0]["cash_release"], marker)

    def test_gateway_zero_available_never_falls_back_to_total(self):
        account = type("Account", (), {"cash": {"available": 0, "total": 999999.0,
                                                "nav": 330000.0}})()
        services = type("Services", (), {"sdk_call": lambda self, _desc, acct: acct})()
        context = type("Context", (), {"account": account})()
        gw = GmGateway(context, "osc", services, log=lambda *_a: None)
        snap = gw.get_cash_snapshot()
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["available"], 0.0)
        self.assertEqual(gw.get_cash(), 0.0)


class FakeMorningRT:
    def __init__(self, book_dir):
        self.book_dir = book_dir
        self.audits = []
        self.sdk_calls = 0
        self.gw = type("GW", (), {"get_cash": lambda self: 1000.0,
                                  "get_positions": lambda self: {}})()
        self.gm = object()

    def gateway(self, _context):
        return self.gw

    def param(self, _key, default=None):
        return default

    def sdk_call(self, *_a, **_k):
        self.sdk_calls += 1
        raise AssertionError("空 D+1 持仓不得调用行情")

    def code_to_gm(self, code):
        return "SHSE." + str(code)

    def log(self, *_a):
        pass

    def audit(self, rec):
        self.audits.append(rec)

    def risk(self, *_a, **_k):
        pass


class TestMorningEmptyArtifact(unittest.TestCase):
    def test_no_d1_positions_writes_standard_artifact_without_market_or_orders(self):
        with tempfile.TemporaryDirectory(prefix="osc_morning_empty_") as td:
            rt = FakeMorningRT(td)
            now = dt.datetime(2026, 12, 2, 10, 0, 0)
            placed = osc_hooks.try_morning_sell(rt, object(), now, "2026-12-02")
            self.assertEqual(placed, 0)
            self.assertEqual(rt.sdk_calls, 0)
            fp = os.path.join(td, "sells_morning_2026-12-02.json")
            self.assertTrue(os.path.exists(fp))
            with open(fp, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["note"], "no_d1_positions")
            self.assertEqual(saved["sells"], [])
            self.assertEqual(saved["summary"]["sells_planned"], 0)
            self.assertEqual(saved["summary"]["sells_placed"], 0)
            self.assertEqual(saved["summary"]["sells_filled"], 0)
            self.assertEqual(rt.audits[-1]["note"], "no_d1_positions")


if __name__ == "__main__":
    unittest.main(verbosity=2)
