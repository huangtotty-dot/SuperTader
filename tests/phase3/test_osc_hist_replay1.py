# -*- coding: utf-8 -*-
"""OSC HIST-REPLAY-1：历史重建、时点硬过滤、退出、权益与指标定向测试。"""
from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from core import osc_hist_replay1 as H
from core import osc_gap_pit1_close as C

D0 = "2026-10-19"
D1 = "2026-10-20"
D2 = "2026-10-21"
D3 = "2026-10-22"
D4 = "2026-10-23"
SIM = "2026-10-23 23:59:59"
CAL = [D0, D1, D2, D3, D4]


def _bar(stamp, o, h, l, c, v=1000.0):
    return {"time": stamp, "open": o, "high": h, "low": l, "close": c, "volume": v}


def _day_rows(date, close=10.0, high=None, low=None, eod_close=None):
    high = high if high is not None else close + 0.1
    low = low if low is not None else close - 0.1
    eod_close = eod_close if eod_close is not None else close
    rows = []
    for clock in C.DAY_CLOCKS:
        c = close
        if clock == "14:50":
            c = close
        rows.append(_bar(f"{date} {clock}:00", close, high, low, close))
    rows.append(_bar(f"{date} 15:00:00", eod_close, eod_close, eod_close, eod_close, v=1000.0))
    return rows


def _write_minute(root: Path, code: str, rows: list[dict], saved_at="2026-12-17 16:00:00"):
    suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
    fp = root / "t_io" / "cache" / "tushare_mins" / f"{code}.{suffix}_5min.json"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps({"date": "2026-12-17", "saved_at": saved_at, "rows": rows},
                             ensure_ascii=False), encoding="utf-8")


def _entry():
    return {"code": "000001", "entry_date": D0, "entry_price": 10.0, "qty": 1000,
            "buy_notional": 10000.0, "entry_fee": 10000.0 * float(H._w50().FEE_BUY),
            "prev_close": 9.8, "ma20": 12.0, "dev20": 9.8 / 12.0 - 1.0,
            "entry_status": "filled"}


class HistoricalAccessAndAuditTests(unittest.TestCase):
    def test_10am_entry_filter_and_entry_bar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            for clock in ("09:30", "09:35", "09:40", "09:45", "09:50", "09:55", "10:00", "10:05"):
                rows.append(_bar(f"{D0} {clock}:00", 10.0, 10.2, 9.9, 10.1))
            _write_minute(root, "000001", rows)
            early = H.HistoricalDataAccess(root, f"{D0} 09:59:59")
            minute_rows = early.load_minute("000001", D0)["rows"]
            times = {r["time"] for r in minute_rows}
            self.assertIn(f"{D0} 09:55:00", times)
            self.assertNotIn(f"{D0} 10:00:00", times, "10:00 后数据不得进入早于 10:00 的访问")
            eb = H.aggregate_entry_bar(early, "000001", D0, expected_price=10.1)
            self.assertEqual(eb["status"], "open_censored")
            at = H.HistoricalDataAccess(root, f"{D0} 10:00:00")
            eb2 = H.aggregate_entry_bar(at, "000001", D0, expected_price=10.1)
            self.assertEqual(eb2["status"], "complete")
            self.assertAlmostEqual(eb2["minute_close"], 10.1)
            self.assertFalse(eb2["one_price_bar"])
            self.assertTrue(eb2["reasons"] == [])

    def test_full_pool_rebuilt_from_all_reason_ok_not_picks_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 4 个 ok（picks 只含 1 只），另有 gap_capped/失败/bar_missing 各 1
            candidates = {c: {"prev_close": 10.0, "ma20": 12.0, "board": "测试", "name": c}
                          for c in ("000001", "000002", "000003", "000004", "000005", "000006")}
            prescreen = {"date": D0, "generated_at": f"{D0} 09:30:00", "ok": True,
                         "universe": "full_market", "candidates_n": len(candidates),
                         "candidates": candidates}
            stocks = []
            gaps = {"000001": 0.03, "000002": 0.02, "000003": 0.01, "000004": 0.04,
                    "000005": 0.12, "000006": 0.001}
            for i, (code, gap) in enumerate(gaps.items()):
                if code == "000004":
                    continue
                if code == "000005":
                    stocks.append({"code": code, "board": "测试", "gap": gap,
                                   "reason": "gap_capped", "status": "rejected", "rank": None})
                elif code == "000006":
                    stocks.append({"code": code, "board": "测试", "gap": gap,
                                   "reason": "not_above_vwap", "status": "failed", "rank": None,
                                   "gates": {"weak": True, "g1": True, "g2": True, "g3": False}})
                else:
                    stocks.append({"code": code, "board": "测试", "gap": gap,
                                   "reason": "ok", "status": "picked" if code == "000001" else "spare",
                                   "rank": 1 if code == "000001" else None,
                                   **({"price": 10.2} if code == "000002" else
                       ({"price": 10.1} if code == "000003" else {}))})
            stocks.append({"code": "000004", "board": "测试", "gap": None,
                           "reason": "bar_missing", "status": "failed", "rank": None})
            funnel = {"pool_n": 5, "weak": 5, "g1": 5, "g2": 5, "g3": 4,
                      "all": 4, "n_tradable": 3, "n_failures": 2}
            decision = {"date": D0, "generated_at": f"{D0} 10:00:05",
                        "strategy": "oversold_gap_confirm", "mode": "live",
                        "premarket": {"universe": "full_market", "board_top_n": 5},
                        "funnel": funnel,
                        "reason_counts": {"not_above_vwap": 1},
                        "gap_capped": [{"code": "000005"}],
                        "picks": [{"code": "000001"}], "spares": [{"code": "000002"}],
                        "stocks": stocks}
            audit = H.audit_archive_day(D0, decision, prescreen, {}, [])
            self.assertEqual(audit["status"], "eligible_pending_outcomes", audit["reasons"])
            codes = [r["code"] for r in audit["qualified_pool"]]
            self.assertEqual(codes, ["000001", "000002", "000003"])
            audit2 = H.audit_archive_day(D0, decision, prescreen, {}, [])
            self.assertEqual(json.dumps(audit, sort_keys=True, ensure_ascii=False),
                             json.dumps(audit2, sort_keys=True, ensure_ascii=False),
                             "相同输入重复运行结果必须确定")

    def test_board_filter_and_metadata_gates_fail_closed(self):
        # prescreen 多一只被 board filter 排除；需 audit 留痕才能对账
        pre_all = {c: {"prev_close": 10.0, "ma20": 12.0, "board": "测试", "name": c}
                   for c in ("000001", "000002", "000003")}
        prescreen = {"date": D0, "generated_at": f"{D0} 09:30:00", "ok": True,
                     "universe": "full_market", "candidates_n": 3, "candidates": pre_all}
        dec_stocks = [
            {"code": "000001", "board": "测试", "gap": 0.01, "reason": "ok", "status": "picked", "rank": 1},
            {"code": "000003", "board": "测试", "gap": 0.005, "reason": "not_above_vwap", "status": "failed",
             "rank": None, "gates": {"weak": True, "g1": True, "g2": True, "g3": False}},
        ]
        decision = {"date": D0, "generated_at": f"{D0} 10:00:05", "strategy": "oversold_gap_confirm",
                    "premarket": {"universe": "full_market", "board_top_n": 5},
                    "funnel": {"pool_n": 2, "weak": 2, "g1": 2, "g2": 2, "g3": 1, "all": 1,
                               "n_tradable": 1, "n_failures": 1},
                    "reason_counts": {"not_above_vwap": 1}, "gap_capped": [],
                    "picks": [], "spares": [], "stocks": dec_stocks}
        # 无 board 留痕：prescreen 多一只 → 不可对账
        audit = H.audit_archive_day(D0, decision, prescreen, {}, [])
        self.assertEqual(audit["status"], "insufficient_data")
        self.assertTrue(any("unreconciled" in r for r in audit["reasons"]))
        ev = [{"event": "osc_board_regime_filter", "stage": "initial",
               "allowed": ["000001", "000003"],
               "blocked": [{"code": "000002", "reason": "board_regime_uni_down"}],
               "unavailable": []}]
        audit2 = H.audit_archive_day(D0, decision, prescreen, {}, ev)
        self.assertEqual(audit2["status"], "eligible_pending_outcomes", audit2["reasons"])
        # prescreen 迟到 10:00 后 → 阻断
        pre_late = dict(prescreen, generated_at=f"{D0} 10:02:00")
        audit3 = H.audit_archive_day(D0, decision, pre_late, {}, ev)
        self.assertIn("prescreen_not_premarket", audit3["reasons"])


class ReplayAndTimingTests(unittest.TestCase):
    def _mk_minute(self, root, code, date, close_map):
        rows = []
        for date_key, spec in close_map.items():
            rows.extend(_day_rows(date_key, close=spec.get("close", 10.0),
                                  high=spec.get("high"), low=spec.get("low"),
                                  eod_close=spec.get("eod", spec.get("close", 10.0))))
        _write_minute(root, code, rows)

    def test_d1_pop_and_d2_no_e1_and_missing_bars_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # D0 入场日、D1 E1 不 pop（高 10.1）、D2 10:00 高 12.0 也不得触发 pop；D3 到期
            rows = []
            rows.extend(_day_rows(D0, close=10.0, high=10.1, low=9.9, eod_close=10.0))
            # D1: 10:00 前高点低于 10.2（temp=40 pop target +2%）
            d1 = _day_rows(D1, close=10.0, high=10.1, low=9.9, eod_close=10.0)
            rows.extend(d1)
            # D2: 10:00 前高点 12.0 远超目标，但 E1 不得在 D2 触发
            d2 = _day_rows(D2, close=10.0, high=12.0, low=9.9, eod_close=10.0)
            rows.extend(d2)
            d3 = _day_rows(D3, close=10.0, high=10.1, low=9.9, eod_close=10.0)
            rows.extend(d3)
            _write_minute(root, "000001", rows)
            access = H.HistoricalDataAccess(root, SIM)
            tr = H.replay_trade_historical(_entry(), access, CAL, temp=40)
            self.assertEqual(tr["round_trip_status"], "closed_data_complete")
            self.assertEqual(tr["exit_date"], D3)
            self.assertEqual(tr["exit_reason"], "horizon_expired",
                             "D2 高开不得触发 E1；只在 D+1 检查 pop，D+3 14:50 到期")
            # D+1 正常 pop 的对照
            with tempfile.TemporaryDirectory() as tmp2:
                root2 = Path(tmp2)
                rows2 = _day_rows(D0, close=10.0, high=10.1, low=9.9, eod_close=10.0)
                rows2 += _day_rows(D1, close=10.3, high=10.4, low=9.9, eod_close=10.3)
                _write_minute(root2, "000001", rows2)
                tr2 = H.replay_trade_historical(_entry(), H.HistoricalDataAccess(root2, SIM),
                                                CAL, temp=40)
                self.assertEqual(tr2["exit_date"], D1)
                self.assertEqual(tr2["exit_reason"], "pop_sell")
                self.assertAlmostEqual(tr2["exit_price"], 10.3)
            # D+1 缺一根 5min 棒：不得静默 hold
            with tempfile.TemporaryDirectory() as tmp3:
                root3 = Path(tmp3)
                rows3 = [r for r in rows if not str(r["time"]).startswith(D1 + " 10:00")]
                _write_minute(root3, "000001", rows3)
                tr3 = H.replay_trade_historical(_entry(), H.HistoricalDataAccess(root3, SIM),
                                                CAL, temp=40)
                self.assertEqual(tr3["round_trip_status"], "not_run/insufficient_data")
                self.assertIsNone(tr3["net_pnl"])
            # 未来时点（sim=D1 09:00）保持 open_censored
            with tempfile.TemporaryDirectory() as tmp4:
                root4 = Path(tmp4)
                rows4 = [r for r in rows if str(r["time"]).startswith(D0)]
                _write_minute(root4, "000001", rows4)
                tr4 = H.replay_trade_historical(_entry(), H.HistoricalDataAccess(root4, f"{D1} 09:00:00"),
                                                CAL, temp=40)
                self.assertEqual(tr4["round_trip_status"], "open_censored")
                self.assertIsNone(tr4["net_pnl"])

    def test_eod_uses_raw_1500_close_not_adjusted_daily(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            rows.extend(_day_rows(D0, close=10.0, high=10.1, low=9.9, eod_close=10.25))
            rows.extend(_day_rows(D1, close=10.3, high=10.4, low=9.9, eod_close=10.3))
            _write_minute(root, "000001", rows)
            # 日线缓存写一个与 5min 原始价不一致的“事后复权”值；不得用于历史 EOD
            daily_fp = root / "t_io" / "cache" / "daily_kline" / "000001.json"
            daily_fp.parent.mkdir(parents=True, exist_ok=True)
            daily_fp.write_text(json.dumps({"date": "2026-12-17", "saved_at": "2026-12-17 15:30:00",
                                            "forming": [], "rows": [
                                                {"date": D0, "open": 9.0, "high": 9.1, "low": 8.9,
                                                 "close": 9.15, "volume": 1000},
                                                {"date": D1, "open": 9.2, "high": 9.3, "low": 9.1,
                                                 "close": 9.3, "volume": 1000}]}), encoding="utf-8")
            access = H.HistoricalDataAccess(root, SIM)
            eod = H.historical_eod_close(access, "000001", D0)
            self.assertEqual(eod["status"], "complete")
            self.assertAlmostEqual(eod["close"], 10.25)
            self.assertEqual(eod["eod_source"], "historical_5min_1500_close")
            self.assertTrue(eod["retrospective_history"])

    def test_cohort_equity_accounting_and_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            rows.extend(_day_rows(D0, close=10.0, high=10.1, low=9.9, eod_close=10.5))
            rows.extend(_day_rows(D1, close=10.3, high=10.4, low=9.9, eod_close=10.3))
            _write_minute(root, "000001", rows)
            access = H.HistoricalDataAccess(root, SIM)
            tr = H.replay_trade_historical(_entry(), access, CAL, temp=40)
            e0 = H._w50().allocate_entries([
                {"code": "000001", "entry_price": 10.0, "gap": 0.01,
                 "entry_bar": {"open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0}}],
                H.STARTING_CASH, single_budget=H.SINGLE_BUDGET,
                daily_budget=H.DAILY_BUDGET, cash_headroom=H.CASH_HEADROOM)[0][0]
            # 用真实 replay 的 entry 计算权益
            entries = [dict(e0, entry_date=D0, prev_close=9.8, ma20=12.0)]
            eq = H.build_cohort_equity(D0, "gap_ascending", H.STARTING_CASH,
                                       entries, [tr], CAL, SIM)
            self.assertTrue(all(r["status"] == "complete" for r in eq))
            self.assertAlmostEqual(eq[0]["total_equity"],
                                   eq[0]["cash"] + eq[0]["market_value"], places=6)
            # 平仓日无持仓 → 权益=回款现金
            self.assertEqual(eq[-1]["open_positions"], 0)
            self.assertAlmostEqual(eq[-1]["total_equity"], eq[-1]["cash"], places=6)
            self.assertAlmostEqual(eq[-1]["market_value"], 0.0, places=6)


    def test_top4_shared_pool_ties_budget_lot_fees_and_determinism(self):
        pool = [
            {"code": "000004", "gap": 0.05, "entry_price": 10.0, "entry_status": "filled"},
            {"code": "000001", "gap": 0.01, "entry_price": 11.0, "entry_status": "filled"},
            {"code": "000002", "gap": 0.01, "entry_price": 12.0, "entry_status": "filled"},
            {"code": "000003", "gap": 0.03, "entry_price": 13.0, "entry_status": "filled"},
            {"code": "000005", "gap": 0.02, "entry_price": 14.0, "entry_status": "filled"},
            {"code": "000006", "gap": 0.04, "entry_price": 15.0, "entry_status": "filled"},
        ]
        arms = H._w50().select_arms(pool, top_n=H.TOP_N)
        self.assertEqual([r["code"] for r in arms["gap_ascending"]],
                         ["000001", "000002", "000005", "000003"])
        self.assertEqual([r["code"] for r in arms["gap_descending"]],
                         ["000004", "000006", "000003", "000005"])
        self.assertEqual(len(arms["gap_ascending"]), H.TOP_N)
        self.assertEqual(len(arms["gap_descending"]), H.TOP_N)
        self.assertTrue({r["code"] for r in arms["gap_ascending"]} <= {r["code"] for r in pool})
        self.assertTrue({r["code"] for r in arms["gap_descending"]} <= {r["code"] for r in pool})
        bars = {r["code"]: {"open": r["entry_price"], "high": r["entry_price"] + 0.1,
                            "low": r["entry_price"] - 0.1, "close": r["entry_price"],
                            "volume": 1000.0} for r in pool}
        for rows_arm in arms.values():
            for r in rows_arm:
                r["entry_bar"] = bars[r["code"]]
        entries, cash_after = H._w50().allocate_entries(
            arms["gap_ascending"], H.STARTING_CASH,
            single_budget=H.SINGLE_BUDGET, daily_budget=H.DAILY_BUDGET,
            cash_headroom=H.CASH_HEADROOM)
        total = 0.0
        for e in entries:
            qty = int(e["qty"])
            self.assertEqual(qty % 100, 0)
            self.assertLessEqual(qty * e["entry_price"], float(H.SINGLE_BUDGET) + 1e-6)
            self.assertAlmostEqual(e["entry_fee"], qty * e["entry_price"] * float(H._w50().FEE_BUY),
                                   places=8)
            total += qty * e["entry_price"]
        self.assertLessEqual(total, float(H.DAILY_BUDGET) + 1e-6)
        self.assertGreaterEqual(float(cash_after), 0.0)
        # 相同输入重复选择/分配逐字节一致
        arms2 = H._w50().select_arms(pool, top_n=H.TOP_N)
        for r in arms2["gap_ascending"]:
            r["entry_bar"] = bars[r["code"]]
        entries2, cash2 = H._w50().allocate_entries(
            arms2["gap_ascending"], H.STARTING_CASH,
            single_budget=H.SINGLE_BUDGET, daily_budget=H.DAILY_BUDGET,
            cash_headroom=H.CASH_HEADROOM)
        self.assertEqual(json.dumps([(e["code"], e["qty"], e["entry_fee"]) for e in entries],
                                    sort_keys=True),
                         json.dumps([(e["code"], e["qty"], e["entry_fee"]) for e in entries2],
                                    sort_keys=True))
        self.assertEqual(float(cash_after), float(cash2))

    def test_metrics_pairing_costs_and_verdict_gates(self):
        def day(d, asc, desc):
            return {"date": d, "status": "eligible", "arms": {
                "gap_ascending": {"closed": True, "trades": [], "equity": [
                    {"date": d, "status": "complete", "total_equity": asc * H.STARTING_CASH}]},
                "gap_descending": {"closed": True, "trades": [], "equity": [
                    {"date": d, "status": "complete", "total_equity": desc * H.STARTING_CASH}]},
            }}
        days = [day("2026-10-19", 0.01, 0.005), day("2026-10-20", 0.02, 0.01),
                day("2026-11-18", -0.01, 0.0), day("2026-12-09", 0.015, 0.01)]
        m = H.compute_metrics(days)
        self.assertEqual(m["n_paired_days"], 4)
        self.assertAlmostEqual(m["mean_delta_final"], ((0.005 + 0.01 - 0.01 + 0.005) / 4))
        self.assertAlmostEqual(m["median_delta_final"], 0.005)
        self.assertAlmostEqual(m["mean_delta_after_remove_max"], ((0.005 - 0.01 + 0.005) / 3))
        # 样本不足 → INCONCLUSIVE_EXTEND_HISTORY，不做最终停止/通过
        v = H.decide_verdict(m, audit_problems=[], implementation_problems=[])
        self.assertEqual(v["verdict"], "INCONCLUSIVE_EXTEND_HISTORY")
        # 合成全样本满足 20 天/40 笔，但 mean_delta<=0 → REJECT_HISTORICAL
        big = [day(f"2026-10-{i+1:02d}" if i < 15 else f"2026-11-{i-14:02d}",
                   0.0, 0.001) for i in range(20)]
        mb = H.compute_metrics(big)
        mb["closed_round_trips_asc"] = 40
        mb["closed_round_trips_desc"] = 40
        vb = H.decide_verdict(mb, audit_problems=[], implementation_problems=[])
        self.assertEqual(vb["verdict"], "REJECT_HISTORICAL")


class AcceptanceFixTests(unittest.TestCase):
    def test_p0_2_price_source_audit_three_regression_samples(self):
        cases = [
            ("2026-10-30", "688411", 136.75, 135.60, True),
            ("2026-11-10", "300534", 11.35, 11.27, True),
            ("2026-11-30", "688627", 239.85, 241.09, True),
            ("2026-10-19", "002368", 12.75, 12.75, False),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            for date, code, decision, minute, conflict in cases:
                # 每个代码独立文件，写入对应日期的 10:00 bar
                rows = [{"time": f"{date} 10:00:00", "open": minute, "high": minute,
                         "low": minute, "close": minute, "volume": 1000.0}]
                _write_minute(root, code, rows)
            for date, code, decision, minute, conflict in cases:
                out = H.audit_entry_price_source(
                    {"date": date, "entry_date": date, "code": code,
                     "entry_price": decision, "entry_price_source": "decision"},
                    H.HistoricalDataAccess(root, "2026-12-17 23:59:59"))
                self.assertEqual(out["tushare_1000_close"], minute)
                self.assertAlmostEqual(out["abs_diff"], abs(decision - minute), places=6)
                self.assertAlmostEqual(out["rel_diff"], abs(decision - minute) / decision, places=8)
                self.assertEqual(out["source_conflict"], conflict)
                self.assertEqual(out["tushare_bar_time"], f"{date} 10:00:00")
                self.assertFalse(out["within_tolerance"] if conflict else not out["within_tolerance"])

    def test_p0_1_mdd_includes_starting_cash_and_direction(self):
        self.assertAlmostEqual(H._max_drawdown([900.0, 800.0], 1000.0), 0.2, places=9)
        self.assertAlmostEqual(H._max_drawdown([900.0, 800.0]), 1 / 9, places=9)

        def _day(d, asc_vals, desc_vals):
            return {"date": d, "status": "eligible", "arms": {
                "gap_ascending": {"closed": True, "trades": [], "equity": [
                    {"date": d, "status": "complete", "total_equity": v} for v in asc_vals]},
                "gap_descending": {"closed": True, "trades": [], "equity": [
                    {"date": d, "status": "complete", "total_equity": v} for v in desc_vals]},
            }}
        # asc 首日即跌破期初现金并继续下跌；desc 仅小幅回撤
        days = [_day("2026-10-19", [360000.0, 320000.0], [390000.0, 380000.0])]
        m = H.compute_metrics(days)
        self.assertAlmostEqual(m["asc_max_cohort_mdd"], 0.2, places=6)
        self.assertAlmostEqual(m["desc_max_cohort_mdd"], 0.05, places=6)
        self.assertGreater(m["asc_max_cohort_mdd"], m["desc_max_cohort_mdd"] + 0.005,
                           "修正后 MDD 必须包含期初 400000，两臂风险方向不得反转")
        # 首日亏损必须在 MDD 中
        m2 = H.compute_metrics([_day("2026-10-19", [390000.0], [400000.0])])
        self.assertAlmostEqual(m2["asc_max_cohort_mdd"], 390000.0 / 400000.0 and
                               (400000.0 - 390000.0) / 400000.0, places=9)

    def test_p0_3_gm_explained_false_is_unexplained_and_partial(self):
        from scripts.experiment import osc_hist_replay1_gm_check_20261217 as GC
        sel = [{"code": "002281", "diff_class": "input_data_mismatch|selection_mismatch",
                "explained": False, "note": "qualified_entry_bar_mismatch"}]
        summ = GC._summarize_arm_rows(sel, [], [], [])
        self.assertEqual(summ["unexplained_count"], 1)
        self.assertEqual(summ["explained_false_count"], 1)
        # 任一抽样 GM 非 complete → partial_or_blocked
        st = GC._overall_status(["2026-11-12"], [("2026-11-12", "gap_ascending", {
            "gm_equity_closed": False, "gm_status": "not_run/insufficient_data"})],
            unexplained=0, explained_false=0, sample_dates=["2026-11-12"])
        self.assertEqual(st, "partial_or_blocked")
        st2 = GC._overall_status(["2026-10-19"], [
            ("2026-10-19", "gap_ascending", {"gm_equity_closed": True}),
            ("2026-10-19", "gap_descending", {"gm_equity_closed": True})],
            unexplained=0, explained_false=0, sample_dates=["2026-10-19"])
        self.assertEqual(st2, "compared")

    def test_p1_1_corporate_action_factor_jump_blocks_trade(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # D0 正常比例 1.0；D1 复权因子从 1.0 跳到 0.8 → 持有期中间公司行动/复权跳变
            rows = []
            rows.extend(_day_rows(D0, close=10.0, high=10.1, low=9.9, eod_close=10.0))
            rows.extend(_day_rows(D1, close=10.3, high=10.4, low=9.9, eod_close=10.3))
            _write_minute(root, "000001", rows)
            daily_fp = root / "t_io" / "cache" / "daily_kline" / "000001.json"
            daily_fp.parent.mkdir(parents=True, exist_ok=True)
            daily_fp.write_text(json.dumps({"date": "2026-12-17", "saved_at": "2026-12-17 15:30:00",
                                            "forming": [], "rows": [
                                                {"date": D0, "open": 10, "high": 10, "low": 10,
                                                 "close": 10.0, "volume": 1000},
                                                {"date": D1, "open": 10, "high": 10, "low": 10,
                                                 "close": 8.0, "volume": 1000}]}), encoding="utf-8")
            tr = H.replay_trade_historical(_entry(), H.HistoricalDataAccess(root, SIM), CAL, temp=40)
            self.assertEqual(tr["round_trip_status"], "not_run/insufficient_data")
            self.assertEqual(tr["corporate_action_status"], "inconsistent")
            self.assertTrue(any("corporate_action" in r for r in tr.get("reasons") or []))
            self.assertIsNone(tr["net_pnl"])
            self.assertTrue(tr.get("corporate_action_jumps"))
            # 正常恒定比例（1.0 → 1.0）可通过
            daily_fp.write_text(json.dumps({"date": "2026-12-17", "saved_at": "2026-12-17 15:30:00",
                                            "forming": [], "rows": [
                                                {"date": D0, "open": 10, "high": 10, "low": 10,
                                                 "close": 10.0, "volume": 1000},
                                                {"date": D1, "open": 10, "high": 10, "low": 10,
                                                 "close": 10.3, "volume": 1000}]}), encoding="utf-8")
            tr2 = H.replay_trade_historical(_entry(), H.HistoricalDataAccess(root, SIM), CAL, temp=40)
            self.assertEqual(tr2["round_trip_status"], "closed_data_complete")
            self.assertEqual(tr2["exit_reason"], "pop_sell")

    def test_p0_2_uniform_minute_price_helpers_and_tolerance(self):
        # 跨源容差规则：超过 0.10%/1分 标 source_conflict；同值通过
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_minute(root, "300534", [{"time": "2026-11-10 10:00:00",
                                             "open": 11.27, "high": 11.27, "low": 11.27,
                                             "close": 11.27, "volume": 1000.0}])
            src = H.audit_entry_price_source(
                {"entry_date": "2026-11-10", "code": "300534",
                 "entry_price": 11.35, "entry_price_source": "decision_gap_x_prescreen_prev_close"},
                H.HistoricalDataAccess(root, "2026-12-17 23:59:59"))
            self.assertTrue(src["source_conflict"])
            self.assertGreater(src["rel_diff"], H.PRICE_SOURCE_REL_TOL)
            self.assertEqual(src["decision_price_source"], "decision_gap_x_prescreen_prev_close")


class G3VerdictWiringTests(unittest.TestCase):
    def _metrics(self):
        return {
            "n_paired_days": 20,
            "closed_round_trips_asc": 40,
            "closed_round_trips_desc": 40,
            "mean_delta_final": 0.01,
            "median_delta_final": 0.01,
            "asc_mean_return": 0.02,
            "cost_scenarios": {"0.002": {"mean_delta": 0.005}},
            "worst_daily_delta": -0.005,
            "asc_max_cohort_mdd": 0.05,
            "desc_max_cohort_mdd": 0.05,
            "mean_delta_after_remove_max": 0.005,
            "paired_t": 2.5,
            "time_slices": {"S1": {"mean_delta": 0.01}, "S2": {"mean_delta": 0.01},
                            "S3": {"mean_delta": -0.01}},
        }

    def _gm(self, **kw):
        base = {"status": "compared", "unexplained_count": 0,
                "explained_false_count": 0, "gm_runs_noncomplete": 0}
        base.update(kw)
        return base

    def _ca(self, **kw):
        base = {"closed_partial_or_unavailable": 0, "closed_unavailable": 0,
                "closed_inconsistent": 0, "closed_not_checked": 0,
                "inconsistent_trades": 0, "not_checked_trades": 1,
                "not_checked_nonclosed_trades": 1}
        base.update(kw)
        return base

    def test_full_g1_g2_t_blocks_pass_all_quality_gates(self):
        m = self._metrics()
        p = {"source_confirmed": True}
        ca = self._ca()
        ok = H.decide_verdict(m, gm_crosscheck=self._gm(), corporate_action=ca,
                              price_source_review=p)
        self.assertEqual(ok["verdict"], "HISTORICAL_PASS_TO_PAPER", ok)
        # 1) GM 占位 / 未完成
        for label, gm in [
            ("missing", None),
            ("placeholder", {"status": "not_run"}),
            ("partial", self._gm(status="partial_or_blocked", gm_runs_noncomplete=6)),
            ("explained_false", self._gm(explained_false_count=1)),
            ("unexplained", self._gm(unexplained_count=1)),
        ]:
            with self.subTest(gm=label):
                v = H.decide_verdict(m, gm_crosscheck=gm, corporate_action=ca,
                                     price_source_review=p)
                self.assertNotEqual(v["verdict"], "HISTORICAL_PASS_TO_PAPER", (label, v))
                self.assertEqual(v["verdict"], "INCONCLUSIVE_EXTEND_HISTORY")
        # 2) 公司行动 partial / closed not_checked / inconsistent 均阻断 G3
        for label, c in [
            ("partial", self._ca(closed_partial_or_unavailable=1)),
            ("not_checked", self._ca(closed_not_checked=1)),
            ("inconsistent", self._ca(closed_inconsistent=1)),
            ("unavailable", self._ca(closed_unavailable=1)),
        ]:
            with self.subTest(ca=label):
                v = H.decide_verdict(m, gm_crosscheck=self._gm(), corporate_action=c,
                                     price_source_review=p)
                self.assertNotEqual(v["verdict"], "HISTORICAL_PASS_TO_PAPER", (label, v))
        # 3) 价格源统一口径未确认 → 阻断 G3
        v = H.decide_verdict(m, gm_crosscheck=self._gm(), corporate_action=ca,
                             price_source_review={"source_confirmed": False})
        self.assertNotEqual(v["verdict"], "HISTORICAL_PASS_TO_PAPER")
        # 4) 非闭合 not_checked 仅披露，不阻断闭合样本 G3
        v2 = H.decide_verdict(m, gm_crosscheck=self._gm(), corporate_action=ca,
                              price_source_review=p)
        self.assertEqual(v2["verdict"], "HISTORICAL_PASS_TO_PAPER")

    def test_p2_mixed_explained_true_selection_mismatch_still_unattributed(self):
        from scripts.experiment import osc_hist_replay1_gm_check_20261217 as GC
        rows = [{"code": "000001",
                 "diff_class": "input_data_mismatch|selection_mismatch",
                 "explained": True, "note": "upstream_forgot_flag"}]
        summ = GC._summarize_arm_rows(rows, [], [], [])
        self.assertEqual(summ["unexplained_count"], 1)
        self.assertEqual(summ["explained_false_count"], 0)
