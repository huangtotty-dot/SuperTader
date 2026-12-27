# -*- coding: utf-8 -*-
"""板块轮动 × 首次站上5日线（弱转强）策略：核心口径单元测试（离线）。

覆盖：
  · stock_features：回站 / launch（线下天数、回撤）/ 收益字段
  · score_boards：s_breakout2 公式、成分数<20 与风格指数剔除、排序
  · generate_signals：触发条件 + 精选条件（ret1≥8%、非龙头、60/20日弱、回避大成交额前20%）
  · 离场：收盘破 MA5 / 盘中阈值=前4日收盘均值
  · run_scan：本地 daily_kline + watchlist 读取端到端（临时目录）
"""
import json
import sys
import tempfile
import unittest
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
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
        self.assertEqual([b["board"] for b in res["top_boards"]][0], "A")
        codes = [s["code"] for s in res["signals"]]
        self.assertIn(cand, codes)
        sig = next(s for s in res["signals"] if s["code"] == cand)
        self.assertEqual(sig["rank_ret1_in_board"], 2)
        self.assertGreaterEqual(sig["pct_ret60_in_board"], 0.6)
        self.assertGreaterEqual(sig["pct_ret20_in_board"], 0.5)
        self.assertGreater(sig["pct_amt_in_board"], 0.2)
        # 龙头不满足 launch，不应入选
        self.assertNotIn("600018", codes)

    def test_reject_ret1_below_8(self):
        feats, bmap, names, cfg, cand = self._universe({"ret1": 7.0})
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
        self.assertNotIn(cand, [s["code"] for s in res["signals"]])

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

    def test_reject_large_amount_top20(self):
        feats, bmap, names, cfg, cand = self._universe({"amount": 1e12})
        res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
        self.assertNotIn(cand, [s["code"] for s in res["signals"]])
        # 关闭回避后应可入选（其余条件均满足）
        cfg2 = replace(cfg, avoid_large_amount=False)
        res2 = S.generate_signals(feats, bmap, names=names, cfg=cfg2)
        self.assertIn(cand, [s["code"] for s in res2["signals"]])

    def test_reject_launch_fail(self):
        for ov in ({"below_streak_prev": 4}, {"dd60": -10.0}):
            feats, bmap, names, cfg, cand = self._universe(ov)
            res = S.generate_signals(feats, bmap, names=names, cfg=cfg)
            self.assertNotIn(cand, [s["code"] for s in res["signals"]])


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

    def test_no_slot_when_full(self):
        orders = S.plan_slot_orders(
            self._cands(2), total_capital=1_000_000, available_cash=1_000_000,
            held_codes=["600101", "600102", "600103", "600104", "600105"],
            prices={"600001": 10.0, "600002": 10.0},
        )
        self.assertEqual(orders, [])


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
        res = S.run_scan(self.days[-1], daily_dir=self.daily, watchlist_path=self.wl, min_history_bars=60)
        self.assertEqual(res["as_of"], self.days[-1])
        self.assertEqual([b["board"] for b in res["top_boards"]][0], "A")
        codes = [s["code"] for s in res["signals"]]
        self.assertIn("600019", codes)
        self.assertNotIn("600018", codes)  # 龙头不满足 launch
        f = res["diagnostics"]
        self.assertGreater(f["n_trigger"], 0)
        self.assertEqual(f["n_final"], len(res["signals"]))

    def test_stale_code_excluded(self):
        # 把候选最后一根日期改成昨日 → 不应进入当日特征/信号
        fp = self.daily / "600019.json"
        d = json.loads(fp.read_text(encoding="utf-8"))
        d["rows"][-1]["date"] = self.days[-2]
        fp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        res = S.run_scan(self.days[-1], daily_dir=self.daily, watchlist_path=self.wl, min_history_bars=60)
        self.assertNotIn("600019", [s["code"] for s in res["signals"]])


if __name__ == "__main__":
    unittest.main()
