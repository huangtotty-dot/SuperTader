# -*- coding: utf-8 -*-
"""候选㊲全持有期影子：离线临时目录，零委托、零生产账本写入。"""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_full_hold_shadow as FH  # noqa: E402


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class TestFullHoldShadow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="osc_full_hold_shadow_")
        self.root = Path(self.tmp.name)
        days = ["2026-12-%02d" % d for d in (11, 14, 15, 16, 17)]
        write_json(self.root / "t_io/cache/daily_kline/index_sh000001.json",
                   {"rows": [{"date": d} for d in days]})
        ranks = {
            "20261211": [("大消费", 4), ("机器人", 8)],
            "20261214": [("大消费", 4), ("机器人", 7)],
            "20261215": [("大消费", 7), ("机器人", 6)],
        }
        summary = {}
        for day, head in ranks.items():
            rows = [{"板块": b, "排名": r} for b, r in head]
            rows += [{"板块": "其他%d" % i, "排名": i + 10} for i in range(14)]
            summary[day] = rows
        write_json(self.root / "stock_hunter/history/daily_summary.json", summary)
        write_json(self.root / "t_io/state/weak_strong_book/positions.json", self.book())

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def book():
        return {"open": {
            "600001": {"entry_date": "2026-12-15", "entry_price": 10.0,
                       "qty": 1000, "days_held": 0, "temp": 48.0, "board": "大消费"},
            "600002": {"entry_date": "2026-12-11", "entry_price": 20.0,
                       "qty": 500, "days_held": 2, "temp": 64.2, "board": "机器人"},
            "600003": {"entry_date": "2026-12-16", "entry_price": 8.0,
                       "qty": 100, "days_held": 0, "temp": 48.0, "board": "大消费"},
        }, "closed": {}}

    @staticmethod
    def history(rows):
        return pd.DataFrame([{"symbol": "SHSE." + code, "eob": tm, "open": op,
                              "high": hi, "low": min(op, cl), "close": cl}
                             for code, tm, op, hi, cl in rows])

    def test_plan_covers_d1_and_older_but_not_t1_same_day(self):
        payload, _ = FH.save_plan(str(self.root), "2026-12-16", self.book()["open"],
                                  now=dt.datetime(2026, 12, 16, 9, 31))
        self.assertTrue(payload["natural"])
        rows = {r["code"]: r for r in payload["positions"]}
        self.assertEqual(set(rows), {"600001", "600002"})
        self.assertEqual(rows["600001"]["target_px"], 10.3)
        self.assertEqual(rows["600002"]["target_px"], 21.0)
        self.assertTrue(rows["600001"]["p2_armed"])
        self.assertEqual(rows["600001"]["p2_signal_date"], "2026-12-15")
        self.assertFalse(rows["600002"]["p2_armed"])

    def test_prior_exit_is_not_repeated_and_pairs_when_actual_later_settles(self):
        FH.save_plan(str(self.root), "2026-12-16", self.book()["open"],
                     now=dt.datetime(2026, 12, 16, 9, 31))
        history = self.history([
            ("600001", "2026-12-16 09:31:00", 10.31, 10.32, 10.31),
            ("600001", "2026-12-16 10:00:00", 10.2, 10.25, 10.2),
            ("600002", "2026-12-16 10:00:00", 20.0, 20.1, 20.0),
        ])
        first = FH.finalize(str(self.root), "2026-12-16", self.book(), history,
                            now=dt.datetime(2026, 12, 16, 14, 57))
        row = next(r for r in first["positions"] if r["code"] == "600001")
        self.assertEqual(row["p1_status"], "filled_pre10")
        self.assertEqual(row["p1_price"], 10.31)
        self.assertEqual(row["p2_status"], "triggered_10am")
        self.assertEqual(row["p2_price"], 10.2)
        self.assertIsNone(row.get("p1_delta_pp"), "真实 A 未结算时不提前配收益")

        next_book = self.book()
        next_book["open"].pop("600001")
        next_book["closed"]["600001"] = {
            "entry_date": "2026-12-15", "entry_price": 10.0, "exit_date": "2026-12-17",
            "exit_price": 10.0, "exit_qty": 1000, "exit_reason": "horizon_expired"}
        FH.save_plan(str(self.root), "2026-12-17", next_book["open"],
                     now=dt.datetime(2026, 12, 17, 9, 31))
        second = FH.finalize(str(self.root), "2026-12-17", next_book, None,
                             now=dt.datetime(2026, 12, 17, 14, 57))
        row = next(r for r in second["positions"] if r["code"] == "600001")
        self.assertEqual(row["p1_status"], "completed_prior_recovered")
        self.assertEqual(row["p1_exit_date"], "2026-12-16")
        self.assertAlmostEqual(row["p1_delta_pp"], 100 * ((10.31 / 10 - 1 - FH.COST) - (1 - 1 - FH.COST)))
        self.assertAlmostEqual(row["p2_delta_pp"], 2.0)
        state = read_json(self.root / "t_io/validation/osc_full_hold_exit_shadow/shadow/state.json")
        self.assertEqual(state["p1_completed"]["600001|2026-12-15"]["date"], "2026-12-16")
        summary = FH.build_summary(str(self.root))
        self.assertEqual(summary["p1"]["paired"]["n"], 1)
        self.assertEqual(summary["p2"]["paired"]["n"], 1)

    def test_real_pop_cannot_fill_after_10am(self):
        book = {"open": {}, "closed": {"600001": {
            "entry_date": "2026-12-15", "entry_price": 10.0, "exit_date": "2026-12-16",
            "exit_price": 10.5, "exit_qty": 1000, "exit_reason": "pop_sell"}}}
        open_pos = self.book()["open"]
        FH.save_plan(str(self.root), "2026-12-16", open_pos,
                     now=dt.datetime(2026, 12, 16, 9, 31))
        history = self.history([
            ("600001", "2026-12-16 10:00:00", 10.1, 10.2, 10.1),
            ("600001", "2026-12-16 10:01:00", 10.6, 11.0, 10.8),
            ("600002", "2026-12-16 10:00:00", 20.0, 20.1, 20.0),
        ])
        result = FH.finalize(str(self.root), "2026-12-16", book, history)
        row = next(r for r in result["positions"] if r["code"] == "600001")
        self.assertEqual(row["p1_status"], "original_exit_no_limit_fill")
        self.assertEqual(row["p1_price"], 10.5)

    def test_late_start_never_writes_natural_state_or_summary(self):
        payload, path = FH.save_plan(str(self.root), "2026-12-16", self.book()["open"],
                                     now=dt.datetime(2026, 12, 16, 11, 0), natural=True)
        self.assertFalse(payload["natural"])
        self.assertIn("late_start", path)
        result = FH.finalize(str(self.root), "2026-12-16", self.book(), None)
        self.assertFalse(result["natural"])
        self.assertFalse((self.root / "t_io/validation/osc_full_hold_exit_shadow/shadow/state.json").exists())
        self.assertEqual(FH.build_summary(str(self.root))["n_dates"], 0)

    def test_d1_no_fill_keeps_same_position_active_on_d2(self):
        FH.save_plan(str(self.root), "2026-12-16", self.book()["open"],
                     now=dt.datetime(2026, 12, 16, 9, 31))
        first = FH.finalize(str(self.root), "2026-12-16", self.book(), self.history([
            ("600001", "2026-12-16 10:00:00", 10.1, 10.2, 10.1),
        ]), now=dt.datetime(2026, 12, 16, 14, 57))
        row = next(r for r in first["positions"] if r["code"] == "600001")
        self.assertEqual(row["p1_status"], "no_fill_open")

        plan, _ = FH.save_plan(str(self.root), "2026-12-17", self.book()["open"],
                               now=dt.datetime(2026, 12, 17, 9, 31))
        planned = next(r for r in plan["positions"] if r["code"] == "600001")
        self.assertTrue(planned["p1_active"], "D+1 未成交不得把同一仓位的后续持有日标记完成")
        second = FH.finalize(str(self.root), "2026-12-17", self.book(), self.history([
            ("600001", "2026-12-17 09:40:00", 10.2, 10.32, 10.25),
        ]), now=dt.datetime(2026, 12, 17, 14, 57))
        row = next(r for r in second["positions"] if r["code"] == "600001")
        self.assertEqual(row["p1_status"], "filled_pre10")
        self.assertEqual(row["p1_exit_date"], "2026-12-17")
        self.assertEqual(row["p1_price"], 10.3)

    def test_same_day_and_future_eod_rank_cannot_change_signal(self):
        path = self.root / "stock_hunter/history/daily_summary.json"
        summary = read_json(path)
        future_rows = [{"板块": "大消费", "排名": 1}]
        future_rows += [{"板块": "其他%d" % i, "排名": i + 10} for i in range(15)]
        summary["20261216"] = future_rows
        write_json(path, summary)
        payload, _ = FH.save_plan(str(self.root), "2026-12-16", self.book()["open"],
                                  now=dt.datetime(2026, 12, 16, 9, 31))
        row = next(r for r in payload["positions"] if r["code"] == "600001")
        self.assertTrue(row["p2_armed"])
        self.assertEqual(row["p2_signal_date"], "2026-12-15")
        self.assertEqual(row["p2_rank_prev2"], 4)
        self.assertEqual(row["p2_rank_prev1"], 7)
        self.assertEqual(payload["rank_proof"]["prev1"], "2026-12-15")

    def test_hook_adapter_uses_injected_history_and_never_gateway(self):
        sys.path.insert(0, str(ROOT / "execution" / "auto"))
        from oversold_gap_confirm import hooks

        class GM:
            ADJUST_PREV = 1
            history = None

        class RT:
            def __init__(self, outer):
                self.book_dir = str(outer.root / "t_io/state/weak_strong_book")
                self.gm = GM()
                self.gm.history = lambda **_kwargs: outer.history([])
                self.audits = []
                self.logs = []

            def code_to_gm(self, code):
                return "SHSE." + code

            def sdk_call(self, _desc, fn):
                return fn()

            def audit(self, rec):
                self.audits.append(rec)

            def log(self, message):
                self.logs.append(message)

        rt = RT(self)
        n = hooks.run_full_hold_plan(rt, dt.datetime(2026, 12, 16, 9, 31), "2026-12-16")
        self.assertEqual(n, 2)
        result = hooks.run_full_hold_final(rt, None, dt.datetime(2026, 12, 16, 14, 57), "2026-12-16")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["natural"])
        self.assertFalse(hasattr(rt, "gateway"), "影子适配器不得索取交易网关")

    def test_missing_p2_10am_is_explicit_not_morning_high(self):
        FH.save_plan(str(self.root), "2026-12-16", self.book()["open"],
                     now=dt.datetime(2026, 12, 16, 9, 31))
        history = self.history([("600001", "2026-12-16 09:35:00", 10.0, 99.0, 10.0)])
        result = FH.finalize(str(self.root), "2026-12-16", self.book(), history)
        row = next(r for r in result["positions"] if r["code"] == "600001")
        self.assertEqual(row["p2_status"], "triggered_10am")
        self.assertEqual(row["p2_price"], 10.0,
                         "09:35 是10:00前最后一根60s收盘；早盘最高99不得成为退潮价")
        self.assertNotEqual(row["p2_price"], 99.0)


if __name__ == "__main__":
    unittest.main()
