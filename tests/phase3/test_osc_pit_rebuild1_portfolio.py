# -*- coding: utf-8 -*-
"""OSC-PIT-REBUILD-1 组合仿真/对账/版本隔离测试（P2.2 约束）。"""
from __future__ import annotations

import copy
import csv
import hashlib
import json
import statistics
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_pit_rebuild1 as R  # noqa: E402

CFG_SYN = {"start_date": "2026-07-20", "end_date": "2026-07-31", "bootstrap_iters": 200}


def _read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def run_syn(bundle=None, out_dir=None, cfg=None):
    b = bundle if bundle is not None else R.synthetic_bundle()
    c = {**R.DEFAULT_CONFIG, **CFG_SYN, **(cfg or {})}
    return R.run_rebuild(b, c, out_dir=out_dir, run_id=Path(out_dir).name)


class TestPortfolioConstraints(unittest.TestCase):
    def test_build_buy_plan_lot_min_commission_cash(self):
        self.assertEqual(R.floor_lot(99500.0, 10.0, 100), 9900)
        self.assertEqual(R.floor_lot(999.0, 10.0, 100), 0)
        self.assertAlmostEqual(R.fee_yuan(10000.0, "BUY"), 5.1, places=9)
        self.assertAlmostEqual(R.fee_yuan(10000.0, "SELL"), 10.1, places=9)
        self.assertAlmostEqual(R.fee_yuan(60000.0, "BUY"), 5.124 + 0.6, places=6)
        picks = [{"code": "600001", "price": 10.0, "gap": 0.04},
                 {"code": "600002", "price": 10.0, "gap": 0.03},
                 {"code": "600003", "price": 10.0, "gap": 0.02}]
        picks.append({"code": "600004", "price": 10.0, "gap": 0.01})
        plan = R.call_production_buy_plan(picks, {}, cash_budget=150000.0,
                                          single_budget=100000.0, min_lot=100,
                                          cash_headroom=0.95)
        self.assertEqual(plan[0]["qty_place"], 10000)
        self.assertEqual(plan[1]["qty_place"], 4700)
        self.assertEqual(plan[2]["qty_place"], 200)
        self.assertEqual(plan[3]["qty_place"], 0)
        self.assertIn("below_min_lot", plan[3]["defer_reason"])
        for r in plan:
            self.assertEqual(r["qty_place"] % 100, 0)
        rr = R.net_return_pct_with_fees(10.0, 10.5, 1000, slippage_bp=10.0)
        self.assertAlmostEqual(rr["buy_fee"], 5.1001, places=6)
        self.assertAlmostEqual(rr["sell_fee"], 10.3499, places=6)
        self.assertLess(rr["ret_pct"], 5.0)
        self.assertGreater(rr["ret_pct"], 4.5)

    def test_portfolio_synthetic_run_constraints_and_reconciliation(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            port = res["portfolio"]
            ps = port["summary"]
            fills = port["fills"]
            buys = [f for f in fills if f["side"] == "BUY"]
            sells = [f for f in fills if f["side"] == "SELL"]
            self.assertTrue(buys)
            self.assertTrue(sells)
            for f in buys + sells:
                self.assertEqual(int(f["qty"]) % 100, 0)
                self.assertGreater(f["qty"], 0)
            for t in port["closed_trades"]:
                self.assertGreater(t["exit_date"], t["entry_date"])  # T+1
            for d in port["daily"]:
                self.assertGreaterEqual(d["cash"], -1e-6)
                self.assertAlmostEqual(d["equity"], d["cash"] + d["market_value"], places=6)
                day_buy_notional = sum(f["notional"] for f in buys if f["date"] == d["date"])
                self.assertLessEqual(day_buy_notional, 400000.0 + 1e-6)
            for f in buys:
                self.assertLessEqual(f["qty"] * f["price_ref"], 100000.0 + 1e-6)
            self.assertTrue(ps["reconciliation_cash_plus_mv_equals_equity"])
            self.assertTrue(ps["reconciliation_initial_plus_pnl_equals_equity"])
            self.assertAlmostEqual(
                ps["initial_cash"] + ps["realized_pnl_yuan"] + ps["unrealized_pnl_yuan"],
                ps["final_equity"], places=4)
            # 未闭合持仓不是最终绩效：open positions 不计入 closed_trades
            open_codes = {p["code"] for p in port["open_positions"]}
            closed_codes = {t["code"] for t in port["closed_trades"]}
            self.assertFalse(open_codes & closed_codes)

    def test_portfolio_cash_shortage_no_fill_and_opportunity_cost(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td, cfg={"portfolio_initial_cash": 150000.0})
            ps = res["portfolio"]["summary"]
            self.assertLessEqual(ps["initial_cash"], 150000.0)
            self.assertGreater(ps["no_fill_count"], 0)
            self.assertGreater(ps["n_closed_trades"], 0)
            reasons = set(ps["no_fill_reason_counts"])
            self.assertIn("below_min_lot(不足一手)", reasons)
            for d in res["portfolio"]["daily"]:
                self.assertGreaterEqual(d["cash"], -1e-6)
            self.assertTrue(ps["reconciliation_cash_plus_mv_equals_equity"])
            # 机会成本仅来自有 B0 反事实收益的 picks；不得把未成交当 0 收益成交
            nf = res["portfolio"]["no_fill_rows"]
            for row in nf:
                self.assertNotEqual(row.get("opportunity_cost_ret_pct"), 0.0)

    def test_portfolio_t1_limit_down_halt(self):
        b = R.synthetic_bundle()
        cal = b["calendar"]
        i0 = cal.index("2026-07-20")
        d1, d2, d3 = cal[i0 + 1], cal[i0 + 2], cal[i0 + 3]
        code = "600002"
        entry = 10.93
        # D 收盘 10.93*1.005 ≈ 10.98 → 跌停价约 9.89
        prev_d_close = next(r[4] for r in b["daily"][code] if r[0] == "2026-07-20")
        ld = R.limit_down_price(prev_d_close, code)
        # D+1 封死跌停；D+2 停牌（无日线/分钟）；D+3 恢复收盘 9.4（不跌停）
        new_daily = []
        for r in b["daily"][code]:
            if r[0] == "2026-07-20":
                new_daily.append(r)
            elif r[0] == d1:
                new_daily.append((d1, ld, ld, ld, ld, 100000.0))
            elif r[0] == d2:
                continue  # halt
            elif r[0] == d3:
                new_daily.append((d3, 9.4, 9.42, 9.38, 9.4, 100000.0))
            else:
                new_daily.append(r)
        b["daily"][code] = new_daily
        b["mins30"][code][d1] = [
            ("09:30", ld, ld, ld, ld, 100.0), ("10:00", ld, ld, ld, ld, 5000.0),
            ("15:00", ld, ld, ld, ld, 1000.0)]
        b["mins30"][code].pop(d2, None)
        b["mins30"][code][d3] = [
            ("09:30", 9.4, 9.4, 9.4, 9.4, 100.0),
            ("10:00", 9.4, 9.42, 9.38, 9.4, 5000.0),
            ("15:00", 9.4, 9.4, 9.4, 9.4, 1000.0)]
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            port = res["portfolio"]
            blocked = [f for f in port["fills"] if f["side"] == "SELL_BLOCKED"]
            self.assertTrue(any(f["code"] == code and f["date"] == d1 for f in blocked))
            closed = next(t for t in port["closed_trades"] if t["code"] == code)
            self.assertEqual(closed["exit_date"], d3)
            self.assertEqual(closed["exit_reason"], "horizon_expired")
            # T+1：任何闭合交易都不能在入场日卖出
            for t in port["closed_trades"]:
                self.assertGreater(t["exit_date"], t["entry_date"])

    def test_limit_up_entry_no_fill_in_portfolio(self):
        b = R.synthetic_bundle()
        code = "600099"
        cal = b["calendar"]
        d0 = "2026-07-20"
        i0 = cal.index(d0)
        prev_close = 10.0
        lu = R.limit_up_price(prev_close, code)
        rows = []
        for i, d in enumerate(cal):
            if i <= i0 - 3:
                rows.append((d, 11.0, 11.0, 11.0, 11.0, 100000.0))
            elif i == i0 - 2:
                rows.append((d, 9.0, 9.0, 9.0, 9.0, 100000.0))
            elif i == i0 - 1:
                rows.append((d, prev_close, prev_close, prev_close, prev_close, 100000.0))
            elif i == i0:
                rows.append((d, prev_close, lu, lu, lu, 100000.0))
            else:
                rows.append((d, lu, lu, lu, lu, 100000.0))
        b["daily"][code] = rows
        b["boards"][code] = "测试板"
        b["meta"][code] = {"name": "涨停测试"}
        b["mins30"][code] = {}
        b["mins30"][code][cal[i0 - 1]] = [
            ("09:30", prev_close, prev_close, prev_close, prev_close, 100.0),
            ("10:00", prev_close, prev_close, prev_close, prev_close, 1000.0),
            ("15:00", prev_close, prev_close, prev_close, prev_close, 1000.0)]
        for i, d in enumerate(cal):
            if i < i0:
                continue
            if d == d0:
                bars = [("09:30", prev_close, prev_close, prev_close, prev_close, 100.0),
                        ("10:00", prev_close, lu, prev_close, lu, 50000.0)]
            else:
                bars = [("09:30", lu, lu, lu, lu, 100.0),
                        ("10:00", lu, lu, lu, lu, 1000.0)]
            bars += [(t, lu, lu, lu, lu, 100.0) for t in
                     ("10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00")]
            b["mins30"][code][d] = bars
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td, cfg={"top_n": 10})
            port = res["portfolio"]
            self.assertFalse(any(f.get("code") == code and f["side"] == "BUY"
                                 for f in port["fills"]))
            self.assertTrue(any(nf["code"] == code and nf["reason"] == "entry_no_fill_limit_up"
                                for nf in port["no_fill_rows"]))
            # 研究层同样 no_fill，不得当成交
            tr = next(t for t in res["trades"] if t["code"] == code)
            self.assertEqual(tr["status"], R.NO_FILL)


class TestVersionAndAccountReconciliation(unittest.TestCase):
    def test_version_comparability_not_merged(self):
        positions = {
            "open": {"600010": {"entry_date": "2026-12-22", "entry_price": 10.0,
                                "qty": 1000}},
            "closed": {
                "600001": {"entry_date": "2026-10-19", "entry_price": 10.0,
                           "exit_price": 9.0, "qty": 1000, "exit_date": "2026-10-22"},
                "600002": {"entry_date": "2026-11-26", "entry_price": 10.0,
                           "exit_price": 10.5, "qty": 1000, "exit_date": "2026-12-01"},
                "600003": {"entry_date": "2026-12-20", "entry_price": 10.0,
                           "exit_price": 9.5, "qty": 1000, "exit_date": "2026-12-23"},
                "600004": {"entry_date": "2026-12-21", "entry_price": 10.0,
                           "exit_price": None, "qty": 1000},
            },
        }
        v = R.build_version_comparability(positions)
        closed = [r for r in v["rows"] if r["status"] == "closed"]
        opened = [r for r in v["rows"] if r["status"] == "open_marks_not_final"]
        self.assertEqual(len(closed), 3)
        self.assertEqual(len(opened), 1)
        for r in v["rows"]:
            self.assertFalse(r["combinable_with_current"])
            self.assertTrue(r["non_combinable_reason"])
        by = {r["version"]: r for r in closed}
        self.assertIn("legacy(<2026-11-26)", by)
        self.assertIn("tcombo_v1(2026-11-26~2026-12-19)", by)
        self.assertIn("tcombo_pop05(>=2026-12-20)", by)
        self.assertAlmostEqual(by["legacy(<2026-11-26)"]["mean_price_ret_pct"], -10.0)
        self.assertAlmostEqual(by["tcombo_v1(2026-11-26~2026-12-19)"]["mean_price_ret_pct"], 5.0)
        self.assertAlmostEqual(by["tcombo_pop05(>=2026-12-20)"]["mean_price_ret_pct"], -5.0)
        self.assertFalse(v["all_versions_combinable"])

    def test_account_reconciliation_unreconciled_gap_forbids_exact_return(self):
        cal = R._weekdays("2026-12-01", "2026-12-25")
        last = cal[-1]
        bundle = {
            "calendar": cal,
            "daily": {
                "600010": [(last, 9.0, 9.1, 8.9, 9.0, 100000.0)],
                "600001": [(last, 9.0, 9.1, 8.9, 9.0, 100000.0)],
            },
            "equity_daily_latest": {"date": last, "equity": 10000.0, "cash": 1000.0,
                                    "market_value": 9000.0},
            "equity_daily_first": {"date": "2026-08-31", "equity": 50000.0},
            "positions": {
                "open": {"600010": {"entry_date": "2026-12-22", "entry_price": 10.0,
                                    "qty": 1000}},
                "closed": {"600001": {"entry_date": "2026-10-19", "entry_price": 10.0,
                                      "exit_price": 9.0, "exit_qty": 1000},
                           "600009": {"entry_date": "2026-10-20", "entry_price": 10.0,
                                      "exit_price": 9.5, "exit_qty": 1000}},
            },
            "attribution_summary": {"periods": {
                "legacy": {"pnl_est": -5000.0},
                "ALL": {"pnl_est": -5000.0}}},
        }
        rec = R.build_account_reconciliation(bundle)
        self.assertTrue(rec["snapshot_reconciled"])
        self.assertFalse(rec["cumulative_reconciled"])
        self.assertFalse(rec["osc_exact_return_allowed"])
        self.assertFalse(rec["osc_exact_return_reported"])
        self.assertLess(rec["unreconciled_gap_yuan"], -1000.0)
        self.assertIn("未逐笔对账", rec["note"])
        cum = next(r for r in rec["rows"]
                   if r["check"] == "cumulative_equity_change_vs_ledger_pnl")
        self.assertEqual(cum["status"], "UNRECONCILED")
        self.assertAlmostEqual(cum["difference"], rec["unreconciled_gap_yuan"], places=6)
        # 无 equity_daily 数据时也禁止输出精确收益率
        rec2 = R.build_account_reconciliation({"calendar": cal, "positions": {},
                                               "daily": {}, "equity_daily_latest": {}})
        self.assertFalse(rec2["osc_exact_return_allowed"])
        self.assertFalse(rec2["osc_exact_return_reported"])

    def test_summary_reports_unreconciled_flag(self):
        b = R.synthetic_bundle()
        cal = b["calendar"]
        last = cal[-1]
        b["equity_daily_latest"] = {"date": last, "equity": 10000.0, "cash": 1000.0,
                                    "market_value": 9000.0}
        b["equity_daily_first"] = {"date": "2026-05-01", "equity": 50000.0}
        b["daily"]["600010"] = [(last, 9.0, 9.1, 8.9, 9.0, 100000.0)]
        b["positions"] = {
            "open": {"600010": {"entry_date": last, "entry_price": 10.0, "qty": 1000}},
            "closed": {"600001": {"entry_date": "2026-10-19", "entry_price": 10.0,
                                  "exit_price": 9.0, "exit_qty": 1000}},
        }
        b["attribution_summary"] = {"periods": {"legacy": {"pnl_est": -1000.0},
                                                "ALL": {"pnl_est": -1000.0}}}
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            s = res["summary"]
            self.assertFalse(s["key_results"]["account_cumulative_reconciled"])
            self.assertFalse(s["key_results"]["osc_exact_return_reported"])
            self.assertLess(s["key_results"]["account_unreconciled_gap_yuan"], -1000.0)
            self.assertIn("UNRECONCILED", s["deliverable_status"]["account_reconciliation"])
            self.assertFalse(s["production_ready"])
            self.assertFalse(s["production_change_authorized"])
            self.assertTrue(s["research_only"])
            self.assertIn(s["final_status"], (
                "RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW", "RESEARCH_PASS_PENDING_FORWARD",
                "BLOCKED_DATA", "FAIL_IMPLEMENTATION"))

    def test_oos_and_recovery_gate_never_authorizes_production(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            oos = res["oos"]
            self.assertFalse(oos["confirmatory_oos_claim"])
            self.assertFalse(oos["walk_forward_rule_selection_performed"])
            gate = res["summary"]["recovery_gate"]
            self.assertFalse(gate["recovery_eligible"])
            self.assertTrue(gate["canary_not_authorized"])
            self.assertFalse(gate["production_change_authorized"])
            conds = {c["condition"]: c for c in gate["conditions"]}
            self.assertFalse(conds["natural_forward_same_version_sufficient"]["passed"])
            self.assertFalse(conds["data_completeness_and_manifest"]["passed"])


class TestFix1F3RecoveryGate(unittest.TestCase):
    @staticmethod
    def _all_pass_inputs():
        cal_days = ["2026-12-%02d" % d for d in range(20, 27)]
        closed = {}
        for i in range(60):
            day = "2026-12-%02d" % (20 + (i % 5))
            closed["C%04d" % i] = {
                "entry_date": "2026-12-%s" % ("20" if i % 5 == 0 else "21" if i % 5 == 1
                                              else "22" if i % 5 == 2 else "23" if i % 5 == 3
                                              else "24"),
                "exit_date": "2026-12-25", "entry_price": 10.0, "exit_price": 11.0,
            }
        # 用 30+ 个不同入场日（字符串日期；仅用于实际计数函数）
        closed = {}
        for i in range(60):
            day = "2026-02-%02d" % (1 + (i % 28))
            # 让日期 >= 2026-12-20 且 30+ 个不同日期 → 用 2027-01 日期
            day = "2027-01-%02d" % (1 + (i % 28))
            closed["C%04d" % i] = {"entry_date": day, "exit_date": "2027-02-01",
                                   "entry_price": 10.0, "exit_price": 11.0}
        for i in range(10):
            day = "2027-02-%02d" % (1 + i)
            closed["D%04d" % i] = {"entry_date": day, "exit_date": "2027-03-01",
                                   "entry_price": 10.0, "exit_price": 11.0}
        bundle = {"positions": {"open": {}, "closed": closed}}
        version = {"all_versions_combinable": False, "unversioned_closed": 0,
                   "rows": [{"version": "tcombo_pop05(>=2026-12-20)"}]}
        stats = {
            "trade_weighted": {"mean_pct": 2.0, "ci95": [1.0, 3.0]},
            "daily_equal_weight": {"mean_pct": 2.0, "ci95": [1.0, 3.0]},
            "execution_grade": {
                "production_ready": True, "n_production_grade": 10, "n_proxy_replay": 0,
                "proxy_ratio": 0.0, "vwap_exact_ratio": 1.0, "minute_path_1min_ratio": 1.0,
                "manifest_complete": True,
            },
        }
        portfolio = {"summary": {"daily_return_ci95": [1.0, 3.0], "n_days": 40}}
        oos = {
            "confirmatory_oos_available": True,
            "confirmatory_oos_metrics": {"trade_weighted_mean_net_pct": 2.0,
                                         "daily_equal_mean_net_pct": 2.0},
            "blocks": [{"block": "b1", "trade_weighted_ci95": [1.0, 3.0],
                        "trade_weighted_mean_net_pct": 2.0, "resolved": 60,
                        "by_pool_source": {"production_snapshot": {"resolved": 60}}}],
        }
        cfg = {**R.DEFAULT_CONFIG, "economic_threshold_net_pct": 0.20}
        trades = [{"status": R.RESOLVED, "ret_net_pct": 2.0, "date": "2027-01-05"}] * 60
        return trades, stats, portfolio, oos, cfg, bundle, version

    def test_f3_hardcoded_removed_and_all_conditions_pass_still_no_production_auth(self):
        trades, stats, portfolio, oos, cfg, bundle, version = self._all_pass_inputs()
        gate = R.evaluate_recovery_gate(trades, stats, portfolio, oos, cfg,
                                        bundle=bundle, version=version)
        self.assertTrue(gate["all_conditions_passed"])
        self.assertTrue(gate["recovery_eligible"])
        self.assertFalse(gate["production_change_authorized"])
        self.assertTrue(gate["canary_not_authorized"])
        self.assertFalse(gate["production_ready"])
        by = {c["condition"]: c for c in gate["conditions"]}
        self.assertTrue(by["oos_net_mean_above_frozen_threshold"]["passed"])
        self.assertEqual(by["oos_net_mean_above_frozen_threshold"]["observed"],
                         {"trade_weighted_mean_net_pct": 2.0,
                          "daily_equal_mean_net_pct": 2.0})
        self.assertTrue(by["natural_forward_same_version_sufficient"]["passed"])
        self.assertEqual(by["natural_forward_same_version_sufficient"]["observed"]
                         ["current_version_closed_with_price"], 70)
        self.assertTrue(by["data_completeness_and_manifest"]["passed"])
        self.assertTrue(by["no_unexplained_version_mixing"]["passed"])

    def test_f3_any_condition_fail_means_recovery_eligible_false(self):
        trades, stats, portfolio, oos, cfg, bundle, version = self._all_pass_inputs()
        for mutate in ("daily_ci_cross", "tw_ci_cross", "port_ci_cross", "blocks_negative",
                       "natural_zero", "proxy_data", "manifest_false", "version_unversioned"):
            st = copy.deepcopy(stats); po = copy.deepcopy(portfolio); oo = copy.deepcopy(oos)
            bu = copy.deepcopy(bundle); ve = copy.deepcopy(version)
            if mutate == "daily_ci_cross":
                st["daily_equal_weight"]["ci95"] = [-1.0, 3.0]
            elif mutate == "tw_ci_cross":
                st["trade_weighted"]["ci95"] = [-1.0, 3.0]
            elif mutate == "port_ci_cross":
                po["summary"]["daily_return_ci95"] = [-1.0, 3.0]
            elif mutate == "blocks_negative":
                oo["blocks"][0]["trade_weighted_ci95"] = [-2.0, 3.0]
            elif mutate == "natural_zero":
                bu["positions"] = {"open": {}, "closed": {}}
            elif mutate == "proxy_data":
                st["execution_grade"].update({"n_production_grade": 0, "n_proxy_replay": 10,
                                              "proxy_ratio": 1.0, "production_ready": False})
            elif mutate == "manifest_false":
                st["execution_grade"]["manifest_complete"] = False
            elif mutate == "version_unversioned":
                ve["unversioned_closed"] = 1
            gate = R.evaluate_recovery_gate(trades, st, po, oo, cfg,
                                            bundle=bu, version=ve)
            self.assertFalse(gate["all_conditions_passed"], mutate)
            self.assertFalse(gate["recovery_eligible"], mutate)
            self.assertFalse(gate["production_change_authorized"], mutate)
            self.assertTrue(gate["canary_not_authorized"], mutate)

    def test_f3_oos_condition_na_without_confirmatory_oos_even_if_full_sample_high(self):
        trades, stats, portfolio, oos, cfg, bundle, version = self._all_pass_inputs()
        oos["confirmatory_oos_available"] = False
        oos["confirmatory_oos_claim"] = False
        gate = R.evaluate_recovery_gate(trades, stats, portfolio, oos, cfg,
                                        bundle=bundle, version=version)
        c = next(c for c in gate["conditions"]
                 if c["condition"] == "oos_net_mean_above_frozen_threshold")
        self.assertFalse(c["passed"])
        self.assertIsNone(c["observed"])
        self.assertEqual(c["na_reason"], "confirmatory_oos_not_available")
        self.assertEqual(c["descriptive_full_sample_only"]["label"], "descriptive_not_oos")
        self.assertFalse(gate["recovery_eligible"])

    def test_f3_natural_forward_counts_are_computed_not_hardcoded(self):
        trades, stats, portfolio, oos, cfg, bundle, version = self._all_pass_inputs()
        nf_full = R.evaluate_natural_forward_sufficiency(bundle, version, cfg)
        self.assertTrue(nf_full["passed"])
        self.assertEqual(nf_full["observed"]["current_version_closed_with_price"], 70)
        cfg_hi = {**cfg, "natural_forward_min_closed_trades": 100}
        self.assertFalse(R.evaluate_natural_forward_sufficiency(bundle, version,
                                                                cfg_hi)["passed"])
        empty = {"positions": {"open": {}, "closed": {}}}
        nf0 = R.evaluate_natural_forward_sufficiency(empty, version, cfg)
        self.assertFalse(nf0["passed"])
        self.assertEqual(nf0["observed"]["current_version_closed_with_price"], 0)

    def test_f3_selected_zero_returns_blocked_data_with_headers(self):
        b = R.synthetic_bundle()
        cfg = {"top_n": 0}
        with tempfile.TemporaryDirectory() as td:
            c = {**R.DEFAULT_CONFIG, **CFG_SYN, **cfg}
            res = R.run_rebuild(b, c, out_dir=td, run_id="t")
            self.assertEqual(res["final_status"], "BLOCKED_DATA")
            sm = json.loads((Path(td) / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(sm["final_status"], "BLOCKED_DATA")
            self.assertTrue(any("selected=0" in x for x in sm["blocked_reasons"]))
            self.assertEqual(sm["funnel"]["selected"], 0)
            for fn in ("trades.csv", "returns_by_period.csv", "mechanism_trades.csv",
                       "execution_sensitivity.csv", "portfolio_daily.csv",
                       "portfolio_fills.csv", "portfolio_closed_trades.csv",
                       "portfolio_no_fill.csv", "portfolio_open_positions.csv"):
                fp = Path(td) / fn
                self.assertTrue(fp.exists(), fn)
                header = fp.read_text(encoding="utf-8-sig").splitlines()[0]
                self.assertTrue(header.strip(), "empty header: " + fn)
            self.assertTrue((Path(td) / "run_manifest.json").exists())
            gate = json.loads((Path(td) / "recovery_gate.json").read_text(encoding="utf-8"))
            self.assertFalse(gate["recovery_eligible"])
            self.assertFalse(gate["production_change_authorized"])

    def test_f3_proxy_never_production_ready_regardless_of_returns(self):
        trades = [{"production_ready": False, "ret_net_pct": 99.0,
                   "degrade_reasons": "missing_amount_vwap|minute_path_not_1min|exit_price_not_1min",
                   "vwap_source": "vwap_proxy_typical"} for _ in range(5)]
        eg = R._execution_grade_stats(trades, {"manifest_complete": True})
        self.assertFalse(eg["production_ready"])
        self.assertEqual(eg["n_proxy_replay"], 5)
        self.assertEqual(eg["proxy_ratio"], 1.0)
        self.assertLess(eg["vwap_exact_ratio"], 1.0)
        self.assertLess(eg["minute_path_1min_ratio"], 1.0)
        trades2, stats, portfolio, oos, cfg, bundle, version = self._all_pass_inputs()
        stats["execution_grade"] = eg
        gate = R.evaluate_recovery_gate(trades2, stats, portfolio, oos, cfg,
                                        bundle=bundle, version=version)
        by = {c["condition"]: c for c in gate["conditions"]}
        self.assertFalse(by["data_completeness_and_manifest"]["passed"])
        self.assertFalse(gate["recovery_eligible"])


class TestFix1F5PortfolioAuditArtifacts(unittest.TestCase):
    def test_portfolio_raw_tables_recompute_summary_and_reconciliation(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            d = Path(td)
            for fn in ("portfolio_daily.csv", "portfolio_fills.csv",
                       "portfolio_closed_trades.csv", "portfolio_no_fill.csv",
                       "portfolio_open_positions.csv", "portfolio_summary.json",
                       "mechanism_trades.csv", "execution_sensitivity.csv",
                       "paired_mechanism_stats.json", "recovery_gate.json",
                       "fix_acceptance_matrix.md"):
                self.assertTrue((d / fn).exists(), fn)
            rd = lambda fn: _read_csv(d / fn)
            daily = rd("portfolio_daily.csv")
            fills = rd("portfolio_fills.csv")
            closed = rd("portfolio_closed_trades.csv")
            no_fill = rd("portfolio_no_fill.csv")
            opens = rd("portfolio_open_positions.csv")
            ps = json.loads((d / "portfolio_summary.json").read_text(encoding="utf-8"))
            # 日表：cash+mv=equity；最大回撤与总收益可重算
            for r in daily:
                self.assertAlmostEqual(float(r["cash"]) + float(r["market_value"]),
                                       float(r["equity"]), places=6)
                self.assertGreaterEqual(float(r["cash"]), -1e-6)
            peak = 0.0; mdd = 0.0
            for r in daily:
                e = float(r["equity"]); peak = max(peak, e)
                if peak > 0:
                    mdd = min(mdd, e / peak - 1.0)
            self.assertAlmostEqual(mdd * 100.0, float(ps["max_drawdown_pct"]), places=6)
            self.assertAlmostEqual((float(daily[-1]["equity"]) / float(ps["initial_cash"]) - 1) * 100,
                                   float(ps["total_return_pct"]), places=6)
            # 成交表：整手/最低佣金/现金流水/T+1/不加仓
            cash = float(ps["initial_cash"])
            held = {}
            for f in fills:
                self.assertEqual(int(f["qty"]) % 100, 0)
                self.assertAlmostEqual(R.fee_yuan(float(f["notional"]), f["side"]),
                                       float(f["fee"]), places=6)
                if f["side"] == "BUY":
                    self.assertEqual(held.get(f["code"], 0), 0, "pyramiding violation")
                    cash -= float(f["notional"]) + float(f["fee"])
                    held[f["code"]] = held.get(f["code"], 0) + int(f["qty"])
                else:
                    cash += float(f["notional"]) - float(f["fee"])
                    held[f["code"]] = 0
                self.assertAlmostEqual(cash, float(f["cash_after"]), places=6)
            self.assertAlmostEqual(cash, float(ps["final_cash"]), places=6)
            for t in closed:
                self.assertGreater(t["exit_date"], t["entry_date"])
            # 计数一致
            self.assertEqual(len(closed), int(ps["n_closed_trades"]))
            self.assertEqual(len(no_fill), int(ps["no_fill_count"]))
            self.assertEqual(len(opens), int(ps["n_open_positions"]))
            self.assertEqual(len(fills), int(ps["n_fills"]))
            # 初始 + 已实现 + 未实现 = 期末权益
            realized = sum(float(t["pnl_yuan"]) for t in closed)
            unreal = sum(float(o["unrealized_pnl_yuan"]) for o in opens)
            self.assertAlmostEqual(float(ps["initial_cash"]) + realized + unreal,
                                   float(daily[-1]["equity"]), places=4)
            self.assertAlmostEqual(realized, float(ps["realized_pnl_yuan"]), places=4)
            self.assertAlmostEqual(unreal, float(ps["unrealized_pnl_yuan"]), places=4)
            # 对账文件 scope 分离：仿真全 reconciled；账户行单独 scope
            recon = rd("portfolio_reconciliation.csv")
            sim = [r for r in recon if r["scope"] == "portfolio_simulation"]
            acct = [r for r in recon if r["scope"] == "account_vs_ledger"]
            self.assertTrue(sim)
            self.assertTrue(all(r["status"] == "reconciled" for r in sim))
            self.assertTrue(acct)
            self.assertEqual(next(r for r in sim if r["check"] == "portfolio_lot_100_all_fills")
                             ["status"], "reconciled")
            self.assertEqual(next(r for r in sim if r["check"] == "portfolio_t1_exit_after_entry")
                             ["status"], "reconciled")
            self.assertEqual(next(r for r in sim if r["check"] == "portfolio_no_pyramiding_constraint")
                             ["status"], "reconciled")
            # no_fill 反事实来源列
            for r in no_fill:
                self.assertIn(r["opportunity_cost_source"],
                              ("B0_baseline_resolved_net_ret_pct",
                               "NA_no_resolved_B0_counterfactual"))


class TestFix2F5InputManifestHash(unittest.TestCase):
    """FIX2/F5.1：组合输入 Manifest 哈希血缘（非空/合法/真实匹配；失败关闭不得伪造 READY）。"""

    def _manifest(self, td, name="frozen_input_manifest.json", body=None):
        fp = Path(td) / name
        fp.write_text(json.dumps(body or {"frozen_input_id": "fi-test",
                                          "files": [{"rel": "a", "size": 1}]},
                                 ensure_ascii=False), encoding="utf-8")
        return fp, R.sha256_file(fp)

    def _bundle_with_manifest(self, td, sha, legacy="__same__"):
        fp, actual = self._manifest(td)
        b = R.synthetic_bundle()
        b["freeze_root"] = str(Path(td))
        b["freeze_info"] = {"manifest_path": str(fp), "manifest_sha256": sha,
                            "content_digest": "f" * 64, "frozen_input_id": "fi-test",
                            "workspace_root": str(td)}
        if legacy == "__same__":
            b["freeze_manifest_sha256"] = sha
        else:
            b["freeze_manifest_sha256"] = legacy
        return b, actual

    def test_f5_1_manifest_hash_from_freeze_info_flows_to_portfolio_summary(self):
        with tempfile.TemporaryDirectory() as td:
            mdir = Path(td) / "frozen"
            mdir.mkdir()
            fp, actual = self._manifest(mdir)
            self.assertTrue(R.is_valid_sha256_hex(actual))
            b = R.synthetic_bundle()
            b["freeze_root"] = str(mdir)
            # 仅 freeze_info 提供哈希（旧字段 None）：新路径必须优先复用同源值
            b["freeze_info"] = {"manifest_path": str(fp), "manifest_sha256": actual,
                                "content_digest": "f" * 64, "frozen_input_id": "fi-test",
                                "workspace_root": str(mdir)}
            out = Path(td) / "out"
            out.mkdir()
            res = run_syn(b, out)
            ps = json.loads((out / "portfolio_summary.json").read_text(encoding="utf-8"))
            sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(ps["input_manifest_sha256"], actual)
            self.assertTrue(ps["input_manifest_sha256_valid"])
            self.assertNotIn("input_manifest_sha256_error", ps)
            self.assertEqual(sm["input_manifest_sha256"], actual)
            self.assertIsNone(sm["input_manifest_sha256_error"])
            self.assertEqual(sm["final_status"], "RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW")
            self.assertTrue(R.validate_input_manifest_hash(ps["input_manifest_sha256"], actual))
            # 记录 JSON 中 retained hash 与真实文件逐字节一致（无伪造/硬编码）
            self.assertEqual(actual, hashlib.sha256(fp.read_bytes()).hexdigest())

    def test_f5_1_legacy_field_works_and_must_match_freeze_info(self):
        with tempfile.TemporaryDirectory() as td:
            fp, actual = self._manifest(td)
            b = R.synthetic_bundle()
            b["freeze_root"] = str(Path(td))
            b["freeze_info"] = {"manifest_path": str(fp), "content_digest": "f" * 64}
            b["freeze_manifest_sha256"] = actual
            out = Path(td) / "out"; out.mkdir()
            res = run_syn(b, out)
            ps = json.loads((out / "portfolio_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(ps["input_manifest_sha256"], actual)
            self.assertEqual(res["final_status"], "RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW")
        with tempfile.TemporaryDirectory() as td:
            # freeze_info 与 legacy 不同值 → 失败关闭（同源校验）
            fp, actual = self._manifest(td)
            b = R.synthetic_bundle()
            b["freeze_root"] = str(Path(td))
            b["freeze_info"] = {"manifest_path": str(fp), "manifest_sha256": actual,
                                "content_digest": "f" * 64}
            b["freeze_manifest_sha256"] = "0" * 64
            out = Path(td) / "out"; out.mkdir()
            res = run_syn(b, out)
            ps = json.loads((out / "portfolio_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(res["final_status"], "BLOCKED_DATA")
            self.assertIsNone(ps["input_manifest_sha256"])
            self.assertFalse(ps["input_manifest_sha256_valid"])
            self.assertIn("!=", ps["input_manifest_sha256_error"])

    def test_f5_1_validate_audit_rejects_none_empty_malformed_mismatch(self):
        expected = "a" * 64
        for bad in (None, "", "abc", "a" * 63, "a" * 65, "A" * 64, "g" * 64, " " + "a" * 64,
                    "0" * 64, "a" * 64 + "\n"):
            self.assertFalse(R.validate_input_manifest_hash(bad, expected), repr(bad))
        self.assertFalse(R.validate_input_manifest_hash(None))
        self.assertFalse(R.validate_input_manifest_hash(""))
        self.assertTrue(R.validate_input_manifest_hash(expected, expected))
        self.assertFalse(R.validate_input_manifest_hash(expected, "b" * 64))
        self.assertFalse(R.validate_input_manifest_hash(expected, "not-a-hash"))

    def test_f5_1_invalid_or_mismatched_hash_blocks_ready(self):
        cases = [
            ("none", None, "__same__"),
            ("empty", "", "__same__"),
            ("short", "abc", "__same__"),
            ("uppercase_hex", "A" * 64, "__same__"),
            ("non_hex", "z" * 64, "__same__"),
            ("mismatch_file", "0" * 64, "__same__"),
            ("legacy_mismatch", "__actual__", "0" * 64),
        ]
        for name, sha, legacy in cases:
            with tempfile.TemporaryDirectory() as td:
                fp, actual = self._manifest(td)
                b = R.synthetic_bundle()
                b["freeze_root"] = str(Path(td))
                use_sha = actual if sha == "__actual__" else sha
                b["freeze_info"] = {"manifest_path": str(fp), "manifest_sha256": use_sha,
                                    "content_digest": "f" * 64}
                b["freeze_manifest_sha256"] = use_sha if legacy == "__same__" else legacy
                out = Path(td) / "out"; out.mkdir()
                res = run_syn(b, out)
                ps = json.loads((out / "portfolio_summary.json").read_text(encoding="utf-8"))
                sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(res["final_status"], "BLOCKED_DATA", name)
                self.assertEqual(sm["final_status"], "BLOCKED_DATA", name)
                self.assertTrue(any("input_manifest_sha256" in x
                                    for x in sm["blocked_reasons"]), name)
                self.assertIsNone(ps["input_manifest_sha256"], name)
                self.assertFalse(ps["input_manifest_sha256_valid"], name)
                self.assertTrue(ps.get("input_manifest_sha256_error"), name)
                self.assertTrue(R.validate_input_manifest_hash(actual, actual), name)

    def test_f5_1_missing_or_unreadable_manifest_blocks_ready(self):
        # 冻结模式声明但没有清单路径 → 失败关闭
        with tempfile.TemporaryDirectory() as td:
            b = R.synthetic_bundle()
            b["freeze_root"] = str(Path(td))
            b["freeze_info"] = {"manifest_sha256": "a" * 64, "content_digest": "f" * 64}
            out = Path(td) / "out"; out.mkdir()
            res = run_syn(b, out)
            sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(res["final_status"], "BLOCKED_DATA")
            self.assertTrue(any("input_manifest_sha256" in x for x in sm["blocked_reasons"]))
        # 清单路径不存在/不可读 → 失败关闭
        with tempfile.TemporaryDirectory() as td:
            b = R.synthetic_bundle()
            b["freeze_root"] = str(Path(td))
            b["freeze_info"] = {"manifest_path": str(Path(td) / "missing.json"),
                                "manifest_sha256": "a" * 64, "content_digest": "f" * 64}
            out = Path(td) / "out"; out.mkdir()
            res = run_syn(b, out)
            ps = json.loads((out / "portfolio_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(res["final_status"], "BLOCKED_DATA")
            self.assertIn("unreadable", ps["input_manifest_sha256_error"])
        # 上游已记录清单读取错误（runner freeze_error）→ 失败关闭
        with tempfile.TemporaryDirectory() as td:
            b = R.synthetic_bundle()
            b["freeze_root"] = str(Path(td))
            b["freeze_info"] = {"manifest_sha256": None, "error": "JSONDecodeError: bad"}
            b["freeze_manifest_error"] = "JSONDecodeError: bad"
            out = Path(td) / "out"; out.mkdir()
            res = run_syn(b, out)
            sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(res["final_status"], "BLOCKED_DATA")
            self.assertTrue(any("input_manifest_sha256" in x for x in sm["blocked_reasons"]))
            self.assertIsNone(sm["input_manifest_sha256"])

    def test_f5_1_resolve_helper_is_same_source(self):
        with tempfile.TemporaryDirectory() as td:
            fp, actual = self._manifest(td)
            ok = {"freeze_root": td,
                  "freeze_info": {"manifest_path": str(fp), "manifest_sha256": actual},
                  "freeze_manifest_sha256": actual}
            self.assertEqual(R.resolve_input_manifest_sha256(ok), (actual, None))
            # 非冻结（合成）bundle：无清单 → (None, None)，不误伤既有测试
            self.assertEqual(R.resolve_input_manifest_sha256({}), (None, None))
            bad = dict(ok); bad["freeze_manifest_sha256"] = "0" * 64
            sha, err = R.resolve_input_manifest_sha256(bad)
            self.assertIsNone(sha); self.assertIn("!=", err)


if __name__ == "__main__":
    unittest.main()
