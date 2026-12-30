# -*- coding: utf-8 -*-
"""板块轮动 × 首次站上5日线（弱转强）策略：核心口径单元测试（离线）。

覆盖：
  · stock_features：回站 / launch（线下天数、回撤）/ 收益字段
  · score_boards：s_breakout2 公式、成分数<20 与风格指数剔除、排序
  · generate_signals：触发条件 + 精选条件（R2: Top5、ret1≥8%、非龙头、60/20日弱≥0.4、
    默认不回避大成交额但可显式开启）
  · 离场：收盘破 MA5 / 盘中阈值=前4日收盘均值
  · run_scan：本地 daily_kline + watchlist 读取端到端（临时目录）
  · 综合情绪分区：弱势/缺失严 R2；平稳 launch 放宽；强势再取消 60/20 日弱过滤
"""
import json
import sys
import tempfile
import unittest
from unittest import mock
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from strategies import sector_rotation_ma5 as S  # noqa: E402


def _weekdays(start, n):
    d = date.fromisoformat(start)
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _feat(**kw):
    base = dict(
        close=10.0, ma5=9.5, ma10=9.4, ma20=9.3, ma60=9.2,
        prev_close=9.6, prev_ma5=9.7, reclaim=False, above_ma5=True, above_ma20=True,
        below_streak_prev=0, dd60=-5.0, ret1=1.0, ret5=1.0, ret20=2.0, ret60=5.0,
        amount=1e8, has_ret60=True,
    )
    base.update(kw)
    return base


class TestStockFeatures(unittest.TestCase):
    def test_reclaim_after_decline(self):
        closes = [20.0 - i * (8.0 / 60.0) for i in range(61)]  # 20 → 12.0 线性下跌
        closes.append(closes[-1] * 1.09)                       # 今日 +9%
        f = S.stock_features(closes, amount=1.2e8)
        self.assertIsNotNone(f)
        self.assertTrue(f["reclaim"])
        self.assertGreaterEqual(f["below_streak_prev"], 5)
        self.assertLessEqual(f["dd60"], -15.0)
        self.assertAlmostEqual(f["ret1"], 9.0, places=2)
        self.assertLess(f["ret60"], 0)
        self.assertEqual(f["amount"], 1.2e8)

    def test_no_reclaim_when_already_above(self):
        closes = [10.0 + i * 0.1 for i in range(70)]
        f = S.stock_features(closes)
        self.assertFalse(f["reclaim"])
        self.assertEqual(f["below_streak_prev"], 0)

    def test_insufficient_bars(self):
        self.assertIsNone(S.stock_features([10.0] * 19))


class TestBoardScore(unittest.TestCase):
    def test_formula_and_eligibility(self):
        df = pd.DataFrame([
            dict(board="A", n=25, b_ret1=3.0, b_ret20=-5.0, b_pct5=90.0, b_pct20=10.0, b_reclaim_frac=50.0),
            dict(board="B", n=22, b_ret1=1.0, b_ret20=2.0, b_pct5=70.0, b_pct20=60.0, b_reclaim_frac=20.0),
            dict(board="C", n=20, b_ret1=0.5, b_ret20=3.0, b_pct5=50.0, b_pct20=50.0, b_reclaim_frac=10.0),
            dict(board="D", n=30, b_ret1=-1.0, b_ret20=5.0, b_pct5=30.0, b_pct20=40.0, b_reclaim_frac=5.0),
            dict(board="SMALL", n=10, b_ret1=9.0, b_ret20=9.0, b_pct5=99.0, b_pct20=99.0, b_reclaim_frac=99.0),
            dict(board="同花顺漂亮100", n=40, b_ret1=9.0, b_ret20=9.0, b_pct5=99.0, b_pct20=99.0, b_reclaim_frac=99.0),
        ])
        out = S.score_boards(df)
        self.assertEqual(list(out["board"]), ["A", "B", "C", "D"])  # SMALL/风格指数被剔除
        self.assertEqual(int(out.loc[0, "board_rank"]), 1)
        # 手工核验 A 的 s_breakout2：4 个合格板块的 pct rank 分别为 0.25/0.5/0.75/1.0
        exp_a = 0.35 * 1.0 + 0.25 * (1.0 - 0.25) + 0.20 * (1.0 - 0.25) + 0.20 * 1.0
        self.assertAlmostEqual(float(out.loc[0, "s_breakout2"]), exp_a, places=9)

    def test_empty(self):
        self.assertTrue(S.score_boards(pd.DataFrame()).empty)


class TestGenerateSignals(unittest.TestCase):
    def _universe(self, cand_overrides=None, avoid_large=None):
        feats, bmap, names = {}, {}, {}
        n_per = 20
        board_specs = {
            "A": dict(ret1=3.0, ret20=5.0, ret60=10.0),
            "B": dict(ret1=1.0, ret20=3.0, ret60=8.0),
            "C": dict(ret1=0.5, ret20=2.0, ret60=6.0),
            "D": dict(ret1=-1.0, ret20=1.0, ret60=4.0),
        }
        code_i = 1
        for b, spec in board_specs.items():
            for k in range(n_per):
                code = f"600{code_i:03d}"; code_i += 1
                f = _feat(ret1=spec["ret1"], ret20=spec["ret20"], ret60=spec["ret60"],
                          reclaim=False, above_ma5=True, above_ma20=True,
                          amount=(1e10 if k < 4 else 1e8))
                feats[code] = f
                bmap[code] = b
                names[code] = f"票{code_i}"
        # A 板块：候选（第2名，历史弱、今日+9%、回站+launch）
        cand = "600019"
        feats[cand].update(dict(
            ret1=9.0, ret20=-5.0, ret60=-10.0, reclaim=True, below_streak_prev=8,
            dd60=-25.0, amount=1e8,
        ))
        # A 板块：龙头（第1名，今日+12%；不满足 launch）
        leader = "600018"
        feats[leader].update(dict(ret1=12.0, ret20=6.0, ret60=12.0, reclaim=True,
                                  below_streak_prev=0, dd60=-3.0, amount=1e8))
        if cand_overrides:
            feats[cand].update(cand_overrides)
        cfg = S.DEFAULT_CONFIG
        if avoid_large is not None:
            cfg = replace(cfg, avoid_large_amount=avoid_large)
        return feats, bmap, names, cfg, cand

    def test_selects_weak_to_strong_non_leader(self):
        feats, bmap, names, cfg, cand = self._universe()
        self.assertEqual(cfg.top_n_boards, 5)
        self.assertEqual(cfg.weak_ret60_pct, 0.4)
        self.assertEqual(cfg.weak_ret20_pct, 0.4)
        self.assertFalse(cfg.avoid_large_amount)
        self.assertTrue(cfg.sentiment_weak_no_entry)
        # v1.10 弱勢区防御子策略默认（避风港核心33 / 20%小预算 / 最多1只 / 仅comp>=40清仓）
        self.assertTrue(cfg.weak_defense_enabled)
        self.assertEqual(len(cfg.weak_defense_core_codes), 33)
        self.assertEqual(cfg.weak_defense_max_positions, 1)
        self.assertAlmostEqual(cfg.weak_defense_slot_pct, 0.20)
        self.assertTrue(cfg.weak_defense_exit_on_comp_recovery)
        self.assertTrue(cfg.weak_defense_ignore_ma5_exit)
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
        self.assertEqual([b["board"] for b in res["top_boards"]][0], "A")
        self.assertEqual(len(res["top_boards"]), 4)  # 4 个板块均落在 Top5 内
        # 显式收紧回 Top3 时只返回 3 个板块（验证 top_n_boards 配置生效）
        res3 = S.generate_signals(feats, bmap, names=names, cfg=replace(cfg, top_n_boards=3))
        self.assertEqual(len(res3["top_boards"]), 3)
        codes = [s["code"] for s in res["signals"]]
        self.assertIn(cand, codes)
        sig = next(s for s in res["signals"] if s["code"] == cand)
        self.assertEqual(sig["rank_ret1_in_board"], 2)
        self.assertGreaterEqual(sig["pct_ret60_in_board"], 0.4)
        self.assertGreaterEqual(sig["pct_ret20_in_board"], 0.4)
        self.assertGreater(sig["pct_amt_in_board"], 0.2)
        # 龙头不满足 launch，不应入选
        self.assertNotIn("600018", codes)

    def test_reject_ret1_below_8(self):
        feats, bmap, names, cfg, cand = self._universe({"ret1": 7.0})
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
        self.assertNotIn(cand, [s["code"] for s in res["signals"]])

    def test_launch_signals_output_for_launch_stage_candidates(self):
        # launch 阶段候选：过 board/reclaim/launch 但未过强精选（strong_ret1_pct=100 阻断）
        feats, bmap, names, cfg, cand = self._universe()
        res = S.generate_signals(feats, bmap, names=names,
                                 cfg=replace(cfg, strong_ret1_pct=100.0))
        self.assertEqual(res["signals"], [])
        launch = res["launch_signals"]
        self.assertIn(cand, [s["code"] for s in launch])
        self.assertNotIn("600018", [s["code"] for s in launch])  # 龙头 launch 不满足
        row = next(s for s in launch if s["code"] == cand)
        self.assertEqual(row["stage"], "launch")
        self.assertGreaterEqual(row["ret1"], 5.0)
        self.assertEqual(res["diagnostics"]["n_launch"], len(launch))
        # 详细未通过原因：被 strong_ret1_pct=100 阻断 → 给出精选·个股涨幅不足
        self.assertTrue(any("精选: 个股当日涨幅" in r and "< 100" in r
                            for r in row["fail_reasons"]))
        # 板块强度阈值抬高 → 触发阶段原因可见
        res_trig = S.generate_signals(feats, bmap, names=names,
                                      cfg=replace(cfg, trigger_board_ret1_pct=99.0))
        self.assertEqual(res_trig["signals"], [])
        row2 = next(s for s in res_trig["launch_signals"] if s["code"] == cand)
        self.assertTrue(any("触发: 板块当日涨幅" in r and "< 99" in r
                            for r in row2["fail_reasons"]))

    def test_reject_leader_rank1(self):
        feats, bmap, names, cfg, cand = self._universe({"ret1": 13.0})
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
        self.assertNotIn(cand, [s["code"] for s in res["signals"]])

    def test_reject_strong_past_60d(self):
        feats, bmap, names, cfg, cand = self._universe({"ret60": 30.0})
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
        self.assertNotIn(cand, [s["code"] for s in res["signals"]])

    def test_reject_strong_past_20d(self):
        feats, bmap, names, cfg, cand = self._universe({"ret20": 30.0})
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
        self.assertNotIn(cand, [s["code"] for s in res["signals"]])

    def test_large_amount_r2_default_allows_but_flag_can_reject(self):
        feats, bmap, names, cfg, cand = self._universe({"amount": 1e12})
        # R2 默认关闭大成交额回避 → 大额票可入选
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
        self.assertIn(cand, [s["code"] for s in res["signals"]])
        # 显式开启回避后应被剔除（其余条件均满足）
        cfg2 = replace(cfg, avoid_large_amount=True)
        res2 = S.generate_signals(feats, bmap, names=names, cfg=cfg2)
        self.assertNotIn(cand, [s["code"] for s in res2["signals"]])

    def test_reject_launch_fail(self):
        for ov in ({"below_streak_prev": 4}, {"dd60": -10.0}):
            feats, bmap, names, cfg, cand = self._universe(ov)
            res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
            self.assertNotIn(cand, [s["code"] for s in res["signals"]])

    def test_board_trigger_relative_mode(self):
        # comp>=40 时 board_trigger_rel 用 板块涨幅 >= 全市场均涨幅 替代绝对 >=2%
        feats, bmap, names, cfg, cand = self._universe()
        cfg_rel = replace(cfg, board_trigger_rel=True)
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg_rel)
        self.assertIn(cand, [s["code"] for s in res["signals"]])
        self.assertTrue(res["diagnostics"]["board_trigger_rel"])
        # 绝对阈值仍生效（默认 R2）
        self.assertFalse(S.generate_signals(feats, bmap, names=names, cfg=cfg)["diagnostics"]["board_trigger_rel"])


class TestSlotAllocation(unittest.TestCase):
    def _cands(self, n=6):
        return [{"code": f"600{i:03d}"} for i in range(1, n + 1)]

    def test_five_slots_each_le_20pct(self):
        orders = S.plan_slot_orders(
            self._cands(6), total_capital=1_000_000, available_cash=1_000_000,
            held_codes=[], prices={f"600{i:03d}": 10.0 for i in range(1, 7)},
        )
        self.assertEqual(len(orders), 5)                      # 最多 5 槽
        self.assertEqual([o["slot"] for o in orders], [1, 2, 3, 4, 5])
        for o in orders:
            self.assertLessEqual(o["pct_of_total"], 20.0)
            self.assertLessEqual(o["total_cost"], o["budget_cap"] + 1e-6)
            self.assertEqual(o["qty"] % 100, 0)
        codes = {o["code"] for o in orders}
        self.assertNotIn("600006", codes)                     # 第 6 个无槽
        self.assertLessEqual(sum(o["total_cost"] for o in orders), 1_000_000)

    def test_cash_constraint_and_lot_rounding(self):
        orders = S.plan_slot_orders(
            self._cands(3), total_capital=1_000_000, available_cash=350_000,
            held_codes=[], prices={f"600{i:03d}": 10.0 for i in range(1, 4)},
        )
        self.assertEqual(len(orders), 2)
        self.assertLessEqual(orders[0]["pct_of_total"], 20.0)
        self.assertLessEqual(orders[0]["total_cost"] + orders[1]["total_cost"], 350_000)
        self.assertLessEqual(orders[1]["total_cost"], 200_000)

    def test_existing_positions_occupy_slots_and_no_duplicate(self):
        orders = S.plan_slot_orders(
            self._cands(6), total_capital=1_000_000, available_cash=1_000_000,
            held_codes=["600001", "600002"], prices={f"600{i:03d}": 10.0 for i in range(1, 7)},
            used_slots={"600001": 3, "600002": 5},
        )
        self.assertEqual(len(orders), 3)
        self.assertEqual([o["slot"] for o in orders], [1, 2, 4])
        self.assertNotIn("600001", [o["code"] for o in orders])
        self.assertNotIn("600002", [o["code"] for o in orders])

    def test_skip_unaffordable_lot(self):
        orders = S.plan_slot_orders(
            self._cands(2), total_capital=1_000_000, available_cash=1_000_000,
            held_codes=[], prices={"600001": 3000.0, "600002": 10.0},
        )
        self.assertEqual([o["code"] for o in orders], ["600002"])

    def test_min_fill_ratio_skips_fragment_slot(self):
        # 可用现金 350k，槽上限 200k：第 1 槽 200k，第 2 槽仅 150k(>=50% 半槽)可开；不足半槽则跳过
        orders = S.plan_slot_orders(
            self._cands(3), total_capital=1_000_000, available_cash=260_000,
            held_codes=[], prices={f"600{i:03d}": 10.0 for i in range(1, 4)},
        )
        # 第1槽 200k 后剩 60k < 0.5*200k → 不再开碎仓
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["code"], "600001")
        # 默认允许 >=半槽：150k 可开第2槽
        orders2 = S.plan_slot_orders(
            self._cands(3), total_capital=1_000_000, available_cash=350_000,
            held_codes=[], prices={f"600{i:03d}": 10.0 for i in range(1, 4)},
        )
        self.assertEqual(len(orders2), 2)

    def test_no_slot_when_full(self):
        orders = S.plan_slot_orders(
            self._cands(2), total_capital=1_000_000, available_cash=1_000_000,
            held_codes=["600101", "600102", "600103", "600104", "600105"],
            prices={"600001": 10.0, "600002": 10.0},
        )
        self.assertEqual(orders, [])

    def test_max_per_board_cap_four(self):
        cands = [{"code": f"600{i:03d}", "board": "A"} for i in range(1, 6)]
        cands.append({"code": "600006", "board": "B"})
        prices = {c["code"]: 10.0 for c in cands}
        orders = S.plan_slot_orders(
            cands, total_capital=1_000_000, available_cash=1_000_000,
            held_codes=[], prices=prices, max_per_board=4,
        )
        self.assertEqual(len(orders), 5)
        self.assertEqual([o["code"] for o in orders[:4]], ["600001", "600002", "600003", "600004"])
        self.assertEqual(orders[4]["code"], "600006")  # 第 5 个 A 板被 cap4 跳过，改买 B 板

    def test_max_per_board_counts_held_boards(self):
        cands = [{"code": "600001", "board": "A"}, {"code": "600002", "board": "A"},
                 {"code": "600003", "board": "A"}]
        orders = S.plan_slot_orders(
            cands, total_capital=1_000_000, available_cash=1_000_000,
            held_codes=["600101"], prices={c["code"]: 10.0 for c in cands},
            board_map={"600101": "A"}, max_per_board=4,
        )
        # 已持 1 只 A 板 → 还能买 3 只 A(总4)；全候选均 A，允许3
        self.assertEqual([o["code"] for o in orders], ["600001", "600002", "600003"])
        cands2 = cands + [{"code": "600004", "board": "A"}, {"code": "600005", "board": "A"}]
        orders2 = S.plan_slot_orders(
            cands2, total_capital=1_000_000, available_cash=1_000_000,
            held_codes=["600101", "600102", "600103"], prices={c["code"]: 10.0 for c in cands2},
            board_map={"600101": "A", "600102": "A", "600103": "A"}, max_per_board=4,
        )
        # 已持 3 只 A → 只能再买 1 只 A
        self.assertEqual([o["code"] for o in orders2], ["600001"])

    def test_audit_explains_slot_selection_and_unfilled_reasons(self):
        """2026-12-29：audit 标注哪几只占槽、其余为什么没占上（不改返回/不改下单）。"""
        # 6 只候选 / 5 槽 → 前 5 只占槽、第 6 只 slots_full
        cands = [{"code": f"60000{i}", "board": f"B{i}"} for i in range(1, 7)]
        prices = {c["code"]: 10.0 for c in cands}
        audit = {}
        orders = S.plan_slot_orders(cands, total_capital=1_000_000, available_cash=1_000_000,
                                    held_codes=[], prices=prices, audit=audit)
        self.assertEqual([o["code"] for o in orders], ["600001", "600002", "600003", "600004", "600005"])
        self.assertEqual([o["slot"] for o in orders], [1, 2, 3, 4, 5])
        self.assertTrue(audit["600001"]["selected"])
        self.assertEqual(audit["600001"]["slot"], 1)
        self.assertEqual(audit["600001"]["status"], "slot_selected")
        self.assertFalse(audit["600006"]["selected"])
        self.assertEqual(audit["600006"]["status"], "slots_full")
        self.assertIn("槽位已满", audit["600006"]["reason"])
        # 同板块上限 / 已持有 / 买不起 1 手 / 现金不足半槽
        c2 = [{"code": "600011", "board": "A"}, {"code": "600012", "board": "A"},
              {"code": "600013", "board": "C"}, {"code": "600014", "board": "C"}]
        a2 = {}
        S.plan_slot_orders(c2, total_capital=1_000_000, available_cash=1_000_000,
                           held_codes=["600099"], prices={c["code"]: 10.0 for c in c2},
                           board_map={"600099": "Z"}, max_per_board=1, audit=a2)
        self.assertTrue(a2["600011"]["selected"])
        self.assertEqual(a2["600012"]["status"], "board_cap")
        self.assertIn("单板块上限", a2["600012"]["reason"])
        a3 = {}
        S.plan_slot_orders([{"code": "600099"}], total_capital=1_000_000,
                           available_cash=1_000_000, held_codes=["600099"],
                           prices={"600099": 10.0}, audit=a3)
        self.assertEqual(a3["600099"]["status"], "already_held")
        a4 = {}
        S.plan_slot_orders([{"code": "600021"}], total_capital=1_000_000,
                           available_cash=50_000, held_codes=[],
                           prices={"600021": 10.0}, audit=a4)
        self.assertEqual(a4["600021"]["status"], "cash_low")
        a5 = {}
        S.plan_slot_orders([{"code": "600031"}], total_capital=1_000_000,
                           available_cash=1_000_000, held_codes=[],
                           prices={"600031": 3000.0}, audit=a5)
        self.assertEqual(a5["600031"]["status"], "cannot_afford")


class TestExit(unittest.TestCase):
    def test_exit_on_close(self):
        self.assertTrue(S.exit_on_close([10, 10, 10, 10, 9.5]))
        self.assertFalse(S.exit_on_close([10, 10, 10, 10, 10.5]))
        self.assertFalse(S.exit_on_close([10, 10]))

    def test_intraday_threshold(self):
        prev = [10.0, 11.0, 12.0, 13.0]
        self.assertAlmostEqual(S.intraday_exit_level(prev), 11.5)
        self.assertTrue(S.should_exit_intraday(11.4, prev))
        self.assertFalse(S.should_exit_intraday(11.5, prev))


class TestSentimentRelax(unittest.TestCase):
    def test_zone_and_config(self):
        cfg = S.DEFAULT_CONFIG
        # R2 基线：Top5 / launch 5,-15 / weak .4 / 不回避大额
        self.assertEqual(cfg.top_n_boards, 5)
        self.assertEqual(cfg.launch_below_days, 5)
        self.assertEqual(cfg.launch_dd60_pct, -15.0)
        self.assertEqual(cfg.weak_ret60_pct, 0.4)
        self.assertFalse(cfg.avoid_large_amount)
        self.assertTrue(cfg.sentiment_weak_no_entry)
        # v1.10 弱勢区防御子策略默认（避风港核心33 / 20%小预算 / 最多1只 / 仅comp>=40清仓）
        self.assertTrue(cfg.weak_defense_enabled)
        self.assertEqual(len(cfg.weak_defense_core_codes), 33)
        self.assertEqual(cfg.weak_defense_max_positions, 1)
        self.assertAlmostEqual(cfg.weak_defense_slot_pct, 0.20)
        self.assertTrue(cfg.weak_defense_exit_on_comp_recovery)
        self.assertTrue(cfg.weak_defense_ignore_ma5_exit)
        # 缺失 / 弱势：维持 R2 严格
        for comp in (None, 30.0, 39.99):
            c = S.config_for_sentiment(comp, cfg)
            self.assertEqual((c.launch_below_days, c.launch_dd60_pct, c.weak_ret60_pct, c.weak_ret20_pct),
                             (5, -15.0, 0.4, 0.4))
            self.assertEqual(S.sentiment_zone(comp, cfg), "missing" if comp is None else "weak")
        # 平稳（40~60）：launch>=2日 & dd<=-10%、weak 0.2/0.2、板块仍绝对 b_ret1>=2%
        c = S.config_for_sentiment(50.0, cfg)
        self.assertEqual(S.sentiment_zone(50.0, cfg), "stable")
        self.assertEqual((c.launch_below_days, c.launch_dd60_pct), (2, -10.0))
        self.assertEqual((c.weak_ret60_pct, c.weak_ret20_pct), (0.2, 0.2))
        self.assertFalse(c.board_trigger_rel)
        # 强势（>=60）：v1.12 strong_weak40 恢复 R2 弱过滤 0.4/0.4，launch 仍放宽
        c = S.config_for_sentiment(70.0, cfg)
        self.assertEqual(S.sentiment_zone(70.0, cfg), "strong")
        self.assertEqual((c.launch_below_days, c.launch_dd60_pct), (2, -10.0))
        self.assertEqual((c.weak_ret60_pct, c.weak_ret20_pct), (0.4, 0.4))
        self.assertFalse(c.board_trigger_rel)
        # 关闭开关 → 永远严格
        off = replace(cfg, sentiment_relax_enabled=False)
        c = S.config_for_sentiment(70.0, off)
        self.assertEqual((c.launch_below_days, c.weak_ret60_pct, c.board_trigger_rel), (5, 0.4, False))

    def test_load_composite_temp(self):
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "comp.json"
            fp.write_text(json.dumps({
                "2026-11-27": {"comp": 53.3, "sent_ma": 67.8},
                "2026-11-26": {"comp": 34.1},
                "2026-11-25": {"comp": None},
            }), encoding="utf-8")
            m = S.load_composite_temp(fp)
            self.assertEqual(m, {"2026-11-27": 53.3, "2026-11-26": 34.1})
            self.assertEqual(S.load_composite_temp(Path(td) / "missing.json"), {})


class TestWeakDefense(unittest.TestCase):
    def test_generate_weak_defense_signals_only_core33_reclaim(self):
        feats = {
            "601398": {"reclaim": True, "ret1": 2.1, "vol20": 12.0, "close": 5.6, "ret5": 1.0,
                       "ret20": 2.0, "ret60": 3.0, "below_streak_prev": 4, "dd60": -12.0},
            "601939": {"reclaim": True, "ret1": 4.5, "vol20": 18.0, "close": 6.1, "ret5": 2.0,
                       "ret20": 3.0, "ret60": 4.0, "below_streak_prev": 6, "dd60": -18.0},
            "600000": {"reclaim": True, "ret1": 9.9, "vol20": 5.0, "close": 8.0, "ret5": 3.0,
                       "ret20": 4.0, "ret60": 5.0, "below_streak_prev": 5, "dd60": -20.0},
            "600900": {"reclaim": False, "ret1": 3.0, "vol20": 8.0, "close": 30.0, "ret5": 0.0,
                       "ret20": 0.0, "ret60": 0.0, "below_streak_prev": 2, "dd60": -10.0},
        }
        bmap = {"601398": "金融", "601939": "金融", "600000": "金融", "600900": "电力"}
        names = {"601398": "工商银行", "601939": "建设银行", "600000": "浦发银行", "600900": "长江电力"}
        sigs = S.generate_weak_defense_signals(feats, bmap, names=names)
        # v1.11：核心33内按 20日波动率 vol20 升序（低波优先），同波再 ret1 降序；非核心33(600000)剔除
        self.assertEqual([x["code"] for x in sigs], ["601398", "601939"])
        self.assertTrue(all(x["strategy"] == "defense_weak" and x["defense"] for x in sigs))
        self.assertEqual(sigs[0]["name"], "工商银行")
        self.assertEqual(sigs[0]["board"], "金融")
        self.assertEqual(sigs[0]["vol20"], 12.0)
        # vol20 缺失回落按 ret1 排序（不崩溃）
        f2 = {k: dict(v) for k, v in feats.items()}
        f2["601398"].pop("vol20", None)
        sigs2 = S.generate_weak_defense_signals(f2, bmap, names=names)
        self.assertEqual(sigs2[0]["code"], "601939")   # 601398 vol20 缺失置后

    def test_weak_zone_run_scan_uses_defense_and_flags(self):
        # 直接 mock load_features_asof/composite：验证弱势区主策略暂停但防御候选被输出
        feats = {
            "601398": {"reclaim": True, "ret1": 2.1, "vol20": 12.0, "close": 5.6, "ret5": 1.0,
                       "ret20": 2.0, "ret60": 3.0, "below_streak_prev": 4, "dd60": -12.0},
            "601939": {"reclaim": True, "ret1": 4.5, "vol20": 18.0, "close": 6.1, "ret5": 2.0,
                       "ret20": 3.0, "ret60": 4.0, "below_streak_prev": 6, "dd60": -18.0},
        }
        bmap = {"601398": "金融", "601939": "金融"}
        names = {"601398": "工商银行", "601939": "建设银行"}
        with tempfile.TemporaryDirectory() as td:
            comp_fp = Path(td) / "comp.json"
            comp_fp.write_text(json.dumps({"2026-12-25": {"comp": 22.2}}), encoding="utf-8")
            with mock.patch.object(S, "load_features_asof", return_value=(feats, bmap, names, "2026-12-25")):
                res = S.run_scan("2026-12-25", daily_dir=td, watchlist_path=Path(td) / "wl.json",
                                 composite_temp_path=comp_fp)
            self.assertTrue(res["sentiment"]["weak_paused"])
            self.assertTrue(res["sentiment"]["weak_defense_active"])
            self.assertEqual([s["code"] for s in res["signals"]], ["601398"])  # v1.11 lowvol20 优先 + max_positions=1
            self.assertEqual(res["signals"][0]["strategy"], "defense_weak")
            self.assertEqual(res["diagnostics"]["n_defense_candidates"], 2)
            # 2026-12-29：弱势区仍保留主策略（进攻）参考候选（此处特征不满足 R2 严格，空）
            self.assertIn("offensive_signals", res)
            self.assertEqual(res["offensive_signals"], [])
            self.assertEqual(res["diagnostics"]["n_offensive"], 0)
            # launch_signals 同样必须存在（空列表=真实为空，区别于旧版缺字段）
            self.assertIn("launch_signals", res)
            self.assertEqual(res["launch_signals"], [])
            # 关闭防御 → 弱势区无信号
            cfg2 = replace(S.DEFAULT_CONFIG, weak_defense_enabled=False)
            with mock.patch.object(S, "load_features_asof", return_value=(feats, bmap, names, "2026-12-25")):
                res2 = S.run_scan("2026-12-25", daily_dir=td, watchlist_path=Path(td) / "wl.json",
                                  cfg=cfg2, composite_temp_path=comp_fp)
            self.assertEqual(res2["signals"], [])
            self.assertFalse(res2["sentiment"]["weak_defense_active"])


    def test_weak_defense_candidate_full_list_keeps_all_six(self):
        """任务书 C：6 条防御候选完整保留，正式 signals 仍只截取 Top1。"""
        core = list(S.DEFENSE_CORE33[:6])
        feats = {}
        for i, code in enumerate(core):
            feats[code] = {"reclaim": True, "ret1": 3.0 - i * 0.1, "vol20": 10.0 + i,
                           "close": 10.0, "ret5": 1.0, "ret20": 2.0, "ret60": 3.0,
                           "below_streak_prev": 4, "dd60": -12.0}
        bmap = {c: "金融" for c in core}
        names = {c: f"防御{i+1}" for i, c in enumerate(core)}
        with tempfile.TemporaryDirectory() as td:
            comp_fp = Path(td) / "comp.json"
            comp_fp.write_text(json.dumps({"2026-12-25": {"comp": 22.2}}), encoding="utf-8")
            with mock.patch.object(S, "load_features_asof",
                                   return_value=(feats, bmap, names, "2026-12-25")):
                res = S.run_scan("2026-12-25", daily_dir=td, watchlist_path=Path(td) / "wl.json",
                                 composite_temp_path=comp_fp)
        self.assertEqual(len(res["signals"]), 1)
        self.assertEqual(res["signals"][0]["code"], core[0])
        self.assertEqual(res["diagnostics"]["n_defense_candidates"], 6)
        full = res["weak_defense_candidate_list"]
        self.assertEqual(len(full), 6)
        self.assertEqual([x["code"] for x in full], core)
        self.assertEqual([x["rank"] for x in full], [1, 2, 3, 4, 5, 6])
        self.assertTrue(full[0]["selected"])
        self.assertIsNone(full[0]["not_selected_reason"])
        for x in full[1:]:
            self.assertFalse(x["selected"])
            self.assertIn("未进 Top1", x["not_selected_reason"])
        self.assertEqual(res["sentiment"]["weak_defense_candidates"], 6)

class TestSentimentBlockedMarking(unittest.TestCase):
    """2026-12-29：除综合情绪条件外全部满足、本应入选但被情绪条件拦下的股票标注。"""

    def _run(self, comp, cand_overrides, cfg=None):
        feats, bmap, names, _cfg, cand = TestGenerateSignals()._universe(cand_overrides)
        if cfg is None:
            cfg = S.DEFAULT_CONFIG
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "comp.json"
            fp.write_text(json.dumps({"2026-12-28": {"comp": comp}}), encoding="utf-8")
            with mock.patch.object(S, "load_features_asof",
                                   return_value=(feats, bmap, names, "2026-12-28")):
                res = S.run_scan("2026-12-28", daily_dir=td,
                                 watchlist_path=Path(td) / "wl.json",
                                 cfg=cfg, composite_temp_path=fp)
        return res, cand

    def test_weak_zone_marks_sentiment_only_blocked(self):
        # 线下仅 4 日（<严格 R2 的 5 日）但满足平稳区放宽（>=2 日）且回撤 <= -10%：
        # 严格口径不入选（不在 offensive_signals），但“除综合情绪外已满足”→ 标注 blocked_by_sentiment
        # 关闭 weak_offense 保持旧“只标注不买”口径对照
        res, cand = self._run(25.0, {"below_streak_prev": 4, "dd60": -20.0},
                              cfg=replace(S.DEFAULT_CONFIG, weak_offense_enabled=False))
        self.assertTrue(res["sentiment"]["weak_paused"])
        self.assertNotIn(cand, [s["code"] for s in res["offensive_signals"]])
        row = next(s for s in res["sentiment_blocked_signals"] if s["code"] == cand)
        self.assertEqual(row["stage"], "sentiment_blocked")
        self.assertTrue(row["blocked_by_sentiment"])
        self.assertFalse(row["selected"])
        self.assertEqual(row["select_status"], "blocked_by_sentiment")
        self.assertIn("综合情绪条件未过", row["sentiment_reason"])
        # 严格 R2 口径下未过的具体项（便于 UI 说明“为何除情绪外都满足”）
        self.assertTrue(any("launch:" in x for x in row["strict_fail_reasons"]))
        self.assertGreaterEqual(res["diagnostics"]["n_sentiment_blocked"], 1)
        # 弱势区实际下单仍只有防御信号（若命中核心33），进攻参考候选不得混入 signals
        self.assertTrue(all(s.get("strategy") == "defense_weak" for s in res["signals"]))
        self.assertNotIn(cand, [s["code"] for s in res["signals"]])

    def test_weak_zone_strict_pass_also_marked_blocked(self):
        # 满足严格 R2（线下 8 日）→ 在 offensive_signals 中，但弱势区仍只被情绪闸门拦下
        res, cand = self._run(25.0, {"below_streak_prev": 8, "dd60": -25.0})
        row = next(s for s in res["offensive_signals"] if s["code"] == cand)
        self.assertFalse(row["selected"])
        self.assertTrue(row["blocked_by_sentiment"])
        self.assertEqual(row["select_status"], "blocked_by_sentiment")
        self.assertIn("综合情绪条件未过", row["sentiment_reason"])
        lrow = next(s for s in res["launch_signals"] if s["code"] == cand)
        self.assertTrue(lrow["blocked_by_sentiment"])
        self.assertFalse(lrow["selected"])

    def test_weak_zone_relaxed_green_row_bought_as_weak_offense(self):
        """2026-12-30 v1.13：弱势区仅放松宽(relaxed_only)+mkt_ok 信号，按保守仓 weak_offense 买入。"""
        res, cand = self._run(25.0, {"below_streak_prev": 4, "dd60": -20.0})
        self.assertTrue(res["sentiment"]["weak_paused"])
        self.assertTrue(res["sentiment"]["weak_offense_enabled"])
        self.assertTrue(res["sentiment"]["weak_offense_active"])
        self.assertEqual(res["sentiment"]["weak_offense_max_positions"], 1)
        self.assertAlmostEqual(res["sentiment"]["weak_offense_slot_pct"], 0.05)
        self.assertEqual([s["code"] for s in res["weak_offense_signals"]], [cand])
        sig = res["signals"][-1]
        self.assertEqual(sig["code"], cand)
        self.assertEqual(sig["strategy"], "weak_offense")
        self.assertFalse(sig["defense"])
        self.assertTrue(sig["relaxed_only"])
        self.assertTrue(sig["selected"])
        self.assertEqual(res["diagnostics"]["weak_offense_signals"], 1)
        row = next(s for s in res["sentiment_blocked_signals"] if s["code"] == cand)
        self.assertTrue(row["selected"])
        self.assertFalse(row["blocked_by_sentiment"])
        self.assertEqual(row["select_status"], "selected")

    def test_weak_zone_strict_r2_not_bought_as_weak_offense(self):
        """严格 R2 弱势信号（均益为负）即使严格通过也只标注，不进入 weak_offense。"""
        res, cand = self._run(25.0, {"below_streak_prev": 8, "dd60": -25.0})
        self.assertEqual(res["weak_offense_signals"], [])
        self.assertFalse(res["sentiment"]["weak_offense_active"])
        off = next(s for s in res["offensive_signals"] if s["code"] == cand)
        self.assertEqual(off["select_status"], "blocked_by_sentiment")
        self.assertNotIn(cand, [s["code"] for s in res["signals"]])

    def test_weak_zone_weak_offense_requires_mkt_up_guard(self):
        cfg = replace(S.DEFAULT_CONFIG, sentiment_relax_mkt_min=100.0)
        res, cand = self._run(25.0, {"below_streak_prev": 4, "dd60": -20.0}, cfg=cfg)
        self.assertEqual(res["weak_offense_signals"], [])
        self.assertFalse(res["sentiment"]["weak_offense_active"])
        row = next(s for s in res["sentiment_blocked_signals"] if s["code"] == cand)
        self.assertEqual(row["select_status"], "blocked_by_sentiment")

    def test_stable_zone_marks_selected(self):
        res, cand = self._run(50.0, {"below_streak_prev": 4, "dd60": -20.0})
        self.assertFalse(res["sentiment"]["weak_paused"])
        codes = [s["code"] for s in res["signals"]]
        self.assertIn(cand, codes)
        row = next(s for s in res["offensive_signals"] if s["code"] == cand)
        self.assertTrue(row["selected"])
        self.assertEqual(row["select_status"], "selected")
        self.assertFalse(row["blocked_by_sentiment"])
        self.assertIsNone(row["sentiment_reason"])
        self.assertEqual(res["sentiment_blocked_signals"], [])
        self.assertGreaterEqual(res["diagnostics"]["n_selected"], 1)


class TestEndToEndScan(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.daily = self.root / "daily_kline"; self.daily.mkdir()
        self.days = _weekdays("2026-09-01", 65)
        # 4 个板块 ×20 只；A 板块：候选 600019（先跌后+9%回站），其余稳步小涨
        wl = {}
        for bi, (board, drift) in enumerate([
            ("A", 0.002), ("B", 0.0005), ("C", 0.0002), ("D", -0.0005),
        ]):
            for k in range(20):
                code = f"600{bi * 20 + k + 1:03d}"
                wl[code] = {"name": f"{board}{k}", "category1": board}
                if code == "600019":
                    # A 板块候选：60 日线性下跌 + 今日 +9%（回站+launch+历史相对弱）
                    closes = [20.0 - i * (8.0 / 60.0) for i in range(64)]
                    closes.append(closes[-1] * 1.09)
                else:
                    closes = [10.0 * (1.0 + drift) ** i for i in range(65)]
                    if bi == 0:
                        closes[-1] = closes[-2] * (1.12 if code == "600018" else 1.03)
                    elif bi == 1:
                        closes[-1] = closes[-2] * 1.01
                    elif bi == 2:
                        closes[-1] = closes[-2] * 1.005
                    else:
                        closes[-1] = closes[-2] * 0.99
                rows = []
                for d, c in zip(self.days, closes):
                    amt = 1e10 if (bi == 0 and k < 4) else 5e7
                    rows.append({"date": d, "open": c, "high": c, "low": c, "close": round(c, 4),
                                 "volume": 1e5, "amount": amt})
                (self.daily / f"{code}.json").write_text(
                    json.dumps({"rows": rows}, ensure_ascii=False), encoding="utf-8")
        # 一只非 watchlist 文件应被忽略
        (self.daily / "600999.json").write_text(json.dumps({"rows": []}), encoding="utf-8")
        self.wl = self.root / "watchlist.json"
        self.wl.write_text(json.dumps(wl, ensure_ascii=False), encoding="utf-8")

    def test_run_scan(self):
        comp_fp = self.root / "comp_weak.json"
        comp_fp.write_text(json.dumps({self.days[-1]: {"comp": 25.0}}), encoding="utf-8")
        res = S.run_scan(self.days[-1], daily_dir=self.daily, watchlist_path=self.wl,
                         min_history_bars=60, composite_temp_path=comp_fp)
        self.assertEqual(res["as_of"], self.days[-1])
        self.assertEqual([b["board"] for b in res["top_boards"]][0], "A")
        self.assertEqual(res["sentiment"]["zone"], "weak")
        self.assertFalse(res["sentiment"]["relax_applied"])
        self.assertTrue(res["sentiment"]["weak_paused"])
        # v1.9：弱势区 comp<40 暂停新开仓
        self.assertEqual(res["signals"], [])
        self.assertTrue(res["diagnostics"]["weak_paused"])
        self.assertEqual(res["diagnostics"]["n_final"], 0)
        # 2026-12-29：弱势区实际不下单，但按进攻策略（R2 严格口径）选出的股票仍需输出供 UI 参考
        off_codes = [s["code"] for s in res["offensive_signals"]]
        self.assertIn("600019", off_codes)
        self.assertNotIn("600018", off_codes)
        self.assertEqual(res["diagnostics"]["n_offensive"], len(res["offensive_signals"]))
        # launch 阶段候选（启动前提）也随扫描输出，供 UI 标注 launch
        launch_codes = [s["code"] for s in res["launch_signals"]]
        self.assertIn("600019", launch_codes)
        self.assertNotIn("600018", launch_codes)
        lrow = next(s for s in res["launch_signals"] if s["code"] == "600019")
        self.assertEqual(lrow["stage"], "launch")
        self.assertEqual(res["diagnostics"]["n_launch"], len(res["launch_signals"]))
        # 关闭弱势暂停开关 → 仍按 R2 严格要求产出信号
        cfg_np = replace(S.DEFAULT_CONFIG, sentiment_weak_no_entry=False)
        res_np = S.run_scan(self.days[-1], daily_dir=self.daily, watchlist_path=self.wl,
                            cfg=cfg_np, min_history_bars=60, composite_temp_path=comp_fp)
        codes = [s["code"] for s in res_np["signals"]]
        self.assertIn("600019", codes)
        self.assertNotIn("600018", codes)  # 龙头不满足 launch
        self.assertFalse(res_np["sentiment"]["weak_paused"])
        # 非弱势时进攻参考与信号一致
        self.assertEqual([s["code"] for s in res_np["offensive_signals"]], codes)
        f = res_np["diagnostics"]
        self.assertGreater(f["n_trigger"], 0)
        self.assertEqual(f["n_final"], len(res_np["signals"]))
        # 强势情绪：配置放宽并在结果里可见
        comp_fp.write_text(json.dumps({self.days[-1]: {"comp": 70.0}}), encoding="utf-8")
        res2 = S.run_scan(self.days[-1], daily_dir=self.daily, watchlist_path=self.wl,
                          min_history_bars=60, composite_temp_path=comp_fp)
        self.assertEqual(res2["sentiment"]["zone"], "strong")
        self.assertTrue(res2["sentiment"]["relax_applied"])
        self.assertEqual(res2["sentiment"]["launch_below_days"], 2)
        self.assertEqual(res2["sentiment"]["weak_ret60_pct"], 0.4)
        self.assertEqual(res2["sentiment"]["weak_ret20_pct"], 0.4)
        self.assertFalse(res2["sentiment"]["board_trigger_rel"])
        self.assertTrue(res2["sentiment"]["require_mkt_up"])
        self.assertEqual(res2["sentiment"]["mkt_min"], 0.0)
        for sig in res2["signals"]:
            self.assertIn("relaxed_only", sig)
            self.assertIn("core", sig)
        self.assertTrue(all("core" in s for s in res2["signals"]))
        self.assertFalse(res2["sentiment"]["weak_paused"])

    def test_stale_code_excluded(self):
        # 把候选最后一根日期改成昨日 → 不应进入当日特征/信号
        fp = self.daily / "600019.json"
        d = json.loads(fp.read_text(encoding="utf-8"))
        d["rows"][-1]["date"] = self.days[-2]
        fp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        res = S.run_scan(self.days[-1], daily_dir=self.daily, watchlist_path=self.wl, min_history_bars=60)
        self.assertNotIn("600019", [s["code"] for s in res["signals"]])


class TestFormingNotReady(unittest.TestCase):
    """F5：当日 forming 行不得进入板块收盘特征，run_scan 明确 not_ready。"""

    def test_forming_today_excluded_and_scan_not_ready(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); daily = root / "daily"; daily.mkdir()
            day = date(2026, 12, 30)
            rows = []
            for i in range(250):
                dt = day - timedelta(days=249 - i)
                rows.append({"date": dt.isoformat(), "close": 10.0 + i * 0.01,
                             "volume": 10000, "amount": 10000000.0})
            (daily / "600001.json").write_text(json.dumps(
                {"rows": rows, "forming": [day.isoformat()]}, ensure_ascii=False), encoding="utf-8")
            wl = root / "wl.json"
            wl.write_text(json.dumps({"600001": {"category": "银行", "name": "测试银行"}},
                                     ensure_ascii=False), encoding="utf-8")
            diag = {}
            feats, _b, _n, used = S.load_features_asof(
                day.isoformat(), daily_dir=daily, watchlist_path=wl, diagnostics=diag)
            self.assertEqual(used, day.isoformat())
            self.assertEqual(feats, {}, "forming 当日行不得进入特征")
            self.assertTrue(diag.get("not_ready"))
            self.assertIn("600001", diag.get("forming_codes") or [])
            # run_scan 公开返回明确 not_ready/forming，不输出信号
            res = S.run_scan(day.isoformat(), daily_dir=daily, watchlist_path=wl,
                             composite_temp_path=root / "comp.json")
            self.assertFalse(res.get("input_ready"))
            self.assertEqual(res.get("input_status"), "not_ready_forming")
            self.assertEqual(res.get("forming_codes"), ["600001"])
            self.assertEqual(res.get("signals"), [])
            self.assertEqual(res.get("weak_defense_candidate_list"), [])

    def test_partial_forming_blocks_entire_section_publish(self):
        """部分股票 forming 时不得用其余股票发布貌似完整的当日截面。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); daily = root / "daily"; daily.mkdir()
            day = date(2026, 12, 30)
            rows_f = []
            for i in range(250):
                dt = day - timedelta(days=249 - i)
                close = 10.0 + i * 0.01
                rows_f.append({"date": dt.isoformat(), "close": close,
                               "volume": 10000, "amount": 10000000.0})
            rows_ok = [dict(r, close=r["close"] * 1.1) for r in rows_f]
            (daily / "600001.json").write_text(json.dumps(
                {"rows": rows_f, "forming": [day.isoformat()]}, ensure_ascii=False), encoding="utf-8")
            (daily / "600002.json").write_text(json.dumps(
                {"rows": rows_ok, "forming": []}, ensure_ascii=False), encoding="utf-8")
            wl = root / "wl.json"
            wl.write_text(json.dumps({"600001": {"category": "银行", "name": "A"},
                                      "600002": {"category": "银行", "name": "B"}},
                                     ensure_ascii=False), encoding="utf-8")
            diag = {}
            feats, _b, _n, used = S.load_features_asof(
                day.isoformat(), daily_dir=daily, watchlist_path=wl, diagnostics=diag)
            self.assertEqual(used, day.isoformat())
            self.assertIn("600002", feats)
            self.assertNotIn("600001", feats)
            self.assertTrue(diag.get("not_ready"))
            res = S.run_scan(day.isoformat(), daily_dir=daily, watchlist_path=wl,
                             composite_temp_path=root / "comp.json")
            self.assertFalse(res.get("input_ready"))
            self.assertEqual(res.get("input_status"), "not_ready_forming")
            self.assertIn("600001", res.get("forming_codes") or [])
            self.assertEqual(res.get("signals"), [])

    def test_forming_cleared_allows_normal_scan(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); daily = root / "daily"; daily.mkdir()
            day = date(2026, 12, 30)
            rows = []
            for i in range(250):
                dt = day - timedelta(days=249 - i)
                rows.append({"date": dt.isoformat(), "close": 10.0 + i * 0.01,
                             "volume": 10000, "amount": 10000000.0})
            (daily / "600001.json").write_text(json.dumps(
                {"rows": rows, "forming": []}, ensure_ascii=False), encoding="utf-8")
            wl = root / "wl.json"
            wl.write_text(json.dumps({"600001": {"category": "银行", "name": "测试银行"}},
                                     ensure_ascii=False), encoding="utf-8")
            diag = {}
            feats, _b, _n, used = S.load_features_asof(
                day.isoformat(), daily_dir=daily, watchlist_path=wl, diagnostics=diag)
            self.assertEqual(used, day.isoformat())
            self.assertIn("600001", feats)
            self.assertFalse(diag.get("not_ready"))


if __name__ == "__main__":
    unittest.main()
