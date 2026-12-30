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
            "600019": {"name": "进攻参考", "category1": "军工"},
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
            "offensive_signals": [{"code": "600019", "ret1": 9.5, "board_rank": 1, "close": 12.0}],
            "launch_signals": [{"code": "600019", "ret1": 6.0, "board_rank": 1, "close": 12.0,
                                "stage": "launch",
                                "fail_reasons": ["触发: 板块当日涨幅 1.51% < 2%"]}],
            "sentiment": {"comp": 25.0, "zone": "weak", "weak_paused": True},
            "diagnostics": {"n_features": 5000, "n_reclaim": 40, "n_launch": 3,
                            "n_trigger": 2, "n_strong": 1, "n_final": 1,
                            "weak_paused": True, "n_offensive": 1},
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
        # 2026-12-29：弱势区防御时进攻策略参考候选 + 情绪字段
        self.assertTrue(d["scan"]["weak_paused"])
        self.assertEqual(d["scan"]["offensive_n"], 1)
        self.assertTrue(d["scan"]["offensive_present"])
        self.assertEqual(d["scan"]["launch_n"], 1)
        self.assertTrue(d["scan"]["launch_present"])
        self.assertEqual(d["scan"]["launch_signals"][0]["stage"], "launch")
        self.assertEqual(d["scan"]["launch_signals"][0]["fail_reasons"],
                         ["触发: 板块当日涨幅 1.51% < 2%"])
        self.assertEqual(d["scan"]["offensive_signals"][0]["code"], "600019")
        self.assertEqual(d["scan"]["offensive_signals"][0]["name"], "进攻参考")
        self.assertEqual(d["scan"]["offensive_signals"][0]["board"], "军工")
        self.assertEqual(d["scan"]["sentiment"]["comp"], 25.0)
        self.assertEqual(len(d["events"]), 2)

    def test_legacy_scan_without_offensive_field(self):
        # 旧版 scan_latest 无 offensive_signals 字段时：明确标记 offensive_present=False
        fp = self.root / U.STATE_REL / "scan_latest.json"
        d = json.loads(fp.read_text(encoding="utf-8"))
        d.pop("offensive_signals", None)
        d.pop("launch_signals", None)
        fp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        v = U.build_view(self.root, now=self.now)
        self.assertFalse(v["scan"]["offensive_present"])
        self.assertFalse(v["scan"]["launch_present"])
        self.assertEqual(v["scan"]["offensive_signals"], [])
        self.assertEqual(v["scan"]["offensive_n"], 0)
        self.assertEqual(v["scan"]["launch_signals"], [])
        self.assertEqual(v["scan"]["launch_n"], 0)
        self.assertTrue(v["scan"]["weak_paused"])

    def test_present_empty_lists_are_true_zero_not_legacy(self):
        """字段存在且为 [] → present=True / n=0（真实为 0）；区别于字段缺失的 present=False。"""
        fp = self.root / U.STATE_REL / "scan_latest.json"
        d = json.loads(fp.read_text(encoding="utf-8"))
        d["offensive_signals"] = []
        d["launch_signals"] = []
        fp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        v = U.build_view(self.root, now=self.now)
        self.assertTrue(v["scan"]["offensive_present"])
        self.assertTrue(v["scan"]["launch_present"])
        self.assertEqual(v["scan"]["offensive_signals"], [])
        self.assertEqual(v["scan"]["launch_signals"], [])
        self.assertEqual(v["scan"]["offensive_n"], 0)
        self.assertEqual(v["scan"]["launch_n"], 0)

    def test_defense_candidate_list_and_pending_executable_layers(self):
        """任务书 C/B2：防御候选全集透传（缺字段/真实空/6条）与 pending 可执行分层字段。"""
        fp = self.root / U.STATE_REL / "scan_latest.json"
        d = json.loads(fp.read_text(encoding="utf-8"))
        # legacy 缺字段
        v0 = U.build_view(self.root, now=self.now)
        self.assertFalse(v0["scan"]["weak_defense_candidate_list_present"])
        self.assertEqual(v0["scan"]["weak_defense_candidate_list"], [])
        # 存在且真实为 []
        d["weak_defense_candidate_list"] = []
        fp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        v1 = U.build_view(self.root, now=self.now)
        self.assertTrue(v1["scan"]["weak_defense_candidate_list_present"])
        self.assertEqual(v1["scan"]["weak_defense_candidate_list_n"], 0)
        # 完整 6 条
        d["weak_defense_candidate_list"] = [
            {"code": f"60090{i}", "name": f"防御{i}", "board": "金融", "rank": i,
             "selected": i == 1, "slot_status": "slots_full" if i == 1 else "not_in_top_max_positions",
             "executable": False} for i in range(1, 7)
        ]
        fp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        pf = self.root / U.STATE_REL / "pending.json"
        pd = json.loads(pf.read_text(encoding="utf-8"))
        pd.update({"buy_signal_n": 1, "executable_buy": [], "executable_buy_n": 0,
                   "blocked_buy": [{"code": "600941", "reason": "slots_full"}],
                   "blocked_buy_n": 1})
        pf.write_text(json.dumps(pd, ensure_ascii=False), encoding="utf-8")
        v2 = U.build_view(self.root, now=self.now)
        self.assertTrue(v2["scan"]["weak_defense_candidate_list_present"])
        self.assertEqual(v2["scan"]["weak_defense_candidate_list_n"], 6)
        self.assertEqual(v2["scan"]["weak_defense_candidate_list"][0]["name"], "防御1")
        self.assertEqual(v2["pending"]["buy_signal_n"], 1)
        self.assertEqual(v2["pending"]["executable_buy_n"], 0)
        self.assertTrue(v2["pending"]["executable_buy_present"])
        self.assertEqual(v2["pending"]["blocked_buy"][0]["reason"], "slots_full")

    def test_missing_state_graceful(self):
        d = U.build_view(self.root / "empty", now=self.now)
        self.assertFalse(d["available"])
        self.assertEqual(d["positions"], [])
        self.assertEqual(len(d["slots"]), 5)

    def test_sentiment_blocked_field_exposed(self):
        """2026-12-29：除综合情绪条件外已满足的候选（仅标注，不进待买）在 UI 数据层透出。"""
        fp = self.root / U.STATE_REL / "scan_latest.json"
        d = json.loads(fp.read_text(encoding="utf-8"))
        d["sentiment_blocked_signals"] = [{
            "code": "600019", "board": "军工", "board_rank": 1, "ret1": 9.5,
            "stage": "sentiment_blocked", "blocked_by_sentiment": True,
            "selected": False, "select_status": "blocked_by_sentiment",
            "sentiment_reason": "综合情绪条件未过：comp=25 < 40（弱势区暂停新开仓）",
        }]
        fp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        v = U.build_view(self.root, now=self.now)
        self.assertTrue(v["scan"]["sentiment_blocked_present"])
        self.assertEqual(v["scan"]["sentiment_blocked_n"], 1)
        row = v["scan"]["sentiment_blocked_signals"][0]
        self.assertEqual(row["name"], "进攻参考")
        self.assertTrue(row["blocked_by_sentiment"])
        self.assertFalse(row["selected"])
        # 参考候选不得混入 pending buy
        self.assertNotIn("600019", [x["code"] for x in v["pending"]["buy"]])

    def test_history_dates_and_load_archive(self):
        """2026-12-29：按日期复盘——history 归档优先，缺失当日回退 scan_latest。"""
        hdir = self.root / U.STATE_REL / "history"
        hdir.mkdir(parents=True, exist_ok=True)
        (hdir / "2026-12-27.json").write_text(json.dumps({
            "schema": "sector-rotation-history.v1", "date": "2026-12-27",
            "saved_at": "2026-12-27 15:15:10",
            "scan": {"as_of": "2026-12-27", "generated_at": "2026-12-27 15:15:10",
                     "top_boards": [{"board": "军工", "rank": 1, "s_breakout2": 0.7,
                                     "n": 100, "b_ret1": 1.2, "b_pct5": 60.0,
                                     "b_pct20": 30.0, "b_ret20": -2.0, "b_reclaim_frac": 10.0}],
                     "signals": [{"code": "600003", "ret1": 9.0}],
                     "offensive_signals": [],
                     "launch_signals": [],
                     "sentiment_blocked_signals": [{"code": "600019", "blocked_by_sentiment": True,
                                                    "selected": False, "sentiment_reason": "x"}],
                     "diagnostics": {"weak_paused": True, "n_features": 100},
                     "sentiment": {"comp": 22.0, "zone": "weak"}},
            "pending": {"generated_on": "2026-12-27",
                        "buy": [{"code": "600003", "strategy": "defense_weak"}], "sell": []},
        }, ensure_ascii=False), encoding="utf-8")
        (hdir / "index.json").write_text(json.dumps({
            "schema": "sector-rotation-history-index.v1", "dates": ["2026-12-27"],
            "latest": "2026-12-27"}), encoding="utf-8")
        v = U.build_view(self.root, now=self.now)
        self.assertEqual(v["history_dates"], ["2026-12-27", "2026-12-28"])
        got = U.load_history(self.root, "2026-12-27")
        self.assertTrue(got["available"])
        self.assertEqual(got["source"], "history")
        self.assertEqual(got["date"], "2026-12-27")
        self.assertEqual(got["scan"]["top_boards"][0]["board"], "军工")
        self.assertEqual(got["scan"]["signals"][0]["name"], "测试待卖")
        self.assertEqual(got["scan"]["signals"][0]["board"], "军工")
        self.assertEqual(got["scan"]["sentiment_blocked_signals"][0]["name"], "进攻参考")
        self.assertEqual(got["pending"]["buy"][0]["name"], "测试待卖")
        self.assertEqual(got["dates"], ["2026-12-27", "2026-12-28"])
        # 未归档的当日：回退读 scan_latest + pending
        fb = U.load_history(self.root, "2026-12-28")
        self.assertTrue(fb["available"])
        self.assertEqual(fb["source"], "scan_latest_fallback")
        self.assertEqual(fb["pending"]["buy"][0]["code"], "600002")
        # 默认日期取最新可用
        latest = U.load_history(self.root)
        self.assertEqual(latest["date"], "2026-12-28")
        # 无记录日期
        miss = U.load_history(self.root, "2026-12-20")
        self.assertFalse(miss["available"])

    def test_actual_fill_gross_cost_when_fee_na(self):
        """2026-12-30 601665 实况：actual_total_cost=NA、计划 total_cost 按限价算高 2%。
        持仓成本必须回退实际成交金额，浮盈与掘金一致（示例：+690 而非 -1271）。"""
        sd = self.root / U.STATE_REL
        (sd / "live_status.json").write_text(json.dumps({
            "ts": "2026-12-30 15:01:00", "total_capital": 500669.51,
            "cash": {"available": 402413.51},
            "positions": {"600001": {"qty": 1000, "available": 1000}},
        }), encoding="utf-8")
        (sd / "slot_ledger.json").write_text(json.dumps({"entries": [{
            "date": "2026-12-28", "code": "600001", "slot": 1, "qty": 1000,
            "price": 12.24, "amount": 12240.0, "fee": 1.17, "total_cost": 12241.17,
            "actual_fill_qty": 1000, "actual_fill_price": 12.0,
            "actual_gross_amount": 12000.0, "actual_amount": 12000.0,
            "actual_fee": "NA", "actual_total_cost": "NA", "fill_status": "filled",
        }]}, ensure_ascii=False), encoding="utf-8")
        v = U.build_view(self.root, now=self.now)
        p = v["positions"][0]
        self.assertEqual(p["entry_price"], 12.0)
        self.assertEqual(p["total_cost"], 12000.0)
        self.assertEqual(p["market_value"], 12500.0)   # 收盘 12.5 * 1000
        self.assertEqual(p["unreal_pnl"], 500.0)
        self.assertAlmostEqual(p["unreal_pct"], 4.17, places=2)


if __name__ == "__main__":
    unittest.main()
