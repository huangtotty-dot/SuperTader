# -*- coding: utf-8 -*-
"""OSC REPAIR-AUCTION-1 测试：因果修复 episode 状态机、RA1 纪律与 TRAIN/VALIDATION 隔离。"""
from __future__ import annotations

import copy
import csv
import hashlib
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core import osc_repair_auction_1 as C

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io" / "validation" / "osc_repair_auction_1_20261218"
SCRIPT = ROOT / "scripts/experiment/osc_repair_auction_1_replay_20261218.py"
DAY0 = "2026-10-30"
DAY1 = "2026-11-02"
CLOCKS = C.ALL_DAY_CLOCKS


def make_bar(day, clock, o, h, l, c, v=1000.0):
    return {"time": f"{day} {clock}:00", "open": o, "high": h, "low": l,
            "close": c, "volume": v}


def ra1_day(day=DAY1, overrides=None, closes=None, lows=None):
    base_closes = ([10.25, 10.15, 10.19, 10.18, 10.17, 10.19, 10.16, 10.15,
                    10.17, 10.16, 10.18] + [10.18] * 35)
    if closes is not None:
        base_closes = list(closes) + [closes[-1]] * max(0, 46 - len(closes))
    base_lows = {}
    if lows:
        base_lows = dict(lows)
    overrides = overrides or {}
    rows = []
    for i, clock in enumerate(CLOCKS):
        if i in overrides:
            o, h, l, c, v = overrides[i]
        else:
            c = base_closes[i]
            o = c
            h = c + 0.05
            l = base_lows.get(i, c - 0.05)
            v = 1000.0
        rows.append(make_bar(day, clock, o, h, l, c, v))
    return rows


class TestRepairEpisodeStateMachine(unittest.TestCase):
    def test_provisional_low_low_age_confirm_freeze_and_new_low_after(self):
        rows = ra1_day(lows={7: 10.05})
        series = C.build_repair_series(10.0, [DAY1], {DAY1: rows})
        self.assertEqual(series["status"], "valid")
        bars = series["bars"]
        # idx1 启动：arm 后首次 close<=H*0.99；anchor=10.30；provisional low=10.10；low_age=0
        e = series["episode"]
        self.assertTrue(e["episode_started"])
        self.assertEqual(e["start_index"], 1)
        self.assertAlmostEqual(e["anchor_high"], 10.30)
        self.assertAlmostEqual(e["provisional_low"], 10.10)
        # 确认前不得有 repair_low / mid_level 正式值
        self.assertIsNone(bars[2]["repair_low"])
        self.assertIsNone(bars[2]["mid_level"])
        self.assertEqual(bars[2]["low_age"], 1)
        self.assertEqual(bars[3]["low_age"], 2)
        # idx4 low_age=3 -> confirmed; repair_low=10.10, mid=(10.30+10.10)/2=10.20
        self.assertTrue(bars[4]["repair_confirmed"])
        self.assertAlmostEqual(bars[4]["repair_low"], 10.10)
        self.assertAlmostEqual(bars[4]["mid_level"], 10.20)
        self.assertEqual(e["repair_confirm_index"], 4)
        # idx7 low=10.05 < repair_low 10.10 -> new_low_after=true；repair_low/mid 不回改
        self.assertTrue(bars[7]["new_low_after_confirmation"])
        self.assertAlmostEqual(bars[7]["repair_low"], 10.10)
        self.assertAlmostEqual(bars[7]["mid_level"], 10.20)
        self.assertEqual(e["end_reason"], "path_end_censored")
        self.assertTrue(e["valid_episode"])

    def test_full_repair_ends_episode_and_only_first_episode_used(self):
        # 第一段启动后未确认即 close>=anchor -> full_repair_before_confirm，不找第二段
        closes = [10.25, 10.15, 10.16, 10.40] + [10.40] * 42
        rows = ra1_day(closes=closes, lows={1: 10.10, 2: 10.12})
        res = C.build_repair_state_events(10.0, [DAY1], {DAY1: rows}, code="000001",
                                          entry_date=DAY0)
        self.assertEqual(res["status"], "valid")
        ep = res["episode"]
        self.assertFalse(ep["repair_confirmed"])
        self.assertEqual(ep["end_reason"], "full_repair_before_confirm")
        self.assertEqual(res["events"], [])
        # 之后即使再次回撤也不得启动第二段
        later = copy.deepcopy(rows)
        later[10] = make_bar(DAY1, CLOCKS[10], 10.1, 10.15, 10.0, 10.1)
        res2 = C.build_repair_series(10.0, [DAY1], {DAY1: later})
        self.assertEqual(res2["episode"]["end_reason"], "full_repair_before_confirm")
        self.assertFalse(res2["episode"]["valid_episode"])

    def test_full_repair_after_confirmation_closes_episode(self):
        closes = [10.25, 10.15, 10.19, 10.18, 10.17, 10.19, 10.16, 10.15,
                  10.17, 10.16, 10.18, 10.18, 10.40] + [10.40] * 33
        rows = ra1_day(closes=closes, lows={7: 10.05})
        series = C.build_repair_series(10.0, [DAY1], {DAY1: rows})
        e = series["episode"]
        self.assertTrue(e["valid_episode"])
        self.assertEqual(e["end_reason"], "full_repair")
        self.assertEqual(e["end_index"], 12)
        self.assertFalse(series["bars"][12]["in_episode"])

    def test_missing_duplicate_invalid_bars_and_label_lookback(self):
        rows = ra1_day()
        # 重复棒 invalid
        dup = copy.deepcopy(rows)
        dup.append(copy.deepcopy(dup[0]))
        self.assertEqual(C.build_repair_series(10.0, [DAY1], {DAY1: dup})["status"], "invalid")
        # 非法棒 invalid
        bad = copy.deepcopy(rows)
        bad[2]["volume"] = 0
        self.assertEqual(C.build_repair_series(10.0, [DAY1], {DAY1: bad})["status"], "invalid")
        # 清空某个时钟 -> validate_path_coverage invalid，不填0
        miss = [r for r in rows if not r["time"].endswith("10:25:00")]
        vc = C.validate_path_coverage({DAY1: miss}, [DAY1])
        self.assertEqual(vc["status"], "invalid")
        self.assertGreater(vc["missing_bars_n"], 0)
        # 事件必须从 confirm+6 起且 t+1..t+6 同日完整；idx10 是第一行
        res = C.build_repair_state_events(10.0, [DAY1], {DAY1: rows}, code="000001",
                                          entry_date=DAY0)
        self.assertEqual(res["status"], "valid")
        self.assertTrue(res["events"])
        self.assertTrue(all(e["bars_since_confirm"] >= 6 for e in res["events"]))
        self.assertEqual(min(e["day_bar_idx"] for e in res["events"]), 10)
        self.assertTrue(all(e["day_bar_idx"] <= 39 for e in res["events"]))


class TestFactorsAndVolume(unittest.TestCase):
    def test_failed_reclaim_count_fixed_mid_true_to_false(self):
        # 确认后 reclaim state: idx7 close10.30>=mid true; idx8 false -> fail1; idx9 true; idx10 false -> fail2
        closes = [10.25, 10.15, 10.19, 10.18, 10.17, 10.19, 10.16, 10.25,
                  10.19, 10.28, 10.18] + [10.18] * 35
        rows = ra1_day(closes=closes)
        series = C.build_repair_series(10.0, [DAY1], {DAY1: rows})
        bars = series["bars"]
        self.assertEqual(bars[6]["failed_reclaim_count"], 0)
        self.assertTrue(bars[7]["reclaim_state"])
        self.assertEqual(bars[8]["failed_reclaim_count"], 1)
        self.assertEqual(bars[10]["failed_reclaim_count"], 2)
        # 初始 false 不计失败（ra1_day 确认棒 close 10.17<mid）
        base = C.build_repair_series(10.0, [DAY1], {DAY1: ra1_day()})
        self.assertEqual(base["bars"][4]["reclaim_state"], False)
        self.assertEqual(base["bars"][4]["failed_reclaim_count"], 0)

    def test_direction_volume_flat_excluded_and_zero_denominator_invalid(self):
        rows = ra1_day(lows={7: 10.05})
        series = C.build_repair_series(10.0, [DAY1], {DAY1: rows})
        bars = series["bars"]
        # closes confirm..10:
        # idx4 10.17 vs prev 10.18 down; idx5 10.19 up; idx6 10.16 down;
        # idx7 10.15 down; idx8 10.17 up; idx9 10.16 down; idx10 10.18 up
        # flat? none in this fixture after confirm; idx3->4 down
        self.assertEqual(bars[10]["up_volume"], 3000.0)
        self.assertEqual(bars[10]["down_volume"], 4000.0)
        self.assertAlmostEqual(bars[10]["up_volume_share"], 3.0 / 7.0)
        # 平盘棒成交量不进入方向分母
        flat_closes = [10.25, 10.15, 10.19, 10.17, 10.17, 10.17, 10.17, 10.17,
                       10.17, 10.17, 10.17] + [10.17] * 35
        flat_rows = ra1_day(closes=flat_closes)
        fs = C.build_repair_series(10.0, [DAY1], {DAY1: flat_rows})
        b4 = fs["bars"][4]
        self.assertEqual(b4["up_volume"], 0.0)
        self.assertEqual(b4["down_volume"], 0.0)
        self.assertIsNone(b4["up_volume_share"])
        self.assertIsNone(b4["repair_score"])
        self.assertIn("flat_direction_volume_zero", b4["invalid_reason"])

    def test_repair_ratio_score_and_path_zero(self):
        rows = ra1_day(lows={7: 10.05})
        series = C.build_repair_series(10.0, [DAY1], {DAY1: rows})
        b10 = series["bars"][10]
        expected_ratio = (10.18 - 10.10) / (10.30 - 10.10)
        self.assertAlmostEqual(b10["repair_ratio"], expected_ratio)
        self.assertAlmostEqual(b10["repair_ratio_clipped"], max(0, min(1, expected_ratio)))
        s1 = max(0, min(1, expected_ratio))
        s2 = b10["up_volume_share"]
        s3 = math.exp(-b10["failed_reclaim_count"])
        s4 = 0.0 if b10["new_low_after_confirmation"] else 1.0
        self.assertAlmostEqual(b10["repair_score"], (s1 + s2 + s3 + s4) / 4.0)
        # 参考价缺失 invalid
        self.assertEqual(C.build_repair_series(None, [DAY1], {DAY1: rows})["status"], "invalid")


class TestRA1(unittest.TestCase):
    def test_no_ra1_before_d1_1000_and_signal_state_based(self):
        rows = ra1_day(lows={7: 10.05})
        series = C.build_repair_series(10.0, [DAY1], {DAY1: rows})
        # 构造一个已在 repair confirm 后 >=6 根的 state，但早盘10:00仍禁止
        st = series["bars"][10]
        early_state = {**st, "in_episode": True, "repair_confirmed": True,
                       "bars_since_confirm": 6, "repair_ratio": 0.4,
                       "up_volume_share": 0.4, "new_low_after_confirmation": True,
                       "failed_reclaim_count": 0}
        bar = make_bar(DAY1, "10:00", 10.18, 10.23, 10.13, 10.18)
        early = C.evaluate_ra1_bar(bar, early_state, 10.0, 1, "10:00")
        self.assertEqual(early["status"], "early_pop_window")
        self.assertEqual(early["rules"], [])
        sig = C.evaluate_ra1_bar(make_bar(DAY1, "10:25", 10.18, 10.23, 10.13, 10.18),
                                 early_state, 10.0, 1, "10:25")
        self.assertEqual(sig["rules"], [C.RA1_RULE])
        # 状态不满足（如 repair_ratio>=0.5）不触发
        no = C.evaluate_ra1_bar(bar, {**early_state, "repair_ratio": 0.5}, 10.0, 2, "10:25")
        self.assertEqual(no["rules"], [])

    def test_next_bar_open_p1_priority_single_exit_and_pop(self):
        rows = ra1_day(lows={7: 10.05}, overrides={11: (10.04, 10.20, 10.0, 10.16, 1000)})
        rec = {"code": "000001", "entry_date": DAY0, "entry_price": 10.0,
               "target_price": 12.0, "actual_exit_date": DAY1,
               "actual_reason": "horizon_expired", "a_price": 10.0}
        res = C.replay_position(rec, [DAY0, DAY1], {DAY1: rows})
        self.assertEqual(res["status"], "valid")
        row = res["row"]
        self.assertEqual(row["h_reason"], C.RA1_RULE)
        self.assertTrue(row["h_signal_time"].endswith("10:25:00"))
        self.assertTrue(row["h_exit_time"].endswith("10:30:00"))
        self.assertAlmostEqual(row["h_price"], 10.04)  # 下一棒 open
        # P1 目标优先：idx10 触 target -> p1_target_limit，不生成 RA1
        rows_p1 = ra1_day(lows={7: 10.05}, overrides={10: (10.18, 10.50, 10.13, 10.40, 1000)})
        res_p1 = C.replay_position({**rec, "target_price": 10.45}, [DAY0, DAY1],
                                   {DAY1: rows_p1})
        self.assertEqual(res_p1["row"]["h_reason"], "p1_target_limit")
        self.assertAlmostEqual(res_p1["row"]["h_price"], 10.45)
        self.assertFalse(any(t.get("rules") == C.RA1_RULE for t in res_p1["traces"]
                             if t.get("signal_time") == f"{DAY1} 10:25:00"))
        # SL5/到期兜底与真实 pop 与 P1 一致
        calm = [make_bar(DAY1, c, 10.1, 10.15, 10.05, 10.1) for c in CLOCKS]
        for reason in ("sl5_deep", "horizon_expired"):
            rf = C.replay_position({**rec, "actual_reason": reason, "a_price": 9.5},
                                   [DAY0, DAY1], {DAY1: calm})
            self.assertEqual(rf["row"]["h_reason"], "original_" + reason)
            self.assertAlmostEqual(rf["row"]["h_price"], 9.5)
        pop_rows = [make_bar(DAY1, c, 10.0, 10.1, 9.9, 10.0) for c in C.POP_DAY_CLOCKS]
        rec_pop = {**rec, "actual_reason": "pop_sell", "a_price": 10.6}
        rr = C.replay_position(rec_pop, [DAY0, DAY1], {DAY1: pop_rows})
        # P1 rule path compare using attack? RA1 replay with pop only handles pop/P1; compare price/time to P1 expectation
        self.assertEqual(rr["row"]["h_reason"], "original_pop_sell")
        self.assertAlmostEqual(rr["row"]["h_price"], 10.6)

    def test_locked_skip_no_double_p1_and_fees_mdd(self):
        rows = ra1_day(lows={7: 10.05}, overrides={
            11: (9.7, 9.7, 9.7, 9.7, 1000),  # idx11 一字下跌，RA1信号(idx10)无法成交
            15: (10.18, 12.5, 10.13, 12.4, 1000),  # 后续触 P1 target
        })
        rec = {"code": "000001", "entry_date": DAY0, "entry_price": 10.0,
               "target_price": 12.0, "actual_exit_date": DAY1,
               "actual_reason": "horizon_expired", "a_price": 10.0}
        res = C.replay_position(rec, [DAY0, DAY1], {DAY1: rows})
        self.assertEqual(res["status"], "valid")
        locked = [t for t in res["traces"] if t.get("execution") == "locked_sell_skip"]
        self.assertTrue(locked)
        self.assertTrue(locked[0]["bar_time"].endswith("10:30:00"))
        self.assertFalse(str(res["row"]["h_exit_time"]).endswith("10:30:00"))
        if res["row"]["h_reason"] == C.RA1_RULE:
            self.assertNotAlmostEqual(res["row"]["h_price"], 12.0)
        shared = 9.8 / 10.0 - 1 - C.COST
        metrics = [
            {"code": "A", "entry_date": DAY0, "actual_exit_date": "D1",
             "entry_price": 10.0, "p1_net": 0.01, "h_price": 10.5,
             "h_reason": C.RA1_RULE, "h_net": 10.5 / 10 - 1 - C.COST},
            {"code": "B", "entry_date": DAY0, "actual_exit_date": "D2",
             "entry_price": 10.0, "p1_net": shared, "h_price": 9.8,
             "h_reason": "p1_target_limit", "h_net": shared},
        ]
        self.assertAlmostEqual(C.impact_net(metrics[0], 20),
                               10.5 * (1 - 0.002) / 10 - 1 - C.COST)
        self.assertAlmostEqual(C.impact_net(metrics[1], 20), shared)
        m = C.metrics_against_p1(metrics)
        self.assertEqual(m["changed_n"], 1)
        self.assertAlmostEqual(m["p1_mdd_pp"], -100.0 * shared)
        mdd = C.mdd_daily([{"actual_exit_date": "D1", "h_net": -0.10},
                           {"actual_exit_date": "D2", "h_net": 0.05}])
        self.assertAlmostEqual(mdd, 10.0)


class TestGatesAndOutputs(unittest.TestCase):
    def test_train_validation_isolation_and_freeze_reject(self):
        if (OUT / "train_freeze.json").exists():
            s = json.loads((OUT / "summary.json").read_text(encoding="utf-8"))
            self.assertFalse(s["train_isolation"]["outcome_panel_read"])
            self.assertFalse(s["train_isolation"]["validation_labels_read"])
            self.assertTrue((OUT / "train_freeze.json").exists())
            # 用错误 freeze hash 调 validation 必须在读取 validation 标签前拒绝
            with tempfile.TemporaryDirectory() as td:
                p = subprocess.run(
                    [sys.executable, str(SCRIPT), "--root", str(ROOT), "--stage", "validate",
                     "--out", str(Path(td) / "validation"), "--train-freeze", "0" * 64],
                    capture_output=True, text=True, encoding="utf-8")
                self.assertNotEqual(p.returncode, 0)
                vs = json.loads((Path(td) / "validation" / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(vs["status"], "TRAIN_FREEZE_MISMATCH")
                self.assertFalse(vs.get("validation_labels_read", False))

    def test_no_nomination_or_validation_fail_or_event_insufficient_no_performance(self):
        self.assertEqual(C.decide_status(False, False), "BLOCKED_DATA")
        self.assertEqual(C.decide_status(True, False), "DISCOVERY_NEGATIVE")
        self.assertEqual(C.decide_status(True, True, None), "TRAIN_NOMINATED_VALIDATION_NOT_RUN")
        self.assertEqual(C.decide_status(True, True, False), "VALIDATION_NOT_CONFIRMED")
        self.assertEqual(C.decide_status(True, True, True, False), "INSUFFICIENT_EVENTS")
        if (OUT / "summary.json").exists():
            s = json.loads((OUT / "summary.json").read_text(encoding="utf-8"))
            nom = json.loads((OUT / "factor_nominations.json").read_text(encoding="utf-8"))
            if not nom["factor_nominations"]:
                self.assertEqual(s["status"], "DISCOVERY_NEGATIVE")
                self.assertFalse(s["performance_executed"])
                self.assertIsNone(s["performance"])
                self.assertEqual(s["b_stage_status"], "NOT_RUN_A_STAGE_NO_NOMINATION")
                vc = json.loads((OUT / "validation_confirmation.json").read_text(encoding="utf-8"))
                self.assertEqual(vc["status"], "NOT_RUN_A_STAGE_NO_NOMINATION")
                self.assertFalse(vc["validation_labels_read"])
                for name in ("signals.csv", "pairs.csv", "exit_audit.csv"):
                    with (OUT / name).open(encoding="utf-8-sig", newline="") as f:
                        self.assertEqual(list(csv.DictReader(f)), [])
            self.assertFalse(s["formal_challenger_authorized"])
            self.assertFalse(s["production_change_authorized"])

    def test_primary_direction_uses_entry_date_mean_not_pooled(self):
        """构造 pooled IC 正、入场日聚簇均 IC 负的样例：不得提名。"""
        import importlib.util
        spec = importlib.util.spec_from_file_location("repair_replay_test_mod", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        events = []
        # date A: 120 events with strong positive relationship (dominates pooled)
        for i in range(120):
            events.append({
                "candidate_code": f"A{i:03d}", "entry_date": "2026-10-20",
                "event_date": "2026-10-21", "forward_close_return_30m": 0.01 * i,
                "repair_ratio": float(i), "up_volume_share": float(i) / 120.0,
                "failed_reclaim_count": -float(i), "new_low_after_confirmation": bool(i % 2),
                "repair_score": float(i), "pop_proxy": False, "board": "其他",
                "old_bull": True,
                "old_ema_trend": 0.0, "old_macd_hist": 0.0, "old_rsi14": 50.0,
                "old_atr_pct": 0.01, "old_vwap_dev": 0.0, "old_vol_ratio": 1.0,
                "attack_F1": 0.0, "attack_F2": 0.0, "attack_F3": 0.0,
                "attack_F4": 0.0, "attack_F5": 0.0, "attack_F6": 0.0,
            })
        # dates B..G: negative IC smaller magnitude; 6 dates => mean negative, pooled positive?
        # pooled still dominated by A; each later date negative
        for j, date in enumerate(["2026-10-21", "2026-10-26", "2026-10-27", "2026-10-30", "2026-11-02"]):
            for i in range(6):
                events.append({
                    "candidate_code": f"B{j}{i:02d}", "entry_date": date,
                    "event_date": "2026-11-03", "forward_close_return_30m": -0.01 * i,
                    "repair_ratio": float(i), "up_volume_share": float(i) / 6.0,
                    "failed_reclaim_count": float(i), "new_low_after_confirmation": False,
                    "repair_score": float(i), "pop_proxy": False, "board": "其他",
                    "old_bull": False,
                    "old_ema_trend": 1.0, "old_macd_hist": 1.0, "old_rsi14": 40.0,
                    "old_atr_pct": 0.01, "old_vwap_dev": 0.0, "old_vol_ratio": 1.0,
                    "attack_F1": 1.0, "attack_F2": 1.0, "attack_F3": 1.0,
                    "attack_F4": 1.0, "attack_F5": 1.0, "attack_F6": 1.0,
                })
        keys = {(e["candidate_code"], e["entry_date"]) for e in events}
        daily = []
        factors, rows, byf, nominated = mod.evaluate_factors(events, keys, daily, C.TRAIN_BLOCKS)
        # R1 pooled positive? check opposite/cluster direction handling
        m = byf["R1_repair_ratio"]
        # R1 entry-date mean IC must be negative due per-date ICs; condition must be false
        self.assertIsNotNone(m["entry_date_mean_ic"])
        self.assertFalse(m["conditions"]["primary_direction_entry_date_mean_matches_expected"])
        self.assertNotIn("R1_repair_ratio", nominated)
        if m["pooled_spearman_ic"] is not None and m["pooled_spearman_ic"] * m["entry_date_mean_ic"] < 0:
            self.assertFalse(m["conditions"]["pooled_and_cluster_not_opposite"])

    def test_required_artifacts_and_deterministic_digest(self):
        if OUT.exists():
            for name in ("config.json", "input_manifest.json", "train_freeze.json",
                         "novelty_audit.csv", "coverage_by_candidate.csv",
                         "repair_episodes.csv", "feature_causality_audit.csv",
                         "repair_state_events.csv", "factor_daily_ic.csv",
                         "factor_summary.csv", "old_signal_overlap.csv",
                         "factor_nominations.json", "validation_confirmation.json",
                         "signals.csv", "pairs.csv", "exit_audit.csv",
                         "summary.json", "decision.md", "experiments.jsonl",
                         "deterministic_digest.txt"):
                self.assertTrue((OUT / name).exists(), name)
            digest = (OUT / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
            self.assertEqual(len(digest), 64)
            cfg = C.config()
            self.assertEqual(C.config_hash(cfg), C.config_hash(C.config()))
            self.assertFalse(cfg["parameter_search"])
            self.assertTrue(cfg["old_indicators_overlap_audit_only"])
            self.assertFalse(cfg["sector_membership_used"])
            # 两个全新进程实际双运行 train，核心产物与摘要一致
            with tempfile.TemporaryDirectory() as td:
                outs = []
                for k in (1, 2):
                    out_dir = Path(td) / f"run{k}"
                    p = subprocess.run(
                        [sys.executable, str(SCRIPT), "--root", str(ROOT),
                         "--stage", "train", "--out", str(out_dir / "train")],
                        capture_output=True, text=True, encoding="utf-8")
                    self.assertEqual(p.returncode, 0, p.stderr[-500:])
                    outs.append(out_dir)
                self.assertEqual(
                    (outs[0] / "deterministic_digest.txt").read_text(encoding="utf-8"),
                    (outs[1] / "deterministic_digest.txt").read_text(encoding="utf-8"))
                for name in ("repair_state_events.csv", "repair_episodes.csv",
                             "factor_summary.csv", "factor_daily_ic.csv",
                             "old_signal_overlap.csv", "factor_nominations.json"):
                    h1 = hashlib.sha256((outs[0] / name).read_bytes()).hexdigest()
                    h2 = hashlib.sha256((outs[1] / name).read_bytes()).hexdigest()
                    self.assertEqual(h1, h2, name)


if __name__ == "__main__":
    unittest.main()
