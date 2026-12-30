# -*- coding: utf-8 -*-
"""主升浪策略 UI 数据组装（core.main_wave_ui）与核心纯函数单测（离线临时目录）。"""
import json
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import main_wave_ui as U  # noqa: E402
from strategies import main_wave as MW  # noqa: E402


class TestMainWaveView(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = self.root = Path(self._tmp.name)
        sd = root / U.STATE_REL
        fdir = sd / "followup"
        fdir.mkdir(parents=True, exist_ok=True)
        wl = {"600001": {"name": "测试持仓", "category1": "半导体"},
              "600002": {"name": "测试后续", "category1": "医药"}}
        fp = root / U.WL_REL
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps(wl, ensure_ascii=False), encoding="utf-8")
        kd = root / U.DAILY_REL
        kd.mkdir(parents=True, exist_ok=True)
        (kd / "600001.json").write_text(json.dumps({"rows": [
            {"date": "2026-12-24", "close": 10.0}, {"date": "2026-12-25", "close": 11.0},
        ]}), encoding="utf-8")
        now = "2026-12-28 10:05:00"
        (sd / "heartbeat.json").write_text(json.dumps({
            "ts": now, "phase": "盘中持有/等待收盘确认", "version": MW.VERSION,
            "strategy_id": "f07270e0-0286-11f2-8941-98fa9b8df5e7", "running": True,
        }), encoding="utf-8")
        (sd / "live_status.json").write_text(json.dumps({
            "ts": now, "phase": "盘中持有/等待收盘确认", "total_capital": 500000.0,
            "cash": {"available": 400000.0}, "positions": {"600001": {"qty": 1000, "available": 0}},
        }), encoding="utf-8")
        (sd / "slot_ledger.json").write_text(json.dumps({"entries": [
            {"date": "2026-12-25", "code": "600001", "slot": 1, "qty": 1000, "price": 10.0,
             "total_cost": 10001.0, "pct_of_total": 2.0},
        ]}), encoding="utf-8")
        (sd / "pending.json").write_text(json.dumps({
            "generated_on": "2026-12-25", "consumed_on": None,
            "buy": [{"code": "600002", "name": "测试后续", "dd_from_peak_pct": -12.0,
                     "pre_spread_min5_pct": 4.5}],
            "sell": ["600003"], "sell_reasons": {"600003": "break_ma10"},
        }, ensure_ascii=False), encoding="utf-8")
        (sd / "scan_latest.json").write_text(json.dumps({
            "as_of": "2026-12-25", "generated_at": "2026-12-25 15:36:00",
            "comp": 22.2, "comp_ok": False, "gate": "comp<45 暂停新开仓（仅观察）",
            "signals": [], "diagnostics": {"universe_n": 5000, "trigger_n_today": 2,
                                           "pool_n": 601, "root_n": 20, "quality_n": 3, "signal_n": 0},
        }, ensure_ascii=False), encoding="utf-8")
        (sd / "events.jsonl").write_text(
            json.dumps({"ts": "2026-12-25 15:36:00", "event": "scan_ok", "signals": []}) + "\n",
            encoding="utf-8")
        for d in ("2026-12-24", "2026-12-25"):
            (fdir / f"{d}.json").write_text(json.dumps({
                "schema": "main-wave-followup.v1", "date": d, "comp": 22.2, "comp_ok": False,
                "gate": "comp<45 暂停新开仓（仅观察）", "universe_n": 5000, "trigger_n_today": 2,
                "pool_stocks": 2, "signal_n": 0,
                "stocks": [{"code": "600002", "name": "测试后续", "board": "医药",
                            "trigger_date": "2026-10-20", "days_since_trig": 40, "status": "回踩中",
                            "buy_signal": False, "root_signal": False, "close": 10.0}],
            }, ensure_ascii=False), encoding="utf-8")
        (fdir / "latest.json").write_text((fdir / "2026-12-25.json").read_text(encoding="utf-8"), encoding="utf-8")
        (fdir / "index.json").write_text(json.dumps({"dates": ["2026-12-24", "2026-12-25"]}), encoding="utf-8")
        self.now = datetime(2026, 12, 28, 10, 6, 0)

    def test_view_complete(self):
        d = U.build_view(self.root, now=self.now)
        self.assertTrue(d["available"])
        self.assertTrue(d["heartbeat"]["running"])
        self.assertEqual(d["heartbeat"]["age_sec"], 60)
        self.assertEqual(d["account"]["slots_used"], 1)
        self.assertEqual(d["account"]["slots_max"], 5)
        self.assertAlmostEqual(d["account"]["exposure_pct"], 2.2)  # 11000 / 500000
        self.assertEqual(d["positions"][0]["name"], "测试持仓")
        self.assertEqual(d["pending"]["buy_n"], 1)
        self.assertEqual(d["pending"]["sell"], ["600003"])
        self.assertEqual(d["scan"]["comp"], 22.2)
        self.assertFalse(d["scan"]["comp_ok"])
        self.assertEqual(d["followup_dates"], ["2026-12-24", "2026-12-25"])
        self.assertEqual(d["followup_latest"]["date"], "2026-12-25")

    def test_followup_by_date(self):
        d = U.load_followup(self.root, "2026-12-24")
        self.assertTrue(d["available"])
        self.assertEqual(d["date"], "2026-12-24")
        self.assertEqual(d["next_date"], "2026-12-25")
        self.assertEqual(d["stocks"][0]["code"], "600002")
        none = U.load_followup(self.root, "2026-01-01")
        self.assertFalse(none["available"])

    def test_actual_fill_gross_cost_when_fee_na(self):
        """同板块轮动：手续费未知时持仓成本取 actual_gross_amount，不取计划限价 total_cost。"""
        sd = self.root / U.STATE_REL
        (sd / "live_status.json").write_text(json.dumps({
            "ts": "2026-12-30 15:01:00", "total_capital": 500000.0,
            "cash": {"available": 400000.0},
            "positions": {"600001": {"qty": 1000, "available": 1000}},
        }), encoding="utf-8")
        (sd / "slot_ledger.json").write_text(json.dumps({"entries": [{
            "date": "2026-12-30", "code": "600001", "slot": 1, "qty": 1000,
            "price": 12.24, "amount": 12240.0, "total_cost": 12241.17,
            "actual_fill_qty": 1000, "actual_fill_price": 12.0,
            "actual_gross_amount": 12000.0, "actual_total_cost": "NA",
            "fill_status": "filled",
        }]}, ensure_ascii=False), encoding="utf-8")
        v = U.build_view(self.root, now=self.now)
        # setUp 日线 600001 最后收盘=11.0 → mv=11000；成本必须用 12000 而非计划 12241
        p = v["positions"][0]
        self.assertEqual(p["total_cost"], 12000.0)
        self.assertEqual(p["market_value"], 11000.0)
        self.assertEqual(p["unreal_pnl"], -1000.0)

    def test_core_helpers(self):
        self.assertTrue(MW.should_exit_ma10([10.0] * 10 + [9.0]))
        self.assertFalse(MW.should_exit_ma10([10.0] * 11))
        with mock.patch.object(MW, "COMP_GATE_ENABLED", True):
            p1 = MW.make_followup_payload("2026-12-25", [], comp=22.2)
            self.assertFalse(p1["comp_ok"])
            p2 = MW.make_followup_payload("2026-12-25", [], comp=50.0)
            self.assertTrue(p2["comp_ok"])
        # 2026-12-29 前向验证：情绪打分卡点临时去掉 → comp<45 也放行
        self.assertFalse(MW.COMP_GATE_ENABLED)
        p3 = MW.make_followup_payload("2026-12-25", [], comp=22.2)
        self.assertTrue(p3["comp_ok"])
        self.assertFalse(p3["comp_gate_enabled"])
        self.assertIn("临时关闭", p3["gate"])
        p4 = MW.make_followup_payload("2026-12-25", [], comp=None)
        self.assertTrue(p4["comp_ok"], "闸门关闭时 comp 缺失也不拦开仓")

    def test_diagnose_buy_point_comp_blocked_and_not_ready_reasons(self):
        ready = {"code": "600010", "name": "测试", "root_signal": True, "quality_ok": True,
                 "buy_signal": True, "close": 10.0, "ma5": 9.5, "ma10": 9.0, "ma60": 8.0,
                 "buy_v520": 0.8, "pre_spread_min5_pct": 4.0, "dd_from_peak_pct": -12.0,
                 "act_ratio": 3.5, "vol_min_v520": 0.5}
        r = MW.diagnose_buy_point(ready, comp_ok=False)
        self.assertTrue(r["buy_qualified"])
        self.assertEqual(r["buy_status"], "comp_blocked")
        self.assertIn("仅综合情绪", r["buy_note"])
        self.assertEqual(r["buy_fail_reasons"], [])
        r_ok = MW.diagnose_buy_point(ready, comp_ok=True)
        self.assertEqual(r_ok["buy_status"], "ready")
        notready = {"root_signal": False, "quality_ok": False, "buy_signal": False,
                    "close": 10.0, "ma5": 10.5, "ma10": 11.0, "ma60": 8.0, "buy_v520": 1.5,
                    "pre_spread_min5_pct": 8.0, "dd_from_peak_pct": -3.0}
        r3 = MW.diagnose_buy_point(notready, comp_ok=False)
        self.assertFalse(r3["buy_qualified"])
        self.assertEqual(r3["buy_status"], "not_ready")
        txt = "；".join(r3["buy_fail_reasons"])
        for key in ("未站上5日线", "未站上10日线", "未缩量", "MA粘合", "回踩不充分"):
            self.assertIn(key, txt)
        # 量能过滤（V0.12）：root/qual 都过但持续放量不足/未缩量 → 未满足买点，列出量能原因
        vol_bad = dict(ready, buy_signal=False, act_ratio=1.9, vol_min_v520=0.85,
                       root_signal=True, quality_ok=True)
        rv = MW.diagnose_buy_point(vol_bad, comp_ok=False)
        self.assertFalse(rv["buy_qualified"])
        vt = "；".join(rv["buy_fail_reasons"])
        self.assertIn("持续放量不足", vt)
        self.assertIn("缩量不充分", vt)
        # make_followup_payload 落盘时自动带买点判定与计数（闸门开启口径）
        with mock.patch.object(MW, "COMP_GATE_ENABLED", True):
            p = MW.make_followup_payload("2026-12-25", [ready], comp=22.2)
            self.assertEqual(p["signal_n"], 1)
            self.assertEqual(p["comp_blocked_n"], 1)
            self.assertEqual(p["buy_ready_n"], 0)
            self.assertEqual(p["stocks"][0]["buy_status"], "comp_blocked")
            self.assertTrue(p["comp_gate_enabled"])
        # 当前生产口径（闸门临时关闭）：comp<45 也直接 ready 可买
        p_off = MW.make_followup_payload("2026-12-25", [ready], comp=22.2)
        self.assertFalse(p_off["comp_gate_enabled"])
        self.assertTrue(p_off["comp_ok"])
        self.assertEqual(p_off["buy_ready_n"], 1)
        self.assertEqual(p_off["comp_blocked_n"], 0)
        self.assertEqual(p_off["stocks"][0]["buy_status"], "ready")
        self.assertIn("临时关闭", p_off["stocks"][0]["buy_note"])
        # load_followup 对旧归档记录即时补判定
        d = U.load_followup(self.root, "2026-12-24")
        row = d["stocks"][0]
        self.assertIn("buy_status", row)
        self.assertIn("buy_fail_reasons", row)

    def test_rules_panel_button_toggle(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="mwRulesBtn"', html)
        self.assertIn('onclick="toggleMainWaveRules()"', html)
        self.assertIn('id="mwRulesPanel"', html)
        self.assertIn('<ol', html)
        self.assertIn("function toggleMainWaveRules()", js)
        self.assertIn('getElementById("mwRulesPanel")', js)
        # 2026-12-29 owner：候选池不再按日期下拉分类；单一实时池，每日新触发加入 / 到期删除
        self.assertNotIn('id="mwFollowupDate"', html)
        self.assertIn("function refreshMainWavePool()", js)
        self.assertIn("候选池改为单一实时池", js)
        self.assertIn("触发当日直接入池", html)

    def test_followup_sort_by_latest_quality_distance_to_buy(self):
        """2026-12-29 owner：池内其它股票按最新质量『越接近买点越靠前』排序。"""
        fdir = self.root / U.STATE_REL / "followup"
        date = "2026-12-27"
        base = {"board": "医药", "trigger_date": "2026-12-20", "status": "站上MA5",
                "root_signal": False, "quality_ok": False, "buy_signal": False,
                "ma5": 9.5, "ma10": 9.0, "ma60": 8.0, "ma5_rising": True,
                "pre_spread_min5_pct": 5.0, "dd_from_peak_pct": -12.0,
                "act_ratio": 3.5, "vol_min_v520": 0.5, "buy_v520": 0.8}
        # 接近买点：只差 close>MA5（8/9 满足，缺口小）
        near = dict(base, code="600301", name="接近", close=9.4, days_since_trig=5)
        # 较远：close 低于 MA5 且 v520 未缩量、回撤不充分（满足更少）
        far = dict(base, code="600302", name="较远", close=9.0, days_since_trig=1,
                   buy_v520=1.7, dd_from_peak_pct=-2.0)
        # 更远：根均线全破
        far2 = dict(base, code="600303", name="最远", close=7.0, days_since_trig=0,
                    buy_v520=2.0, pre_spread_min5_pct=9.0, dd_from_peak_pct=5.0,
                    act_ratio=1.5, vol_min_v520=0.9)
        (fdir / f"{date}.json").write_text(json.dumps({
            "schema": "main-wave-followup.v1", "date": date, "comp": 50.0, "comp_ok": True,
            "gate": "comp>=45 允许新开仓", "universe_n": 5000, "trigger_n_today": 1,
            "pool_stocks": 3, "signal_n": 0, "stocks": [far2, far, near],
        }, ensure_ascii=False), encoding="utf-8")
        d = U.load_followup(self.root, date)
        self.assertEqual([s["code"] for s in d["stocks"]], ["600301", "600302", "600303"])
        met = {s["code"]: s["buy_met"] for s in d["stocks"]}
        self.assertGreater(met["600301"], met["600302"])
        self.assertGreater(met["600302"], met["600303"])
        self.assertTrue(all(s.get("buy_total", 0) > 0 for s in d["stocks"]))

    def test_followup_gate_disabled_marks_ready(self):
        """2026-12-29：闸门关闭时 comp<45 的买点也标 ready（可买），不再绿色行/仅情绪未过。"""
        fdir = self.root / U.STATE_REL / "followup"
        date = "2026-12-28"
        stock = {"code": "002819", "name": "东方中科", "board": "半导体",
                 "trigger_date": "2026-09-24", "days_since_trig": 62, "status": "买点触发",
                 "close": 10.0, "ma5": 9.5, "ma10": 9.0, "ma60": 8.0, "ma5_rising": True,
                 "buy_v520": 0.8, "pre_spread_min5_pct": 4.0, "dd_from_peak_pct": -12.0,
                 "act_ratio": 3.5, "vol_min_v520": 0.5, "root_signal": True,
                 "quality_ok": True, "buy_signal": True}
        (fdir / f"{date}.json").write_text(json.dumps({
            "schema": "main-wave-followup.v1", "date": date, "comp": 22.2,
            "comp_ok": True, "comp_gate_enabled": False,
            "gate": "情绪闸门已临时关闭（前向验证：comp<45 也可开仓）",
            "universe_n": 5000, "trigger_n_today": 0, "pool_stocks": 1, "signal_n": 1,
            "stocks": [stock],
        }, ensure_ascii=False), encoding="utf-8")
        d = U.load_followup(self.root, date)
        self.assertFalse(d["comp_gate_enabled"])
        self.assertEqual(d["stocks"][0]["buy_status"], "ready")
        self.assertEqual(d["buy_ready_n"], 1)
        self.assertEqual(d["comp_blocked_n"], 0)
        self.assertIn("临时关闭", d["gate"])

    def test_build_followup_detects_pool(self):
        # 合成 130 日：t=122 放量 3 日大涨入池；t=125 仍在 90 日池内
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-06-01", periods=130)]
        closes = [10.0] * 123
        for i, r in zip(range(120, 123), (0.10, 0.10, 0.10)):
            closes[i] = closes[i - 1] * (1 + r)
        closes += [closes[-1] * 0.99] * 7
        vols = [1000.0] * 120 + [5000.0] * 3 + [800.0] * 7
        rows = []
        for i, d in enumerate(dates):
            c = closes[i]
            rows.append({"date": d, "open": c, "high": c * 1.01, "low": c * 0.99,
                         "close": c, "volume": vols[i], "amount": 50_000_000.0})
        ddir = self.root / "dk"
        ddir.mkdir(parents=True, exist_ok=True)
        (ddir / "600002.json").write_text(json.dumps({"rows": rows}), encoding="utf-8")
        # 目标日取 t=125（T0=122 后第3日）
        td = dates[125]
        res = MW.build_followup(td, [td], daily_dir=ddir, watchlist_path=self.root / U.WL_REL)
        st = res["stocks_by_date"][td]
        self.assertEqual(len(st), 1)
        self.assertEqual(st[0]["code"], "600002")
        self.assertEqual(st[0]["trigger_date"], dates[121])
        # 2026-12-29 owner：触发当日直接入池（不再等 T+3）
        self.assertEqual(MW.POOL_START_LAG, 0)
        t0 = st[0]["trigger_date"]
        res0 = MW.build_followup(t0, [t0], daily_dir=ddir, watchlist_path=self.root / U.WL_REL)
        st0 = res0["stocks_by_date"][t0]
        self.assertEqual(len(st0), 1)
        self.assertEqual(st0[0]["days_since_trig"], 0)

    def test_followup_sort_buy_point_first_and_show_beyond_slots(self):
        fdir = self.root / U.STATE_REL / "followup"
        date = "2026-12-26"
        stocks = []
        # 7 只满足买点（超过 5 槽仍全部显示）+ 2 只未满足
        for i in range(7):
            stocks.append({"code": f"6001{i:02d}", "name": f"买点{i}", "board": "医药",
                           "trigger_date": "2026-12-20", "days_since_trig": 10,
                           "close": 10.0, "ma5": 9.5, "ma10": 9.0, "ma60": 8.0,
                           "buy_v520": 0.8, "pre_spread_min5_pct": 4.0,
                           "dd_from_peak_pct": -12.0, "root_signal": True,
                           "act_ratio": 3.5, "vol_min_v520": 0.5,
                           "quality_ok": True, "buy_signal": True, "status": "买点触发"})
        stocks.append({"code": "600201", "name": "未满足", "board": "医药",
                       "trigger_date": "2026-12-24", "days_since_trig": 1,
                       "close": 10.0, "ma5": 10.5, "ma10": 11.0, "ma60": 8.0,
                       "buy_v520": 1.5, "pre_spread_min5_pct": 8.0,
                       "dd_from_peak_pct": -3.0, "root_signal": False,
                       "quality_ok": False, "buy_signal": False, "status": "站上MA5"})
        (fdir / f"{date}.json").write_text(json.dumps({
            "schema": "main-wave-followup.v1", "date": date, "comp": 50.0, "comp_ok": True,
            "gate": "comp>=45 允许新开仓", "universe_n": 5000, "trigger_n_today": 1,
            "pool_stocks": len(stocks), "signal_n": 7, "stocks": stocks,
        }, ensure_ascii=False), encoding="utf-8")
        d = U.load_followup(self.root, date)
        self.assertTrue(d["available"])
        self.assertEqual(len(d["stocks"]), 8)
        # 7 只满足买点的排最前（不截断），未满足排后
        self.assertEqual([s["code"] for s in d["stocks"][:7]],
                         [f"6001{i:02d}" for i in range(7)])
        self.assertEqual(d["stocks"][7]["code"], "600201")
        self.assertEqual(d["buy_ready_n"], 7)
        self.assertTrue(all(s["buy_status"] == "ready" for s in d["stocks"][:7]))
        self.assertEqual(d["stocks"][7]["buy_status"], "not_ready")
        self.assertTrue(d["stocks"][7]["buy_fail_reasons"])


class TestMainWaveAlert(unittest.TestCase):
    def setUp(self):
        from core import main_wave_alert as MA
        self.MA = MA
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.stock = {"code": "002819", "name": "东方中科", "board": "半导体",
                      "trigger_date": "2026-09-24", "days_since_trig": 62,
                      "close": 10.5, "ret1_pct": 10.0, "dd_from_peak_pct": -18.3,
                      "pre_spread_min5_pct": 4.09, "buy_v520": 0.62,
                      "act_ratio": 3.81, "vol_min_v520": 0.44,
                      "buy_met": 9, "buy_total": 9, "buy_signal": True}

    def test_card_contains_keyword_and_comp_gate_status(self):
        c = self.MA.build_buy_card([self.stock], date="2026-12-29", comp=26.5,
                                   comp_ok=False, gate="comp<45 暂停新开仓（仅观察）")
        txt = json.dumps(c, ensure_ascii=False)
        self.assertIn("掘金模拟盘", txt)
        self.assertIn("002819", txt)
        self.assertIn("东方中科", txt)
        self.assertIn("仅情绪闸门未过", txt)
        self.assertIn("act_ratio 3.81", txt)
        c2 = self.MA.build_buy_card([self.stock], date="2026-12-29", comp=55.0,
                                    comp_ok=True, gate="comp>=45 允许新开仓",
                                    pending_codes=["002819"])
        self.assertIn("可买", json.dumps(c2, ensure_ascii=False))
        # 2026-12-29 前向验证：闸门关闭 → comp<45 也标可买，并注明闸门临时关闭
        c3 = self.MA.build_buy_card([self.stock], date="2026-12-29", comp=26.5,
                                    comp_ok=True, gate="情绪闸门已临时关闭（前向验证：comp<45 也可开仓）",
                                    pending_codes=["002819"], gate_enabled=False)
        txt3 = json.dumps(c3, ensure_ascii=False)
        self.assertIn("情绪闸门已临时关闭", txt3)
        self.assertIn("可买", txt3)
        self.assertNotIn("仅情绪闸门未过", txt3)

    def test_push_dedup_and_retry_on_failure(self):
        MA = self.MA
        calls = []

        def fake_send(payload, **kw):
            calls.append((payload, kw))
            return (True, "")

        with mock.patch.object(MA, "send_feishu_payload_ex", side_effect=fake_send):
            r1 = MA.push_buy_signals([self.stock], date="2026-12-29", comp=26.5,
                                     comp_ok=False, root=self.root)
            self.assertTrue(r1["sent"])
            self.assertEqual(r1["new_codes"], ["002819"])
            self.assertEqual(len(calls), 1)
            self.assertIn("main-wave-buy-2026-12-29-002819", calls[0][1].get("message_id", ""))
            # 同日同代码再次扫描：不重复推
            r2 = MA.push_buy_signals([self.stock], date="2026-12-29", comp=26.5,
                                     comp_ok=False, root=self.root)
            self.assertFalse(r2["sent"])
            self.assertEqual(r2["reason"], "already_pushed")
            self.assertEqual(len(calls), 1)
            # 新交易日：重新推送
            r3 = MA.push_buy_signals([self.stock], date="2026-12-30", comp=26.5,
                                     comp_ok=False, root=self.root)
            self.assertTrue(r3["sent"])
            self.assertEqual(len(calls), 2)
        # dry_run 不发网络
        r4 = MA.push_buy_signals([self.stock], date="2026-12-31", comp=26.5,
                                 comp_ok=False, root=self.root, dry_run=True)
        self.assertEqual(r4["reason"], "dry_run")
        # 发送失败不写去重，可重试
        with mock.patch.object(MA, "send_feishu_payload_ex", return_value=(False, "timeout")):
            r5 = MA.push_buy_signals([self.stock], date="2027-01-04", comp=26.5,
                                     comp_ok=False, root=self.root)
            self.assertFalse(r5["sent"])
        with mock.patch.object(MA, "send_feishu_payload_ex", return_value=(True, "")):
            r6 = MA.push_buy_signals([self.stock], date="2027-01-04", comp=26.5,
                                     comp_ok=False, root=self.root)
            self.assertTrue(r6["sent"])


class TestMainWaveFormingNotReady(unittest.TestCase):
    """F5：主升浪 forming 日行排除并向上传递 not_ready/forming。"""

    def _make_daily(self, root, forming_day):
        root.mkdir(parents=True, exist_ok=True)
        daily = root / "daily"; daily.mkdir()
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-06-01", periods=130)]
        rows = [{"date": dt, "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
                 "volume": 100000, "amount": 100000000.0} for dt in dates]
        (daily / "600001.json").write_text(json.dumps(
            {"rows": rows, "forming": [forming_day] if forming_day else []},
            ensure_ascii=False), encoding="utf-8")
        wl = root / "wl.json"
        wl.write_text(json.dumps({"600001": {"name": "测试", "category1": "医药"}},
                                 ensure_ascii=False), encoding="utf-8")
        return daily, wl, dates[-1]

    def test_forming_row_excluded_and_build_followup_not_ready(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            day = "2026-11-27"
            # 用 bdate_range 末尾日期做 forming 日
            daily0, wl0, last_day = self._make_daily(root / "a", None)
            daily, wl, last_day = self._make_daily(root / "b", None)
            # 重建：将最后一行标记为 forming
            payload = json.loads((daily / "600001.json").read_text(encoding="utf-8"))
            payload["forming"] = [last_day]
            (daily / "600001.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            self.assertIsNone(MW.load_stock_rows("600001", last_day, daily))
            diag = {}
            fix = MW.build_followup(last_day, [last_day], daily_dir=daily,
                                    watchlist_path=wl, diagnostics=diag)
            self.assertFalse(fix.get("input_ready"))
            self.assertIn("600001", fix.get("forming_codes") or [])
            self.assertTrue(diag.get("not_ready"))
            res = MW.run_scan(last_day, daily_dir=daily, watchlist_path=wl,
                              comp_path=root / "comp.json")
            self.assertFalse(res.get("input_ready"))
            self.assertEqual(res.get("input_status"), "not_ready_forming")
            self.assertEqual(res.get("signals"), [])
            self.assertEqual(res.get("followup", {}).get("stocks"), [])

    def test_forming_cleared_returns_rows(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            daily, wl, last_day = self._make_daily(root, None)
            data = MW.load_stock_rows("600001", last_day, daily)
            self.assertIsNotNone(data)
            self.assertEqual(data["dates"][-1], last_day)
            diag = {}
            fix = MW.build_followup(last_day, [last_day], daily_dir=daily,
                                    watchlist_path=wl, diagnostics=diag)
            self.assertTrue(fix.get("input_ready"))
            self.assertFalse(diag.get("not_ready"))


if __name__ == "__main__":
    unittest.main()
