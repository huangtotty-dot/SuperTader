# -*- coding: utf-8 -*-
"""超跌跳空确认 · 预筛「昨收新鲜度」校验单测 —— 2026-12-15（owner 当日拍板）。

## 背景

12-02 起掘金批量日线里有部分票的最后一根停在 1~5 个交易日之前（12-11 占候选的 23%、
12-14 占 58%）。原实现直接把「最后一根」当昨收 ⇒ 陈旧票的 gap 虚高、在 gap 降序里排在
最前，10:00 的「缺口守住 / 站上昨收」也自动成立 ⇒ 实质绕过 W1「昨收<MA20」
（12-15 收盘时 8 只持仓里有 7 只属于此类）。

## 钉什么

  F1 部分陈旧：最后一根完整日线 ≠ 上一交易日的票被剔除（哪怕它按陈旧数据看是超跌票）
  F2 陈旧票不计入板块大涨家数（否则陈旧票能把一个板块顶成热门、挤掉真热门）
  F3 整池陈旧（全池最新一根早于日历的上一交易日）⇒ 抛错 ⇒ 调用方 fail-closed
  F4 日历不可用 ⇒ 退化为「全池最新一根」判定：不崩溃、不误杀新鲜票
  F5 日历自身陈旧（最新一根比日历的最后一天还新）⇒ 以最新一根为准，不误杀
  F6 日历覆盖范围内的非交易日坏数据，不参与「全池最新一根」的判定
  F7 当日 forming bar 不参与（原有语义不变）
  F8 留痕：stats 出参、prepare 写出的 prescreen_{date}.json、缓存回读都带新鲜度计数

运行：python -m unittest tests.phase3.test_osc_prescreen_freshness -v
"""
import csv
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "execution" / "auto")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from oversold_gap_confirm import hooks as osc_hooks                   # noqa: E402
from oversold_gap_confirm import prescreen                           # noqa: E402

_CAL = ["2026-12-%02d" % (d + 1) for d in range(25)]     # 合成交易日历 12-01 … 12-25
_PREV = _CAL[-1]                                         # 「上一交易日」= 12-25
_TODAY = "2026-12-28"


def _oversold(n=25):
    """缓跌序列 ⇒ 昨收 < MA20。"""
    return [20.0 - 0.1 * i for i in range(n)]


def _uptrend_lu(n=25):
    """上行 + 末日 +10%（贡献板块大涨家数）。"""
    xs = [10.0 + 0.1 * i for i in range(n)]
    xs[-1] = xs[-2] * 1.10
    return xs


def _frame(closes, stale_days=0, cal=None):
    """日线夹具，默认止于上一交易日；`stale_days=k` ⇒ 掘金少给了最近 k 根（末根停在 k 个交易日前）。"""
    cal = list(cal or _CAL)
    keep = len(closes) - stale_days
    return pd.DataFrame({"date": cal[:keep], "close": closes[:keep]})


class _FakeProvider(object):
    def __init__(self, frames):
        self.frames = frames

    def daily_many(self, codes, days=40):
        return {c: self.frames[c] for c in codes if c in self.frames}


class _Sandbox(unittest.TestCase):
    """沙箱宇宙：tmp industry_map.csv（申万行业即板块标签）+ 可注入的交易日历。"""

    ROWS = [("600101", "半导一", "半导体"), ("600102", "半导二", "半导体"), ("600103", "半导三", "半导体"),
            ("600100", "半导超跌", "半导体"), ("600104", "半导陈旧", "半导体"),
            ("600201", "医一", "医药"), ("600202", "医二", "医药"), ("600203", "医三", "医药"),
            ("600204", "医四", "医药"), ("600205", "医五", "医药")]

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="osc_fresh_")
        fp = os.path.join(self._tmp, "industry_map.csv")
        with open(fp, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["代码", "名称", "行业名称"])
            w.writerows(self.ROWS)
        self._old = (prescreen._INDUSTRY_MAP_FP, prescreen.sym2board_map,
                     prescreen._calendar_trading_days, prescreen.default_provider)
        prescreen._INDUSTRY_MAP_FP = fp
        prescreen.sym2board_map = lambda: {}
        self.set_calendar(_CAL)
        self.addCleanup(self._restore)

    def set_calendar(self, cal):
        prescreen._calendar_trading_days = lambda: list(cal)

    def _restore(self):
        (prescreen._INDUSTRY_MAP_FP, prescreen.sym2board_map,
         prescreen._calendar_trading_days, prescreen.default_provider) = self._old

    @staticmethod
    def _mixed():
        """半导体 3 只新鲜涨停票 + 1 只新鲜超跌 + 1 只陈旧超跌；医药 5 只**陈旧**涨停票。"""
        return {
            "600101": _frame(_uptrend_lu()), "600102": _frame(_uptrend_lu()),
            "600103": _frame(_uptrend_lu()),
            "600100": _frame(_oversold()),
            "600104": _frame(_oversold(), stale_days=4),
            "600201": _frame(_uptrend_lu(), stale_days=4), "600202": _frame(_uptrend_lu(), stale_days=4),
            "600203": _frame(_uptrend_lu(), stale_days=4), "600204": _frame(_uptrend_lu(), stale_days=4),
            "600205": _frame(_uptrend_lu(), stale_days=4),
        }


class TestFreshnessGuard(_Sandbox):
    def test_f1_stale_oversold_dropped_fresh_kept(self):
        stats = {}
        cand = prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(self._mixed()),
                                              stats=stats)
        self.assertEqual(set(cand), {"600100"},
                         "只留新鲜的超跌票；按陈旧昨收看是超跌的 600104 必须被剔除")
        self.assertEqual(cand["600100"]["prev_close"], _oversold()[-1], "新鲜票的昨收仍是真实昨收")

    def test_f2_stale_bars_do_not_count_toward_board_limit_ups(self):
        # 医药有 5 只「陈旧涨停票」：若陈旧票计入大涨家数，医药(5) 会挤掉半导体(3) 成为唯一热门板块，
        # 而医药里没有超跌票 ⇒ 候选为空。校验后医药只算 0 家，半导体入选，600100 成为候选。
        cand = prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(self._mixed()))
        self.assertIn("600100", cand, "陈旧票不得把医药顶成热门板块")

    def test_stats_report_counts(self):
        stats = {}
        prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(self._mixed()), stats=stats)
        self.assertEqual(stats["expected_prev_date"], _PREV)
        self.assertEqual(stats["calendar_prev_date"], _PREV)
        self.assertEqual(stats["freshest_bar_date"], _PREV)
        self.assertEqual(stats["with_daily"], 10)
        self.assertEqual(stats["fresh"], 4)
        self.assertEqual(stats["stale_dropped"], 6)
        self.assertEqual(stats["no_daily"], 0)
        self.assertEqual(stats["calendar_source"], "index_sh000001")

    def test_no_stats_argument_keeps_behaviour(self):
        cand = prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(self._mixed()))
        self.assertEqual(set(cand), {"600100"})

    def test_f3_whole_universe_stale_fails_closed(self):
        frames = {c: _frame(_oversold(), stale_days=2) for c in
                  ("600101", "600102", "600103", "600100")}
        stats = {}
        with self.assertRaises(RuntimeError) as cm:
            prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(frames), stats=stats)
        self.assertIn("整池陈旧", str(cm.exception))
        self.assertEqual(stats["freshest_bar_date"], _CAL[-3])
        self.assertEqual(stats["stale_dropped"], 4)
        self.assertEqual(stats["fresh"], 0)

    def test_f4_calendar_unavailable_falls_back_to_freshest_bar(self):
        self.set_calendar([])
        stats = {}
        cand = prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(self._mixed()),
                                              stats=stats)
        self.assertEqual(set(cand), {"600100"}, "日历不可用时仍按全池最新一根剔除陈旧票")
        self.assertEqual(stats["calendar_source"], "unavailable")
        self.assertIsNone(stats["calendar_prev_date"])
        self.assertEqual(stats["expected_prev_date"], _PREV)

    def test_f4b_calendar_unavailable_and_all_equally_old_is_undetectable(self):
        """已知局限：日历不可用且掘金整池同样滞后时无从识别——只能靠日历，故日历文件不可缺。"""
        self.set_calendar([])
        frames = {c: _frame(_oversold(), stale_days=3) for c in ("600101", "600100")}
        cand = prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(frames))
        self.assertEqual(cand, {}, "两只都是超跌票、无人贡献大涨家数 ⇒ 无热门板块 ⇒ 0 候选（原有语义）")

    def test_f5_stale_calendar_does_not_kill_fresh_bars(self):
        self.set_calendar(_CAL[:-3])                 # 日历停在 12-22，掘金已有 12-25 的完整日线
        stats = {}
        cand = prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(self._mixed()),
                                              stats=stats)
        self.assertEqual(set(cand), {"600100"})
        self.assertEqual(stats["expected_prev_date"], _PREV)
        self.assertEqual(stats["calendar_prev_date"], _CAL[-4])
        self.assertEqual(stats["stale_dropped"], 6)

    def test_f6_non_trading_day_bar_inside_calendar_not_credible(self):
        cal = [d for d in _CAL if d != "2026-12-20"]  # 12-20 视为休市
        expected, cal_prev, freshest = prescreen.resolve_expected_prev(
            _TODAY, ["2026-12-20", "2026-12-25", "2026-12-19"], cal)
        self.assertEqual((expected, cal_prev, freshest), (_PREV, _PREV, _PREV))
        expected, _, freshest = prescreen.resolve_expected_prev(_TODAY, ["2026-12-20", "2026-12-19"], cal)
        self.assertEqual(freshest, "2026-12-19", "休市日的坏数据不参与「全池最新一根」")
        self.assertEqual(expected, _PREV, "仍有日历上一交易日兜底")

    def test_f6b_bogus_holiday_bar_stock_is_dropped(self):
        cal = [d for d in _CAL if d != "2026-12-20"]
        fresh_lu = _frame(_uptrend_lu(24), cal=cal)
        frames = {"600101": fresh_lu, "600102": fresh_lu, "600103": fresh_lu,
                  "600100": _frame(_oversold(24), cal=cal),
                  "600104": pd.DataFrame({"date": cal[:23] + ["2026-12-20"],   # 末根落在休市日
                                          "close": _oversold(24)[:23] + [19.9]})}
        self.set_calendar(cal)
        stats = {}
        cand = prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(frames), stats=stats)
        self.assertEqual(set(cand), {"600100"})
        self.assertEqual(stats["stale_dropped"], 1)

    def test_f7_today_forming_bar_ignored(self):
        closes = _oversold()
        frames = {
            "600101": _frame(_uptrend_lu()), "600102": _frame(_uptrend_lu()),
            "600100": pd.DataFrame({"date": _CAL + [_TODAY], "close": closes + [99.0]}),
        }
        stats = {}
        cand = prescreen.premarket_candidates(1, _TODAY, provider=_FakeProvider(frames), stats=stats)
        self.assertEqual(cand["600100"]["prev_close"], closes[-1], "当日 forming bar 不得成为昨收")
        self.assertEqual(stats["fresh"], 3)
        self.assertEqual(stats["stale_dropped"], 0)


class _RT(object):
    def __init__(self, book_dir):
        self.book_dir = book_dir
        self.logs, self.audits = [], []

    def param(self, k, d=None):
        return {"osc_enabled": True, "osc_board_top_n": 1, "osc_universe_full_market": True}.get(k, d)

    def log(self, *a, **k):
        self.logs.append(" ".join(str(x) for x in a))

    def audit(self, rec):
        self.audits.append(dict(rec))


class TestFreshnessAuditTrail(_Sandbox):
    def test_f8_prepare_logs_audits_and_persists_freshness(self):
        prescreen.default_provider = lambda: _FakeProvider(self._mixed())
        osc_hooks.reset_day(_TODAY)
        self.addCleanup(osc_hooks.reset_day, _TODAY)
        rt = _RT(self._tmp)
        self.assertTrue(osc_hooks.prepare(rt, None, None, _TODAY))
        self.assertTrue(any("昨收新鲜度" in line and "陈旧剔除 6" in line for line in rt.logs),
                        "预筛日志必须写出新鲜/陈旧/无日线计数")
        self.assertEqual([a for a in rt.audits if a.get("event") == "osc_prescreen_freshness"]
                         [0]["stale_dropped"], 6)
        with open(os.path.join(self._tmp, "prescreen_%s.json" % _TODAY), encoding="utf-8") as f:
            payload = json.load(f)
        self.assertEqual(payload["candidates_n"], 1)
        self.assertEqual(payload["freshness"]["expected_prev_date"], _PREV)
        self.assertEqual(payload["freshness"]["stale_dropped"], 6)
        # 进程盘中重启走缓存回读：新鲜度留痕一并恢复
        osc_hooks._STATE["prescreen_meta"] = {}
        cand = osc_hooks._read_prescreen_cache(rt, _TODAY)
        self.assertEqual(set(cand), {"600100"})
        self.assertEqual(osc_hooks._STATE["prescreen_meta"]["freshness"]["stale_dropped"], 6)

    def test_f8b_prepare_fails_closed_and_records_error_when_all_stale(self):
        frames = {c: _frame(_oversold(), stale_days=2) for c in ("600101", "600102", "600100")}
        prescreen.default_provider = lambda: _FakeProvider(frames)
        osc_hooks.reset_day(_TODAY)
        self.addCleanup(osc_hooks.reset_day, _TODAY)
        rt = _RT(self._tmp)
        self.assertFalse(osc_hooks.prepare(rt, None, None, _TODAY), "整池陈旧 ⇒ 预筛失败 ⇒ fail-closed")
        self.assertEqual(osc_hooks._STATE["candidates"], {})
        self.assertTrue(any(a.get("event") == "osc_prepare_fail" and "整池陈旧" in a.get("error", "")
                            for a in rt.audits))


if __name__ == "__main__":
    unittest.main(verbosity=2)
