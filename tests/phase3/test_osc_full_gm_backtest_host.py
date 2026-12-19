# -*- coding: utf-8 -*-
"""OSC 完整逻辑 GM 离线回测宿主 · 纯离线单测（2026-12-19）。"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
HOST_PATH = ROOT / "execution" / "auto" / "osc_full_gm_backtest_strategy.py"


def _load_host():
    spec = importlib.util.spec_from_file_location("osc_full_bt_host_under_test", HOST_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class OscFullGmBacktestHostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.H = _load_host()

    def _dummy_session(self, now_text="2026-06-23 10:00:00", today="2026-06-23"):
        obj = object.__new__(self.H._Session)
        obj.now_naive = dt.datetime.strptime(now_text, "%Y-%m-%d %H:%M:%S")
        obj.today_str = today
        obj.api = SimpleNamespace(ADJUST_PREV=1, ADJUST_NONE=0)
        obj._history_calls = 0
        obj._history_errors = []
        obj._temp_cache = {}
        obj.sandbox_root = ""
        obj.repo_root = ""
        return obj

    def test_history_end_time_clamped_to_sim_now_and_pit_adjust_end(self):
        s = self._dummy_session()
        kw = s._normalize_history_kwargs({
            "symbol": ["SHSE.600000"], "frequency": "1800s",
            "start_time": "2026-06-23 09:25:00", "end_time": "2026-06-23 10:01:00",
            "adjust": 1,
        }, "history")
        self.assertEqual(kw["end_time"], "2026-06-23 10:00:00")
        self.assertEqual(kw["adjust_end_time"], "2026-06-23")

    def test_history_n_missing_end_time_uses_sim_now(self):
        s = self._dummy_session()
        kw = s._normalize_history_kwargs({
            "symbol": "SHSE.000001", "frequency": "1d", "count": 900,
        }, "history_n")
        self.assertEqual(kw["end_time"], "2026-06-23 10:00:00")
        self.assertNotIn("adjust_end_time", kw)

    def test_no_pit_adjust_end_for_non_prev_adjust(self):
        s = self._dummy_session()
        kw = s._normalize_history_kwargs({
            "symbol": "SHSE.600000", "frequency": "1d", "end_time": "2026-06-23 09:00:00",
            "adjust": 0,
        }, "history")
        self.assertNotIn("adjust_end_time", kw)

    def test_latest_sent_ma_is_strictly_prior_day(self):
        H = self.H
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "t_io" / "index_regime" / "composite_temp.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({
                "2026-06-18": {"sent_ma": 11.0},
                "2026-06-19": {"sent_ma": 22.5},
                "2026-06-23": {"sent_ma": 99.0},   # 当日/Future-like key must not leak
                "2026-06-24": {"sent_ma": 100.0},
            }), encoding="utf-8")
            s = self._dummy_session(now_text="2026-06-23 10:00:00", today="2026-06-23")
            s.sandbox_root = td
            self.assertEqual(s.latest_sent_ma(), 22.5)

    def test_pit_daily_many_returns_only_past_limited_window(self):
        H = self.H
        s = self._dummy_session(now_text="2026-06-23 09:25:00", today="2026-06-23")
        dates = ["2026-05-%02d" % d for d in range(1, 32)] + \
                ["2026-06-%02d" % d for d in range(1, 31)]
        closes = [float(i + 1) for i in range(len(dates))]
        s._panel_frames = {"600000": object()}  # truthy panel marker
        s._panel_dates = {"600000": dates}
        s._panel_closes = {"600000": closes}
        out = s.pit_daily_many(["600000"], days=40)
        fr = out["600000"]
        self.assertEqual(len(fr), 45)
        self.assertTrue((fr["date"] < "2026-06-23").all())
        self.assertEqual(fr["date"].iloc[-1], "2026-06-22")

    def test_sim_datetime_uses_injected_clock(self):
        H = self.H
        old_clock = H._SimDateTime._clock
        try:
            fixed = dt.datetime(2026, 6, 23, 10, 0, 0)
            H._SimDateTime._clock = lambda: fixed
            got = H._SimDateTime.now()
            self.assertEqual((got.year, got.month, got.day, got.hour, got.minute), (2026, 6, 23, 10, 0))
        finally:
            H._SimDateTime._clock = old_clock

    def test_sandbox_isolation_guard_helpers(self):
        # 确认策略源码没有生产账本硬编码路径；所有路径来自 config
        src = HOST_PATH.read_text(encoding="utf-8")
        self.assertNotIn("t_io\\\\state\\\\weak_strong_book", src)
        self.assertIn("OSC_FULL_BT_REFUSE_NON_BACKTEST", src)


if __name__ == "__main__":
    unittest.main()
