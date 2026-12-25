# -*- coding: utf-8 -*-
"""W48 IC 监控面板新鲜度（临时 CSV/JSON，全离线，不更新生产 panel）。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd
import numpy as np


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from t_io.validation.factor_mining import ic_monitor as IM  # noqa: E402
from t_io.validation.factor_mining import ic_layer as IL  # noqa: E402


class TestICMonitorFreshness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)
        self._patchers = [
            mock.patch.object(IM, "ROLL_CSV", self.out / "roll60_ic.csv"),
            mock.patch.object(IM, "STATUS_JSON", self.out / "monitor_status.json"),
        ]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        self._tmp.cleanup()

    def _store(self, ic_end):
        idx = pd.bdate_range(end=pd.Timestamp(ic_end), periods=70)
        return pd.DataFrame({
            f: ([-0.01] * len(idx) if f == "REV10" else [0.01] * len(idx))
            for f in IM.FACTORS
        }, index=idx)

    def _build(self, panel_end, expected="2026-11-27", ic_end="2026-11-18"):
        return IM.build_monitor(
            self._store(ic_end), pd.Timestamp(ic_end), pd.Timestamp(expected),
            warn_days=10, alarm_days=20,
            panel_end=(pd.Timestamp(panel_end) if panel_end is not None else None),
            expected_panel_end=pd.Timestamp(expected))

    def test_stale_panel_disables_weight_advice_even_with_historical_alarm(self):
        status = self._build("2026-11-17")
        self.assertTrue(status["stale"])
        self.assertEqual(status["data_status"], "stale_panel")
        self.assertEqual(status["panel_end"], "2026-11-17")
        self.assertEqual(status["expected_panel_end"], "2026-11-27")
        self.assertFalse(status["overall"]["production_weight_change_allowed"])
        self.assertFalse(status["overall"]["any_alarm"])
        self.assertEqual(status["overall"]["historical_alarm_factors"], ["REV10"])
        self.assertIn("禁止据此调整生产权重", status["overall"]["action"])
        self.assertTrue(all(s["suggested_weight_mult"] is None
                            for s in status["factors"].values()))
        persisted = json.loads((self.out / "monitor_status.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["data_status"], "stale_panel")

    def test_fresh_panel_only_produces_candidates_until_version_gate_allows(self):
        status = self._build("2026-11-27", ic_end="2026-11-18")
        self.assertFalse(status["stale"])
        self.assertEqual(status["data_status"], "ready")
        self.assertEqual(status["ic_end"], "2026-11-18")
        self.assertEqual(status["panel_end"], "2026-11-27")
        self.assertFalse(status["overall"]["production_weight_change_allowed"])
        self.assertTrue(status["overall"]["any_alarm"])
        self.assertEqual(status["factors"]["REV10"]["candidate_weight_mult"], 0.5)
        self.assertEqual(status["factors"]["GAP"]["candidate_weight_mult"], 1.0)
        self.assertTrue(all(s["suggested_weight_mult"] is None
                            for s in status["factors"].values()))
        self.assertIn("等待 S1/IC 同版本门禁", status["overall"]["action"])

    def test_unknown_panel_end_fails_closed(self):
        status = self._build(None)
        self.assertTrue(status["stale"])
        self.assertEqual(status["data_status"], "panel_end_unknown")
        self.assertIsNone(status["panel_end"])
        self.assertFalse(status["overall"]["production_weight_change_allowed"])
        self.assertTrue(all(s["suggested_weight_mult"] is None
                            for s in status["factors"].values()))

    def test_panel_ahead_of_as_of_fails_closed_without_calling_it_stale(self):
        status = self._build("2026-11-28")
        self.assertFalse(status["stale"])
        self.assertEqual(status["data_status"], "panel_ahead_of_as_of")
        self.assertFalse(status["overall"]["production_weight_change_allowed"])
        self.assertTrue(all(s["suggested_weight_mult"] is None
                            for s in status["factors"].values()))

    def test_calendar_unverified_disables_weight_advice_even_when_panel_matches(self):
        status = IM.build_monitor(
            self._store("2026-11-18"), pd.Timestamp("2026-11-18"),
            pd.Timestamp("2026-11-27"), warn_days=10, alarm_days=20,
            panel_end=pd.Timestamp("2026-11-27"),
            expected_panel_end=pd.Timestamp("2026-11-27"),
            calendar_verified=False, calendar_source="weekday_fallback_unverified",
            calendar_reason="local_index_calendar_unavailable")
        self.assertEqual(status["data_status"], "calendar_unverified")
        self.assertFalse(status["calendar"]["verified"])
        self.assertFalse(status["overall"]["production_weight_change_allowed"])
        self.assertIn("交易日历未核验", status["overall"]["action"])

    def test_default_as_of_uses_independent_calendar_not_cached_sessions(self):
        cache = self.out / "daily"
        cache.mkdir()
        (cache / "index_sh000300.json").write_text(json.dumps({
            "rows": [{"date": "2026-09-30", "close": 4500},
                     {"date": "2026-11-26", "close": 4600},
                     {"date": "2026-11-27", "close": 4700},
                     {"date": "2026-12-01", "close": 4800}]
        }), encoding="utf-8")
        self.assertEqual(str(IM._default_as_of("2026-11-28", cache).date()), "2026-11-27")
        self.assertEqual(str(IM._default_as_of("2026-11-29", cache).date()), "2026-11-27")
        self.assertEqual(str(IM._default_as_of("2026-11-30", cache).date()), "2026-11-30")
        reopened = IM.resolve_as_of("2026-10-08", cache)
        self.assertEqual(str(reopened["as_of"].date()), "2026-10-08")
        self.assertTrue(reopened["calendar_verified"])
        self.assertEqual(reopened["calendar_source"], "sse_calendar")

    def test_forming_cache_does_not_redefine_calendar_target(self):
        cache = self.out / "forming"
        cache.mkdir()
        (cache / "index_sh000300.json").write_text(json.dumps({
            "forming": ["2026-11-27"],
            "eod_verified": [],
            "rows": [{"date": "2026-11-26", "close": 4600},
                     {"date": "2026-11-27", "close": 4700}]
        }), encoding="utf-8")
        got = IM.resolve_as_of("2026-11-27", cache)
        self.assertEqual(str(got["as_of"].date()), "2026-11-27")
        self.assertTrue(got["calendar_verified"])

    def test_missing_cache_does_not_make_independent_calendar_unverified(self):
        got = IM.resolve_as_of("2026-11-30", self.out / "missing")
        self.assertEqual(str(got["as_of"].date()), "2026-11-30")
        self.assertTrue(got["calendar_verified"])
        self.assertEqual(got["calendar_source"], "sse_calendar")


class TestICEmptyAndFailureState(unittest.TestCase):
    def test_empty_order_rank_and_all_nan_factor_return_na(self):
        empty_f = np.array([], dtype=float)
        empty_g = np.array([], dtype=np.int64)
        order = IL._group_order(empty_f, empty_g)
        self.assertEqual(order.size, 0)
        self.assertTrue(np.issubdtype(order.dtype, np.integer))
        self.assertEqual(IL._avg_rank_contig(empty_f, empty_g).size, 0)
        with self.assertRaisesRegex(ValueError, "等长一维数组"):
            IL._group_order(np.array([1.0]), np.array([], dtype=np.int64))

        dates = pd.bdate_range("2026-12-01", periods=8)
        panel = pd.DataFrame({
            "symbol": ["600000"] * len(dates), "date": dates,
            "open": np.linspace(10, 10.7, len(dates)),
            "high": np.linspace(10.1, 10.8, len(dates)),
            "low": np.linspace(9.9, 10.6, len(dates)),
            "close": np.linspace(10.05, 10.75, len(dates)),
            "volume": [100000] * len(dates), "amount": [1000000] * len(dates),
        })
        factor = pd.DataFrame({"date": dates, "symbol": ["600000"] * len(dates),
                               "value": [np.nan] * len(dates)})
        result = IL.evaluate_factor(factor, panel, horizons=(1,), min_coverage=1)
        self.assertEqual(result[1]["buy_open"]["n_days"], 0)
        self.assertTrue(result[1]["buy_open"]["ic_series"].empty)
        self.assertTrue(np.isnan(result[1]["buy_open"]["rank_ic_mean"]))

    def test_partial_tail_day_cannot_advance_ic_end(self):
        dates = pd.bdate_range("2026-12-01", periods=8)
        symbols = [str(600000 + i) for i in range(30)]
        rows = []
        for symbol in symbols:
            for i, day in enumerate(dates):
                rows.append({"symbol": symbol, "date": day, "open": 10.0 + i * 0.1,
                             "close": 10.05 + i * 0.1})
        full = pd.DataFrame(rows)
        self.assertEqual(IM._latest_ic_end(full, dates[-1]), dates[1])
        partial = full[~((full["symbol"] != symbols[0]) & (full["date"] == dates[-1]))]
        self.assertEqual(int((partial["date"] == dates[-1]).sum()), 1)
        self.assertEqual(IM._latest_ic_end(partial, dates[-1]), dates[0])

    def test_main_failure_persists_target_date_attempts_and_last_success(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            previous = {
                "generated_at": "2026-12-24 23:51:45", "run_id": "old-success",
                "as_of": "2026-12-24", "data_status": "ready",
                "ic_end": "2026-12-14", "panel_end": "2026-12-24",
                "expected_panel_end": "2026-12-24",
                "factors": {f: {"suggested_weight_mult": 0.5,
                                "candidate_weight_mult": 0.5} for f in IM.FACTORS},
                "overall": {"alarm_factors": ["GAP"], "warn_factors": []},
            }
            status_fp = out / "monitor_status.json"
            status_fp.write_text(json.dumps(previous), encoding="utf-8")
            error = ValueError("zero-size array to reduction operation fmin which has no identity")
            with mock.patch.object(IM, "STATUS_JSON", status_fp), \
                    mock.patch.object(IM, "ROLL_CSV", out / "roll60.csv"), \
                    mock.patch.object(IM, "update_ic_store", side_effect=error), \
                    mock.patch.object(sys, "argv", ["ic_monitor.py", "--date", "2026-12-25", "--no-plot"]):
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        IM.main()
            status = json.loads(status_fp.read_text(encoding="utf-8"))
            self.assertEqual(status["status"], "failed")
            self.assertEqual(status["data_status"], "ic_calculation_failed")
            self.assertEqual(status["as_of"], "2026-12-25")
            self.assertEqual(status["failed_stage"], "update_ic_store")
            self.assertEqual(status["error_type"], "ValueError")
            self.assertFalse(status["overall"]["production_weight_change_allowed"])
            self.assertFalse(status["data_gate"]["allowed"])
            self.assertEqual(status["last_success"]["run_id"], "old-success")
            self.assertTrue(all(v["suggested_weight_mult"] is None
                                for v in status["factors"].values()))
            attempts = list((out / "attempts").glob("2026-12-25_*.json"))
            self.assertEqual(len(attempts), 2)
            self.assertEqual(len({json.loads(p.read_text(encoding="utf-8"))["run_id"]
                                  for p in attempts}), 2)

    def test_atomic_status_failure_preserves_previous_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "monitor_status.json"
            fp.write_bytes(b'{"data_status":"ready"}')
            before = fp.read_bytes()
            with mock.patch("core.data_kernel.store.os.replace", side_effect=OSError("injected")):
                with self.assertRaises(OSError):
                    IM._atomic_status(fp, {"data_status": "failed"})
            self.assertEqual(fp.read_bytes(), before)
            self.assertEqual(list(fp.parent.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
