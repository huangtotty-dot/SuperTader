# -*- coding: utf-8 -*-
"""自动盘·板块轮动策略页数据组装（core.sector_rotation_ui）单测（离线临时目录）。"""
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import sector_rotation_ui as U  # noqa: E402


class TestSectorRotationView(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = self.root = Path(self._tmp.name)
        sd = root / U.STATE_REL
        sd.mkdir(parents=True, exist_ok=True)
        # watchlist
        wl = {
            "600001": {"name": "测试持仓", "category1": "网络安全"},
            "600002": {"name": "测试待买", "category1": "创新药"},  # MERGES → 医药
            "600003": {"name": "测试待卖", "category1": "军工"},
        }
        fp = root / U.WL_REL
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps(wl, ensure_ascii=False), encoding="utf-8")
        # daily kline for 600001
        kd = root / U.DAILY_REL
        kd.mkdir(parents=True, exist_ok=True)
        (kd / "600001.json").write_text(json.dumps({"rows": [
            {"date": "2026-12-25", "close": 11.0}, {"date": "2026-12-28", "close": 12.5},
        ]}), encoding="utf-8")
        now = "2026-12-28 10:05:00"
        (sd / "heartbeat.json").write_text(json.dumps({
            "ts": now, "phase": "盘中监控(破MA5离场)", "version": "v1", "strategy_id": "842bcd59-x",
        }), encoding="utf-8")
        (sd / "live_status.json").write_text(json.dumps({
            "ts": now, "phase": "盘中监控(破MA5离场)", "total_capital": 1_000_000.0,
            "cash": {"available": 600_000.0}, "positions": {"600001": {"qty": 1000, "available": 1000}},
        }), encoding="utf-8")
        (sd / "slot_ledger.json").write_text(json.dumps({"entries": [
            {"date": "2026-12-28", "code": "600001", "slot": 2, "qty": 1000, "price": 10.0,
             "total_cost": 10001.0, "pct_of_total": 1.0},
        ]}), encoding="utf-8")
        (sd / "pending.json").write_text(json.dumps({
            "generated_on": "2026-12-28", "consumed_on": None,
            "buy": [{"code": "600002", "board_rank": 1, "ret1": 9.2, "close": 10.0}],
            "sell": ["600003"],
        }, ensure_ascii=False), encoding="utf-8")
        (sd / "scan_latest.json").write_text(json.dumps({
            "as_of": "2026-12-28", "generated_at": "2026-12-28 15:36:00",
            "top_boards": [{"board": "医药", "rank": 1, "s_breakout2": 0.61, "n": 100,
                            "b_ret1": 2.5, "b_pct5": 80.0, "b_pct20": 50.0, "b_ret20": -1.0,
                            "b_reclaim_frac": 20.0}],
            "signals": [{"code": "600002", "ret1": 9.2}],
            "diagnostics": {"n_features": 5000, "n_reclaim": 40, "n_launch": 3,
                            "n_trigger": 2, "n_strong": 1, "n_final": 1},
        }, ensure_ascii=False), encoding="utf-8")
        (sd / "events.jsonl").write_text(
            json.dumps({"ts": "2026-12-28 09:31:00", "event": "order", "code": "600001", "side": "BUY", "qty": 1000}) + "\n" +
            json.dumps({"ts": "2026-12-28 15:36:00", "event": "scan_ok", "signals": ["600002"]}) + "\n",
            encoding="utf-8")
        self.now = datetime(2026, 12, 28, 10, 6, 0)

    def test_view_complete(self):
        d = U.build_view(self.root, now=self.now)
        self.assertTrue(d["available"])
        self.assertTrue(d["heartbeat"]["running"])
        self.assertEqual(d["heartbeat"]["phase"], "盘中监控(破MA5离场)")
        self.assertEqual(d["heartbeat"]["age_sec"], 60)
        self.assertEqual(d["account"]["slots_used"], 1)
        self.assertEqual(d["account"]["slots_max"], 5)
        self.assertEqual(d["account"]["total_capital"], 1_000_000.0)
        self.assertAlmostEqual(d["account"]["exposure_pct"], 1.25)  # 12500 / 1e6
        # slots: 1 free, 2 occupied
        self.assertFalse(d["slots"][0]["occupied"])
        self.assertTrue(d["slots"][1]["occupied"])
        self.assertEqual(d["slots"][1]["code"], "600001")
        self.assertEqual(d["slots"][1]["slot"], 2)
        # position enriched
        p = d["positions"][0]
        self.assertEqual(p["name"], "测试持仓")
        self.assertEqual(p["board"], "网络安全")
        self.assertEqual(p["last_price"], 12.5)
        self.assertEqual(p["market_value"], 12500.0)
        self.assertEqual(p["unreal_pnl"], 2499.0)
        # pending + board + events
        self.assertEqual(d["pending"]["buy_n"], 1)
        self.assertEqual(d["pending"]["buy"][0]["name"], "测试待买")
        self.assertEqual(d["pending"]["buy"][0]["board"], "医药")  # MERGES 生效
        self.assertEqual(d["pending"]["sell"], ["600003"])
        self.assertEqual(d["scan"]["top_boards"][0]["board"], "医药")
        self.assertEqual(len(d["events"]), 2)

    def test_missing_state_graceful(self):
        d = U.build_view(self.root / "empty", now=self.now)
        self.assertFalse(d["available"])
        self.assertEqual(d["positions"], [])
        self.assertEqual(len(d["slots"]), 5)


if __name__ == "__main__":
    unittest.main()
