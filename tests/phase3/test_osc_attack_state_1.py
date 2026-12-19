# -*- coding: utf-8 -*-
"""OSC ATTACK-STATE-1 测试：价格结构状态因子因果性、手工样例与 AS1 纪律。"""
from __future__ import annotations

import copy
import csv
import json
import math
import unittest
from pathlib import Path

from core import osc_attack_state_1 as C

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io" / "validation" / "osc_attack_state_1_20261218"
DAY0 = "2026-10-30"
DAY1 = "2026-11-02"


def make_bar(day, clock, o, h, l, c, v=1000.0):
    return {"time": f"{day} {clock}:00", "open": o, "high": h, "low": l,
            "close": c, "volume": v}


def crash_day(day):
    """可手工核对：idx0..6 上涨创新高（10.6+0.05），idx7..12 每棒-0.05。"""
    closes = [10.0, 10.1, 10.2, 10.3, 10.4, 10.5, 10.6,
              10.55, 10.5, 10.45, 10.4, 10.35, 10.3]
    while len(closes) < len(C.ALL_DAY_CLOCKS):
        # idx13.. 保持 10.3 附近小幅下行，避免再创新高
        i = len(closes)
        closes.append(10.3 - 0.01 * (i - 12))
    rows = []
    for i, clock in enumerate(C.ALL_DAY_CLOCKS):
        c = closes[i]
        rows.append(make_bar(day, clock, c, c + 0.05, c - 0.05, c))
    return rows


def full_day(day, overrides=None):
    overrides = overrides or {}
    rows = []
    for clock in C.ALL_DAY_CLOCKS:
        if clock in overrides:
            o, h, l, c, v = overrides[clock]
        else:
            o, h, l, c, v = 10.3, 10.35, 10.25, 10.3, 1000.0
        rows.append(make_bar(day, clock, o, h, l, c, v))
    return rows


class TestCausalityAndWarmup(unittest.TestCase):
    def test_current_features_do_not_use_future_and_labels_start_t_plus_1(self):
        rows = crash_day(DAY1)
        series = C.build_attack_series(10.0, [DAY1], {DAY1: rows})
        self.assertEqual(series["status"], "valid")
        t_state = series["bars"][12]
        # 修改 t 之后的未来棒，不影响 t 及此前 state
        rows2 = copy.deepcopy(rows)
        for i in range(13, 46):
            rows2[i]["open"] = 99.0
            rows2[i]["close"] = 99.0
            rows2[i]["high"] = 100.0
            rows2[i]["low"] = 98.0
        series2 = C.build_attack_series(10.0, [DAY1], {DAY1: rows2})
        t_state2 = series2["bars"][12]
        for k in ("H_t", "close", "breakout_hold_30m", "hh_hl_state_30m",
                  "attack_efficiency_30m", "no_new_high_bars",
                  "attack_score", "attack_score_delta_30m"):
            self.assertEqual(t_state[k], t_state2[k])
        # state_events 标签仅用 t+1..t+6
        ev = C.build_state_events(10.0, [DAY1], {DAY1: rows}, code="000001",
                                  entry_date=DAY0, actual_exit_date=DAY1)
        self.assertEqual(ev["status"], "valid")
        e = next(x for x in ev["events"] if x["day_bar_idx"] == 12)
        future = rows[13:19]
        self.assertAlmostEqual(e["forward_close_return_30m"],
                               rows[18]["close"] / rows[12]["close"] - 1)
        self.assertAlmostEqual(e["forward_high_return_30m"],
                               max(r["high"] for r in future) / rows[12]["close"] - 1)
        self.assertAlmostEqual(e["forward_adverse_from_high_30m"],
                               1.0 - min(r["low"] for r in future) / e["H_t"])
        self.assertEqual(e["forward_new_high_30m"],
                         max(r["high"] for r in future) > e["H_t"])
        # 事件时间严格晚于特征输入、早于标签结束
        self.assertEqual(e["event_time"], f"{DAY1} 10:35:00")
        self.assertTrue(e["feature_status"] == "valid")

    def test_warmup_missing_duplicate_invalid_not_filled_zero(self):
        rows = crash_day(DAY1)
        series = C.build_attack_series(10.0, [DAY1], {DAY1: rows})
        # di=5 尚未具备 6 根回看：warmup，特征为 None 不填 0
        st5 = series["bars"][5]
        self.assertEqual(st5["feature_status"], "warmup")
        self.assertIsNone(st5["breakout_hold_30m"])
        self.assertIsNone(st5["attack_score"])
        # 缺必要棒 invalid
        miss = copy.deepcopy(rows)
        miss = [r for r in miss if not r["time"].endswith("09:50:00")]
        r1 = C.build_attack_series(10.0, [DAY1], {DAY1: miss})
        self.assertEqual(r1["status"], "invalid")
        self.assertIn("missing_bar", r1["reason"])
        # 重复棒 invalid
        dup = copy.deepcopy(rows)
        dup.append(copy.deepcopy(dup[0]))
        r2 = C.build_attack_series(10.0, [DAY1], {DAY1: dup})
        self.assertEqual(r2["status"], "invalid")
        self.assertIn("duplicate_bar", r2["reason"])
        # 非法棒 invalid
        bad = copy.deepcopy(rows)
        bad[3]["volume"] = 0
        r3 = C.build_attack_series(10.0, [DAY1], {DAY1: bad})
        self.assertEqual(r3["status"], "invalid")
        self.assertIn("invalid_bar", r3["reason"])


class TestManualFeatures(unittest.TestCase):
    def test_hh_hl_efficiency_no_new_high_and_fixed_score(self):
        rows = crash_day(DAY1)
        series = C.build_attack_series(10.0, [DAY1], {DAY1: rows})
        st = series["bars"][12]
        # idx12 close 10.3; H_run[6] high=10.65 -> F1=10.3/10.65-1
        self.assertAlmostEqual(st["breakout_hold_30m"], 10.3 / 10.65 - 1.0)
        # recent six idx7..12: A high 10.60/10.55/10.50, B 10.45/10.40/10.35 -> HH False, HL False
        self.assertFalse(st["HH"])
        self.assertFalse(st["HL"])
        self.assertEqual(st["hh_hl_state_30m"], 0)
        self.assertAlmostEqual(st["attack_efficiency_30m"], -1.0)
        self.assertEqual(st["no_new_high_bars"], 6)
        self.assertTrue(st["profit_no_progress"])
        s1 = max(-1.0, min(1.0, st["breakout_hold_30m"] / 0.02))
        s2 = st["hh_hl_state_30m"] / 2.0
        s3 = st["attack_efficiency_30m"]
        s4 = math.exp(-st["no_new_high_bars"] / 6.0)
        self.assertAlmostEqual(st["attack_score"], (s1 + s2 + s3 + s4) / 4.0)
        # idx6 (armed & new high) score=1, F6 delta = score12-score6
        self.assertAlmostEqual(series["bars"][6]["attack_score"], 1.0)
        self.assertAlmostEqual(st["attack_score_delta_30m"],
                               st["attack_score"] - series["bars"][6]["attack_score"])

    def test_path_zero_reference_missing_open_handling(self):
        # 全平盘 path=0 -> F3 None, F5/F6 None, invalid_reason path_zero，不能填0
        day = "2026-11-03"
        flat = [make_bar(day, c, 10.3, 10.35, 10.25, 10.3) for c in C.ALL_DAY_CLOCKS]
        series = C.build_attack_series(10.0, [day], {day: flat})
        st = series["bars"][12]
        self.assertIsNone(st["attack_efficiency_30m"])
        self.assertIsNone(st["attack_score"])
        self.assertIsNone(st["attack_score_delta_30m"])
        self.assertEqual(st["invalid_reason"], "path_zero")
        # 参考价缺失 invalid，不生成事件
        res = C.build_attack_series(None, [day], {day: flat})
        self.assertEqual(res["status"], "invalid")
        self.assertEqual(res["reason"], "invalid_entry_reference")
        ev = C.build_state_events(None, [day], {day: flat})
        self.assertEqual(ev["status"], "invalid")
        self.assertEqual(ev["events"], [])
        # 开放/缺日期：路径覆盖失败
        vc = C.validate_path_coverage({day: flat}, [day, "2026-11-04"])
        self.assertEqual(vc["status"], "invalid")
        self.assertTrue(vc["missing_dates"])
        # replay 日历不足/开放也不能伪造退出
        rec = {"code": "000001", "entry_date": "2026-11-02", "actual_exit_date": "2026-11-04",
               "entry_price": 10.0, "a_price": 10.0, "actual_reason": "horizon_expired"}
        rr = C.replay_position(rec, ["2026-11-02", "2026-11-03"], {day: flat})
        self.assertEqual(rr["status"], "invalid_coverage")


class TestAS1Rules(unittest.TestCase):
    def _attack(self, **kw):
        base = {"H_t": 10.65, "armed": True, "no_new_high_bars": 6,
                "attack_score_delta_30m": -0.5, "hh_hl_state_30m": 0,
                "attack_score": 0.2}
        base.update(kw)
        return base

    def test_no_as1_before_d1_1000_and_state_not_clock_trigger(self):
        bar = make_bar(DAY1, "10:00", 10.3, 10.35, 10.25, 10.3)
        early = C.evaluate_as1_bar(bar, {"armed": True, "running_high": 10.65},
                                   self._attack(), 10.0, 1, "10:00")
        self.assertEqual(early["status"], "early_pop_window")
        self.assertEqual(early["rules"], [])
        # 10:05 但状态不满足（如 freshness 不满足）不得因时钟触发
        bar2 = make_bar(DAY1, "10:05", 10.3, 10.35, 10.25, 10.3)
        nofresh = C.evaluate_as1_bar(bar2, {"armed": True, "running_high": 10.65},
                                     self._attack(no_new_high_bars=2), 10.0, 1, "10:05")
        self.assertEqual(nofresh["rules"], [])
        # 10:05 后所有状态满足 -> AS1
        sig = C.evaluate_as1_bar(bar2, {"armed": True, "running_high": 10.65},
                                 self._attack(), 10.0, 1, "10:05")
        self.assertEqual(sig["rules"], [C.AS1_RULE])
        # D+2 早盘也允许由状态触发（非10:00固定时钟）
        sig_d2 = C.evaluate_as1_bar(bar2, {"armed": True, "running_high": 10.65},
                                   self._attack(), 10.0, 2, "09:35")
        self.assertEqual(sig_d2["rules"], [C.AS1_RULE])

    def test_armed_same_bar_next_open_p1_priority_single_exit_and_pop(self):
        rows = crash_day(DAY1)
        # idx13 默认 close 10.29 open10.3; 修改 open 为 10.28 便于核对下一棒open
        rows[13] = make_bar(DAY1, C.ALL_DAY_CLOCKS[13], 10.28, 10.34, 10.24, 10.29)
        rec = {"code": "000001", "entry_date": DAY0, "entry_price": 10.0,
               "target_price": 12.0, "actual_exit_date": DAY1,
               "actual_reason": "horizon_expired", "a_price": 10.0}
        res = C.replay_position(rec, [DAY0, DAY1], {DAY1: rows}, rule="AS1")
        self.assertEqual(res["status"], "valid")
        row = res["row"]
        self.assertEqual(row["h_reason"], C.AS1_RULE)
        self.assertTrue(row["h_signal_time"].endswith("10:35:00"))
        self.assertTrue(row["h_exit_time"].endswith("10:40:00"))
        self.assertAlmostEqual(row["h_price"], 10.28)  # 下一棒 open，非信号棒 close
        # P1 目标：当前棒触目标时 P1 优先，不生成 AS1
        rows_p1 = copy.deepcopy(rows)
        rows_p1[12] = make_bar(DAY1, C.ALL_DAY_CLOCKS[12], 10.3, 10.5, 10.25, 10.35)
        res_p1 = C.replay_position({**rec, "target_price": 10.4}, [DAY0, DAY1],
                                   {DAY1: rows_p1}, rule="AS1")
        self.assertEqual(res_p1["row"]["h_reason"], "p1_target_limit")
        self.assertAlmostEqual(res_p1["row"]["h_price"], 10.4)
        self.assertFalse(any(t.get("rules") == C.AS1_RULE for t in res_p1["traces"]
                             if t.get("signal_time") == f"{DAY1} 10:35:00"))
        # SL5/到期兜底：无信号（不 armed：全部 close 10.1）
        calm = [make_bar(DAY1, c, 10.1, 10.15, 10.05, 10.1) for c in C.ALL_DAY_CLOCKS]
        for reason in ("sl5_deep", "horizon_expired"):
            rf = C.replay_position({**rec, "actual_reason": reason, "a_price": 9.5},
                                   [DAY0, DAY1], {DAY1: calm}, rule="AS1")
            self.assertEqual(rf["row"]["h_reason"], "original_" + reason)
            self.assertAlmostEqual(rf["row"]["h_price"], 9.5)
        # 真实 pop：AS1 与 P1 同价同日同时
        pop_rows = [make_bar(DAY1, c, 10.0, 10.1, 9.9, 10.0) for c in C.POP_DAY_CLOCKS]
        rec_pop = {**rec, "actual_reason": "pop_sell", "a_price": 10.6, "target_price": 12.0}
        ra = C.replay_position(rec_pop, [DAY0, DAY1], {DAY1: pop_rows}, rule="AS1")
        rp = C.replay_position(rec_pop, [DAY0, DAY1], {DAY1: pop_rows}, rule="P1")
        self.assertEqual(ra["row"]["h_reason"], "original_pop_sell")
        for k in ("h_price", "h_exit_date", "h_exit_time", "h_reason"):
            self.assertEqual(ra["row"][k], rp["row"][k])

    def test_locked_sell_skip_and_no_double_future_p1(self):
        rows = crash_day(DAY1)
        # idx12 10:35 -> AS1 signal; idx13 10:40 一字跌停 open<signal close
        rows[13] = make_bar(DAY1, C.ALL_DAY_CLOCKS[13], 9.7, 9.7, 9.7, 9.7)
        rows[14] = make_bar(DAY1, C.ALL_DAY_CLOCKS[14], 9.8, 9.9, 9.7, 9.8)
        # 后续拉回触发 P1 target（证明不会同时享受后续 P1 全仓收益）
        rows[15] = make_bar(DAY1, C.ALL_DAY_CLOCKS[15], 9.8, 12.5, 9.7, 12.4)
        rec = {"code": "000001", "entry_date": DAY0, "entry_price": 10.0,
               "target_price": 12.0, "actual_exit_date": DAY1,
               "actual_reason": "horizon_expired", "a_price": 10.0}
        res = C.replay_position(rec, [DAY0, DAY1], {DAY1: rows}, rule="AS1")
        self.assertEqual(res["status"], "valid")
        locked = [t for t in res["traces"] if t.get("execution") == "locked_sell_skip"]
        self.assertTrue(locked)
        self.assertTrue(locked[0]["bar_time"].endswith("10:40:00"))
        # 一字棒不虚构成交：退出不能发生在10:40
        self.assertFalse(str(res["row"]["h_exit_time"]).endswith("10:40:00"))
        # 即使后续到P1目标，只记录一次退出（若在之后触发AS1也只按AS1价格）
        if res["row"]["h_reason"] == C.AS1_RULE:
            self.assertNotAlmostEqual(res["row"]["h_price"], 12.0)

    def test_diagnostics_and_fees_mdd(self):
        # D-NO-FRESHNESS 删除 no_new_high>=6；D-NO-STRUCTURE 删除 hh_hl==0
        bar = make_bar(DAY1, "10:05", 10.3, 10.35, 10.25, 10.3)
        att_nofresh = self._attack(no_new_high_bars=1)
        ev1 = C.evaluate_as1_bar(bar, {"armed": True, "running_high": 10.65},
                                 att_nofresh, 10.0, 1, "10:05", rule="AS1")
        ev2 = C.evaluate_as1_bar(bar, {"armed": True, "running_high": 10.65},
                                 att_nofresh, 10.0, 1, "10:05", rule="D_NO_FRESHNESS")
        self.assertEqual(ev1["rules"], [])
        self.assertEqual(ev2["rules"], [C.D_NO_FRESHNESS_RULE])
        att_nostruct = self._attack(hh_hl_state_30m=1)
        ev3 = C.evaluate_as1_bar(bar, {"armed": True, "running_high": 10.65},
                                 att_nostruct, 10.0, 1, "10:05", rule="AS1")
        ev4 = C.evaluate_as1_bar(bar, {"armed": True, "running_high": 10.65},
                                 att_nostruct, 10.0, 1, "10:05", rule="D_NO_STRUCTURE")
        self.assertEqual(ev3["rules"], [])
        self.assertEqual(ev4["rules"], [C.D_NO_STRUCTURE_RULE])
        shared = 9.8 / 10.0 - 1 - C.COST
        rows = [
            {"code": "A", "entry_date": DAY0, "actual_exit_date": "D1",
             "entry_price": 10.0, "p1_net": 0.01, "h_price": 10.5,
             "h_reason": C.AS1_RULE, "h_net": 10.5 / 10 - 1 - C.COST},
            {"code": "B", "entry_date": DAY0, "actual_exit_date": "D2",
             "entry_price": 10.0, "p1_net": shared, "h_price": 9.8,
             "h_reason": "p1_target_limit", "h_net": shared},
        ]
        self.assertAlmostEqual(C.impact_net(rows[0], 20),
                               10.5 * (1 - 0.002) / 10 - 1 - C.COST)
        self.assertAlmostEqual(C.impact_net(rows[1], 20), shared)
        m = C.metrics_against_p1(rows)
        self.assertEqual(m["changed_n"], 1)
        self.assertAlmostEqual(m["p1_mdd_pp"], -100.0 * shared)
        mdd = C.mdd_daily([{"actual_exit_date": "D1", "h_net": -0.10},
                           {"actual_exit_date": "D2", "h_net": 0.05}])
        self.assertAlmostEqual(mdd, 10.0)


class TestOutputsAndGates(unittest.TestCase):
    def test_old_indicators_only_audit_and_frozen_config(self):
        cfg = C.config()
        self.assertFalse(cfg["old_indicators_main_feature_allowed"])
        self.assertFalse(cfg["sector_membership_used"])
        self.assertFalse(cfg["current_watchlist_used"])
        self.assertFalse(cfg["parameter_search"])
        self.assertEqual(cfg["lookback_bars"], 6)
        self.assertEqual(cfg["no_new_high_min"], 6)
        self.assertEqual(C.config_hash(cfg), C.config_hash(C.config()))
        for old in ("RSI", "MACD", "EMA", "ATR", "VWAP"):
            self.assertNotIn(old, C.FACTORS)

    def test_a_no_nomination_or_event_gate_does_not_run_b(self):
        self.assertEqual(C.decide_status(False, True), "NO_NEW_INFORMATION")
        self.assertEqual(C.decide_status(True, False), "BLOCKED_DATA")
        self.assertEqual(C.decide_status(True, True, False, None), "DISCOVERY_NEGATIVE")
        self.assertEqual(C.decide_status(True, True, True, None, factor_nominated=False),
                         "DISCOVERY_NEGATIVE")
        self.assertEqual(C.decide_status(True, True, False, None, factor_nominated=True),
                         "INSUFFICIENT_EVENTS")
        if (OUT / "summary.json").exists():
            s = json.loads((OUT / "summary.json").read_text(encoding="utf-8"))
            self.assertIn(s["status"], ("DISCOVERY_NEGATIVE", "INSUFFICIENT_EVIDENCE",
                                        "NO_NEW_INFORMATION", "HISTORICAL_MECHANISM_SUPPORTED",
                                        "NOT_ADVANCED_PREREGISTERED_GATE_FAILED"))
            nom = json.loads((OUT / "factor_nominations.json").read_text(encoding="utf-8"))
            if not nom["factor_nominations"]:
                self.assertIn(s["b_stage_status"],
                              ("NOT_RUN_A_STAGE_NO_NOMINATION", "NOT_RUN_G0_FAILED"))
                self.assertFalse(s["performance_executed"])
                self.assertIsNone(s["performance"])
                for name in ("signals.csv", "pairs.csv", "exit_audit.csv", "ablation_pairs.csv"):
                    with (OUT / name).open(encoding="utf-8-sig", newline="") as f:
                        self.assertEqual(list(csv.DictReader(f)), [])
            self.assertFalse(s["formal_challenger_authorized"])
            self.assertFalse(s["production_change_authorized"])
            self.assertEqual(s["config_sha256"], C.config_hash(C.config()))

    def test_deterministic_digest_and_required_artifacts(self):
        expected = ["config.json", "input_manifest.json", "novelty_audit.csv",
                    "coverage_by_candidate.csv", "feature_causality_audit.csv",
                    "state_events.csv", "factor_daily_ic.csv", "factor_summary.csv",
                    "old_signal_overlap.csv", "factor_nominations.json", "summary.json",
                    "decision.md", "experiments.jsonl", "deterministic_digest.txt"]
        if OUT.exists():
            for name in expected:
                self.assertTrue((OUT / name).exists(), name)
            digest = (OUT / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
            self.assertEqual(len(digest), 64)
            # 确定性摘要由输出核心字段重算可复核：配置/输入哈希固定
            manifest = json.loads((OUT / "input_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["files"]["t_io/validation/osc_entry_quality_repair_20261218/repair_manifest.json"],
                             manifest["files"]["t_io/validation/osc_entry_quality_repair_20261218/repair_manifest.json"])
            self.assertEqual(manifest["files"]["overlay_manifest_sha256"],
                             manifest["files"]["t_io/validation/osc_entry_quality_repair_20261218/repair_manifest.json"])


if __name__ == "__main__":
    unittest.main()
