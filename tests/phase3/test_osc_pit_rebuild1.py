# -*- coding: utf-8 -*-
"""OSC-PIT-REBUILD-1 核心约束测试（P0：PIT/状态/费用/统计/Manifest/确定性/隔离）。"""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_pit_rebuild1 as R  # noqa: E402

CFG_SYN = {"start_date": "2026-07-20", "end_date": "2026-07-31", "bootstrap_iters": 200}


def run_syn(bundle=None, out_dir=None, cfg=None):
    b = bundle if bundle is not None else R.synthetic_bundle()
    c = {**R.DEFAULT_CONFIG, **CFG_SYN, **(cfg or {})}
    return R.run_rebuild(b, c, out_dir=out_dir, run_id=Path(out_dir).name)


def _make_exit_bundle(temp=50.0, dev20_entry=-0.03, day1_close=9.40, code="600010"):
    """最小退出夹具：日历 6 天；D=2026-07-20 入场 10.0；D+1 收盘 day1_close。"""
    cal = R._weekdays("2026-05-01", "2026-07-31")
    d0 = "2026-07-20"
    i0 = cal.index(d0)
    daily = {code: []}
    for d in cal:
        if d < d0:
            if d == cal[i0 - 1]:
                daily[code].append((d, 10.10, 10.15, 10.05, 10.10, 100000.0))
            else:
                daily[code].append((d, 10.5, 10.6, 10.4, 10.5, 100000.0))
        elif d == d0:
            daily[code].append((d, 10.0, 10.1, 9.95, 10.0, 100000.0))
        elif d == cal[i0 + 1]:
            daily[code].append((d, 9.50, 9.52, day1_close - 0.02, day1_close, 100000.0))
        else:
            daily[code].append((d, day1_close, day1_close, day1_close, day1_close, 100000.0))
    mins30 = {code: {}}
    for d in cal[i0:]:
        if d == d0:
            mins30[code][d] = [("09:30", 9.97, 9.98, 9.96, 9.97, 100.0),
                               ("10:00", 9.98, 10.05, 9.96, 10.0, 5000.0),
                               ("15:00", 10.0, 10.0, 10.0, 10.0, 1000.0)]
        elif d == cal[i0 + 1]:
            mins30[code][d] = [("09:30", 9.50, 9.51, 9.49, 9.50, 100.0),
                               ("10:00", 9.50, 9.52, 9.45, 9.46, 5000.0),
                               ("15:00", day1_close, day1_close, day1_close, day1_close, 1000.0)]
        else:
            c = day1_close
            mins30[code][d] = [("09:30", c, c, c, c, 100.0),
                               ("10:00", c, c, c, c, 1000.0),
                               ("15:00", c, c, c, c, 1000.0)]
    return {
        "root": ".",
        "calendar": cal,
        "daily": daily,
        "boards": {code: "测试板"},
        "meta": {code: {"name": "测试"}},
        "mins30": mins30,
        "mins5": {},
        "snapshots": {},
        "snapshot_meta": {},
        "sent_ma": {d: temp for d in cal},
        "positions": {"open": {}, "closed": {}},
        "equity_daily_latest": {},
        "equity_daily_first": {},
        "attribution_summary": {},
        "input_records": [],
        "code_files": [],
        "git_identity": {"commit": "synthetic", "dirty": False, "status_porcelain": []},
        "protected_files": [],
        "synthetic": True,
    }


def _view(bundle, cfg=None):
    c = {**R.DEFAULT_CONFIG, **(cfg or {})}
    b = dict(bundle)
    b["_daily_prep"] = R.prepare_daily(b.get("daily") or {})
    return R.MarketView(b, c)


class TestPitNoLookahead(unittest.TestCase):
    def test_future_d_close_and_after1000_do_not_change_selection(self):
        b = R.synthetic_bundle()
        cfg = {**R.DEFAULT_CONFIG, **CFG_SYN}
        b["_daily_prep"] = R.prepare_daily(b["daily"])
        v = R.MarketView(b, cfg)
        sel1 = R.select_dates(b, cfg, v)
        d0 = "2026-07-20"
        b2 = copy.deepcopy(b)
        # 改 D 日收盘（daily row date == D）与 10:00 后走势 / 未来所有日线
        new_daily = {}
        for code, rows in b2["daily"].items():
            rr = []
            for r in rows:
                if r[0] == d0:
                    rr.append((r[0], r[1] * 0.5, r[2] * 0.5, r[3] * 0.5, r[4] * 0.5, r[5]))
                elif r[0] > d0:
                    rr.append((r[0], r[1] * 3.0, r[2] * 3.0, r[3] * 3.0, r[4] * 3.0, r[5]))
                else:
                    rr.append(r)
            new_daily[code] = rr
        b2["daily"] = new_daily
        for code in b2["mins30"]:
            for day, bars in b2["mins30"][code].items():
                if day == d0:
                    b2["mins30"][code][day] = [
                        b if b[0] in ("09:30", "10:00") else
                        (b[0], b[1] * 0.2, b[2] * 0.2, b[3] * 0.2, b[4] * 0.2, b[5])
                        for b in bars]
        b2["_daily_prep"] = R.prepare_daily(b2["daily"])
        v2 = R.MarketView(b2, cfg)
        sel2 = R.select_dates(b2, cfg, v2)
        self.assertEqual(sel1["picks_by_date"][d0]["digest"],
                         sel2["picks_by_date"][d0]["digest"])
        self.assertEqual([p["code"] for p in sel1["picks_by_date"][d0]["picks"]],
                         [p["code"] for p in sel2["picks_by_date"][d0]["picks"]])
        logs1 = [r for r in sel1["logs"] if r["date"] == d0]
        logs2 = [r for r in sel2["logs"] if r["date"] == d0]
        key = lambda r: (r["code"], r["status"], r["reason"], r["selection_rank"])
        self.assertEqual([key(r) for r in logs1], [key(r) for r in logs2])

    def test_future_closure_does_not_change_top4(self):
        b = R.synthetic_bundle()
        cfg = {**R.DEFAULT_CONFIG, **CFG_SYN}
        b["_daily_prep"] = R.prepare_daily(b["daily"])
        v = R.MarketView(b, cfg)
        sel1 = R.select_dates(b, cfg, v)
        tr1 = R.build_trades(b, cfg, v, sel1)
        # 把 open_censored 的 600003 和 missing_data 的 600004 的未来路径补全
        b2 = copy.deepcopy(b)
        d0 = "2026-07-20"
        d1 = "2026-07-21"
        # 给 600003 补 D+2 日线/分钟并让 600004 D+1 有 10:00 棒且之后持续
        cal = b2["calendar"]
        i0 = cal.index(d0)
        for code in ("600003", "600004"):
            entry = 10.45 if code == "600003" else 10.66
            for k in range(2, 6):
                day = cal[i0 + k]
                if not any(r[0] == day for r in b2["daily"][code]):
                    b2["daily"][code].append((day, entry, entry, entry, entry, 100000.0))
                b2["mins30"].setdefault(code, {})[day] = [
                    ("09:30", entry, entry, entry, entry, 100.0),
                    ("10:00", entry, entry * 0.997, entry * 0.995, entry * 0.996, 2000.0),
                    ("15:00", entry, entry, entry, entry, 1000.0)]
            if code == "600004":
                b2["mins30"][code][d1] = [
                    ("09:30", entry, entry, entry, entry, 100.0),
                    ("10:00", entry, entry * 0.997, entry * 0.995, entry * 0.996, 2000.0),
                    ("15:00", entry, entry, entry, entry, 1000.0)]
        b2["_daily_prep"] = R.prepare_daily(b2["daily"])
        v2 = R.MarketView(b2, cfg)
        sel2 = R.select_dates(b2, cfg, v2)
        tr2 = R.build_trades(b2, cfg, v2, sel2)
        self.assertEqual(sel1["picks_by_date"][d0]["digest"],
                         sel2["picks_by_date"][d0]["digest"])
        self.assertEqual([t["code"] for t in tr1], [t["code"] for t in tr2])
        # 未来路径变化只影响退出状态，不影响入选
        self.assertEqual([t["freeze_digest"] for t in tr1], [t["freeze_digest"] for t in tr2])
        st1 = {t["code"]: t["status"] for t in tr1}
        st2 = {t["code"]: t["status"] for t in tr2}
        self.assertEqual(st1["600003"], R.OPEN_CENSORED)
        self.assertNotEqual(st1, st2)

    def test_shallow_dev20_does_not_trigger_deep_only_stop(self):
        cfg = {**R.DEFAULT_CONFIG, "start_date": "2026-07-20", "end_date": "2026-07-31"}
        # 浅超跌 dev20=-0.03（非零浮点）：mid 温度只深止损不触发
        b_shallow = _make_exit_bundle(temp=50.0)
        trade = {"date": "2026-07-20", "code": "600010", "entry": 10.0,
                 "dev20": -0.03, "temp": 50.0, "board": "测试板"}
        sim = R.simulate_exit(trade, _view(b_shallow, cfg), cfg)
        self.assertNotEqual(sim["exit_reason"], "sl5_deep")
        if sim["status"] == R.RESOLVED:
            self.assertEqual(sim["exit_reason"], "horizon_expired")
            self.assertNotEqual(sim["exit_date"], "2026-07-21")
        # 深超跌 dev20=-0.08：同一价格路径触发 sl5_deep
        b_deep = _make_exit_bundle(temp=50.0)
        trade_deep = dict(trade, dev20=-0.08)
        sim_deep = R.simulate_exit(trade_deep, _view(b_deep, cfg), cfg)
        self.assertEqual(sim_deep["status"], R.RESOLVED)
        self.assertEqual(sim_deep["exit_reason"], "sl5_deep")
        self.assertEqual(sim_deep["exit_date"], "2026-07-21")
        self.assertAlmostEqual(sim_deep["exit_price"], 9.40, places=6)

    def test_data_grade_requires_exact_vwap_and_1min_path(self):
        g = R.grade_execution_data("missing", "30min", "30min_close_proxy")
        self.assertEqual(g["data_grade"], "proxy_replay")
        self.assertFalse(g["production_ready"])
        self.assertTrue(any("missing_amount_vwap" in x for x in g["degrade_reasons"]))
        g2 = R.grade_execution_data("production_snapshot", "30min", "30min_close_proxy")
        self.assertFalse(g2["production_ready"])
        g3 = R.grade_execution_data("production_snapshot", "1min", "1min")
        self.assertTrue(g3["production_ready"])
        self.assertEqual(g3["data_grade"], "production_grade")
        # 真实数据（synthetic 30min 路径）跑出的所有行都是 proxy_replay
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            self.assertTrue(all(not t["production_ready"] for t in res["trades"]))
            self.assertTrue(all(t["data_grade"] == "proxy_replay" for t in res["trades"]))
        # 带生产快照精确 VWAP + 显式 1min 合成路径才 production_grade
        b2 = R.synthetic_bundle()
        b2["synthetic_path_resolution"] = "1min"
        d0 = "2026-07-20"
        b2["snapshots"] = {d0: {
            "600001": {"prev_close": 9.68, "ma20": 11.724, "board": "测试板",
                       "low": 9.69, "close": 10.0, "vwap": 9.9, "open_gap": 0.01,
                       "gap": 0.033, "name": "合成1", "status": "picked", "reason": "ok"},
            "600002": {"prev_close": 10.60, "ma20": 10.93, "board": "测试板",
                       "low": 10.61, "close": 10.93, "vwap": 10.8, "open_gap": 0.01,
                       "gap": 0.031, "name": "合成2", "status": "picked", "reason": "ok"},
            "600003": {"prev_close": 10.20, "ma20": 10.91, "board": "测试板",
                       "low": 10.21, "close": 10.45, "vwap": 10.3, "open_gap": 0.01,
                       "gap": 0.0245, "name": "合成3", "status": "picked", "reason": "ok"},
            "600004": {"prev_close": 10.35, "ma20": 10.9175, "board": "测试板",
                       "low": 10.36, "close": 10.66, "vwap": 10.5, "open_gap": 0.01,
                       "gap": 0.030, "name": "合成4", "status": "picked", "reason": "ok"},
        }}
        b2["snapshot_meta"] = {d0: {
            "picks": ["600001", "600002", "600003", "600004"],
            "picks_full": [
                {"code": "600001", "gap": 0.033, "rank": 1, "name": "合成1", "board": "测试板"},
                {"code": "600002", "gap": 0.031, "rank": 2, "name": "合成2", "board": "测试板"},
                {"code": "600003", "gap": 0.0245, "rank": 3, "name": "合成3", "board": "测试板"},
                {"code": "600004", "gap": 0.030, "rank": 4, "name": "合成4", "board": "测试板"},
            ],
        }}
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b2, td)
            self.assertTrue(res["trades"])
            self.assertTrue(all(t["production_ready"] for t in res["trades"]))
            self.assertTrue(all(t["data_grade"] == "production_grade" for t in res["trades"]))

    def test_corporate_action_mismatch_and_unverified_prev_rejected_with_reason(self):
        b = R.synthetic_bundle()
        cfg = {**R.DEFAULT_CONFIG, **CFG_SYN}
        d0 = "2026-07-20"
        # (a) 复权日线 prev_close 与分钟 raw prev 不一致（模拟除权/复权错位）
        b2 = copy.deepcopy(b)
        # 把 600001 日线 D-1 收盘改为复权后的 9.68*0.5（分钟 prev 仍为 9.68）
        new_rows = []
        for r in b2["daily"]["600001"]:
            if r[0] == "2026-07-17":
                new_rows.append((r[0], 4.84, 4.84, 4.84, 4.84, r[5]))
            else:
                new_rows.append(r)
        b2["daily"]["600001"] = new_rows
        # 维持测试板 D-1 涨停热度（600004 D-1 +10%），确保 600001 进入候选池再被复权校验排除
        hot_rows = []
        for r in b2["daily"]["600004"]:
            if r[0] == "2026-07-17":
                hot_rows.append((r[0], 11.0, 11.0, 11.0, 11.0, r[5]))
            else:
                hot_rows.append(r)
        b2["daily"]["600004"] = hot_rows
        b2["_daily_prep"] = R.prepare_daily(b2["daily"])
        v2 = R.MarketView(b2, cfg)
        sel2 = R.select_dates(b2, cfg, v2)
        row = next(r for r in sel2["logs"] if r["date"] == d0 and r["code"] == "600001")
        self.assertEqual(row["status"], R.REJECTED)
        self.assertEqual(row["reason"], "corporate_action_or_adjustment_mismatch")
        self.assertEqual(row["degrade_reasons"], "bar_missing:corporate_action_or_adjustment_mismatch")
        self.assertNotIn("600001", [p["code"] for p in sel2["picks_by_date"][d0]["picks"]])
        # (b) 缺上一交易日分钟数据 → prev_close 无法核实 → 排除并记录原因
        b3 = copy.deepcopy(b)
        b3["mins30"]["600002"].pop("2026-07-17", None)
        b3["_daily_prep"] = R.prepare_daily(b3["daily"])
        v3 = R.MarketView(b3, cfg)
        sel3 = R.select_dates(b3, cfg, v3)
        row3 = next(r for r in sel3["logs"] if r["date"] == d0 and r["code"] == "600002")
        self.assertEqual(row3["reason"], "prev_close_unverified_no_prev_minute")
        self.assertNotIn("600002", [p["code"] for p in sel3["picks_by_date"][d0]["picks"]])

    def test_stale_prev_close_excluded_with_reason(self):
        b = _make_exit_bundle()
        cfg = {**R.DEFAULT_CONFIG, **CFG_SYN}
        prep = R.prepare_daily(b["daily"])
        cal = b["calendar"]
        # 去掉 D-1 行 → 最新一根为 D-2，stale
        rows = [r for r in prep["600010"]["dates"]]
        sl = R.pit_daily_slice(prep["600010"], "2026-07-20", cal)
        self.assertTrue(sl["ok"])
        # 制造 stale：截到 D-2
        b2 = copy.deepcopy(b)
        b2["daily"]["600010"] = [r for r in b["daily"]["600010"] if r[0] < "2026-07-17"]
        prep2 = R.prepare_daily(b2["daily"])
        sl2 = R.pit_daily_slice(prep2["600010"], "2026-07-20", cal)
        self.assertFalse(sl2["ok"])
        self.assertEqual(sl2["reason"], "stale_prev_close")
        boards = {"600010": "测试板"}
        pool, stats = R.build_pit_pool("2026-07-20", cal, prep2, boards)
        self.assertEqual(pool, {})
        self.assertEqual(stats.get("stale_prev_close"), 1)


class TestStatusesAndFunnel(unittest.TestCase):
    def test_synthetic_full_run_funnel_and_no_zero_fill(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            fut = res["summary"]["funnel"]
            self.assertEqual(fut["selected"], 4)
            self.assertEqual(fut["resolved"], 2)
            self.assertEqual(fut["open_censored"], 1)
            self.assertEqual(fut["missing_data"], 1)
            self.assertEqual(fut["no_fill"], 0)
            trades = res["trades"]
            for t in trades:
                if t["status"] != R.RESOLVED:
                    self.assertIsNone(t["ret_net_pct"])
                    self.assertIsNone(t["gross_ret_pct"])
            self.assertEqual(sum(1 for t in trades if t["status"] == R.RESOLVED), 2)
            self.assertEqual(len(trades), fut["selected"])
            # 未闭合/缺失不得被静默删除
            self.assertTrue(any(t["status"] == R.OPEN_CENSORED for t in trades))
            self.assertTrue(any(t["status"] == R.MISSING_DATA for t in trades))

    def test_halt_missing_bar_no_fill_states(self):
        # (a) no_fill：10:00 封死涨停但通过 evaluate（open 平开、low=high=close=涨停）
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
        # 让 prev_close < ma20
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
        cfg = {**R.DEFAULT_CONFIG, **CFG_SYN, "top_n": 10, "gap_cap": 0.08}
        b["_daily_prep"] = R.prepare_daily(b["daily"])
        v = R.MarketView(b, cfg)
        sel = R.select_dates(b, cfg, v)
        picks = [p["code"] for p in sel["picks_by_date"][d0]["picks"]]
        self.assertIn(code, picks)
        tr = R.build_trades(b, cfg, v, sel)
        t = next(x for x in tr if x["code"] == code)
        self.assertEqual(t["status"], R.NO_FILL)
        self.assertEqual(t["missing_reason"], "entry_no_fill_limit_up")
        self.assertIsNone(t["ret_net_pct"])

    def test_halt_day_is_explicit_and_not_sold(self):
        cfg = {**R.DEFAULT_CONFIG, "start_date": "2026-07-20", "end_date": "2026-07-31"}
        b = _make_exit_bundle(temp=30.0, day1_close=9.40)  # weak: D+1 close triggers -3% stop
        code = "600010"
        # 让 D+1 全天停牌（无日线行也无分钟）；D+2 恢复并仍低于止损
        cal = b["calendar"]
        d0 = "2026-07-20"; i0 = cal.index(d0)
        halt_day = cal[i0 + 1]
        resume_day = cal[i0 + 2]
        b["daily"][code] = [r for r in b["daily"][code] if r[0] != halt_day]
        b["mins30"][code].pop(halt_day, None)
        trade = {"date": d0, "code": code, "entry": 10.0, "dev20": -0.08,
                 "temp": 30.0, "board": "测试板"}
        sim = R.simulate_exit(trade, _view(b, cfg), cfg)
        self.assertEqual(sim["status"], R.RESOLVED)
        self.assertEqual(sim["exit_date"], resume_day)
        self.assertGreaterEqual(sim["halt_days"], 1)
        self.assertEqual(sim["exit_reason"], "sl5_deep")
        self.assertEqual(sim["held_days"], 2)

    def test_missing_10am_bar_marks_missing_data(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            miss = [t for t in res["trades"] if t["status"] == R.MISSING_DATA]
            self.assertEqual(len(miss), 1)
            self.assertEqual(miss[0]["code"], "600004")
            self.assertEqual(miss[0]["missing_reason"], "missing_10am_bar")

    def test_open_censored_kept_and_not_zero(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            oc = [t for t in res["trades"] if t["status"] == R.OPEN_CENSORED]
            self.assertEqual(len(oc), 1)
            self.assertIsNone(oc[0]["ret_net_pct"])


class TestStatsAndFees(unittest.TestCase):
    def test_estimand_ci_match_and_distinct(self):
        cfg = {**R.DEFAULT_CONFIG, "bootstrap_iters": 300, "seed": 7, "block_days": 5}
        rows = [
            {"date": "2026-07-20", "ret_net_pct": 3.0},
            {"date": "2026-07-20", "ret_net_pct": 2.0},
            {"date": "2026-07-20", "ret_net_pct": 1.0},
            {"date": "2026-07-21", "ret_net_pct": -1.0},
            {"date": "2026-07-22", "ret_net_pct": 0.5},
            {"date": "2026-07-22", "ret_net_pct": -0.5},
        ]
        st = R.estimand_block(rows, cfg)
        tw = st["trade_weighted"]
        dw = st["daily_equal_weight"]
        self.assertEqual(tw["estimand"], "mean_net_return_per_resolved_trade")
        self.assertEqual(dw["estimand"], "mean_of_daily_equal_weight_portfolio_returns")
        self.assertEqual(tw["ci_method"], "date_cluster_bootstrap_pooled_trades")
        self.assertEqual(dw["ci_method"], "date_cluster_bootstrap_daily_means")
        self.assertAlmostEqual(tw["mean_pct"], 5.0 / 6.0, places=9)
        # daily equal: (2.0, -1.0, 0.0) → mean 1/3
        self.assertAlmostEqual(dw["mean_pct"], 1.0 / 3.0, places=9)
        # 独立复算 bootstrap（同 seed/iter）与函数返回一致，且两个 CI 不同
        by_date = {"2026-07-20": [3.0, 2.0, 1.0], "2026-07-21": [-1.0],
                   "2026-07-22": [0.5, -0.5]}
        import random
        import statistics

        def boot(mode):
            dates = sorted(by_date)
            n = len(dates)
            rng = random.Random(7)
            out = []
            daily = [statistics.mean(by_date[d]) for d in dates]
            for _ in range(300):
                if mode == "trade":
                    picked = rng.choices(range(n), k=n)
                    out.append(statistics.mean(v for i in picked for v in by_date[dates[i]]))
                else:
                    picked = rng.choices(range(n), k=n)
                    out.append(statistics.mean(daily[i] for i in picked))
            out.sort()
            return [out[int(300 * 0.025)], out[min(299, int(300 * 0.975))]]
        self.assertEqual(tw["ci95"], boot("trade"))
        self.assertEqual(dw["ci95"], boot("daily"))
        self.assertNotEqual(tw["ci95"], dw["ci95"])
        # time block 使用 daily equal 序列
        self.assertEqual(st["time_block_sensitivity"]["ci_method"],
                         "circular_block_bootstrap_daily_means")
        self.assertEqual(st["time_block_sensitivity"]["block_days"], 5)

    def test_cost_units_and_min_commission(self):
        fr = R.fee_rates("stock")
        self.assertAlmostEqual(fr["fee_buy_decimal"], 0.0000954, places=12)
        self.assertAlmostEqual(fr["fee_sell_decimal"], 0.0005954, places=12)
        self.assertAlmostEqual(fr["fee_buy_pct"], 0.00954, places=9)
        self.assertAlmostEqual(fr["fee_sell_pct"], 0.05954, places=9)
        self.assertAlmostEqual(fr["fee_buy_bp"], 0.954, places=6)
        self.assertAlmostEqual(fr["fee_sell_bp"], 5.954, places=6)
        self.assertAlmostEqual(fr["round_trip_bp"], 6.908, places=6)
        self.assertAlmostEqual(fr["round_trip_pct"], 0.06908, places=9)
        # net_return_pct 与生产 cost_model.leg_pnl 一致
        self.assertAlmostEqual(R.net_return_pct(10.0, 10.5),
                               R.cost_model.leg_pnl("long", 10.0, 10.5), places=12)
        # 5 元最低佣金
        self.assertAlmostEqual(R.fee_yuan(10000.0, "BUY"), 5.0 + 0.10, places=9)
        self.assertAlmostEqual(R.fee_yuan(10000.0, "SELL"), 5.0 + 0.10 + 5.0, places=9)
        self.assertAlmostEqual(R.fee_yuan(100000.0, "BUY"), 8.54 + 1.0, places=9)
        self.assertAlmostEqual(R.fee_yuan(100000.0, "SELL"), 8.54 + 1.0 + 50.0, places=9)
        m10k = R.min_commission_round_trip_pct(10000.0)
        self.assertTrue(m10k["min_commission_active"])
        self.assertAlmostEqual(m10k["round_trip_fee_yuan"], 5.1 + 10.1, places=6)
        m100k = R.min_commission_round_trip_pct(100000.0)
        self.assertAlmostEqual(m100k["round_trip_pct"], 0.06908, places=6)
        self.assertAlmostEqual(m100k["round_trip_bp"], 6.908, places=4)

    def test_round_lot_budget_cash_constraints(self):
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
            self.assertLessEqual(r["qty_place"] * r["price"], 100000.0 + 1e-6)
        # 现金不足
        plan2 = R.call_production_buy_plan(
            [{"code": "600001", "price": 100.0, "gap": 0.04}], {},
            cash_budget=5000.0, single_budget=100000.0, min_lot=100, cash_headroom=0.95)
        self.assertEqual(plan2[0]["qty_place"], 0)
        self.assertIn("below_min_lot", plan2[0]["defer_reason"])
        # 整手向下取整
        self.assertEqual(R.floor_lot(9999.0, 10.0, 100), 900)
        self.assertEqual(R.floor_lot(999.99, 10.0, 100), 0)
        # 含最低佣金+滑点收益
        rr = R.net_return_pct_with_fees(10.0, 10.5, 1000, slippage_bp=10.0)
        self.assertEqual(rr["qty"], 1000)
        self.assertAlmostEqual(rr["buy_px"], 10.01, places=6)
        self.assertAlmostEqual(rr["sell_px"], 10.49, places=6)
        self.assertAlmostEqual(rr["buy_fee"], 5.0 + 0.1001, places=6)
        self.assertAlmostEqual(rr["sell_fee"], 5.0 + 0.1049 + 5.245, places=6)
        self.assertAlmostEqual(rr["ret_pct"], rr["pnl_yuan"] / rr["buy_notional"] * 100, places=9)


class TestAdapterCallsProduction(unittest.TestCase):
    def test_adapter_calls_production_functions(self):
        dec, exe, _pre = R.production_modules()
        counts = {"evaluate": 0, "morning": 0, "close": 0, "layered": 0, "buy": 0}
        o_eval, o_morn, o_close, o_lay, o_buy = (
            dec.evaluate, exe.build_morning_sell_plan, exe.build_sell_plan,
            exe.layered_exit_params, exe.build_buy_plan)

        def w_eval(*a, **k):
            counts["evaluate"] += 1
            return o_eval(*a, **k)

        def w_morn(*a, **k):
            counts["morning"] += 1
            return o_morn(*a, **k)

        def w_close(*a, **k):
            counts["close"] += 1
            return o_close(*a, **k)

        def w_lay(*a, **k):
            counts["layered"] += 1
            return o_lay(*a, **k)

        def w_buy(*a, **k):
            counts["buy"] += 1
            return o_buy(*a, **k)

        dec.evaluate, exe.build_morning_sell_plan, exe.build_sell_plan = w_eval, w_morn, w_close
        exe.layered_exit_params, exe.build_buy_plan = w_lay, w_buy
        try:
            with tempfile.TemporaryDirectory() as td:
                run_syn(R.synthetic_bundle(), td)
        finally:
            dec.evaluate, exe.build_morning_sell_plan, exe.build_sell_plan = o_eval, o_morn, o_close
            exe.layered_exit_params, exe.build_buy_plan = o_lay, o_buy
        self.assertGreaterEqual(counts["evaluate"], 1)
        self.assertGreaterEqual(counts["morning"], 1)
        self.assertGreaterEqual(counts["close"], 1)
        self.assertGreaterEqual(counts["layered"], 1)
        self.assertGreaterEqual(counts["buy"], 1)

    def test_layered_exit_params_production_installed(self):
        weak = R.call_production_layered_params(30.0)
        mid = R.call_production_layered_params(50.0)
        hot = R.call_production_layered_params(70.0)
        self.assertEqual(weak, (-0.005, 3, 0.03, True))
        self.assertEqual(mid, (-0.005, 5, 0.05, False))
        self.assertEqual(hot, (-0.005, 5, 0.05, False))


class TestDeterminismManifestRevision(unittest.TestCase):
    def test_double_process_rerun_identical(self):
        code = (
            "import sys, json, tempfile, hashlib, shutil; sys.path.insert(0, r'%s');"
            "from core import osc_pit_rebuild1 as R;"
            "td=tempfile.mkdtemp();"
            "b=R.synthetic_bundle();"
            "res=R.run_rebuild(b, {'start_date':'2026-07-20','end_date':'2026-07-31','bootstrap_iters':200}, td);"
            "h1=hashlib.sha256(open(td+'/trades.csv','rb').read()).hexdigest();"
            "h2=hashlib.sha256(open(td+'/selection_log.csv','rb').read()).hexdigest();"
            "h3=hashlib.sha256(open(td+'/preregistration.json','rb').read()).hexdigest();"
            "print(json.dumps({'digest':res['core_digest'],'trades_sha':h1,'sel_sha':h2,'prereg_sha':h3}));"
            "shutil.rmtree(td, ignore_errors=True)"
        ) % str(ROOT)
        outs = []
        for _ in range(2):
            cp = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                                capture_output=True, text=True, timeout=120)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            outs.append(json.loads(cp.stdout.strip().splitlines()[-1]))
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(len(outs[0]["digest"]), 64)

    def test_manifest_contains_hashes_and_dirty_identity(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            man = json.loads((Path(td) / "run_manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(man["research_only"])
            self.assertFalse(man["production_change_authorized"])
            for key in ("run_id", "version_id", "strategy", "config", "inputs",
                        "code_files", "git", "run_params", "environment",
                        "parent_revision", "output_revision", "created_at",
                        "manifest_digest"):
                self.assertIn(key, man)
            self.assertEqual(man["run_params"]["random_seed"], R.DEFAULT_CONFIG["seed"])
            self.assertIn("bootstrap_methods", man["run_params"])
            # 真实 run 的 code_files 在 runner 内构造；这里验证 file_meta/sha256 可用
            fp = Path(td) / "preregistration.json"
            self.assertEqual(R.sha256_file(fp), hashlib.sha256(fp.read_bytes()).hexdigest())
            self.assertEqual(res["preregistration_sha256"], R.sha256_file(fp))

    def test_revision_conflict_and_new_revision_no_overwrite(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res1 = run_syn(b, td)
            old_trades = (Path(td) / "trades.csv").read_bytes()
            old_digest = res1["core_digest"]
            # 同一日数据变化 → 同一 run_id 必须拒绝覆盖
            b2 = copy.deepcopy(b)
            b2["sent_ma"]["2026-07-17"] = 70.0  # 改温度 → 退出规则/结果变化
            with self.assertRaises(RuntimeError) as cm:
                run_syn(b2, td)
            self.assertIn("REVISION_CONFLICT", str(cm.exception))
            self.assertEqual((Path(td) / "trades.csv").read_bytes(), old_trades)
            # 新 revision（新 run 目录）允许
            td2 = Path(td) / "rev2"
            td2.mkdir()
            res2 = run_syn(b2, td2)
            self.assertNotEqual(res2["core_digest"], old_digest)

    def test_research_run_does_not_write_production_tree(self):
        # 直接拦截所有写模式打开：研究运行只允许写 out_dir（独立于并发 GUI/main 进程的实时写入）。
        import builtins
        from unittest import mock
        b = R.synthetic_bundle()
        written = []
        real_path_open = Path.open
        real_open = builtins.open

        def spy_path_open(self, mode="r", *a, **k):
            m = k.get("mode", mode)
            if any(ch in str(m) for ch in "wax+"):
                written.append(Path(self).resolve())
            return real_path_open(self, mode, *a, **k)

        def spy_open(file, mode="r", *a, **k):
            if any(ch in str(mode) for ch in "wax+"):
                try:
                    written.append(Path(file).resolve())
                except TypeError:
                    pass
            return real_open(file, mode, *a, **k)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            with mock.patch.object(Path, "open", spy_path_open), \
                    mock.patch.object(builtins, "open", spy_open):
                run_syn(b, td)
            self.assertTrue(written, "expected the run to write artifacts")
            outside = [str(p) for p in written if root not in p.parents and p != root]
            self.assertEqual(outside, [], "research run wrote outside out_dir: %s" % outside)

    def test_f4_migrate_frozen_input_inside_workspace_verified(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "osc_pit_runner_fix1",
            str(ROOT / "scripts" / "experiment" / "osc_pit_rebuild1_20261226.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            repo = td / "repo"
            (repo / "t_io" / "validation" / "osc_pit_rebuild1").mkdir(parents=True)
            src = td / "temp_frozen"
            f1 = src / "daily_kline" / "a.json"
            f2 = src / "tushare_mins" / "b.json"
            f1.parent.mkdir(parents=True); f2.parent.mkdir(parents=True)
            f1.write_text('{"rows":[1,2]}', encoding="utf-8")
            f2.write_text('{"rows":[3]}', encoding="utf-8")
            recs = []
            for rel, fp in (("daily_kline/a.json", f1), ("tushare_mins/b.json", f2)):
                recs.append({"rel": rel, "frozen_path": str(fp), "source_path": str(repo / rel),
                             "size": fp.stat().st_size, "sha256": R.sha256_file(fp)})
            old = {"file_count": 2, "files": recs}
            (src / "freeze_manifest.json").write_text(json.dumps(old), encoding="utf-8")
            out_root = repo / "t_io" / "validation" / "osc_pit_rebuild1"
            mod.cmd_migrate_frozen_input(src, out_root=out_root, repo_root=repo)
            digest = hashlib.sha256(json.dumps(
                [[r["rel"], r["size"], r["sha256"]] for r in sorted(
                    recs, key=lambda x: x["rel"])],
                ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
            fid = "fi-" + digest[:16]
            dest = out_root / "frozen_inputs" / fid
            self.assertTrue(dest.exists())
            fm = json.loads((dest / "frozen_input_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(fm["frozen_input_id"], fid)
            self.assertEqual(fm["content_digest"], digest)
            self.assertEqual(fm["source_temp_root"], str(src.resolve()))
            self.assertEqual(fm["workspace_root"], str(dest.resolve()))
            self.assertEqual(fm["file_count"], 2)
            for rec in fm["files"]:
                wp = Path(rec["workspace_path"])
                self.assertTrue(str(wp.resolve()).startswith(str(repo.resolve())))
                self.assertEqual(R.sha256_file(wp), rec["sha256"])
                self.assertEqual(wp.stat().st_size, rec["size"])
                self.assertTrue(rec["temp_path"])
            # 幂等：第二次同内容不覆盖/不报错
            mod.cmd_migrate_frozen_input(src, out_root=out_root, repo_root=repo)
            # 已存在但内容身份不同 → 拒绝覆盖
            fm_bad = dict(fm); fm_bad["content_digest"] = "0" * 64
            (dest / "frozen_input_manifest.json").write_text(json.dumps(fm_bad), encoding="utf-8")
            with self.assertRaises(RuntimeError) as cm:
                mod.cmd_migrate_frozen_input(src, out_root=out_root, repo_root=repo)
            self.assertIn("FROZEN_REVISION_CONFLICT", str(cm.exception))

    def test_fix2_frozen_manifest_path_single_source(self):
        """FIX2/F5.1：冻结清单入口唯一：新名优先、旧名兜底、都没有必须明确失败。"""
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "osc_pit_runner_fix2",
            str(ROOT / "scripts" / "experiment" / "osc_pit_rebuild1_20261226.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            with self.assertRaises(FileNotFoundError):
                mod._frozen_manifest_path(td)
            old = td / "freeze_manifest.json"
            old.write_text("{}", encoding="utf-8")
            self.assertEqual(mod._frozen_manifest_path(td).resolve(), old.resolve())
            new = td / "frozen_input_manifest.json"
            new.write_text("{}", encoding="utf-8")
            self.assertEqual(mod._frozen_manifest_path(td).resolve(), new.resolve())

    def test_protected_originals_hash_tracking(self):
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "orig.txt"
            fp.write_text("original", encoding="utf-8")
            meta = R.file_meta(fp, "original_report")
            self.assertEqual(meta["sha256"], R.sha256_file(fp))
            self.assertEqual(meta["size"], 8)
            before = {meta["path"]: meta["sha256"]}
            fp.write_text("changed!", encoding="utf-8")
            self.assertNotEqual(R.sha256_file(fp), before[meta["path"]])


if __name__ == "__main__":
    unittest.main()
