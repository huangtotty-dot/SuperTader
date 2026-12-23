# -*- coding: utf-8 -*-
"""GAP-PIT-1 闭合数据、防未来函数、开放删失与组合会计定向测试。"""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from core import osc_gap_pit1_close as C

D0 = "2026-12-17"
D1 = "2026-12-18"
D2 = "2026-12-21"
CAL = [D0, D1, D2, "2026-12-22", "2026-12-23", "2026-12-24"]


def bar(stamp, close=10.0, high=None, low=None, volume=1000):
    high = close + 0.1 if high is None else high
    low = close - 0.1 if low is None else low
    return {"time": stamp, "open": close, "high": high, "low": low,
            "close": close, "volume": volume}


def minute(date, clocks=C.DAY_CLOCKS, close=10.0, high=None, saved_at=None):
    return {"date": date, "saved_at": saved_at or f"{date} 16:00:00",
            "rows": [bar(f"{date} {clock}:00", close=close, high=high) for clock in clocks]}


def daily(date, close=10.0, verified=True):
    return {"date": date, "saved_at": f"{date} 15:30:00", "forming": [],
            "eod_verified": [date] if verified else [],
            "eod_verified_at": f"{date} 15:20:00",
            "rows": [{"date": date, "open": close, "high": close + 0.1,
                      "low": close - 0.1, "close": close, "volume": 1000}]}


def trade(**kwargs):
    row = {"code": "000001", "entry_date": D0, "entry_price": 10.0,
           "qty": 100, "buy_notional": 1000.0, "entry_fee": 1000.0 * 0.0000954,
           "temp": 50, "dev20": -0.1, "entry_status": "filled"}
    row.update(kwargs)
    return row


class BarAndFreshnessTests(unittest.TestCase):
    def test_full_day_has_exactly_46_bars_and_e1_has_six(self):
        self.assertEqual(len(C.DAY_CLOCKS), 46)
        self.assertEqual(len(C.E1_CLOCKS), 6)
        self.assertEqual(C.DAY_CLOCKS[-1], "14:50")
        self.assertIn("11:00", C.DAY_CLOCKS)

    def test_amount_is_not_required_but_ohlc_volume_are(self):
        payload = minute(D1, C.E1_CLOCKS)
        self.assertNotIn("amount", payload["rows"][0])
        self.assertEqual(C.audit_minute_cache(payload, D1, C.E1_CLOCKS,
                                              f"{D1} 10:00:00")["status"], "complete")
        payload["rows"][0]["volume"] = 0
        result = C.audit_minute_cache(payload, D1, C.E1_CLOCKS, f"{D1} 10:00:00")
        self.assertEqual(result["status"], "not_run/insufficient_data")
        self.assertIn("volume_not_positive", result["reasons"][0])

    def test_saved_at_before_required_bar_is_rejected(self):
        payload = minute(D1, C.E1_CLOCKS, saved_at=f"{D1} 09:59:59")
        result = C.audit_minute_cache(payload, D1, C.E1_CLOCKS, f"{D1} 10:00:00")
        self.assertEqual(result["status"], "not_run/insufficient_data")
        self.assertIn("minute_saved_at_before_required_bar", result["reasons"])

    def test_future_required_bar_is_open_not_bad_cache(self):
        result = C.audit_minute_cache({}, D1, C.E1_CLOCKS, f"{D1} 09:59:59")
        self.assertEqual(result["status"], "open_censored")
        self.assertIn("required_time_after_as_of", result["reasons"][0])

    def test_non_mapping_cache_fails_closed_without_exception(self):
        minute_result = C.audit_minute_cache([], D1, C.E1_CLOCKS, f"{D1} 16:00:00")
        daily_result = C.audit_eod_cache([], D1, f"{D1} 16:00:00")
        self.assertEqual(minute_result["status"], "not_run/insufficient_data")
        self.assertEqual(daily_result["status"], "not_run/insufficient_data")

    def test_duplicate_required_bar_is_rejected(self):
        payload = minute(D1, C.E1_CLOCKS)
        payload["rows"].append(dict(payload["rows"][0]))
        result = C.audit_minute_cache(payload, D1, C.E1_CLOCKS, f"{D1} 16:00:00")
        self.assertEqual(result["status"], "not_run/insufficient_data")
        self.assertIn("duplicate_required_bars", result["reasons"][0])


class ExitObservationTests(unittest.TestCase):
    def test_e1_cannot_use_high_after_1000(self):
        minutes = minute(D1, C.DAY_CLOCKS, high=10.1)
        for row in minutes["rows"]:
            if row["time"] > f"{D1} 10:00:00":
                row["high"] = 99.0
        result = C.audit_trade(trade(), minutes, daily(D0), CAL, f"{D1} 10:00:00")
        self.assertEqual(result["round_trip_status"], "open_censored")
        self.assertIsNone(result["exit_price"])
        self.assertEqual(result["observations"][-1]["required_data"], ["full_day_5min_0950"])

    def test_pop_fill_is_same_e1_close_and_needs_no_later_bars(self):
        minutes = minute(D1, C.E1_CLOCKS, close=10.2, high=10.4,
                         saved_at=f"{D1} 10:00:01")
        result = C.audit_trade(trade(), minutes, daily(D0), CAL, f"{D1} 10:00:00")
        self.assertEqual(result["round_trip_status"], "closed_data_complete")
        self.assertEqual(result["exit_reason"], "pop_sell")
        self.assertAlmostEqual(result["exit_price"], 10.2)
        self.assertEqual(result["observations"][-1]["required_data"], ["d1_e1_5min"])
        self.assertIsNone(result["net_pnl"])

    def test_t1_precedes_stop_and_expiry(self):
        result = C.close_exit_decision(D0, D0, 10.0, 1.0, 99, -0.2, temp=20)
        self.assertEqual(result["reason"], "t1_same_day")
        self.assertIsNone(result["exit_price"])

    def test_expiry_precedes_deep_stop(self):
        result = C.close_exit_decision(D0, CAL[5], 10.0, 8.0, 5, -0.2, temp=50)
        self.assertEqual(result["reason"], "horizon_expired")

    def test_deep_and_weak_universal_stop(self):
        deep = C.close_exit_decision(D0, D1, 10.0, 9.4, 1, -0.2, temp=50)
        weak = C.close_exit_decision(D0, D1, 10.0, 9.6, 1, 0.0, temp=40)
        shallow_mid = C.close_exit_decision(D0, D1, 10.0, 9.4, 1, 0.0, temp=50)
        self.assertEqual(deep["reason"], "sl5_deep")
        self.assertEqual(weak["reason"], "sl5_deep")
        self.assertEqual(shallow_mid["reason"], "hold")

    def test_missing_e1_after_1000_is_insufficient(self):
        payload = minute(D1, C.E1_CLOCKS[1:])
        result = C.audit_trade(trade(), payload, daily(D0), CAL, f"{D1} 10:00:00")
        self.assertEqual(result["round_trip_status"], "not_run/insufficient_data")
        self.assertIn("09:35", result["reasons"][0])

    def test_missing_1450_after_non_pop_is_insufficient(self):
        clocks = tuple(clock for clock in C.DAY_CLOCKS if clock != "14:50")
        payload = minute(D1, clocks, close=10.0, high=10.1)
        result = C.audit_trade(trade(), payload, daily(D0), CAL, f"{D1} 16:00:00")
        self.assertEqual(result["round_trip_status"], "not_run/insufficient_data")
        self.assertIn("14:50", result["reasons"][0])
        self.assertEqual(result["observations"][-1]["required_data"], ["full_day_5min_0950"])

    def test_future_is_open_censored_and_never_zero_pnl(self):
        result = C.audit_trade(trade(), minute(D1), daily(D0), CAL, f"{D0} 16:00:00")
        self.assertEqual(result["round_trip_status"], "open_censored")
        self.assertIsNone(result["net_pnl"])
        self.assertIsNone(result["net_return_pct"])
        self.assertNotEqual(result["net_pnl"], 0)


class EquityTests(unittest.TestCase):
    def test_cash_plus_all_open_position_eod_market_value(self):
        audited = C.audit_trade(trade(), minute(D1), daily(D0, close=10.5), CAL,
                                f"{D0} 16:00:00")
        rows = C.build_daily_equity(D0, 2000.0, [trade()], [audited], CAL, f"{D0} 16:00:00")
        self.assertEqual(rows[0]["status"], "complete")
        self.assertAlmostEqual(rows[0]["cash"], 999.9046)
        self.assertAlmostEqual(rows[0]["market_value"], 1050.0)
        self.assertAlmostEqual(rows[0]["total_equity"], 2049.9046)

    def test_missing_eod_fails_whole_day_not_cash_only(self):
        bad_daily = daily(D0, verified=False)
        audited = C.audit_trade(trade(), minute(D1), bad_daily, CAL, f"{D0} 16:00:00")
        rows = C.build_daily_equity(D0, 2000.0, [trade()], [audited], CAL, f"{D0} 16:00:00")
        self.assertEqual(audited["round_trip_status"], "not_run/insufficient_data")
        self.assertEqual(rows[0]["status"], "not_run/insufficient_data")
        self.assertIsNone(rows[0]["market_value"])
        self.assertIsNone(rows[0]["total_equity"])

    def test_open_day_equity_is_null_not_zero_or_cash(self):
        audited = C.audit_trade(trade(), minute(D1), daily(D0), CAL, f"{D1} 09:00:00")
        rows = C.build_daily_equity(D0, 2000.0, [trade()], [audited], CAL, f"{D1} 09:00:00")
        self.assertEqual(rows[-1]["status"], "open_censored")
        self.assertIsNone(rows[-1]["total_equity"])
        self.assertIsNone(rows[-1]["market_value"])
        self.assertIsNotNone(rows[-1]["cash"])

    def test_exit_returns_cash_net_of_sell_fee(self):
        minutes = minute(D1, C.E1_CLOCKS, close=10.2, high=10.4,
                         saved_at=f"{D1} 10:00:01")
        audited = C.audit_trade(trade(), minutes, daily(D0), CAL, f"{D1} 10:00:00")
        rows = C.build_daily_equity(D0, 2000.0, [trade()], [audited], CAL, f"{D1} 10:00:00")
        expected_proceeds = 1020.0 * (1 - 0.0005954)
        self.assertAlmostEqual(audited["cash_proceeds"], expected_proceeds)
        self.assertEqual(rows[-1]["status"], "complete")
        self.assertAlmostEqual(rows[-1]["market_value"], 0.0)
        self.assertAlmostEqual(rows[-1]["total_equity"], 999.9046 + expected_proceeds)
        self.assertEqual(rows[-1]["open_positions"], 0)

    def test_one_unknown_position_invalidates_portfolio_equity(self):
        first = C.audit_trade(trade(), minute(D1), daily(D0), CAL, f"{D0} 16:00:00")
        second_trade = trade(code="000002")
        second = C.audit_trade(second_trade, minute(D1), daily(D0, verified=False), CAL,
                               f"{D0} 16:00:00")
        rows = C.build_daily_equity(D0, 3000.0, [trade(), second_trade], [first, second],
                                    CAL, f"{D0} 16:00:00")
        self.assertEqual(rows[0]["status"], "not_run/insufficient_data")
        self.assertIsNone(rows[0]["total_equity"])


class ReadonlyScriptIntegrationTests(unittest.TestCase):
    def test_ready_snapshot_constructs_two_arms_and_complete_equity(self):
        from tests.phase3.test_osc_gap_pit1 import _case

        snapshot, decision, prescreen, day_state = _case()
        entry_date = snapshot["date"]  # 2026-12-18，下一交易日为 2026-12-21。
        snapshot["execution_params"].update({
            "single_budget": 100000.0, "daily_budget": 400000.0,
            "cash_headroom": 0.95, "temp": 50,
        })
        module_path = Path(__file__).resolve().parents[2] / "scripts" / "experiment" / \
            "gap_pit1_close_readiness_20261217.py"
        spec = importlib.util.spec_from_file_location("gap_pit1_close_test", module_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / "t_io" / "state" / "weak_strong_book"
            samples = root / "t_io" / "validation" / "gate_samples"
            minutes = root / "t_io" / "cache" / "tushare_mins"
            dailies = root / "t_io" / "cache" / "daily_kline"
            for directory in (state, samples, minutes, dailies):
                directory.mkdir(parents=True, exist_ok=True)
            payloads = {
                samples / f"{entry_date}.json": snapshot,
                state / f"decision_{entry_date}.json": decision,
                state / f"prescreen_{entry_date}.json": prescreen,
                state / f"day_state_{entry_date}.json": day_state,
                state / f"exec_report_{entry_date}.json": {
                    "summary": {"cash_available": 400000.0, "cash_read_ok": True}},
                dailies / "index_sh000001.json": {
                    "rows": [{"date": entry_date}, {"date": D2}]},
            }
            for code, rec in snapshot["candidates"].items():
                entry_price = snapshot["bars"][code]["close"]
                suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
                payloads[minutes / f"{code}.{suffix}_5min.json"] = minute(
                    D2, C.E1_CLOCKS, close=entry_price * 1.02,
                    high=entry_price * 1.04, saved_at=f"{D2} 10:00:01")
                payloads[dailies / f"{code}.json"] = daily(entry_date, close=entry_price)
            for path, payload in payloads.items():
                path.write_text(json.dumps(payload), encoding="utf-8")
            summary = module.run(root, root / "out", [entry_date], f"{D2} 10:00:00")
            equity = list(csv_dict_reader(root / "out" / "daily_equity.csv"))
            self.assertEqual(summary["sample"]["entry_snapshot_ready_days"], 1)
            self.assertEqual(summary["sample"]["filled_entries"], 4)
            self.assertEqual(summary["sample"]["closed_round_trips_constructed"], 4)
            self.assertEqual(summary["sample"]["daily_equity_complete_rows"], 4, equity)
            self.assertEqual(summary["performance_comparison"]["status"], "not_run/readiness_only")
            self.assertFalse(summary["production_change_authorized"])
            equity = list(csv_dict_reader(root / "out" / "daily_equity.csv"))
            self.assertEqual(len(equity), 4)
            self.assertTrue(all(row["total_equity"] != "NA" for row in equity))




class GapMinuteRepairToolTests(unittest.TestCase):
    """2026-12-23 工作包 B：研究专用补棒隔离 / 严格校验 / 输入溯源。"""

    @staticmethod
    def _load(name, rel):
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[2] / rel)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    @staticmethod
    def _gm_rows(date, clocks=None, drop=(), dup=()):
        clocks = list(clocks if clocks is not None else C.DAY_CLOCKS)
        rows = []
        for clock in clocks:
            if clock in drop:
                continue
            rec = {"symbol": "SZSE.000166", "eob": f"{date} {clock}:00",
                   "frequency": "300s", "open": 10.0, "high": 10.2,
                   "low": 9.9, "close": 10.05, "volume": 1000.0, "amount": 10050.0}
            rows.append(rec)
            if clock in dup:
                rows.append(dict(rec))
        return rows

    class FakeGM:
        ADJUST_PREV = 1
        def __init__(self, rows):
            self.rows = list(rows)
            self.calls = []
        def history_n(self, **kw):
            self.calls.append(kw)
            return [dict(r) for r in self.rows]

    def test_dry_run_no_gm_no_write_and_apply_is_research_isolated(self):
        mod = self._load("gap_repair_test", "scripts/experiment/gap_pit1_repair_minutes_20261223.py")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gm = self.FakeGM(self._gm_rows("2026-12-23"))
            plan = mod.repair(root=root, out_dir=root / "runs", codes=["000166"],
                              dates=["2026-12-23"], dry_run=True, gm_api=gm, run_id="r1")
            self.assertTrue(plan["dry_run"])
            self.assertEqual(gm.calls, [], "dry-run 不得访问 GM")
            self.assertFalse((root / "runs" / "r1").exists())
            res = mod.repair(root=root, out_dir=root / "runs", codes=["000166"],
                             dates=["2026-12-23"], gm_api=gm, run_id="r1")
            self.assertEqual(res["manifest"]["summary"], {"total": 1, "ok": 1, "failed": 0})
            research = Path(res["research_minutes_dir"])
            payload = json.loads((research / "2026-12-23" / "000166.SZ_5min.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["availability_mode"], "retrospective_repair")
            self.assertEqual(payload["source"], "gm.history_n")
            self.assertEqual(payload["adjust"], "ADJUST_PREV")
            self.assertEqual(payload["saved_at"], payload["fetched_at"])
            self.assertNotEqual(payload["saved_at"], "2026-12-23 16:00:00",
                                "saved_at 必须写真实抓取时间，不能伪造历史时点")
            self.assertEqual(len(payload["raw_response_sha256"]), 64)
            self.assertTrue(payload["validation"]["ok"])
            self.assertEqual(payload["fetch_range"]["start"], "2026-12-23 09:30")
            self.assertEqual(payload["fetch_range"]["end"], "2026-12-23 15:00")
            self.assertFalse((root / "t_io" / "cache" / "tushare_mins").exists(),
                             "研究补棒不得写入生产分钟缓存目录")

    def test_missing_and_duplicate_bars_fail_closed_no_fill(self):
        mod = self._load("gap_repair_test2", "scripts/experiment/gap_pit1_repair_minutes_20261223.py")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gm = self.FakeGM(self._gm_rows("2026-12-23", drop=("14:50",), dup=("10:00",)))
            res = mod.repair(root=root, out_dir=root / "runs", codes=["000166"],
                             dates=["2026-12-23"], gm_api=gm, run_id="bad")
            item = res["manifest"]["items"][0]
            self.assertEqual(item["status"], "failed")
            self.assertFalse(item["ok"])
            payload = json.loads((Path(res["research_minutes_dir"]) /
                                  "2026-12-23" / "000166.SZ_5min.json").read_text(encoding="utf-8"))
            # 不补 0、不填前值：缺的 14:50 不在 rows
            self.assertFalse(any(str(r["time"]).endswith("14:50:00") for r in payload["rows"]))
            joined = "|".join(item["reasons"])
            self.assertIn("duplicate", joined.lower())
            # 仅缺 14:50（无重复）→ 明确 missing
            gm2 = self.FakeGM(self._gm_rows("2026-12-23", drop=("14:50",)))
            res2 = mod.repair(root=root, out_dir=root / "runs", codes=["000166"],
                              dates=["2026-12-23"], gm_api=gm2, run_id="bad2")
            item2 = res2["manifest"]["items"][0]
            self.assertEqual(item2["status"], "failed")
            self.assertIn("missing", "|".join(item2["reasons"]).lower())

    def test_output_cannot_escape_into_production_minutes_and_cli_guard(self):
        mod = self._load("gap_repair_test3", "scripts/experiment/gap_pit1_repair_minutes_20261223.py")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prod = root / "t_io" / "cache" / "tushare_mins"
            base_runs = root / "t_io" / "validation" / "gap_pit1_close_readiness_20261217" / "runs"
            variants = [
                dict(out_dir=prod, run_id="x"),
                dict(out_dir=root / "t_io", run_id="cache/tushare_mins"),
                dict(out_dir=base_runs, run_id="../../../cache/tushare_mins"),
                dict(out_dir=base_runs, run_id="../../../cache/tushare_mins/"),
                dict(out_dir=str(prod) + "/", run_id="nested"),
            ]
            for kw in variants:
                with self.assertRaises(ValueError):
                    mod.repair(root=root, codes=["000166"], dates=["2026-12-23"],
                               gm_api=self.FakeGM(self._gm_rows("2026-12-23")), **kw)
            self.assertFalse(prod.exists(), "路径拒绝必须发生在任何目录创建前")
            # 独立 --minute-dir 必须同时显式给 --out，否则拒绝（不得写自然基线）
            with self.assertRaises(SystemExit):
                mod.main(["--root", str(root), "--codes", "000166",
                          "--dates", "2026-12-23", "--dry-run",
                          "--minute-dir", str(root / "research_minutes"),
                          "--out-root", str(root / "runs")])
            read = self._load("gap_read_test3", "scripts/experiment/gap_pit1_close_readiness_20261217.py")
            with self.assertRaises(SystemExit):
                read.main(["--root", str(root), "--dates", "2026-12-23",
                           "--minute-dir", str(root / "research_minutes")])

    def test_natural_mode_without_out_prints_resolved_default_path(self):
        read = self._load("gap_read_natural", "scripts/experiment/gap_pit1_close_readiness_20261217.py")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            default_out = root / "natural_out"
            with mock.patch.object(read, "DEFAULT_OUT", default_out), \
                 mock.patch.object(read, "run", return_value={"sample": {"days": 0}}) as run_mock:
                import io
                from contextlib import redirect_stdout
                buf = io.StringIO()
                with redirect_stdout(buf):
                    read.main(["--root", str(root), "--dates", "2026-12-23"])
                run_mock.assert_called_once()
            out = json.loads(buf.getvalue())
            self.assertEqual(Path(out["out"]), default_out.resolve())
            self.assertEqual(run_mock.call_args.args[1], default_out.resolve())

    def test_multi_date_repair_uses_unique_date_layout_and_readiness_reads_each_day(self):
        mod = self._load("gap_repair_multi", "scripts/experiment/gap_pit1_repair_minutes_20261223.py")
        read = self._load("gap_read_multi", "scripts/experiment/gap_pit1_close_readiness_20261217.py")
        fixed_dates = ["2026-12-22", "2026-12-23"]
        by_date = {d: self._gm_rows(d) for d in fixed_dates}
        outer = self

        class DateGM:
            ADJUST_PREV = 1
            def __init__(self):
                self.calls = []
            def history_n(self, **kw):
                self.calls.append(kw)
                d = str(kw.get("end_time") or "")[:10]
                return [dict(r) for r in by_date[d]]

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gm = DateGM()
            res = mod.repair(root=root, out_dir=root / "runs", codes=["000166"],
                             dates=fixed_dates, gm_api=gm, run_id="multi")
            self.assertEqual(res["manifest"]["summary"], {"total": 2, "ok": 2, "failed": 0})
            items = res["manifest"]["items"]
            self.assertEqual([x["date"] for x in items], fixed_dates)
            files = [x["file"] for x in items]
            self.assertEqual(files, ["2026-12-22/000166.SZ_5min.json",
                                     "2026-12-23/000166.SZ_5min.json"])
            self.assertEqual(len(set(files)), 2)
            research = Path(res["research_minutes_dir"])
            for it in items:
                fp = research / it["file"]
                self.assertTrue(fp.is_file())
                self.assertEqual(it["file_sha256"],
                                 __import__("hashlib").sha256(fp.read_bytes()).hexdigest())
                payload = json.loads(fp.read_text(encoding="utf-8"))
                self.assertEqual(payload["date"], it["date"])
                self.assertEqual(payload["code"], "000166")
                self.assertTrue(all(str(r["time"]).startswith(it["date"]) for r in payload["rows"]))
                self.assertEqual(len(payload["rows"]), len(C.DAY_CLOCKS))
                mp = read._minute_file_for(research, "000166", it["date"])
                self.assertEqual(mp, fp)
                audit = C.audit_minute_cache(payload, it["date"], C.DAY_CLOCKS, payload["saved_at"])
                self.assertEqual(audit["status"], "complete")

    def test_readiness_records_repaired_minute_input_metadata_and_hashes(self):
        read = self._load("gap_read_test4", "scripts/experiment/gap_pit1_close_readiness_20261217.py")
        mod = self._load("gap_repair_test4", "scripts/experiment/gap_pit1_repair_minutes_20261223.py")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gm = self.FakeGM(self._gm_rows("2026-12-23"))
            res = mod.repair(root=root, out_dir=root / "runs", codes=["000166"],
                             dates=["2026-12-23"], gm_api=gm, run_id="meta")
            minute_dir = Path(res["research_minutes_dir"])
            inputs = read.Inputs(root)
            meta = read._minute_input_meta(root, minute_dir, inputs)
            self.assertEqual(meta["input_mode"], "natural_or_repaired")
            self.assertEqual(meta["minute_dir_kind"], "repaired_research_dir")
            self.assertEqual(meta["source"], "gm.history_n")
            self.assertEqual(meta["adjust"], "ADJUST_PREV")
            self.assertEqual(meta["availability_mode"], "retrospective_repair")
            self.assertTrue(meta["fetched_at"])
            self.assertTrue(meta["manifest_sha256"])
            self.assertFalse(meta["mixed_source_allowed"])
            paths = {x["path"] for x in inputs.sorted()}
            self.assertIn("runs/meta/research_minutes/2026-12-23/000166.SZ_5min.json", paths)
            self.assertIn("runs/meta/research_minutes/manifest.json", paths)
            for rec in inputs.sorted():
                if "research_minutes" in rec["path"] and rec.get("exists"):
                    self.assertEqual(len(rec.get("sha256") or ""), 64)


def csv_dict_reader(path):
    import csv
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


if __name__ == "__main__":
    unittest.main(verbosity=2)
