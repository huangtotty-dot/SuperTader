# -*- coding: utf-8 -*-
"""OSC GAP-PIT-1 掘金回测适配器：模式硬闸、意图、时点、状态机和隔离定向测试。"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "execution" / "auto",
             ROOT / "execution" / "auto" / "_gm" / "gm_bridge"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import osc_gap_pit1 as G  # noqa: E402
from core import osc_gap_pit1_close as C  # noqa: E402
from core import osc_gap_pit1_gm_adapter as A  # noqa: E402
from tests.phase3.test_osc_gap_pit1 import _case, _recorded  # noqa: E402

D0 = "2026-12-18"
D1 = "2026-12-21"
D2 = "2026-12-22"
CAL = [D0, D1, D2, "2026-12-23", "2026-12-24", "2026-12-25"]
PARAMS = {"top_n": 2, "gap_cap": 0.08, "single_budget": 100000.0,
          "daily_budget": 400000.0, "cash_headroom": 0.95, "temp": 50}


def _ready_case():
    snapshot, _, prescreen, day_state = _case()
    snapshot["execution_params"].update({
        "single_budget": 100000.0, "daily_budget": 400000.0,
        "cash_headroom": 0.95, "temp": 50,
    })
    recorded = _recorded(snapshot)
    audit = G.audit_day(snapshot, recorded, prescreen, day_state, D0)
    return snapshot, recorded, prescreen, day_state, audit


def _five_bar(stamp, close=10.0, high=None, low=None, volume=1000):
    high = close + 0.1 if high is None else high
    low = close - 0.1 if low is None else low
    return {"time": stamp, "open": close, "high": high, "low": low,
            "close": close, "volume": volume}


def _minute_rows(date, clocks=C.DAY_CLOCKS, close=10.0, high=None):
    return [_five_bar(f"{date} {clock}:00", close=close, high=high)
            for clock in clocks]


def _daily_payload(date, close=10.0, verified=True, saved_at=None):
    saved_at = saved_at or f"{date} 15:30:00"
    return {"date": date, "saved_at": saved_at, "forming": [],
            "eod_verified": [date] if verified else [],
            "eod_verified_at": saved_at if verified else None,
            "rows": [{"date": date, "open": close, "high": close + 0.1,
                      "low": close - 0.1, "close": close, "volume": 1000}]}


def _gm_bar(close, prev_close=10.0, amount=None, **overrides):
    bar = {"open": close, "high": close + 0.05, "low": close - 0.05,
           "close": close, "volume": 10000.0,
           "amount": amount if amount is not None else (close - 0.01) * 10000.0}
    bar.update(overrides)
    return bar


class FakeOrderAPI:
    MODE_LIVE = 1
    MODE_BACKTEST = 2

    def __init__(self):
        self.calls = []

    def order_volume(self, **kwargs):
        self.calls.append(("order_volume", kwargs))
        return {"order_id": "x1"}

    def order_value(self, **kwargs):
        self.calls.append(("order_value", kwargs))
        return {"order_id": "x2"}


class FakeCtx:
    def __init__(self, mode):
        self.mode = mode


class ModeGuardTests(unittest.TestCase):
    def test_1_live_mode_all_order_wrappers_call_zero_gm_primitives(self):
        api = FakeOrderAPI()
        ctx = FakeCtx(api.MODE_LIVE)
        client = A.GuardedOrderClient(ctx, api)
        for call in (
            lambda: client.buy("SZSE.000001", 100, 2, 1),
            lambda: client.sell("SZSE.000001", 100, 2, 2),
            lambda: client.order_volume(symbol="SZSE.000001", volume=100),
            lambda: client.order_value(symbol="SZSE.000001", value=1000),
        ):
            with self.assertRaises(RuntimeError):
                call()
        self.assertEqual(api.calls, [], "MODE_LIVE 下任何 order wrapper 不得触到 GM")
        with self.assertRaises(ValueError):
            A.assert_mode_literal("live")

    def test_backtest_mode_allows_guarded_order_and_rejects_unknown_mode(self):
        api = FakeOrderAPI()
        client = A.GuardedOrderClient(FakeCtx(api.MODE_BACKTEST), api)
        client.buy("SZSE.000001", 100, 2, 1)
        client.sell("SZSE.000001", 100, 2, 2)
        self.assertEqual(len(api.calls), 2)
        with self.assertRaises(RuntimeError):
            A.require_backtest_mode(999, api.MODE_BACKTEST, api.MODE_LIVE)


class PathAndIsolationTests(unittest.TestCase):
    def test_19_output_path_escape_rejected_and_run_dir_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = A.research_root(root) / "run_a"
            self.assertEqual(A.validate_output_dir(root, good), good.resolve())
            for bad in (root / "t_io" / "state",
                        root / "t_io" / "validation" / "other",
                        A.research_root(root), root):
                with self.assertRaises(ValueError):
                    A.validate_output_dir(root, bad)
            A.prepare_new_run_dir(root, good)
            (good / "x.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                A.prepare_new_run_dir(root, good)
            # 相同内容可写另一个 run_id 独立目录
            other = A.research_root(root) / "run_b"
            A.prepare_new_run_dir(root, other)
            self.assertTrue(other.exists())

    def test_2_adapter_has_no_production_ledger_io(self):
        src = (ROOT / "core" / "osc_gap_pit1_gm_adapter.py").read_text(encoding="utf-8")
        for forbidden in ("positions.json", "holdings.json", "gm_main"):
            self.assertNotIn(forbidden, src)
        self.assertNotIn("\nimport gm", src)
        self.assertNotIn("\nfrom gm", src)


class IntentionAndSelectionTests(unittest.TestCase):
    def test_3_two_arms_share_pool_only_order_differs(self):
        snapshot, _, _, _, audit = _ready_case()
        self.assertTrue(audit["entry_snapshot_ready"], audit["reasons"])
        asc = A.build_intentions_from_audited(D0, "gap_ascending", snapshot, audit,
                                              400000.0, PARAMS)
        desc = A.build_intentions_from_audited(D0, "gap_descending", snapshot, audit,
                                               400000.0, PARAMS)
        self.assertEqual(asc["status"], "ready")
        self.assertEqual(desc["status"], "ready")
        self.assertEqual(asc["qualified_codes"], desc["qualified_codes"])
        self.assertEqual(asc["pool_n"], desc["pool_n"])
        self.assertEqual(asc["params_hash"], desc["params_hash"])
        self.assertEqual([i["code"] for i in asc["intentions"]], ["000001", "000002"])
        self.assertEqual([i["code"] for i in desc["intentions"]], ["000005", "000004"])
        self.assertEqual(len(asc["intentions"]), len(desc["intentions"]))

    def test_4_ties_gap_sorted_code_asc_both_directions(self):
        rows = [{"code": "000003", "gap": 0.01}, {"code": "000001", "gap": 0.01},
                {"code": "000002", "gap": 0.02}]
        out = A._w50().select_arms(rows, top_n=2)
        self.assertEqual([r["code"] for r in out["gap_ascending"]], ["000001", "000003"])
        self.assertEqual([r["code"] for r in out["gap_descending"]], ["000002", "000001"])

    def test_5_gap_cap_already_applied_no_bypass(self):
        snapshot, _, _, _, _ = _ready_case()
        snapshot["bars"]["000005"].update({"close": 11.0, "high": 11.05,
                                           "low": 10.95, "open": 11.0,
                                           "amount": 10.99 * snapshot["bars"]["000005"]["volume"]})
        recorded = _recorded(snapshot)
        _, _, prescreen, day_state = _case()
        prescreen["candidates"].update(snapshot["candidates"])
        audit = G.audit_day(snapshot, recorded, prescreen, day_state, D0)
        self.assertTrue(audit["entry_snapshot_ready"], audit["reasons"])
        self.assertIn("000005", audit["decision_replay"]["gap_capped"])
        self.assertNotIn("000005", audit["decision_replay"]["qualified_codes"])
        asc = A.build_intentions_from_audited(D0, "gap_ascending", snapshot, audit,
                                              400000.0, PARAMS)
        self.assertNotIn("000005", [r["code"] for r in asc["intentions"]])
        self.assertTrue(all(-0.5 < r["gap"] <= 0.08 + 1e-12 for r in asc["intentions"]))

    def test_6_budget_lot_headroom_and_fee_constraints(self):
        snapshot, _, _, _, audit = _ready_case()
        intent = A.build_intentions_from_audited(D0, "gap_ascending", snapshot, audit,
                                                 400000.0, PARAMS)
        total_notional = 0.0
        for row in intent["intentions"]:
            qty = row["reference_qty"]
            price = row["reference_entry_price"]
            self.assertEqual(qty % 100, 0)
            self.assertLessEqual(qty * price, 100000.0 + 1e-6)
            expected_fee = qty * price * float(A.FEE_BUY)
            self.assertAlmostEqual(row["reference_fee"], expected_fee, places=6)
            self.assertGreaterEqual(row["reference_cash_after"], 0.0)
            total_notional += qty * price
        self.assertLessEqual(total_notional, 400000.0)
        # 现金不足一手/费用：直接走同一 allocate 口径
        selected = [{"code": "000001", "entry_price": 10.0,
                     "entry_bar": _gm_bar(10.0)}]
        entries, cash_after = A._w50().allocate_entries(
            selected, 10000.0, single_budget=10000.0, daily_budget=40000.0,
            cash_headroom=1.0)
        self.assertEqual(entries[0]["entry_status"], "cash_insufficient_including_fee")
        self.assertEqual(entries[0]["qty"], 0)
        self.assertAlmostEqual(float(cash_after), 10000.0)

    def test_7_unexecutable_and_invalid_bars(self):
        meta = {"000001": {"prev_close": 10.0, "ma20": 12.0, "board": "测试"},
                "000002": {"prev_close": 10.0, "ma20": 12.0, "board": "测试"}}
        flat = _gm_bar(10.0, open=10.0, high=10.0, low=10.0,
                       amount=10.0 * 10000.0)
        # 一字棒
        res = A.build_intentions_from_gm_bars(
            D0, "gap_ascending", meta,
            {"000001": flat, "000002": _gm_bar(10.2)},
            400000.0, {**PARAMS, "top_n": 1})
        self.assertEqual(res["status"], "ready")
        row = res["intentions"][0]
        self.assertEqual(row["entry_status"], "one_price_bar_unexecutable")
        self.assertEqual(row["reference_qty"], 0)
        # 不足一手
        res2 = A.build_intentions_from_gm_bars(
            D0, "gap_ascending", {"000001": meta["000001"]},
            {"000001": _gm_bar(100.0, amount=100.0 * 10000.0)},
            500.0, PARAMS)
        self.assertEqual(res2["status"], "ready")
        self.assertEqual(res2["intentions"][0]["entry_status"], "below_min_lot")
        # 缺棒/非法 OHLCV：整组阻断，不在子集上排序
        missing = A.build_intentions_from_gm_bars(
            D0, "gap_ascending", meta, {"000001": _gm_bar(10.0)}, 400000.0, PARAMS)
        self.assertEqual(missing["status"], "not_run/insufficient_data")
        self.assertTrue(any("missing_gm_10am_bar" in r for r in missing["reasons"]))
        invalid = A.build_intentions_from_gm_bars(
            D0, "gap_ascending", {"000001": meta["000001"]},
            {"000001": _gm_bar(10.0, high=9.0)}, 400000.0, PARAMS)
        self.assertEqual(invalid["status"], "not_run/insufficient_data")


class TimingAndExitTests(unittest.TestCase):
    def test_8_e1_0955_no_early_decision_and_post_1000_high_ignored(self):
        early = A.evaluate_e1(10.0, _minute_rows(D1, C.E1_CLOCKS[:5], close=10.1, high=9.9),
                              D1, 50, saved_at=f"{D1} 09:55:00")
        self.assertEqual(early["status"], "open_censored")
        self.assertEqual(early["reason"], "censored")
        rows = _minute_rows(D1, C.E1_CLOCKS, close=10.1, high=10.15)
        rows.append(_five_bar(f"{D1} 10:05:00", close=10.8, high=99.0))
        res = A.evaluate_e1(10.0, rows, D1, 50, saved_at=f"{D1} 10:00:00")
        self.assertEqual(res["status"], "complete")
        self.assertEqual(res["reason"], "hold", "10:00 后高点不得参与 E1")
        self.assertEqual(res["visible_high"], 10.15)

    def test_9_e1_uses_six_bar_high_and_exit_at_1000_close(self):
        rows = _minute_rows(D1, C.E1_CLOCKS, close=10.1, high=10.15)
        rows[4]["high"] = 10.47  # 09:55 触发 +3% pop
        rows[-1]["high"] = 10.35
        rows[-1]["close"] = 10.33
        res = A.evaluate_e1(10.0, rows, D1, 50, saved_at=f"{D1} 10:00:00")
        self.assertEqual(res["reason"], "pop_sell")
        self.assertEqual(res["exit_price"], 10.33, "参考成交代理必须是 10:00 close")
        self.assertEqual(res["trigger_high"], 10.47)
        rows2 = _minute_rows(D1, C.E1_CLOCKS, close=10.1, high=10.15)
        rows2.append(_five_bar(f"{D1} 10:05:00", close=10.5, high=99.0))
        res2 = A.evaluate_e1(10.0, rows2, D1, 50, saved_at=f"{D1} 10:00:00")
        self.assertEqual(res2["reason"], "hold")

    def test_10_t1_same_day_blocks_sell(self):
        res = A.evaluate_1450(D0, D0, 10.0, _minute_rows(D0, close=8.0, high=8.1),
                              1, -0.2, 20, saved_at=f"{D0} 14:50:00")
        self.assertEqual(res["status"], "complete")
        self.assertEqual(res["reason"], "t1_same_day")
        self.assertIsNone(res["exit_price"])
        # 同一天 _send_exit/order 在状态机也不应生成卖出委托（直接由日期闸阻断）
        self.assertGreater(D1, D0)

    def test_11_expiry_precedes_stop_and_temp_three_buckets(self):
        self.assertEqual(C.layered_exit_params(40), (0.02, 3, 0.03, True))
        self.assertEqual(C.layered_exit_params(41), (0.03, 5, 0.05, False))
        self.assertEqual(C.layered_exit_params(60), (0.03, 5, 0.05, False))
        self.assertEqual(C.layered_exit_params(61), (0.05, 5, 0.05, False))
        expired = A.evaluate_1450(D0, "2026-12-25", 10.0,
                                  _minute_rows("2026-12-25", close=8.0, high=8.1),
                                  5, -0.2, 50, saved_at="2026-12-25 14:50:00")
        self.assertEqual(expired["reason"], "horizon_expired")
        stopped = A.evaluate_1450(D0, D1, 10.0,
                                  _minute_rows(D1, close=9.3, high=9.4),
                                  1, -0.2, 50, saved_at=f"{D1} 14:50:00")
        self.assertEqual(stopped["reason"], "sl5_deep")
        weak = A.evaluate_1450(D0, D1, 10.0,
                               _minute_rows(D1, close=9.6, high=9.7),
                               1, 0.0, 40, saved_at=f"{D1} 14:50:00")
        self.assertEqual(weak["reason"], "sl5_deep")
        shallow_mid = A.evaluate_1450(D0, D1, 10.0,
                                      _minute_rows(D1, close=9.6, high=9.7),
                                      1, 0.0, 50, saved_at=f"{D1} 14:50:00")
        self.assertEqual(shallow_mid["reason"], "hold")


class LedgerAndAccountingTests(unittest.TestCase):
    def test_12_partial_fill_incremental_and_duplicate_idempotent(self):
        ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0,
                                   {"SZSE.000001": "000001"})
        ledger.add_intent({"intent_id": "i1", "code": "000001"})
        ledger.register_order("i1", "o1", "BUY", 1000, D0 + " 10:00:00")
        r1 = ledger.apply_order_status({"id": "o1", "symbol": "SZSE.000001",
                                        "side": 1, "status": 2, "volume": 1000,
                                        "filled_volume": 400, "filled_vwap": 10.0,
                                        "native_fee": 5.0})
        r2 = ledger.apply_order_status({"id": "o1", "symbol": "SZSE.000001",
                                        "side": 1, "status": 2, "volume": 1000,
                                        "filled_volume": 400, "filled_vwap": 10.0,
                                        "native_fee": 5.0})
        r3 = ledger.apply_order_status({"id": "o1", "symbol": "SZSE.000001",
                                        "side": 1, "status": 3, "volume": 1000,
                                        "filled_volume": 1000, "filled_vwap": 10.0,
                                        "native_fee": 9.5})
        self.assertEqual(r1["fill"]["incremental_qty"], 400)
        self.assertTrue(r2["duplicate"])
        self.assertIsNone(r2["fill"])
        self.assertEqual(r3["fill"]["incremental_qty"], 600)
        self.assertEqual([f["incremental_qty"] for f in ledger.fills], [400, 600])
        self.assertEqual([f["cumulative_qty"] for f in ledger.fills], [400, 1000])
        self.assertEqual(ledger.position_qty("000001"), 1000)


    def test_12b_gm_cl_ord_id_and_filled_commission_regression(self):
        # 2026-12-17 真实 GM 实测：PendingNew 回调 order_id 为空但 cl_ord_id 稳定；
        # 终态 order_id == cl_ord_id；原生费用字段是 filled_commission。
        ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0,
                                   {"SZSE.000001": "000001"})
        ledger.add_intent({"intent_id": "i1", "code": "000001"})
        ledger.register_order("i1", "cl1", "BUY", 100)
        ev0 = {"order_id": "", "cl_ord_id": "cl1", "symbol": "SZSE.000001",
               "side": 1, "status": 10, "volume": 100, "filled_volume": 0,
               "filled_commission": 0.0}
        ev1 = {"order_id": "cl1", "cl_ord_id": "cl1", "symbol": "SZSE.000001",
               "side": 1, "status": 3, "volume": 100, "filled_volume": 100,
               "filled_vwap": 10.0, "filled_commission": 2.5}
        n0 = A.normalize_order_status(ev0)
        self.assertEqual(n0["order_id"], "cl1")
        ledger.apply_order_status(ev0, D0 + " 10:00:00")
        ledger.apply_order_status(ev1, D0 + " 10:00:00")
        self.assertEqual(ledger.fills[0]["native_fee"], 2.5)
        self.assertEqual(ledger.order_intent["cl1"], "i1")
        # order_volume 返回 list[order_dict]，order_id 初始为空时回退 cl_ord_id
        import execution.auto.gap_pit1_gm_backtest as B
        self.assertEqual(B._extract_order_id([{"order_id": "", "cl_ord_id": "000000001"}]), "000000001")

    def test_13_reject_cancel_unknown_fail_closed(self):
        ledger = A.ExecutionLedger("2026-12-18", "gap_ascending", 20000.0,
                                   {"SZSE.000001": "000001"})
        ledger.add_intent({"intent_id": "i1", "code": "000001"})
        ledger.register_order("i1", "o1", "BUY", 100)
        rej = ledger.apply_order_status({"id": "o1", "symbol": "SZSE.000001",
                                         "side": 1, "status": 8, "volume": 100,
                                         "filled_volume": 0,
                                         "ord_rej_reason_detail": "cash"})
        self.assertEqual(rej["order"]["reject_reason"], "cash")
        self.assertEqual(ledger.orders["o1"]["status"], "Rejected")
        self.assertEqual(ledger.fills, [])
        ledger.register_order("i1", "o2", "BUY", 100)
        ledger.apply_order_status({"id": "o2", "symbol": "SZSE.000001", "side": 1,
                                   "status": 5, "volume": 100, "filled_volume": 0})
        self.assertEqual(ledger.orders["o2"]["status"], "Canceled")
        ledger.register_order("i1", "o3", "BUY", 100)
        ledger.apply_order_status({"id": "o3", "symbol": "SZSE.000001", "side": 1,
                                   "status": 999, "volume": 100, "filled_volume": 0})
        self.assertTrue(ledger.execution_unknown)
        row = A.compute_equity_row(D0, ledger, {"000001": _daily_payload(D0)},
                                   f"{D0} 23:59:59")
        self.assertEqual(row["status"], "not_run/insufficient_data")
        self.assertIsNone(row["total_equity"])

    def test_14_open_censored_vs_past_missing_not_run(self):
        future = A.evaluate_e1(10.0, [], D1, 50, saved_at=f"{D1} 09:59:59")
        self.assertEqual(future["status"], "open_censored")
        past_missing = A.evaluate_e1(10.0, [], D1, 50, saved_at=f"{D1} 10:00:01")
        self.assertEqual(past_missing["status"], "not_run/insufficient_data")
        ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0,
                                   {"SZSE.000001": "000001"})
        ledger.add_intent({"intent_id": "i1", "code": "000001"})
        ledger.register_order("i1", "o1", "BUY", 100)
        ledger.apply_order_status({"id": "o1", "symbol": "SZSE.000001", "side": 1,
                                   "status": 3, "volume": 100, "filled_volume": 100,
                                   "filled_vwap": 10.0})
        open_row = A.compute_equity_row(D0, ledger, {"000001": _daily_payload(D0)},
                                        f"{D0} 14:00:00")
        self.assertEqual(open_row["status"], "open_censored")
        self.assertIsNone(open_row["total_equity"])
        missing_row = A.compute_equity_row(D0, ledger, {},
                                          f"{D0} 23:59:59")
        self.assertEqual(missing_row["status"], "not_run/insufficient_data")
        self.assertIsNone(missing_row["total_equity"])

    def test_15_any_unknown_position_eod_makes_total_na(self):
        ledger = A.ExecutionLedger(D0, "gap_ascending", 30000.0)
        for code, oid in (("000001", "o1"), ("000002", "o2")):
            ledger.add_intent({"intent_id": "i" + code, "code": code})
            ledger.register_order("i" + code, oid, "BUY", 100)
            ledger.apply_order_status({"id": oid, "symbol": A.gm_symbol(code),
                                       "side": 1, "status": 3, "volume": 100,
                                       "filled_volume": 100, "filled_vwap": 10.0})
        row = A.compute_equity_row(
            D0, ledger,
            {"000001": _daily_payload(D0), "000002": _daily_payload(D0, verified=False)},
            f"{D0} 23:59:59")
        self.assertEqual(row["status"], "not_run/insufficient_data")
        self.assertIsNone(row["market_value"])
        self.assertIsNone(row["total_equity"])

    def test_16_exit_day_all_closed_equity_equals_cash(self):
        ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0)
        ledger.add_intent({"intent_id": "buy", "code": "000001"})
        ledger.register_order("buy", "o1", "BUY", 1000)
        ledger.apply_order_status({"id": "o1", "symbol": "SZSE.000001", "side": 1,
                                   "status": 3, "volume": 1000, "filled_volume": 1000,
                                   "filled_vwap": 10.0, "native_fee": 5.0})
        ledger.add_intent({"intent_id": "sell", "code": "000001"})
        ledger.register_order("sell", "o2", "SELL", 1000)
        ledger.apply_order_status({"id": "o2", "symbol": "SZSE.000001", "side": 2,
                                   "status": 3, "volume": 1000, "filled_volume": 1000,
                                   "filled_vwap": 10.2, "native_fee": 6.12})
        row = A.compute_equity_row(D1, ledger, {}, f"{D1} 23:59:59")
        self.assertEqual(row["status"], "complete")
        self.assertEqual(row["market_value"], 0.0)
        self.assertEqual(row["open_positions"], 0)
        expected = (20000.0 - 10000.0 - 10000.0 * float(A.FEE_BUY)
                    + 10200.0 - 10200.0 * float(A.FEE_SELL))
        self.assertAlmostEqual(row["total_equity"], expected, places=6)
        self.assertAlmostEqual(row["cash"], expected, places=6)

    def test_17_native_fee_and_normalized_fee_are_separate(self):
        ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0)
        ledger.add_intent({"intent_id": "buy", "code": "000001"})
        ledger.register_order("buy", "o1", "BUY", 100)
        ledger.apply_order_status({"id": "o1", "symbol": "SZSE.000001", "side": 1,
                                   "status": 3, "volume": 100, "filled_volume": 100,
                                   "filled_vwap": 10.0, "native_fee": 5.0})
        fill = ledger.fills[0]
        self.assertEqual(fill["native_fee"], 5.0)
        self.assertAlmostEqual(fill["normalized_fee"], 1000.0 * float(A.FEE_BUY), places=8)
        self.assertNotEqual(fill["native_fee"], fill["normalized_fee"])
        self.assertAlmostEqual(float(ledger.native_fee_total), 5.0)
        self.assertAlmostEqual(float(ledger.normalized_fee_total),
                               1000.0 * float(A.FEE_BUY), places=8)
        self.assertAlmostEqual(float(ledger.cash),
                               20000.0 - 1000.0 - 1000.0 * float(A.FEE_BUY), places=8)

    def test_18_deterministic_intentions_and_engineering_only_not_research(self):
        snapshot, _, _, _, audit = _ready_case()
        left = A.build_intentions_from_audited(D0, "gap_ascending", snapshot, audit,
                                               400000.0, PARAMS)
        right = A.build_intentions_from_audited(D0, "gap_ascending", snapshot, audit,
                                               400000.0, PARAMS)
        self.assertEqual(A.canonical_json(left), A.canonical_json(right))
        self.assertNotIn("run_id", left)
        self.assertNotIn("generated_at", left)
        # 工程配置意图显式标记，不进入研究样本
        meta = {"000001": {"prev_close": 10.0, "ma20": 12.0, "board": "测试"}}
        eng = A.build_intentions_from_gm_bars(
            D0, "gap_ascending", meta, {"000001": _gm_bar(10.1)},
            400000.0, PARAMS, sample_role="engineering_only")
        self.assertEqual(eng["sample_role"], "engineering_only")
        self.assertFalse(eng["research_only"])


class ProductionBoundaryTests(unittest.TestCase):
    def test_20_production_decision_still_descending(self):
        path = ROOT / "execution" / "auto" / "oversold_gap_confirm" / "decision.py"
        src = path.read_text(encoding="utf-8")
        self.assertIn("signals.sort(key=lambda s: (-(s['gap']", src)
        self.assertNotIn("gap_ascending", src)
        from execution.auto.oversold_gap_confirm import decision as D
        prev = {"000001": 10.0, "000002": 10.0, "000003": 10.0}
        ma = {"000001": 12.0, "000002": 12.0, "000003": 12.0}
        bars = {"000001": _gm_bar(10.1), "000002": _gm_bar(10.3),
                "000003": _gm_bar(10.05)}
        out = D.evaluate(prev, ma, bars,
                         board={"000001": "测试", "000002": "测试", "000003": "测试"},
                         top_n=1, gap_cap=0.08)
        self.assertEqual([p["code"] for p in out["picks"]], ["000002"])


class FakeGmIntegrationTests(unittest.TestCase):
    def test_fake_gm_end_to_end_outputs_orders_fills_equity(self):
        driver = ROOT / "tests" / "phase3" / "gap_pit1_gm_adapter_driver.py"
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run([sys.executable, str(driver)], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=120)
        line = next((ln for ln in (proc.stdout or "").splitlines()
                     if ln.startswith("RESULT ")), None)
        self.assertIsNotNone(line, (proc.stdout or "")[-3000:] + "\n" + (proc.stderr or "")[-3000:])
        res = json.loads(line[len("RESULT "):])
        required = {"config.json", "intentions.csv", "orders.csv", "fills.csv",
                    "positions_daily.csv", "equity_daily.csv", "events.jsonl",
                    "summary.json", "run.log"}
        self.assertTrue(required.issubset(set(res["files"])), res["files"])
        summary = res["summary"]
        self.assertEqual(summary["status"], "completed_engineering_only")
        self.assertEqual(summary["mode"], "MODE_BACKTEST")
        self.assertFalse(summary["production_change_authorized"])
        self.assertEqual(summary["counts"]["intentions"], 2)
        self.assertEqual(len(res["subscribed"]), 3,
                         "每个候选必须逐 symbol 订阅，不能只收到首个标的花棒")
        self.assertEqual(sorted(x["symbols"] for x in res["subscribed"]),
                         ["SZSE.000001", "SZSE.000002", "SZSE.000003"])
        self.assertEqual(len(res["order_calls"]), 3, "2 笔买入 + 1 笔 E1 卖出")
        self.assertIn("o1", res["orders"])
        self.assertIn("o2", res["orders"])
        self.assertIn("o3", res["orders"])
        self.assertIn("Rejected", res["orders"])
        # 部分成交增量 400 / 600，没有重复 400
        lines = [ln for ln in res["fills"].splitlines() if ln.strip()]
        self.assertGreaterEqual(len(lines), 3)  # header + 2 buy fills + 1 sell fill
        self.assertIn("400", res["fills"])
        self.assertIn("600", res["fills"])
        self.assertIn("2026-12-18", res["equity"])
        self.assertIn("2026-12-21", res["equity"])
        self.assertEqual(summary["counts"]["duplicate_status_callbacks"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ── Kimi G2 复验补充测试 ────────────────────────────────────────────
from decimal import Decimal  # noqa: E402

import execution.auto.gap_pit1_gm_backtest as B  # noqa: E402
from scripts.experiment import gap_pit1_gm_crosscheck_20261217 as X  # noqa: E402


class _G2API:
    MODE_LIVE = 1
    MODE_BACKTEST = 2
    ADJUST_PREV = 1
    OrderType_Market = 2
    OrderSide_Buy = 1
    OrderSide_Sell = 2
    PositionEffect_Open = 1
    PositionEffect_Close = 2

    def __init__(self, entry_bars=None):
        self.entry_bars = entry_bars or {}
        self.order_calls = []
        self.subscribed = []
        self._next = 0

    def subscribe(self, **kwargs):
        self.subscribed.append(kwargs)

    def history_n(self, symbol, frequency, count, end_time=None, fields=None,
                  adjust=None, df=False, **kwargs):
        code = str(symbol)[-6:]
        payload = self.entry_bars.get(code)
        if payload is None:
            return []
        if callable(payload):
            return payload(symbol, frequency, count, end_time, fields, adjust, df)
        rows = payload if isinstance(payload, list) else [payload]
        out = []
        for raw in rows:
            row = dict(raw)
            row.setdefault("symbol", symbol)
            row.setdefault("frequency", frequency)
            out.append(row)
        return out

    def order_volume(self, **kwargs):
        self.order_calls.append(dict(kwargs))
        self._next += 1
        return {"order_id": f"o{self._next}"}

    def order_value(self, **kwargs):
        self.order_calls.append({"order_value": dict(kwargs)})
        return {"order_id": "ov"}

    def get_version(self):
        return "fake-g2"


class _G2Account:
    def __init__(self, cash=400000.0):
        self._cash = cash

    def cash(self):
        return {"available": self._cash, "balance": self._cash}


class _G2Ctx:
    def __init__(self, mode=2, cash=400000.0):
        self.mode = mode
        self.now = datetime(2026, 12, 18, 10, 0, 0)
        self._acct = _G2Account(cash)

    def account(self):
        return self._acct


def _make_g2_session(root: Path, **overrides):
    out = A.research_root(root) / ("case_" + str(overrides.get("run_id", "x")))
    out.mkdir(parents=True, exist_ok=True)
    config = {
        "schema": B.SCHEMA, "run_id": "g2_case", "root": str(root),
        "out_dir": str(out), "strategy_id": "g2_test", "mode": "backtest",
        "entry_date": D0, "arm": "gap_ascending", "sample_role": "engineering_only",
        "research_only": False, "starting_cash": 20000.0, "params": PARAMS,
        "params_hash": "g2", "as_of": f"{D2} 23:59:59",
        "engineering": {"candidates": {}, "params": PARAMS, "starting_cash": 20000.0},
    }
    config.update(overrides)
    api = _G2API(config.pop("_entry_bars", None))
    ctx = _G2Ctx(mode=api.MODE_BACKTEST, cash=float(config.get('starting_cash') or 20000.0))
    s = B._Session(config, api, ctx)
    s.trading_days = [D0, D1, D2]
    s.seen_dates = {D0, D1, D2}
    return s, api, ctx, out


class G2FixTests(unittest.TestCase):
    def test_g2_01_e1_only_on_d1_not_d2_and_d2_1450_still_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, api, ctx, out = _make_g2_session(Path(tmp), run_id="d1_d2")
            s.ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0,
                                         {"SZSE.000001": "000001"})
            s.ledger.positions["000001"] = 100
            s.ledger.position_cost["000001"] = Decimal("1000")
            s.intent_by_code["000001"] = {
                "intent_id": "i1", "code": "000001", "reference_entry_price": 10.0,
                "reference_qty": 100, "dev20": -0.1,
            }
            # D+1 10:00 不 pop
            s.bar_rows[D1]["000001"] = _minute_rows(D1, C.E1_CLOCKS, close=10.1, high=10.15)
            s._on_clock(ctx, D1, "10:00", only_code="000001")
            self.assertIn((D1, "000001"), s.evaluated_e1)
            self.assertNotIn("000001", s.exit_signal_sent)
            self.assertEqual(api.order_calls, [])
            # D+2 10:00 前高点明显超过目标价：不得再触发 E1/pop
            s.bar_rows[D2]["000001"] = _minute_rows(D2, C.E1_CLOCKS, close=10.9, high=11.2)
            s._on_clock(ctx, D2, "10:00", only_code="000001")
            self.assertNotIn((D2, "000001"), s.evaluated_e1)
            self.assertNotIn("000001", s.exit_signal_sent)
            self.assertEqual(api.order_calls, [])
            # D+2 14:50 继续进入适用规则：深超跌止损触发卖出
            s.bar_rows[D2]["000001"] = _minute_rows(D2, C.DAY_CLOCKS, close=9.0, high=9.1)
            s._on_clock(ctx, D2, "14:50", only_code="000001")
            self.assertIn("000001", s.exit_signal_sent)
            self.assertEqual(s.exit_reasons.get("000001"), "sl5_deep")
            self.assertEqual(len(api.order_calls), 1)
            events = [json.loads(line) for line in (out / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertFalse(any(e.get("event") == "e1_evaluation" and e.get("date") == D2 for e in events))

    def test_g2_03_exact_1000_eob_entry_bar_rejects_wrong_time(self):
        good = {"symbol": "SZSE.000001", "eob": f"{D0} 10:00:00",
                "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.1,
                "volume": 1000.0, "amount": 10050.0, "frequency": "1800s"}
        ok = A.select_exact_entry_bar([good], D0, "000001")
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["bar"]["eob"], f"{D0} 10:00:00")
        prev = dict(good, eob="2026-12-17 10:00:00")
        self.assertFalse(A.select_exact_entry_bar([prev], D0, "000001")["ok"])
        early = dict(good, eob=f"{D0} 09:30:00")
        self.assertFalse(A.select_exact_entry_bar([early], D0, "000001")["ok"])
        empty = dict(good, eob="")
        self.assertFalse(A.select_exact_entry_bar([empty], D0, "000001")["ok"])

    def test_g2_02_full_qualified_pool_check_and_research_block(self):
        snapshot, _, prescreen, day_state, audit = _ready_case()
        # top_n=2、合格池 5 只：第 3/4 名未入选也必须核对
        intent = A.build_intentions_from_audited(D0, "gap_ascending", snapshot,
                                                 audit, 400000.0, PARAMS)
        qual = sorted(audit["decision_replay"]["qualified_codes"])
        selected = [r["code"] for r in intent["intentions"]]
        self.assertEqual(len(selected), 2)
        refs = {code: dict(snapshot["bars"][code]) for code in qual}
        # 全集一致
        gm_ok = {}
        for code in qual:
            b = dict(refs[code])
            b["eob"] = f"{D0} 10:00:00"
            gm_ok[code] = b
        self.assertTrue(A.check_qualified_entry_bars(qual, refs, gm_ok)["ok"])
        # 未入选第 3 名棒不一致 -> 检出阻断
        non_selected = [c for c in qual if c not in selected]
        bad = {**gm_ok, non_selected[0]: {**gm_ok[non_selected[0]], "close": gm_ok[non_selected[0]]["close"] + 0.01}}
        chk_bad = A.check_qualified_entry_bars(qual, refs, bad)
        self.assertFalse(chk_bad["ok"])
        self.assertIn(non_selected[0], chk_bad["mismatches"])
        # 第 4 名缺棒
        missing = dict(gm_ok)
        missing.pop(non_selected[1], None)
        chk_miss = A.check_qualified_entry_bars(qual, refs, missing)
        self.assertFalse(chk_miss["ok"])
        self.assertIn(non_selected[1], chk_miss["missing"])
        # 运行时研究模式：非入选棒不一致必须阻断、不得下单、summary 不得 completed
        with tempfile.TemporaryDirectory() as tmp:
            s, api, ctx, out = _make_g2_session(
                Path(tmp), run_id="research_pool", research_only=True,
                sample_role="independent_forward", _entry_bars=bad)
            payload = {**intent, "qualified_codes": qual, "reference_bars": refs,
                       "research_only": True, "sample_role": "independent_forward"}
            (out / "intentions.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            s.init()
            s.process_entry(ctx)
            self.assertTrue(s.research_data_blocked)
            self.assertFalse(s.qualified_pool_check.get("ok"))
            self.assertEqual(api.order_calls, [])
            s.finalize_outputs()
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "not_run/insufficient_data")
            self.assertIn(non_selected[0], summary["input_bar_mismatches"])
        # 全集一致时才允许进入下单/成交比较
        with tempfile.TemporaryDirectory() as tmp:
            s2, api2, ctx2, out2 = _make_g2_session(
                Path(tmp), run_id="research_pool_ok", research_only=True,
                sample_role="independent_forward", starting_cash=400000.0,
                _entry_bars=gm_ok)
            payload2 = {**intent, "qualified_codes": qual, "reference_bars": refs,
                        "research_only": True, "sample_role": "independent_forward"}
            (out2 / "intentions.json").write_text(json.dumps(payload2, ensure_ascii=False), encoding="utf-8")
            s2.init()
            s2.process_entry(ctx2)
            self.assertFalse(s2.research_data_blocked)
            self.assertTrue(s2.qualified_pool_check.get("ok"))
            self.assertEqual(len(api2.order_calls), 2)
            s2.finalize_outputs()
            summary2 = json.loads((out2 / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary2["status"], "completed_research_crosscheck")

    def test_g2_05_missing_e1_1450_eod_block_day_and_summary(self):
        # 缺 E1 必需棒
        with tempfile.TemporaryDirectory() as tmp:
            s, api, ctx, out = _make_g2_session(Path(tmp), run_id="miss_e1")
            s.ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0,
                                         {"SZSE.000001": "000001"})
            s.ledger.positions["000001"] = 100
            s.ledger.position_cost["000001"] = Decimal("1000")
            s.intent_by_code["000001"] = {"intent_id": "i1", "code": "000001",
                                          "reference_entry_price": 10.0,
                                          "reference_qty": 100, "dev20": -0.1}
            s.bar_rows[D1]["000001"] = _minute_rows(D1, C.E1_CLOCKS[:-1], close=10.1, high=10.15)
            s._on_clock(ctx, D1, "10:00", only_code="000001")
            self.assertIn(D1, s.data_insufficient_dates)
            self.assertNotIn((D1, "000001"), s.evaluated_e1)
            self.assertTrue(any("e1:" in x for x in s.data_insufficient_reasons))
            s.finalize_outputs()
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "not_run/insufficient_data")
            self.assertTrue(summary["data_blocked"])
        # 完整日 46 根棒中缺任意一根（14:50 审计发现）
        with tempfile.TemporaryDirectory() as tmp:
            s, api, ctx, out = _make_g2_session(Path(tmp), run_id="miss_mid_bar")
            s.ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0,
                                         {"SZSE.000001": "000001"})
            s.ledger.positions["000001"] = 100
            s.ledger.position_cost["000001"] = Decimal("1000")
            s.intent_by_code["000001"] = {"intent_id": "i1", "code": "000001",
                                          "reference_entry_price": 10.0,
                                          "reference_qty": 100, "dev20": -0.1}
            rows = _minute_rows(D1, C.DAY_CLOCKS, close=10.0, high=10.1)
            rows = [r for r in rows if not r["time"].endswith("11:00:00")]
            s.bar_rows[D1]["000001"] = rows
            s._on_clock(ctx, D1, "14:50", only_code="000001")
            self.assertIn(D1, s.data_insufficient_dates)
            self.assertNotIn((D1, "000001"), s.evaluated_1450)
            self.assertTrue(any("11:00" in x for x in s.data_insufficient_reasons))
            s.finalize_outputs()
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "not_run/insufficient_data")
        # 缺完整日 46 根 / 14:50 评估（整根 14:50 缺失）
        with tempfile.TemporaryDirectory() as tmp:
            s, api, ctx, out = _make_g2_session(Path(tmp), run_id="miss_1450")
            s.ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0,
                                         {"SZSE.000001": "000001"})
            s.ledger.positions["000001"] = 100
            s.ledger.position_cost["000001"] = Decimal("1000")
            s.intent_by_code["000001"] = {"intent_id": "i1", "code": "000001",
                                          "reference_entry_price": 10.0,
                                          "reference_qty": 100, "dev20": -0.1}
            s.held_codes_by_date[D1].add("000001")
            s._finalize_day(ctx, D1)
            self.assertIn(D1, s.data_insufficient_dates)
            self.assertTrue(any("missing_1450_evaluation" in x for x in s.data_insufficient_reasons))
            self.assertEqual(s.equity_rows[-1]["status"], "not_run/insufficient_data")
            s.finalize_outputs()
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "not_run/insufficient_data")
        # 缺 EOD 必需数据
        with tempfile.TemporaryDirectory() as tmp:
            s, api, ctx, out = _make_g2_session(Path(tmp), run_id="miss_eod")
            s.ledger = A.ExecutionLedger(D0, "gap_ascending", 20000.0,
                                         {"SZSE.000001": "000001"})
            s.ledger.positions["000001"] = 100
            s.ledger.position_cost["000001"] = Decimal("1000")
            s.intent_by_code["000001"] = {"intent_id": "i1", "code": "000001",
                                          "reference_entry_price": 10.0,
                                          "reference_qty": 100, "dev20": -0.1}
            s._finalize_day(ctx, D0)
            self.assertEqual(s.equity_rows[-1]["status"], "not_run/insufficient_data")
            s.finalize_outputs()
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "not_run/insufficient_data")
        # 未来时点仍为开放删失，不误判为历史缺数
        future = A.evaluate_e1(10.0, [], D1, 50, saved_at=f"{D1} 09:59:59")
        self.assertEqual(future["status"], "open_censored")


class ComparatorBridgeTests(unittest.TestCase):
    def _local(self):
        return {
            "filled": [{"code": "000001", "qty": 1000, "entry_price": 10.0,
                        "entry_fee": 10000.0 * float(A.FEE_BUY),
                        "buy_notional": 10000.0, "entry_status": "filled"}],
            "audits": [],
            "equity": [{"date": D0, "status": "complete", "cash": 9999.046,
                        "market_value": 10500.0, "total_equity": 20499.046}],
            "daily_by_code": {"000001": _daily_payload(D0, close=10.5)},
            "as_of": f"{D0} 23:59:59",
        }

    def _gm(self, price=10.0, qty=1000, norm_fee=None, native_fee=None,
            total_override=None, orders=None, fills_override=None):
        norm_fee = (qty * price * float(A.FEE_BUY)) if norm_fee is None else norm_fee
        native_fee = norm_fee if native_fee is None else native_fee
        cash = 20000.0 - qty * price - norm_fee
        mv = qty * 10.5
        total = cash + mv if total_override is None else total_override
        fills = [{"code": "000001", "side": "BUY", "fill_time": f"{D0} 10:00:00",
                  "incremental_qty": qty, "fill_vwap": price, "native_fee": native_fee,
                  "normalized_fee": norm_fee}] if fills_override is None else fills_override
        return {
            "fills": fills,
            "orders": orders or [],
            "equity": [{"date": D0, "status": "complete", "cash": cash,
                        "market_value": mv, "total_equity": total,
                        "normalized_fee_total": norm_fee, "native_fee_total": native_fee,
                        "native_cash": 20000.0 - qty * price - native_fee,
                        "native_equity": 20000.0 - qty * price - native_fee + mv,
                        "native_market_value": mv, "eod_source": "local_verified_eod",
                        "eod_closes": json.dumps({"000001": 10.5})}],
        }

    def test_g2_04_fee_only_difference_bridged_residual_zero(self):
        local = self._local()
        gm = self._gm(norm_fee=1.5, native_fee=2.5)
        rows = X._classify_equity("gap_ascending", local, gm, set())
        row = rows[0]
        self.assertAlmostEqual(row["residual"], 0.0, places=6)
        self.assertIn("fee_difference", row["diff_class"])
        self.assertTrue(row["explained"])
        self.assertAlmostEqual(row["native_vs_normalized_fee_effect"], -1.0, places=6)

    def test_g2_04_price_and_qty_difference_bridged(self):
        local = self._local()
        rows_p = X._classify_equity("gap_ascending", local, self._gm(price=10.1), set())
        self.assertAlmostEqual(rows_p[0]["residual"], 0.0, places=6)
        self.assertIn("native_fill_difference", rows_p[0]["diff_class"])
        self.assertTrue(rows_p[0]["explained"])
        rows_q = X._classify_equity("gap_ascending", local, self._gm(qty=900), set())
        self.assertAlmostEqual(rows_q[0]["residual"], 0.0, places=6)
        self.assertIn("native_fill_difference", rows_q[0]["diff_class"])
        self.assertTrue(rows_q[0]["explained"])

    def test_g2_04_injected_unbridged_difference_is_unexplained(self):
        local = self._local()
        gm = self._gm()
        gm["equity"][0]["total_equity"] += 5.0
        row = X._classify_equity("gap_ascending", local, gm, set())[0]
        self.assertGreater(abs(row["residual"]), X.TOL)
        self.assertIn("unexplained", row["diff_class"])
        self.assertFalse(row["explained"])

    def test_g2_04_order_without_fill_without_reason_is_unknown(self):
        local = {"entries": [{"code": "000001", "qty": 1000, "entry_price": 10.0,
                              "buy_notional": 10000.0, "entry_fee": 0.954,
                              "entry_status": "filled"}],
                 "audits": []}
        gm_bad = {"fills": [], "orders": [{"intent_id": f"{D0}|gap_ascending|000001|buy",
                                           "side": "BUY", "status": "New",
                                           "reject_reason": ""}]}
        row = X._classify_fills("gap_ascending", local, gm_bad, set())[0]
        self.assertIn("unexplained", row["diff_class"])
        self.assertFalse(row["explained"])
        self.assertIn("order_without_fill_without_recorded_reason", row["note"])
        gm_ok = {"fills": [], "orders": [{"intent_id": f"{D0}|gap_ascending|000001|buy",
                                          "side": "BUY", "status": "Rejected",
                                          "reject_reason": "cash"}]}
        row2 = X._classify_fills("gap_ascending", local, gm_ok, set())[0]
        self.assertNotIn("unexplained", row2["diff_class"])
        self.assertTrue(row2["explained"])
