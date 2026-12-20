# -*- coding: utf-8 -*-
"""`core/market_style_rotator.py` 离线单测（2026-12-20）。

全离线：全部用合成指数/板块/涨跌停输入，不读 t_io、不打网络。
覆盖：16 风格全集/唯一性 · 4 类市场场景的榜首匹配 · 实时指数叠加 · 缺失数据降级 ·
     输出契约（top/top3/rank/score 0-100/prev_score/delta）。
"""
import datetime as dt
import math
import os
import sys
import unittest

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core import market_style_rotator as msr  # noqa: E402


def _dates(n=80):
    start = dt.date(2026, 1, 5)
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def _series(n=80, drift=0.0, last=0.0, amp=0.0, start=100.0):
    """生成 n 个交易日收盘；前 n-1 日按 drift%±amp 波动，最后一日用 last%。"""
    closes = [start]
    for i in range(n - 1):
        r = drift + (amp if i % 2 == 0 else -amp)
        if i == n - 2:
            r = last
        closes.append(closes[-1] * (1.0 + r / 100.0))
    return closes


def _base_inputs(index_rets=None, sector_high=None, sector_low=None,
                 zt=45, dt_=8, zb=0.30, n=80, vol_amp=0.0):
    dates = _dates(n)
    idx = {}
    for name in msr.INDEX_NAMES:
        cfg = (index_rets or {}).get(name, {})
        if isinstance(cfg, list):
            rets = cfg
            closes = [100.0]
            for r in rets:
                closes.append(closes[-1] * (1 + r / 100.0))
            closes = closes[-n:]
        else:
            closes = _series(n, drift=cfg.get("drift", 0.0), last=cfg.get("last", 0.0),
                             amp=cfg.get("amp", vol_amp))
        idx[name] = {"dates": dates[-len(closes):], "closes": closes, "source": "test"}
    # 38 板块代理；high/low 集合控制广度
    all_secs = sorted({k for s in msr.STYLES for k in (s.get("sectors") or {})})
    high = set(sector_high or [])
    low = set(sector_low or [])
    sec = {}
    for name in all_secs:
        if name in high:
            p5, p20, bull = 85.0, 82.0, 45.0
        elif name in low:
            p5, p20, bull = 15.0, 12.0, 3.0
        else:
            p5, p20, bull = 35.0, 35.0, 10.0
        pts = []
        for i, d in enumerate(dates[-30:]):
            # 最近 5 个交易日抬升（让 chg20_5d>0），其余持平
            k = max(0.0, (i - 24) / 5.0)
            cur20 = p20 * (0.72 + 0.28 * k) if p20 > 40 else p20 * (1.0 - 0.15 * k)
            cur5 = p5 * (0.78 + 0.22 * k) if p5 > 40 else p5 * (1.0 - 0.10 * k)
            pts.append({"date": d, "pct5": cur5, "pct20": cur20, "pct_bull": bull})
        sec[name] = pts
    breadth = [{"date": d, "zt_count": zt, "dt_count": dt_, "zb_rate": zb}
               for d in dates[-10:]]
    return {
        "as_of": dates[-1], "target_date": dates[-1],
        "index_series": idx, "sector_series": sec,
        "sector_latest": dates[-1], "breadth": breadth,
        "regime": {"last_regime": "range", "days_in_regime": 1},
        "generated_at": "2026-12-20 10:00:00",
    }


class TestStyleRegistry(unittest.TestCase):
    def test_十六个风格方格_唯一(self):
        self.assertEqual(len(msr.STYLES), 16)
        keys = [s["key"] for s in msr.STYLES]
        names = [s["name"] for s in msr.STYLES]
        self.assertEqual(len(set(keys)), 16)
        self.assertEqual(len(set(names)), 16)
        for s in msr.STYLES:
            self.assertTrue(s.get("name"))
            self.assertTrue(s.get("osc_fit"))
            self.assertIn(s.get("mode"), ("proxy", "oversold", "trend", "range"))

    def test_含全部规模风格与交易状态(self):
        keys = set(msr.STYLE_BY_KEY)
        for k in ("large_value", "large_growth", "mid_value", "mid_growth",
                  "small_value", "small_growth", "micro_theme", "dividend_defensive",
                  "tech_growth", "advanced_mfg", "consumer_pharma", "cyclical",
                  "financial_realestate", "oversold_rebound", "trend_bull",
                  "range_balanced"):
            self.assertIn(k, keys)


class TestScenarios(unittest.TestCase):
    def _top(self, out):
        self.assertTrue(out["available"], out)
        styles = out["styles"]
        self.assertEqual(len(styles), 16)
        self.assertEqual([s["rank"] for s in styles], list(range(1, 17)))
        self.assertEqual(out["top"]["key"], styles[0]["key"])
        self.assertEqual(out["top"]["score"], max(s["score"] for s in styles))
        for s in styles:
            self.assertGreaterEqual(s["score"], 0)
            self.assertLessEqual(s["score"], 100)
        return styles[0]

    def test_科技成长与小盘成长占优(self):
        idx = {
            "上证指数": {"drift": 0.0, "last": 0.0},
            "中证A500": {"drift": 0.0, "last": -0.1},
            "中证500": {"drift": 0.02, "last": 0.3},
            "创业板指": {"drift": 0.08, "last": 1.2},
            "科创50": {"drift": 0.10, "last": 1.5},
            "中证1000": {"drift": 0.06, "last": 0.9},
        }
        secs = ["半导体", "AI应用", "光通信", "液冷", "云计算", "算力租赁", "PCB",
                "数据要素", "华为产业链", "量子科技", "消费电子", "机器人", "低空经济"]
        inp = _base_inputs(index_rets=idx, sector_high=secs,
                           sector_low=["金融", "地产", "煤炭", "石油"],
                           zt=70, dt_=4, zb=0.18)
        out = msr.compute_style_rotator(inp)
        top = self._top(out)
        self.assertIn(top["key"], ("tech_growth", "small_growth", "advanced_mfg", "micro_theme"))
        self.assertGreater(top["score"], 60)

    def test_下跌市防御红利占优(self):
        idx = {
            "上证指数": {"drift": -0.02, "last": -0.4, "amp": 0.25},
            "中证A500": {"drift": -0.01, "last": -0.2, "amp": 0.25},
            "中证500": {"drift": -0.05, "last": -1.0, "amp": 0.5},
            "创业板指": {"drift": -0.09, "last": -1.5, "amp": 0.7},
            "科创50": {"drift": -0.10, "last": -1.8, "amp": 0.8},
            "中证1000": {"drift": -0.07, "last": -1.4, "amp": 0.6},
        }
        secs = ["电力", "环保与公用", "石油", "煤炭", "同花顺中特估100",
                "金融", "地产", "公用"]
        inp = _base_inputs(index_rets=idx, sector_high=secs,
                           sector_low=["半导体", "AI应用", "机器人", "商业航天"],
                           zt=25, dt_=20, zb=0.40)
        out = msr.compute_style_rotator(inp)
        top = self._top(out)
        self.assertIn(top["key"], ("dividend_defensive", "large_value", "financial_realestate"))

    def test_急跌后反弹_超跌反弹占优(self):
        # 前 75 日横盘，最后 5 日先急跌后今日反弹；用自定义收益序列
        rets_sh = [0.0] * 74 + [-1.8, -1.5, -1.2, 1.6]
        rets_small = [0.0] * 74 + [-2.2, -1.8, -1.5, 2.1]
        idx = {}
        for name in msr.INDEX_NAMES:
            if name == "中证1000":
                idx[name] = {"ret_custom": rets_small, "n": 80}
            elif name == "上证指数":
                idx[name] = {"ret_custom": rets_sh, "n": 80}
            else:
                idx[name] = {"ret_custom": [r * 0.8 for r in (rets_small if name in ("创业板指", "科创50", "中证500") else rets_sh)], "n": 80}
        # 直接构造自定义指数序列
        dates = _dates(80)
        inp = _base_inputs(index_rets={}, sector_high=["半导体", "机器人", "商业航天"],
                           sector_low=["金融", "地产"], zt=80, dt_=4, zb=0.15)
        # 替换指数序列为急跌后反弹
        for name, cfg in idx.items():
            r = cfg["ret_custom"]
            closes = [100.0]
            for x in r:
                closes.append(closes[-1] * (1 + x / 100.0))
            inp["index_series"][name] = {"dates": dates[-len(closes):],
                                         "closes": closes, "source": "test"}
        out = msr.compute_style_rotator(inp)
        top = self._top(out)
        self.assertEqual(top["key"], "oversold_rebound", top)

    def test_趋势主升占优(self):
        idx = {name: {"drift": 0.28, "last": 1.0, "amp": 0.15} for name in msr.INDEX_NAMES}
        inp = _base_inputs(index_rets=idx, sector_high=None, zt=55, dt_=6, zb=0.25)
        out = msr.compute_style_rotator(inp)
        top = self._top(out)
        self.assertEqual(top["key"], "trend_bull", top)

    def test_低波均衡震荡占优(self):
        idx = {name: {"drift": 0.0, "last": 0.02, "amp": 0.05} for name in msr.INDEX_NAMES}
        inp = _base_inputs(index_rets=idx, sector_high=None, sector_low=None,
                           zt=45, dt_=8, zb=0.30)
        out = msr.compute_style_rotator(inp)
        top = self._top(out)
        self.assertEqual(top["key"], "range_balanced", top)

    def test_实时指数叠加改变分数(self):
        idx = {name: {"drift": 0.0, "last": 0.0} for name in msr.INDEX_NAMES}
        inp = _base_inputs(index_rets=idx, sector_high=["半导体", "AI应用", "光通信"],
                           zt=45, dt_=8, zb=0.30)
        base = msr.compute_style_rotator(inp)
        live_date = "2026-12-21"
        live = {"date": live_date, "time": "10:30:00", "indices": {
            "上证指数": {"change_pct": -0.8, "price": 99.2},
            "中证A500": {"change_pct": -0.6, "price": 99.4},
            "中证500": {"change_pct": 0.2, "price": None},
            "创业板指": {"change_pct": 2.2, "price": None},
            "科创50": {"change_pct": 2.8, "price": None},
            "中证1000": {"change_pct": 1.8, "price": None},
        }}
        out = msr.compute_style_rotator(inp, live=live)
        self._top(out)
        self.assertTrue(out["live"])
        self.assertEqual(out["as_of"], live_date)
        base_map = {s["key"]: s["score"] for s in base["styles"]}
        out_map = {s["key"]: s["score"] for s in out["styles"]}
        self.assertGreater(out_map["small_growth"] + out_map["tech_growth"],
                           base_map["small_growth"] + base_map["tech_growth"])

    def test_缺失数据不崩溃(self):
        out = msr.compute_style_rotator({"as_of": "2026-12-18", "index_series": {},
                                         "sector_series": {}, "breadth": []})
        self.assertFalse(out["available"])
        self.assertEqual(out["styles"], [])
        # 有指数无板块/宽度 → 仍给出 16 个方格，降级为指数代理
        inp = _base_inputs()
        inp["sector_series"] = {}
        inp["breadth"] = []
        out2 = msr.compute_style_rotator(inp)
        self.assertTrue(out2["available"])
        self.assertEqual(len(out2["styles"]), 16)

    def test_上一日分差字段(self):
        inp = _base_inputs(index_rets={name: {"drift": 0.05, "last": 0.5}
                                       for name in msr.INDEX_NAMES})
        out = msr.compute_style_rotator(inp)
        self._top(out)
        for s in out["styles"]:
            self.assertIn("prev_score", s)
            self.assertIn("delta", s)
            self.assertIn("trend", s)
            if s["delta"] is not None:
                self.assertAlmostEqual(s["delta"], s["score"] - s["prev_score"], places=1)


class TestWeekly(unittest.TestCase):
    def test_周界与七月周键(self):
        self.assertEqual(msr._iso_week_bounds("2026-07-01"),
                         ("2026-W27", "2026-06-29", "2026-07-03"))
        self.assertEqual(msr._iso_week_bounds("2026-07-10"),
                         ("2026-W28", "2026-07-06", "2026-07-10"))
        self.assertEqual(msr._iso_week_bounds("2026-07-17"),
                         ("2026-W29", "2026-07-13", "2026-07-17"))
        self.assertEqual(msr._iso_week_bounds("2026-07-31"),
                         ("2026-W31", "2026-07-27", "2026-07-31"))

    def test_按周取最后交易日并输出周环比(self):
        idx = {name: {"drift": (0.08 if name in ("创业板指", "中证1000", "科创50") else 0.0),
                      "last": 0.4} for name in msr.INDEX_NAMES}
        inp = _base_inputs(index_rets=idx, sector_high=["半导体", "AI应用", "机器人"],
                           zt=65, dt_=5, zb=0.20)
        res = msr.compute_weekly_style_rotator(inp, weeks=4)
        self.assertTrue(res["available"])
        self.assertEqual(res["mode"], "weekly")
        self.assertGreaterEqual(len(res["weeks"]), 2)
        for w in res["weeks"]:
            self.assertRegex(w["week"], r"^\d{4}-W\d{2}$")
            self.assertIn(w["week"], res["details"])
            self.assertIn(w["top"]["key"], msr.STYLE_BY_KEY)
            self.assertEqual(w["top"]["score"], max(w["scores"].values()))
        # 周环比：delta = 本周分数 − 上周分数
        ws = res["weeks"]
        for i in range(1, len(ws)):
            cur = res["details"][ws[i]["week"]]
            prev = ws[i - 1]["scores"]
            for st in cur["styles"]:
                self.assertEqual(st["delta_basis"], "week")
                self.assertAlmostEqual(st["delta"], round(st["score"] - prev[st["key"]], 1), places=1)
        # 每周取该周最后交易日
        self.assertEqual(res["week"], ws[-1]["week"])
        self.assertEqual(res["week_as_of"], ws[-1]["as_of"])
        self.assertEqual(res["styles"][0]["score"], res["top"]["score"])

    def test_周度首个周无昨日_无周环比不报错(self):
        inp = _base_inputs()
        res = msr.compute_weekly_style_rotator(inp, weeks=1)
        self.assertTrue(res["available"])
        self.assertEqual(len(res["weeks"]), 1)
        self.assertIsNone(res["styles"][0]["delta"])


if __name__ == "__main__":
    unittest.main()
