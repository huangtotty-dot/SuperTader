# -*- coding: utf-8 -*-
"""OSC COHORT-RESIDUAL-1 测试：同期候选组退潮 C1 纯函数引擎与前置闸纪律。"""
from __future__ import annotations

import copy
import csv
import json
import unittest
from pathlib import Path

from core import osc_cohort_residual_1 as C

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io" / "validation" / "osc_cohort_residual_1_20261218"
DAY0 = "2026-10-30"
DAY1 = "2026-11-02"
PEERS = ["000001", "000002", "000003", "000004"]
REFS = {p: 10.0 for p in PEERS}


def make_bar(day, clock, o, h, l, c, v=1000.0):
    return {"time": f"{day} {clock}:00", "open": o, "high": h, "low": l,
            "close": c, "volume": v}


def cohort_fixture():
    data = {p: [] for p in PEERS}
    for code in PEERS:
        for i, clock in enumerate(C.ALL_DAY_CLOCKS[:7]):
            if i < 6:
                data[code].append(make_bar(DAY1, clock, 9.8, 9.9, 9.7, 9.8))
            elif code == "000004":
                data[code].append(make_bar(DAY1, clock, 10.2, 10.3, 10.1, 10.2))
            else:
                data[code].append(make_bar(DAY1, clock, 9.6, 9.7, 9.4, 9.5))
    return data


SECTOR_OK = {
    "time": f"{DAY1} 10:05:00", "status": "valid", "reason": None,
    "peer_count": 4, "below_count": 3,
    "cohort_below_entry_share": 0.75, "cohort_delta_30m": -0.25,
    "cohort_median_return": -0.05,
}


def valid_cohort(_day, _clock):
    return dict(SECTOR_OK)


def full_day(day, overrides=None):
    overrides = overrides or {}
    rows = []
    for clock in C.ALL_DAY_CLOCKS:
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


class TestCohortFrozenAndDenominator(unittest.TestCase):
    def test_later_pool_change_does_not_alter_frozen_cohort(self):
        pool = ["000001", "000002", "000003", "000004", "000005"]
        frozen = C.freeze_cohort(pool, DAY0)
        self.assertEqual(frozen, tuple(sorted(pool)))
        # 后续候选池变化、当前 watchlist 增减不得改写元组
        pool.append("000099")
        later_pool = {"000099": "later", "000001": None}
        self.assertEqual(frozen, ("000001", "000002", "000003", "000004", "000005"))
        self.assertNotIn("000099", frozen)
        self.assertIsInstance(later_pool, dict)
        with self.assertRaises(TypeError):
            frozen[0] = "000099"  # type: ignore[index]

    def test_held_stock_never_enters_peer_denominator(self):
        cohort, peers = C.split_peers(["000001", "000002", "000003", "000004", "000005"], "000001")
        self.assertEqual(cohort, ("000001", "000002", "000003", "000004", "000005"))
        self.assertEqual(peers, ("000002", "000003", "000004", "000005"))
        self.assertNotIn("000001", peers)
        # 若误把 self 放进 peer 集合，函数 fail-closed invalid
        data = cohort_fixture()
        bad = C.cohort_intraday_features(data, REFS, f"{DAY1} 10:05:00",
                                         PEERS, held_code="000001")
        self.assertEqual(bad["status"], "invalid")
        self.assertEqual(bad["reason"], "self_in_peer_set_forbidden")
        self.assertIsNone(bad["cohort_below_entry_share"])
        # 正确 peers 分母=4
        out = C.cohort_intraday_features(data, REFS, f"{DAY1} 10:05:00",
                                         [p for p in PEERS if p != "000001"],
                                         held_code="000001")
        self.assertEqual(out["status"], "valid")
        self.assertEqual(out["peer_count"], 3)
        self.assertAlmostEqual(out["cohort_below_entry_share"], 2 / 3)

    def test_too_few_peers_invalid_no_borrow_from_other_date(self):
        self.assertFalse(C.cohort_legal(3))
        self.assertTrue(C.cohort_legal(4))
        self.assertFalse(C.cohort_legal(0))
        # peer 数=3 的持仓在 G0-B 判 invalid_cohort_too_small，不从其他日期借股票
        cohort, peers = C.split_peers(["000001", "000002", "000003", "000004"], "000001")
        self.assertEqual(len(peers), 3)
        self.assertFalse(C.cohort_legal(len(peers)))


class TestCohortFeaturesCausality(unittest.TestCase):
    def test_missing_peer_bar_or_duplicate_invalid_not_shrunk(self):
        data = cohort_fixture()
        base = C.cohort_intraday_features(data, REFS, f"{DAY1} 10:05:00", PEERS)
        self.assertEqual(base["status"], "valid")
        self.assertAlmostEqual(base["cohort_below_entry_share"], 0.75)
        self.assertAlmostEqual(base["cohort_delta_30m"], -0.25)
        self.assertLess(base["cohort_median_return"], 0)
        # 少一个 peer 的一根必要棒
        miss = copy.deepcopy(data)
        miss["000003"] = [r for r in miss["000003"] if not r["time"].endswith("09:50:00")]
        r1 = C.cohort_intraday_features(miss, REFS, f"{DAY1} 10:05:00", PEERS)
        self.assertEqual(r1["status"], "invalid")
        self.assertIn("missing_peer_bar", r1["reason"])
        self.assertIsNone(r1["cohort_below_entry_share"])
        self.assertIsNone(r1["cohort_delta_30m"])
        # 缺整个 peer
        r2 = C.cohort_intraday_features(data, {k: v for k, v in REFS.items() if k != "000004"},
                                        f"{DAY1} 10:05:00", PEERS)
        self.assertEqual(r2["status"], "invalid")
        # 重复棒
        dup = copy.deepcopy(data)
        dup["000002"].append(copy.deepcopy(dup["000002"][0]))
        r3 = C.cohort_intraday_features(dup, REFS, f"{DAY1} 10:05:00", PEERS)
        self.assertEqual(r3["status"], "invalid")
        self.assertIn("duplicate_peer_bar", r3["reason"])

    def test_warmup_not_safe_and_missing_not_zero(self):
        data = cohort_fixture()
        out = C.cohort_intraday_features(data, REFS, f"{DAY1} 10:00:00", PEERS)
        self.assertEqual(out["status"], "warmup")
        self.assertIsNone(out["cohort_delta_30m"])
        self.assertFalse(C.cohort_conditions_ok(out))
        # warmup 不得触发 C1
        ev = C.evaluate_c1_bar(make_bar(DAY1, "10:00", 10.2, 10.3, 10.0, 10.05),
                               {"armed": True, "running_high": 10.3}, out, 10.0, 1, "10:00")
        self.assertEqual(ev["rules"], [])
        self.assertFalse(ev["cohort_conditions_ok"])

    def test_future_bars_do_not_change_past_cohort_signal(self):
        data = cohort_fixture()
        t = f"{DAY1} 10:05:00"
        base = C.cohort_intraday_features(data, REFS, t, PEERS)
        data2 = copy.deepcopy(data)
        for code in PEERS:
            for clock in C.ALL_DAY_CLOCKS[7:]:
                data2[code].append(make_bar(DAY1, clock, 1, 1, 1, 1))
        after = C.cohort_intraday_features(data2, REFS, t, PEERS)
        for k in ("status", "cohort_below_entry_share", "cohort_delta_30m",
                  "cohort_median_return", "below_count"):
            self.assertEqual(base[k], after[k])


class TestC1TimingExecutionAndFallback(unittest.TestCase):
    def test_no_c1_on_entry_day_or_before_d1_1000(self):
        early = C.evaluate_c1_bar(make_bar(DAY1, "10:00", 10.2, 10.3, 10.0, 10.05),
                                  {"armed": True, "running_high": 10.3}, SECTOR_OK,
                                  10.0, 1, "10:00")
        self.assertEqual(early["status"], "early_pop_window")
        self.assertEqual(early["rules"], [])
        rows = full_day(DAY1, {"10:05": (10.2, 10.3, 10.0, 10.05, 1000),
                               "10:10": (10.01, 10.02, 9.99, 10.0, 1000)})
        res = C.replay_position(base_rec(), [DAY0, DAY1], {DAY1: rows}, valid_cohort, "C1")
        self.assertEqual(res["status"], "valid")
        self.assertNotEqual(res["row"]["h_exit_date"], DAY0)
        self.assertTrue(all(t["held_trading_day"] >= 1 for t in res["traces"]))

    def test_armed_same_bar_signal_next_open_and_p1_priority_single_exit(self):
        rows = full_day(DAY1, {"10:05": (10.2, 10.3, 10.0, 10.05, 1000),
                               "10:10": (10.01, 10.02, 9.99, 10.0, 1000)})
        res = C.replay_position(base_rec(), [DAY0, DAY1], {DAY1: rows}, valid_cohort, "C1")
        self.assertEqual(res["status"], "valid")
        row = res["row"]
        self.assertEqual(row["h_reason"], C.C1_RULE)
        self.assertTrue(row["h_signal_time"].endswith("10:05:00"))
        self.assertTrue(row["h_exit_time"].endswith("10:10:00"))
        self.assertAlmostEqual(row["h_price"], 10.01)  # 下一棒 open，非信号棒 close
        sig = [t for t in res["traces"] if t.get("rules") == C.C1_RULE]
        self.assertTrue(sig and sig[0]["armed"] is True)
        # 当前棒触 P1 目标：P1 优先，不生成 C1
        rows_p1 = full_day(DAY1, {"10:05": (10.2, 10.5, 10.0, 10.05, 1000)})
        res_p1 = C.replay_position(base_rec(target_price=10.45), [DAY0, DAY1],
                                   {DAY1: rows_p1}, valid_cohort, "C1")
        self.assertEqual(res_p1["row"]["h_reason"], "p1_target_limit")
        self.assertAlmostEqual(res_p1["row"]["h_price"], 10.45)
        self.assertFalse(any(t.get("rules") == C.C1_RULE for t in res_p1["traces"]
                             if t.get("signal_time") == f"{DAY1} 10:05:00"))
        # 无信号 -> 原 SL5/到期兜底；真实 pop 与 P1 规则一致
        for reason in ("sl5_deep", "horizon_expired"):
            res_f = C.replay_position(
                base_rec(actual_reason=reason, a_price=9.5), [DAY0, DAY1],
                {DAY1: full_day(DAY1)}, lambda d, c: {"status": "invalid"}, "C1")
            self.assertEqual(res_f["row"]["h_reason"], "original_" + reason)
            self.assertAlmostEqual(res_f["row"]["h_price"], 9.5)
        pop_rows = [make_bar(DAY1, c, 10.0, 10.1, 9.9, 10.0) for c in C.POP_DAY_CLOCKS]
        rec_pop = base_rec(actual_reason="pop_sell", a_price=10.6, target_price=12.0)
        rj = C.replay_position(rec_pop, [DAY0, DAY1], {DAY1: pop_rows}, valid_cohort, "C1")
        rp = C.replay_position(rec_pop, [DAY0, DAY1], {DAY1: pop_rows}, valid_cohort, "P1")
        self.assertEqual(rj["row"]["h_reason"], "original_pop_sell")
        for k in ("h_price", "h_exit_date", "h_exit_time", "h_reason"):
            self.assertEqual(rj["row"][k], rp["row"][k])

    def test_locked_sell_skip_not_filled_and_retry(self):
        rows = full_day(DAY1, {
            "10:05": (10.2, 10.3, 10.0, 10.05, 1000),
            "10:10": (9.7, 9.7, 9.7, 9.7, 1000),
            "10:15": (9.9, 9.95, 9.8, 9.85, 1000),
        })
        res = C.replay_position(base_rec(), [DAY0, DAY1], {DAY1: rows}, valid_cohort, "C1")
        self.assertEqual(res["status"], "valid")
        self.assertEqual(res["row"]["h_reason"], C.C1_RULE)
        self.assertTrue(res["row"]["h_exit_time"].endswith("10:15:00"))
        self.assertAlmostEqual(res["row"]["h_price"], 9.9)
        locked = [t for t in res["traces"] if t.get("execution") == "locked_sell_skip"]
        self.assertEqual(len(locked), 1)

    def test_early_exit_cannot_keep_future_p1_and_ablations(self):
        rows = full_day(DAY1, {
            "10:05": (10.2, 10.3, 10.0, 10.05, 1000),
            "10:10": (10.01, 10.02, 9.99, 10.0, 1000),
            "10:15": (10.0, 12.5, 9.9, 12.4, 1000),
        })
        res = C.replay_position(base_rec(target_price=12.0), [DAY0, DAY1],
                                {DAY1: rows}, valid_cohort, "C1")
        self.assertEqual(res["row"]["h_reason"], C.C1_RULE)
        self.assertAlmostEqual(res["row"]["h_price"], 10.01)
        self.assertAlmostEqual(res["row"]["h_net"], 10.01 / 10.0 - 1 - C.COST)
        self.assertEqual(res["row"]["impact_weight"], 1.0)
        # 诊断臂：D-COHORT 不需要 giveback；D-STOCK 不需要 cohort
        bar = make_bar(DAY1, "10:05", 10.2, 10.3, 10.25, 10.28)  # giveback 小于1%
        ev_dc = C.evaluate_c1_bar(bar, {"armed": True, "running_high": 10.3},
                                  SECTOR_OK, 10.0, 1, "10:05", rule="D_COHORT")
        self.assertEqual(ev_dc["rules"], [C.D_COHORT_RULE])
        bar2 = make_bar(DAY1, "10:05", 10.2, 10.3, 10.0, 10.05)
        ev_ds = C.evaluate_c1_bar(bar2, {"armed": True, "running_high": 10.3},
                                  {"status": "invalid"}, 10.0, 1, "10:05", rule="D_STOCK")
        self.assertEqual(ev_ds["rules"], [C.D_STOCK_RULE])


class TestCostsMetricsAndGuards(unittest.TestCase):
    def test_costs_10_20bp_shared_not_charged_and_mdd(self):
        shared = 9.8 / 10.0 - 1.0 - C.COST
        rows = [
            {"code": "A", "entry_date": DAY0, "actual_exit_date": "D1",
             "entry_price": 10.0, "p1_net": 0.01, "h_price": 10.5,
             "h_reason": C.C1_RULE, "h_net": 10.5 / 10 - 1 - C.COST},
            {"code": "B", "entry_date": DAY0, "actual_exit_date": "D2",
             "entry_price": 10.0, "p1_net": shared, "h_price": 9.8,
             "h_reason": "p1_target_limit", "h_net": shared},
        ]
        self.assertAlmostEqual(C.impact_net(rows[0], 20),
                               10.5 * (1 - 0.002) / 10 - 1 - C.COST)
        self.assertAlmostEqual(C.impact_net(rows[1], 20), shared)
        m = C.metrics_against_p1(rows)
        deltas = [100 * (rows[0]["h_net"] - 0.01), 0.0]
        self.assertEqual(m["changed_n"], 1)
        self.assertEqual(m["changed_cohort_dates"], 1)
        self.assertAlmostEqual(m["mean_pp"], sum(deltas) / 2)
        self.assertAlmostEqual(m["p1_mdd_pp"], -100.0 * shared)
        mdd = C.mdd_daily([{"actual_exit_date": "D1", "h_net": -0.10},
                           {"actual_exit_date": "D2", "h_net": 0.05}], "h_net")
        self.assertAlmostEqual(mdd, 10.0)
        mdd2 = C.mdd_daily([{"actual_exit_date": "D1", "h_net": -0.10},
                            {"actual_exit_date": "D1", "h_net": 0.0}], "h_net")
        self.assertAlmostEqual(mdd2, 5.0)

    def test_g0_failure_no_performance_and_frozen_settings(self):
        self.assertEqual(C.decide_status(False, True), "NO_NEW_INFORMATION")
        self.assertEqual(C.decide_status(True, False), "BLOCKED_DATA")
        self.assertEqual(C.decide_status(True, True, False), "INSUFFICIENT_EVENTS")
        cfg = C.config()
        self.assertEqual(cfg["peer_min_count"], 4)
        self.assertEqual(cfg["stock_giveback_min"], 0.01)
        self.assertEqual(cfg["cohort_below_entry_share_min"], 0.60)
        self.assertEqual(cfg["cohort_delta_30m_max"], -0.20)
        self.assertFalse(cfg["sector_membership_used"])
        self.assertFalse(cfg["eod_rank_used"])
        self.assertFalse(cfg["current_watchlist_used"])
        self.assertFalse(cfg["parameter_search"])
        self.assertEqual(C.config_hash(cfg), C.config_hash(C.config()))
        if (OUT / "summary.json").exists():
            s = json.loads((OUT / "summary.json").read_text(encoding="utf-8"))
            self.assertIn(s["status"], ("BLOCKED_DATA", "G0B_PASS_DATA_ONLY",
                                        "NO_NEW_INFORMATION", "INSUFFICIENT_EVENTS"))
            self.assertFalse(s["performance_executed"])
            self.assertIsNone(s["performance"])
            self.assertFalse(s["formal_challenger_authorized"])
            self.assertFalse(s["production_change_authorized"])
            self.assertEqual(s["g0_gate_a"]["status"], "PASS_DEFINITION_DISTINCT")
            if s["status"] == "BLOCKED_DATA":
                self.assertFalse(s["g0_gate_b"]["pass"])
                for name in ("signals.csv", "pairs.csv", "exit_audit.csv", "ablation_pairs.csv"):
                    with (OUT / name).open(encoding="utf-8-sig", newline="") as f:
                        self.assertEqual(list(csv.DictReader(f)), [])
            self.assertEqual(len((OUT / "deterministic_digest.txt").read_text(
                encoding="utf-8").strip()), 64)


if __name__ == "__main__":
    unittest.main()
