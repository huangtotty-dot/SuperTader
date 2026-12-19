# -*- coding: utf-8 -*-
"""OSC INTRADAY-RESIDUAL-1 测试：G0 闸门与 J1 纯函数因果引擎。"""
from __future__ import annotations

import copy
import csv
import json
import math
import tempfile
import unittest
from pathlib import Path

from core import osc_intraday_residual_1 as M

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io" / "validation" / "osc_intraday_residual_1_20261218"
DAY0 = "2026-10-30"
DAY1 = "2026-11-02"
DAY2 = "2026-11-03"
SECTOR_VALID = {
    "time": f"{DAY1} 10:05:00", "status": "valid", "reason": None,
    "member_count": 4, "below_count": 3,
    "sector_below_vwap_share": 0.75, "sector_breadth_delta_30m": 0.25,
    "sector_median_mom15": -0.01,
}


def make_bar(day, clock, o, h, l, c, v=1000.0):
    return {"time": f"{day} {clock}:00", "open": o, "high": h, "low": l,
            "close": c, "volume": v}


def sector_fixture():
    members = ["000001", "000002", "000003", "000004"]
    data = {m: [] for m in members}
    for code in members:
        for i, clock in enumerate(M.ALL_DAY_CLOCKS[:7]):
            if i < 6:
                px = 10.3
                data[code].append(make_bar(DAY1, clock, px, px + 0.1, px - 0.1, px))
            else:
                if code == "000004":
                    data[code].append(make_bar(DAY1, clock, 10.4, 10.6, 10.3, 10.5))
                else:
                    data[code].append(make_bar(DAY1, clock, 10.2, 10.25, 9.75, 9.8))
    return members, data


def valid_sector(_day, _clock):
    return dict(SECTOR_VALID)


def full_day(day, overrides=None):
    overrides = overrides or {}
    rows = []
    for clock in M.ALL_DAY_CLOCKS:
        if clock in overrides:
            o, h, l, c, v = overrides[clock]
        else:
            o, h, l, c, v = 10.1, 10.15, 10.05, 10.1, 1000.0
        rows.append(make_bar(day, clock, o, h, l, c, v))
    return rows


def base_rec(**kw):
    rec = {
        "code": "000001", "entry_date": DAY0, "entry_price": 10.0,
        "target_price": 12.0, "target_pct": 0.03, "actual_exit_date": DAY1,
        "actual_reason": "horizon_expired", "a_price": 10.0,
        "actual_exit_legs": 1,
    }
    rec.update(kw)
    return rec


class TestFutureAndCausality(unittest.TestCase):
    def test_future_bars_and_members_do_not_change_past_signal(self):
        members, data = sector_fixture()
        t = f"{DAY1} 10:05:00"
        base = M.sector_intraday_features(data, t, members)
        self.assertEqual(base["status"], "valid")
        self.assertAlmostEqual(base["sector_below_vwap_share"], 0.75)
        self.assertAlmostEqual(base["sector_breadth_delta_30m"], 0.75)
        self.assertLess(base["sector_median_mom15"], 0)
        data2 = copy.deepcopy(data)
        # 未来棒：价格剧烈变化 + 未来重复/非法棒，均不得影响历史 10:05
        for code in members:
            for clock in M.ALL_DAY_CLOCKS[7:]:
                data2[code].append(make_bar(DAY1, clock, 99, 100, 98, 99))
            data2[code].append(make_bar(DAY1, "10:05", 1, 1, 1, 1))  # future copy? same time duplicate
        # 传入固定 members，额外未来成员不得改变结果
        data2["999999"] = [make_bar(DAY1, c, 1, 1, 1, 1) for c in M.ALL_DAY_CLOCKS]
        # 注意 duplicate same time is current, so build a clean future-only mutation:
        data_future = copy.deepcopy(data)
        for code in members:
            for clock in M.ALL_DAY_CLOCKS[7:]:
                data_future[code].append(make_bar(DAY1, clock, 99, 100, 98, 99))
        data_future["999999"] = [make_bar(DAY1, c, 1, 1, 1, 1) for c in M.ALL_DAY_CLOCKS]
        after = M.sector_intraday_features(data_future, t, members)
        for k in ("status", "sector_below_vwap_share", "sector_breadth_delta_30m",
                  "sector_median_mom15", "below_count"):
            self.assertEqual(base[k], after[k])
        # 当前时点若出现重复棒则 invalid（不是未来影响）
        dup = M.sector_intraday_features(data2, t, members)
        self.assertEqual(dup["status"], "invalid")
        self.assertIn("duplicate_member_bar", dup["reason"])
        # 个股 VWAP：未来棒不影响
        v1 = M.stock_intraday_vwap(data["000001"], t)
        v2 = M.stock_intraday_vwap(data_future["000001"], t)
        self.assertAlmostEqual(v1, v2)


class TestSectorBreadthCoverage(unittest.TestCase):
    def test_missing_member_bar_invalid_not_shrunk_denominator(self):
        members, data = sector_fixture()
        # 删除一个成员的 09:50 棒
        data["000003"] = [r for r in data["000003"] if not r["time"].endswith("09:50:00")]
        out = M.sector_intraday_features(data, f"{DAY1} 10:05:00", members)
        self.assertEqual(out["status"], "invalid")
        self.assertIn("missing_member_bar", out["reason"])
        self.assertIsNone(out["sector_below_vwap_share"])
        self.assertIsNone(out["sector_breadth_delta_30m"])
        self.assertIsNone(out["sector_median_mom15"])
        self.assertEqual(out["member_count"], 4)
        # 缺整个成员也 invalid，不能缩减分母
        out2 = M.sector_intraday_features(data, f"{DAY1} 10:05:00", members + ["000099"])
        self.assertEqual(out2["status"], "invalid")

    def test_delta_30m_warmup_is_not_zero_or_safe(self):
        members, data = sector_fixture()
        out = M.sector_intraday_features(data, f"{DAY1} 10:00:00", members)
        self.assertEqual(out["status"], "warmup")
        self.assertIsNone(out["sector_breadth_delta_30m"])
        self.assertFalse(M.sector_conditions_ok(out))
        # 即使个股条件满足，warmup 的板块不能触发 J1
        ev = M.evaluate_j1_bar(
            make_bar(DAY1, "10:00", 10.2, 10.3, 10.0, 10.05), {"armed": True, "running_high": 10.3},
            10.2, out, 10.0, 1, "10:00")
        self.assertEqual(ev["rules"], [])
        self.assertFalse(ev["sector_conditions_ok"])


class TestJ1TimingAndExecution(unittest.TestCase):
    def test_no_j1_before_d1_1000_and_no_entry_day_sell(self):
        members, data = sector_fixture()
        sector = M.sector_intraday_features(data, f"{DAY1} 10:05:00", members)
        self.assertTrue(M.sector_conditions_ok(sector))
        bar = make_bar(DAY1, "10:00", 10.2, 10.3, 10.0, 10.05)
        early = M.evaluate_j1_bar(bar, {"armed": True, "running_high": 10.3},
                                  10.2, sector, 10.0, 1, "10:00")
        self.assertEqual(early["status"], "early_pop_window")
        self.assertEqual(early["rules"], [])
        # replay 只在 D+1..actual_exit 循环，入场日绝不卖
        rows = full_day(DAY1, {"10:05": (10.2, 10.3, 10.0, 10.05, 1000),
                               "10:10": (10.01, 10.02, 9.99, 10.0, 1000)})
        res = M.replay_position(base_rec(), [DAY0, DAY1], {DAY1: rows}, valid_sector, "J1")
        self.assertEqual(res["status"], "valid")
        self.assertNotEqual(res["row"]["h_exit_date"], DAY0)
        self.assertTrue(all(t["held_trading_day"] >= 1 for t in res["traces"]))

    def test_armed_same_bar_signal_executes_only_next_bar_open(self):
        rows = full_day(DAY1, {
            "10:05": (10.2, 10.3, 10.0, 10.05, 1000),
            "10:10": (10.01, 10.02, 9.99, 10.0, 1000),
        })
        res = M.replay_position(base_rec(), [DAY0, DAY1], {DAY1: rows}, valid_sector, "J1")
        self.assertEqual(res["status"], "valid")
        row = res["row"]
        self.assertEqual(row["h_reason"], M.J1_RULE)
        self.assertTrue(row["h_signal_time"].endswith("10:05:00"))
        self.assertTrue(row["h_exit_time"].endswith("10:10:00"))
        self.assertAlmostEqual(row["h_price"], 10.01)  # 下一棒 open，不是信号棒 close 10.05
        sig = [t for t in res["traces"] if t.get("rules") == M.J1_RULE]
        self.assertTrue(sig and sig[0]["armed"] is True)
        self.assertEqual(sig[0]["signal_time"], f"{DAY1} 10:05:00")

    def test_p1_priority_single_exit_and_sl5_horizon_pop_fallbacks(self):
        # 同一棒触 P1 目标：P1 优先，不生成 J1 信号
        rows = full_day(DAY1, {
            "10:05": (10.2, 10.5, 10.0, 10.05, 1000),  # target 10.45 hit
        })
        rec = base_rec(target_price=10.45, a_price=10.0)
        res = M.replay_position(rec, [DAY0, DAY1], {DAY1: rows}, valid_sector, "J1")
        self.assertEqual(res["status"], "valid")
        self.assertEqual(res["row"]["h_reason"], "p1_target_limit")
        self.assertAlmostEqual(res["row"]["h_price"], 10.45)
        self.assertFalse(any(t.get("rules") for t in res["traces"]
                             if t.get("signal_time") == f"{DAY1} 10:05:00"))
        # 无信号 -> 原 SL5 / 到期兜底在 14:50 使用原 A 价格
        for reason in ("sl5_deep", "horizon_expired"):
            rows2 = full_day(DAY1)
            res2 = M.replay_position(
                base_rec(actual_reason=reason, a_price=9.5), [DAY0, DAY1],
                {DAY1: rows2}, lambda d, c: {"status": "invalid", "reason": "missing"},
                "J1")
            self.assertEqual(res2["status"], "valid")
            self.assertEqual(res2["row"]["h_reason"], "original_" + reason)
            self.assertAlmostEqual(res2["row"]["h_price"], 9.5)
            self.assertTrue(res2["row"]["h_exit_time"].endswith("14:50:00"))
        # 真实 pop：只到 D+1 10:00，J1 与 P1 结果完全一致
        pop_rows = [make_bar(DAY1, c, 10.0, 10.1, 9.9, 10.0) for c in M.POP_DAY_CLOCKS]
        rec_pop = base_rec(actual_reason="pop_sell", a_price=10.6, target_price=12.0)
        rj = M.replay_position(rec_pop, [DAY0, DAY1], {DAY1: pop_rows}, valid_sector, "J1")
        rp = M.replay_position(rec_pop, [DAY0, DAY1], {DAY1: pop_rows}, valid_sector, "P1")
        self.assertEqual(rj["status"], "valid")
        self.assertEqual(rj["row"]["h_reason"], "original_pop_sell")
        for k in ("h_price", "h_exit_date", "h_exit_time", "h_reason"):
            self.assertEqual(rj["row"][k], rp["row"][k])

    def test_locked_sell_skip_not_filled_and_retry(self):
        rows = full_day(DAY1, {
            "10:05": (10.2, 10.3, 10.0, 10.05, 1000),
            "10:10": (9.7, 9.7, 9.7, 9.7, 1000),   # 一字下跌，open<signal close
            "10:15": (9.9, 9.95, 9.8, 9.85, 1000),
        })
        res = M.replay_position(base_rec(), [DAY0, DAY1], {DAY1: rows}, valid_sector, "J1")
        self.assertEqual(res["status"], "valid")
        row = res["row"]
        self.assertEqual(row["h_reason"], M.J1_RULE)
        self.assertTrue(row["h_exit_time"].endswith("10:15:00"))
        self.assertAlmostEqual(row["h_price"], 9.9)
        locked = [t for t in res["traces"] if t.get("execution") == "locked_sell_skip"]
        self.assertEqual(len(locked), 1)
        self.assertTrue(locked[0]["bar_time"].endswith("10:10:00"))

    def test_j1_early_exit_cannot_also_keep_future_p1_target(self):
        rows = full_day(DAY1, {
            "10:05": (10.2, 10.3, 10.0, 10.05, 1000),
            "10:10": (10.01, 10.02, 9.99, 10.0, 1000),
            "10:15": (10.0, 12.5, 9.9, 12.4, 1000),  # 后续触及 P1 target 12.0
        })
        res = M.replay_position(base_rec(target_price=12.0), [DAY0, DAY1],
                                {DAY1: rows}, valid_sector, "J1")
        self.assertEqual(res["status"], "valid")
        row = res["row"]
        self.assertEqual(row["h_reason"], M.J1_RULE)
        self.assertAlmostEqual(row["h_price"], 10.01)
        self.assertAlmostEqual(row["h_net"], 10.01 / 10.0 - 1 - M.COST)
        self.assertFalse(row["impact_weight"] == 0.0)


class TestCostsMetricsAndMdd(unittest.TestCase):
    def test_costs_10_20bp_shared_not_charged_and_metrics_mdd(self):
        shared_net = 9.8 / 10.0 - 1.0 - M.COST
        rows = [
            {"code": "A", "actual_exit_date": "D1", "entry_price": 10.0,
             "p1_net": 0.01, "h_price": 10.5, "h_reason": M.J1_RULE,
             "h_net": 10.5 / 10 - 1 - M.COST},
            {"code": "B", "actual_exit_date": "D2", "entry_price": 10.0,
             "p1_net": shared_net, "h_price": 9.8, "h_reason": "p1_target_limit",
             "h_net": shared_net},
        ]
        # J1 新增退出额外收 bps；共享 P1 不重复收费
        self.assertAlmostEqual(
            M.impact_net(rows[0], 20),
            10.5 * (1 - 20 / 10000.0) / 10.0 - 1 - M.COST)
        self.assertAlmostEqual(M.impact_net(rows[1], 20), rows[1]["h_net"])
        m = M.metrics_against_p1(rows)
        deltas = [100 * (rows[0]["h_net"] - 0.01), 100 * (shared_net - shared_net)]
        self.assertEqual(m["changed_n"], 1)
        self.assertEqual(m["changed_exit_days"], 1)
        self.assertAlmostEqual(m["mean_pp"], sum(deltas) / 2)
        self.assertAlmostEqual(m["median_pp"], sum(deltas) / 2)
        self.assertEqual(m["improved_n"], 1)
        self.assertEqual(m["unchanged_n"], 1)
        self.assertAlmostEqual(m["impact20_mean_pp"],
                               (100 * (M.impact_net(rows[0], 20) - 0.01) + 0) / 2)
        # MDD 勾稽：day1 -10%, day2 +5% -> 累计 -10% -> -5%，峰0 -> MDD 10pp
        mdd = M.mdd_daily([
            {"actual_exit_date": "D1", "h_net": -0.10},
            {"actual_exit_date": "D2", "h_net": 0.05},
        ], "h_net")
        self.assertAlmostEqual(mdd, 10.0)
        # 同一天多笔先等权均值再累计
        mdd2 = M.mdd_daily([
            {"actual_exit_date": "D1", "h_net": -0.10},
            {"actual_exit_date": "D1", "h_net": 0.0},
        ], "h_net")
        self.assertAlmostEqual(mdd2, 5.0)

    def test_g0_failure_no_performance_verdict(self):
        self.assertEqual(M.decide_status(False, True), "NO_NEW_INFORMATION")
        self.assertEqual(M.decide_status(True, False), "BLOCKED_DATA")
        self.assertEqual(M.decide_status(True, True, gates=None, performance_run=False),
                         "FAIL_IMPLEMENTATION")
        if (OUT / "summary.json").exists():
            summary = json.loads((OUT / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "BLOCKED_DATA")
            self.assertFalse(summary["performance_executed"])
            self.assertIsNone(summary["performance"])
            self.assertFalse(summary["formal_challenger_authorized"])
            self.assertFalse(summary["production_change_authorized"])
            with (OUT / "pairs.csv").open(encoding="utf-8-sig", newline="") as f:
                self.assertEqual(list(csv.DictReader(f)), [])

    def test_deterministic_config_and_repeat_run(self):
        cfg = M.config()
        self.assertEqual(M.config_hash(cfg), M.config_hash(M.config()))
        self.assertEqual(cfg["arm_high_return"], 0.02)
        self.assertEqual(cfg["stock_giveback_min"], 0.01)
        self.assertEqual(cfg["sector_below_vwap_share_min"], 0.60)
        self.assertEqual(cfg["sector_breadth_delta_30m_min"], 0.20)
        self.assertFalse(cfg["parameter_search"])
        if (OUT / "deterministic_digest.txt").exists():
            digest = (OUT / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
            self.assertEqual(len(digest), 64)


if __name__ == "__main__":
    unittest.main()
