# -*- coding: utf-8 -*-
"""OSC-CASH-BUFFER-1 纯离线合成测试；不写生产树、不生成真实自然样本。"""
import ast
import json
import sys
import tempfile
import unittest
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_cash_buffer_shadow as S  # noqa: E402


class TestOscCashBufferShadow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.days = ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24",
                     "2026-12-25", "2026-12-28", "2026-12-29", "2026-12-30",
                     "2026-12-31", "2027-01-04", "2027-01-05")
        cal = self.root / "t_io" / "cache" / "daily_kline"
        cal.mkdir(parents=True)
        (cal / "index_sh000001.json").write_text(
            json.dumps({"rows": [{"date": d} for d in self.days]}), encoding="utf-8")
        self.state = self.root / "t_io" / "state" / "weak_strong_book"
        self.state.mkdir(parents=True)
        self.prices = {"000001": 99.0, "000002": 60.0}

    def tearDown(self):
        self._tmp.cleanup()

    def write_day(self, day="2026-12-28", cash=105000.0, quantities=(1000, 0),
                  targets=(1000, 0)):
        codes = ["000001", "000002"]
        gaps = [0.06, 0.05]
        devs = [-0.02, -0.04]
        stocks = [{"code": code, "name": f"股票{code}", "board": "测试",
                   "gap": gaps[i], "reason": "ok", "status": "picked", "rank": i + 1}
                  for i, code in enumerate(codes)]
        decision = {"date": day, "generated_at": f"{day} 10:00:05",
                    "strategy": "oversold_gap_confirm", "stocks": stocks,
                    "picks": [dict(row) for row in stocks]}
        prescreen = {"date": day, "candidates": {
            code: {"prev_close": 10.0, "ma20": 10.0 / (1.0 + devs[i]),
                   "name": f"股票{code}", "board": "测试"}
            for i, code in enumerate(codes)}}
        buys = [{"code": code, "price": self.prices[code],
                 "qty_target": targets[i], "qty_placed": quantities[i],
                 "defer_reason": None if quantities[i] else "below_min_lot(不足一手)"}
                for i, code in enumerate(codes)]
        fills = {
            "date": day, "strategy": "oversold_gap_confirm",
            "picks": [{"code": code, "gap": gaps[i]} for i, code in enumerate(codes)],
            "buys": buys,
            "summary": {"cash_available": cash, "cash_before": cash, "cash_read_ok": True},
            "params": {"single_budget": 100000.0, "daily_budget": 400000.0,
                       "cash_headroom": 0.95, "min_lot": 100},
        }
        for name, payload in (("decision", decision), ("prescreen", prescreen), ("fills", fills)):
            (self.state / f"{name}_{day}.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return fills

    def fake_bars(self, code, d0, d5, pop=True):
        i = self.days.index(d0)
        base = self.prices[code]
        out = {}
        for j in range(i, min(i + 6, len(self.days))):
            day = self.days[j]
            out[day] = {}
            if j == i:
                out[day]["10:00"] = {"open": base * 0.999, "close": base,
                                      "high": base * 1.001, "low": base * 0.998}
                out[day]["15:00"] = {"open": base, "close": base * 1.001,
                                      "high": base * 1.002, "low": base * 0.999}
                continue
            high = base if pop else base * 0.990
            close1000 = base * 0.998 if pop else base * 0.990
            if j == i + 1:
                for clock in ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00"):
                    out[day][clock] = {"open": base * 0.99, "close": close1000,
                                        "high": high, "low": base * 0.98}
            out[day]["14:50"] = {"open": base * 0.99, "close": base * 0.99,
                                  "high": base, "low": base * 0.98}
        return out

    def test_shadow_budget_plan_matches_isolated_production_source(self):
        """只编译三个纯函数，不导入策略包，确保预算同构且零柜台依赖。"""
        source_path = ROOT / "execution" / "auto" / "oversold_gap_confirm" / "executor.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
        names = {"_dec", "_floor_lot", "build_buy_plan"}
        selected = [node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name in names]
        self.assertEqual({node.name for node in selected}, names)
        namespace = {"Decimal": Decimal, "InvalidOperation": InvalidOperation,
                     "ROUND_DOWN": ROUND_DOWN, "_swallow": lambda *_: None}
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(source_path), "exec"), namespace)
        cases = [
            ({"picks": [{"code": "000001", "price": 99.0, "gap": 0.06},
                        {"code": "000002", "price": 20.0, "gap": 0.05}],
              "positions": {}, "cash_budget": 100000.0, "single_budget": 100000.0,
              "min_lot": 100, "cash_headroom": 0.95}),
            ({"picks": [{"code": "000001", "price": 99.0},
                        {"code": "000002", "price": 20.0},
                        {"code": "000003", "price": 0.0}],
              "positions": {"000001": {"qty": 100, "available": 0}},
              "cash_budget": 54321.09, "single_budget": 30000.0,
              "min_lot": 100, "cash_headroom": 0.95,
              "code_committed": {"000002": 1000.0}}),
        ]
        for kwargs in cases:
            with self.subTest(cash=kwargs["cash_budget"]):
                self.assertEqual(S._production_buy_plan(**kwargs),
                                 namespace["build_buy_plan"](**kwargs))
        shadow_tree = ast.parse((ROOT / "core" / "osc_cash_buffer_shadow.py").read_text(encoding="utf-8"))
        imported = {alias.name for node in ast.walk(shadow_tree) if isinstance(node, ast.Import)
                    for alias in node.names}
        imported.update(node.module or "" for node in ast.walk(shadow_tree)
                        if isinstance(node, ast.ImportFrom))
        self.assertFalse(any("gateway" in name for name in imported))

    def test_before_start_refused_without_files(self):
        self.write_day("2026-12-25")
        rec, info = S.build_record("2026-12-25", root=self.root)
        self.assertEqual(rec["status"], "not_started")
        self.assertFalse(info["written"])
        self.assertFalse((self.root / S.OUT_REL).exists())

    def test_next_pick_one_lot_reserve_reduces_first_and_adds_second(self):
        self.write_day()
        rec, info = S.build_record("2026-12-28", root=self.root)
        self.assertEqual(rec["status"], "ok")
        self.assertTrue(info["written"])
        self.assertTrue(rec["applied"])
        self.assertTrue(rec["plan_changed"])
        self.assertTrue(rec["baseline_matches_decision_picks"])
        self.assertTrue(rec["baseline_matches_fills_plan"])
        self.assertEqual([p["qty_place"] for p in rec["arms"]["baseline"]["picks"]], [1000, 0])
        self.assertEqual([p["qty_place"] for p in rec["arms"]["buffered"]["picks"]], [900, 200])
        self.assertIsNotNone(rec["arms"]["baseline"]["picks"][0]["entry_price_ref"])
        self.assertIsNotNone(rec["arms"]["baseline"]["picks"][0]["dev20"])
        self.assertAlmostEqual(rec["arms"]["buffered"]["picks"][0]["reserve_for_next"],
                               6000 * (1 + S.FEE_BUY_STOCK))
        self.assertEqual(rec["arms"]["buffered"]["picks"][1]["reserve_for_next"], 0.0)
        self.assertEqual(rec["allocations"], [
            {"code": "000001", "baseline_qty": 1000, "buffered_qty": 900,
             "removed_qty": 100, "added_qty": 0, "kind": "reduced"},
            {"code": "000002", "baseline_qty": 0, "buffered_qty": 200,
             "removed_qty": 0, "added_qty": 200, "kind": "added"},
        ])
        rec2, info2 = S.build_record("2026-12-28", root=self.root)
        self.assertTrue(info2["idempotent"])
        self.assertEqual(rec["recorded_at"], rec2["recorded_at"])

    def test_late_fills_never_backfills_frozen_natural_record(self):
        self.write_day()
        first, _ = S.build_record("2026-12-28", root=self.root)
        path = self.root / S.OUT_REL / "records" / "2026-12-28.json"
        before = path.read_bytes()
        fills_path = self.state / "fills_2026-12-28.json"
        fills = json.loads(fills_path.read_text(encoding="utf-8"))
        fills["summary"]["cash_available"] = 90000.0
        fills_path.write_text(json.dumps(fills), encoding="utf-8")
        second, info = S.build_record("2026-12-28", root=self.root)
        self.assertEqual(second, first)
        self.assertTrue(info["natural_sample_frozen"])
        self.assertTrue(info["late_input_observed"])
        self.assertEqual(path.read_bytes(), before)

    def test_missing_fills_and_invalid_cash_are_issues_not_samples(self):
        self.write_day()
        (self.state / "fills_2026-12-28.json").unlink()
        rec, _ = S.build_record("2026-12-28", root=self.root)
        self.assertEqual(rec["status"], "missing_fills")
        summary = S.build_summary(self.root)
        self.assertEqual(summary["sample"]["n_settled"], 0)
        self.assertEqual(summary["sample"]["n_issue_days"], 1)
        self.assertFalse(summary["sample"]["production_change_authorized"])

    def test_invalid_cash_is_not_a_zero_return_day(self):
        self.write_day(cash=0.0, quantities=(0, 0), targets=(0, 0))
        rec, _ = S.build_record("2026-12-28", root=self.root)
        self.assertEqual(rec["status"], "invalid_cash")
        result = S.record_and_settle("2026-12-28", root=self.root)
        self.assertEqual(result["status"], "invalid_cash")
        self.assertFalse((self.root / S.OUT_REL / "marks" / "2026-12-28.json").exists())

    def test_baseline_plan_mismatch_blocks_entire_day(self):
        self.write_day(quantities=(900, 0))
        rec, _ = S.build_record("2026-12-28", root=self.root)
        self.assertEqual(rec["status"], "baseline_plan_mismatch")
        self.assertFalse(rec["baseline_matches_fills_plan"])
        S.settle_pending("2026-12-29", root=self.root,
                         fetch_fn=lambda c, a, b: self.fake_bars(c, a, b))
        self.assertFalse((self.root / S.OUT_REL / "marks" / "2026-12-28.json").exists())
        self.assertEqual(S.build_summary(self.root)["sample"]["n_issue_days"], 1)

    def test_d0_open_then_d1_pop_settles_all_four_groups_and_identity(self):
        fills = self.write_day()
        fills_bytes = (self.state / "fills_2026-12-28.json").read_bytes()
        calls = []

        def fetch(code, d0, d5):
            calls.append((code, d0, d5))
            return self.fake_bars(code, d0, d5, pop=True)

        first = S.record_and_settle("2026-12-28", root=self.root, fetch_fn=fetch)
        self.assertEqual(first["status"], "ok")
        self.assertEqual(first["settle"], [{"record_date": "2026-12-28", "status": "pending_open"}])
        mark_path = self.root / S.OUT_REL / "marks" / "2026-12-28.json"
        mark = json.loads(mark_path.read_text(encoding="utf-8"))
        self.assertIsNotNone(mark["groups"]["baseline"]["portfolio"]["d0_close"])
        self.assertIsNone(mark["groups"]["baseline"]["portfolio"]["full_hold"])
        self.assertEqual(S.build_summary(self.root)["sample"]["n_settled"], 0)

        settled = S.settle_record("2026-12-28", "2026-12-29", root=self.root, fetch_fn=fetch)
        self.assertEqual(settled["status"], "settled")
        mark = json.loads(mark_path.read_text(encoding="utf-8"))
        self.assertEqual(mark["groups"]["baseline"]["n_trades"], 1)
        self.assertEqual(mark["groups"]["buffered"]["n_trades"], 2)
        self.assertEqual(mark["groups"]["removed"]["n_trades"], 1)
        self.assertEqual(mark["groups"]["added"]["n_trades"], 1)
        self.assertEqual(mark["groups"]["removed"]["picks"][0]["qty"], 100)
        self.assertEqual(mark["groups"]["added"]["picks"][0]["qty"], 200)
        for row in mark["groups"]["baseline"]["picks"]:
            expected = (row["exit_px"] / row["entry_price"] * (1 - S.FEE_SELL_STOCK)
                        / (1 + S.FEE_BUY_STOCK) - 1)
            self.assertAlmostEqual(row["ret_full_hold"], expected)
        self.assertAlmostEqual(
            mark["comparison"]["allocation_pnl_identity_residual"]["full_hold"], 0.0)
        self.assertIsNotNone(mark["opportunity_cost"]["removed"]["full_hold"])
        self.assertIsNotNone(mark["opportunity_cost"]["added"]["full_hold"])
        summary = S.build_summary(self.root)
        self.assertEqual(summary["sample"]["n_settled"], 1)
        self.assertEqual(summary["arm"]["n_applied_days"], 1)
        self.assertEqual(summary["arm"]["n_baseline_trades"], 1)
        self.assertEqual(summary["arm"]["n_buffered_trades"], 2)
        self.assertFalse(summary["sample"]["review_ready"])
        self.assertFalse(summary["sample"]["production_change_authorized"])

        n_calls = len(calls)
        settled_bytes = mark_path.read_bytes()
        again = S.settle_record("2026-12-28", "2027-01-05", root=self.root, fetch_fn=fetch)
        self.assertEqual(again["status"], "settled")
        self.assertEqual(len(calls), n_calls)
        self.assertEqual(mark_path.read_bytes(), settled_bytes)
        self.assertEqual((self.state / "fills_2026-12-28.json").read_bytes(), fills_bytes)
        self.assertEqual(fills["summary"]["cash_available"], 105000.0)
        self.assertFalse((self.state / "positions.json").exists())

    def test_missing_bars_is_pending_then_retries_without_zero_fill(self):
        self.write_day()
        S.build_record("2026-12-28", root=self.root)

        def bad(code, d0, d5):
            return {} if code == "000002" else self.fake_bars(code, d0, d5)

        first = S.settle_record("2026-12-28", "2026-12-29", root=self.root, fetch_fn=bad)
        self.assertEqual(first["status"], "pending_bars")
        mark_path = self.root / S.OUT_REL / "marks" / "2026-12-28.json"
        mark = json.loads(mark_path.read_text(encoding="utf-8"))
        self.assertIsNone(mark["groups"]["buffered"]["portfolio"]["full_hold"])
        self.assertIsNone(mark["groups"]["added"]["portfolio"]["full_hold"])
        second = S.settle_record("2026-12-28", "2026-12-29", root=self.root,
                                 fetch_fn=lambda c, a, b: self.fake_bars(c, a, b))
        self.assertEqual(second["status"], "settled")

    def test_nonpop_expires_on_d5_and_keeps_comparison_additive(self):
        self.write_day()
        S.build_record("2026-12-28", root=self.root)
        result = S.settle_record("2026-12-28", "2027-01-05", root=self.root,
                                 fetch_fn=lambda c, a, b: self.fake_bars(c, a, b, pop=False))
        self.assertEqual(result["status"], "settled")
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-28.json").read_text(encoding="utf-8"))
        self.assertEqual(mark["target_d5"], "2027-01-05")
        for name in ("baseline", "buffered"):
            self.assertTrue(all(p["exit_reason"] == "horizon_expired"
                                for p in mark["groups"][name]["picks"]))
        self.assertAlmostEqual(
            mark["comparison"]["allocation_pnl_identity_residual"]["full_hold"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
