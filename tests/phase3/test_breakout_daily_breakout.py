# -*- coding: utf-8 -*-
"""「当日有效突破」+ 北交所代码映射 + 全池扫描 离线单测（2026-09-29）。

覆盖三件事，对应本次三项需求：

  T1 **codec 北交所市场**：`430047/873169/920819 → BJ`；且 `900xxx`（沪B）**仍归 SH**——
     这是本次最危险的回归点：`920` 与 `900` 都以 `9` 开头，一刀切会把沪B判成北交所。
  T2 **当日有效突破口径**（owner 2026-09-29）：昨收 ≤ 上沿 < 今价，幅度 0.3~8%。
     核心回归闸是**「陈旧突破不得再报」**：旧标签 `向上突破` 只看"当前价在箱体上沿之上"
     （无任何当日成分）⇒ 三周前突破的票每天照旧被扫出来，这正是需求 5 要改掉的。
  T3 **池子 = watchlist 全量**：静态断言 `_concepts` 过滤已从 `_breakout_pool_codes`
     移除（原过滤把 5041 只砍到 1258 只）。

铁律：**全离线**。全部用合成帧，不读 `t_io/`、不打网络、不读 `watchlist_concept.json`
（对池子用**静态源码断言**，避免依赖会变动的本地数据文件）。

运行：python tests/phase3/test_breakout_daily_breakout.py
"""
import os
import sys
import unittest
from datetime import datetime, timedelta

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pandas as pd  # noqa: E402

from core.market_data import codec  # noqa: E402
from core.market_data import bj_daily  # noqa: E402


class TestCodecBeijing(unittest.TestCase):
    """T1：北交所市场判定。"""

    def test_北交所各段归BJ(self):
        for c in ("430047", "873169", "920819", "830799", "400001"):
            self.assertEqual(codec.market_of(c), "BJ", f"{c} 应判北交所")

    def test_沪B不得被误判为北交所(self):
        """最危险的回归点：900xxx 与 920xxx 同以 9 开头。"""
        self.assertEqual(codec.market_of("900901"), "SH", "900xxx 是沪B，必须仍归 SH")
        self.assertEqual(codec.to_gm("900901"), "SHSE.900901")

    def test_既有市场不回归(self):
        for c, m in (("600481", "SH"), ("688981", "SH"), ("000001", "SZ"),
                     ("002639", "SZ"), ("300750", "SZ")):
            self.assertEqual(codec.market_of(c), m, f"{c} 市场判定回归了")

    def test_to_gm前缀(self):
        self.assertEqual(codec.to_gm("430047"), "BJSE.430047")
        self.assertEqual(codec.to_gm("600481"), "SHSE.600481")
        self.assertEqual(codec.to_gm("000001"), "SZSE.000001")

    def test_to_internal可剥北交所前缀(self):
        for g in ("BJSE.430047", "bj430047"):
            self.assertEqual(codec.to_internal(g), "430047", f"{g} 未正确剥离")

    def test_多账户后缀仍剥离(self):
        self.assertEqual(codec.to_gm("430047_A"), "BJSE.430047")


def _band_frame(n=200):
    """n 天在 9.8~10.2 窄幅震荡（构成箱体），末日日期=今日。

    箱体上沿由 `_detect_boxes` 自己算（分位数法），测试不写死数值——
    写死会随检测器调参而脆断。
    """
    # 2026-11-28：每根间隔 2.2 自然日 ⇒ 30 根箱体跨度 ≈66 天，满足"长箱体 ≥60 天"闸
    rows = []
    t0 = datetime.now() - timedelta(days=int(n * 2.2))
    for i in range(n):
        px = 10.0 + (0.2 if i % 2 else -0.2)
        rows.append({"date": (t0 + timedelta(days=int(i * 2.2))).strftime("%Y-%m-%d"),
                     "open": px, "high": px + 0.03, "low": px - 0.03,
                     "close": px, "volume": 1000.0})
    rows[-1]["date"] = datetime.now().strftime("%Y-%m-%d")
    return pd.DataFrame(rows)


class TestDailyBreakoutRule(unittest.TestCase):
    """T2：当日有效突破。"""

    @classmethod
    def setUpClass(cls):
        import gui
        cls.api = gui.Api()
        cls.df = _band_frame()
        cls.box_top = cls.api._box_top_for(cls.df.iloc[:-1])

    def test_合成帧确实构成箱体(self):
        """前置自检：若检测器变了导致这里没箱子，下面的断言会变成空断言。"""
        self.assertIsNotNone(self.box_top, "合成窄幅震荡帧未构成箱体，本类断言将失效")

    def test_历史切片仍判出箱体(self):
        """2026-10-23 回归：`_detect_boxes` 的「近 45 天」必须以**切片末根**为基准，不能用 wall-clock。

        原实现用 `datetime.now()` ⇒ 任何 45 天以前的历史切片，箱体全被丢掉 ⇒
        「🔄 扫描该日」选旧日期永远扫不出突破（静默返回空），长窗口回测也被截成最后约 20 天。
        """
        d = self.df.copy()
        d["date"] = (pd.to_datetime(d["date"]) - pd.Timedelta(days=90)).dt.strftime("%Y-%m-%d")
        self.assertIsNotNone(self.api._box_top_for(d),
                             "历史切片（末根在 90 天前）被判成无箱体 — 45 天闸又用回 wall-clock 了")

    def _with_today(self, px):
        d = self.df.copy()
        d.loc[d.index[-1], "close"] = round(px, 3)
        return d

    def test_今价首穿上沿命中(self):
        r = self.api._breakout_probe_one("T", self._with_today(self.box_top * 1.02))
        self.assertIsNotNone(r, "今日首次站上箱体上沿 2% 应当命中")
        self.assertEqual(r["box_top"], round(self.box_top, 3))
        self.assertAlmostEqual(r["pct_above"], 2.0, places=1)
        # 2026-11-28：长箱体质量字段必须随命中一起返回，且过闸（跨度 ≥60 天、磨盘 ≥20 日）
        self.assertGreaterEqual(r["box_days"], self.api._BK_MIN_BOX_DAYS)
        self.assertGreaterEqual(r["cons_bars"], self.api._BK_MIN_CONS_BARS)
        self.assertIn("cons_run", r)

    def test_陈旧突破不得再报(self):
        """核心回归闸（需求 5）：近 25 天就已在箱体上沿之上 ⇒ 今天不是"当天突破"。"""
        d = self.df.copy()
        px = round(self.box_top * 1.02, 3)
        for i in range(len(d) - 25, len(d)):
            d.loc[d.index[i], ["close", "high", "low"]] = [px, px, px]
        self.assertIsNone(self.api._breakout_probe_one("T", d),
                          "陈旧突破被当成当日突破报出（旧口径的毛病）")

    def test_幅度过小不命中(self):
        self.assertIsNone(self.api._breakout_probe_one("T", self._with_today(self.box_top * 1.001)),
                          f"幅度 < {self.api._BK_MIN_PCT}% 不应命中")

    def test_幅度过大不命中(self):
        self.assertIsNone(self.api._breakout_probe_one("T", self._with_today(self.box_top * 1.09)),
                          f"幅度 > {self.api._BK_MAX_PCT}% 不应命中（已完全脱离箱体）")

    def test_未穿上沿不命中(self):
        self.assertIsNone(self.api._breakout_probe_one("T", self._with_today(self.box_top * 0.98)))

    def test_非交易日不得报今日(self):
        """末日不是今日 ⇒ 说明今日 bar 不存在（周末/盘前），此时报出的会是**上一交易日**的突破。"""
        d = self.df.copy()
        d.loc[d.index[-1], "close"] = round(self.box_top * 1.02, 3)
        d.loc[d.index[-1], "date"] = "2026-09-26"
        self.assertIsNone(self.api._breakout_probe_one("T", d),
                          "非今日 bar 仍被当成「今天」（周末会把周五的突破报出去）")

    def test_切片后不足30根不命中(self):
        """恰好 30 根全量 ⇒ 切掉当日后剩 29 ⇒ `_detect_boxes` 静默返回 [] ⇒ 必须显式挡。"""
        d = self._with_today(self.box_top * 1.02).tail(30).reset_index(drop=True)
        self.assertIsNone(self.api._breakout_probe_one("T", d),
                          "切片后 29 根仍进入检测，会静默漏检")

    def test_空帧与None不崩(self):
        for bad in (None, pd.DataFrame()):
            self.assertIsNone(self.api._breakout_probe_one("T", bad))

    def test_口径常量写死(self):
        """常量被人改动必须显式改这里。

        2026-10-25 按研究收紧：突破幅度上限 8% → **3%**（3~5% 档 T+5 超额 −0.65%，
        0.3~1% 档只有 −0.15%）；当日涨幅 >7% 另行剔除（`_BK_MAX_CHG`，实测 −0.58%）。
        """
        self.assertEqual(self.api._BK_MIN_PCT, 0.3)
        self.assertEqual(self.api._BK_MAX_PCT, 3.0)
        self.assertEqual(self.api._BK_MAX_CHG, 0.07)


class TestPoolAndBatching(unittest.TestCase):
    """T3：池子与批量参数（静态断言，避免依赖可变的本地数据文件）。"""

    @classmethod
    def setUpClass(cls):
        import gui
        with open(gui.__file__, encoding="utf-8") as fh:
            cls.src = fh.read()

    @staticmethod
    def _body(name):
        """取函数体源码，**剥掉 docstring 与注释**。

        不能直接在原始源码里 `assertNotIn`：本文件第一版就栽在这里——旧标识符
        （`_concepts` / `load_stock_tags_batch`）恰好出现在"说明为何改掉它"的
        docstring 里，于是断言把说明当成了代码。
        """
        import ast
        for node in ast.walk(ast.parse(TestPoolAndBatching.src)):
            if isinstance(node, ast.FunctionDef) and node.name == name:
                body = node.body
                if (body and isinstance(body[0], ast.Expr)
                        and isinstance(body[0].value, ast.Constant)
                        and isinstance(body[0].value.value, str)):
                    body = body[1:]
                return "\n".join(ast.unparse(n) for n in body)
        return ""

    def test_池子已去掉概念过滤(self):
        body = self._body("_breakout_pool_codes")
        self.assertTrue(body, "_breakout_pool_codes 缺失")
        self.assertNotIn("_concepts", body,
                         "池子仍在按概念过滤 ⇒ 5041 只会被砍到 1258 只，与需求不符")
        self.assertIn("isdigit", body)

    def test_批量上限不超GM实测行数上限(self):
        """GM `history` 的限制是**总行数约 200k**，不是标的数。

        实测（2026-09-29，300 日历日留窗 ≈200 根/只）：
          1000 只 = 199k 行 ✓ / 1500 只 ✗ GmError 1029「查询结果过大」。
        批次大小 × 每只根数 必须留在该上限内。
        """
        from core.market_data.facade import MarketDataFacade
        import gui
        batch = MarketDataFacade._BATCH_MAX
        bars = gui.Api._BK_SCAN_BARS
        self.assertGreater(batch, 0)
        self.assertLessEqual(batch * bars, 200_000,
                             f"{batch}×{bars}={batch * bars} 行，顶到 GM 上限会被 1029 拒绝")

    def test_扫描不再用逐只标签路径(self):
        """逐只 `load_stock_tags_batch` 是 GM 单线程串行 + 90s 批超时静默丢票，全池不可行。"""
        body = self._body("_scan_breakout")
        self.assertTrue(body, "_scan_breakout 缺失")
        self.assertIn("daily_many", body, "扫描未走批量取数")
        self.assertNotIn("load_stock_tags_batch", body, "扫描仍在走逐只标签路径")

    def test_扫描状态加锁(self):
        for fn in ("start_breakout_scan", "get_breakout_scan", "_scan_breakout",
                   "_bk_cache_get", "_bk_cache_put"):
            self.assertTrue(self._body(fn), f"{fn} 缺失")
        self.assertIn("_BREAKOUT_LOCK", self.src, "扫描状态未加锁（800ms 读线程可读到中间态）")

    def test_强制重扫先失效缓存(self):
        """`get_breakout_scan` 优先返回缓存 ⇒ force 若不先失效，前端第一次 poll 就拿到
        上一轮结果、判 done 并停止轮询，用户看到旧数据、"重新扫描"形同无效。"""
        body = self._body("start_breakout_scan")
        self.assertIn("force", body)
        self.assertIn("pop(cache_key", body, "force 分支未失效内存缓存")
        self.assertIn("unlink", body, "force 分支未失效磁盘缓存")

    def test_两条返回路径都带no_data(self):
        """北交所取不到日线时靠 no_data 如实汇报；两条路径（live state / cache）都不能丢。"""
        self.assertIn("no_data", self._body("get_breakout_scan"),
                      "get_breakout_scan 未带 no_data（缓存命中路径会丢失）")
        self.assertIn("no_data", self._body("_scan_breakout"))
        self.assertIn('"no_data": hit.get("no_data"', self.src)


class TestBjDegrade(unittest.TestCase):
    """北交所降级：取不到返回空帧、不抛（当前环境四种源全不通，见 bj_daily docstring）。"""

    def test_空帧列齐备(self):
        self.assertEqual(list(bj_daily._empty().columns),
                         ["date", "open", "high", "low", "close", "volume"])

    def test_解析东财klines(self):
        raw = ('{"data":{"name":"诺思兰德","klines":["2026-09-25,10.0,10.5,10.6,9.9,1234",'
               '"2026-09-26,10.5,10.7,10.8,10.4,2345"]}}')
        df = bj_daily._parse(raw)
        self.assertEqual(len(df), 2)
        self.assertEqual(list(df.columns), ["date", "open", "high", "low", "close", "volume"])
        self.assertAlmostEqual(float(df["close"].iloc[-1]), 10.7)

    def test_解析空响应得空帧(self):
        for raw in ('{"data":{"klines":[]}}', '{"data":null}', '{}'):
            self.assertTrue(bj_daily._parse(raw).empty)

    def test_东财lows单位不倒置(self):
        """东财 f53=收、f54=高、f55=低 —— 顺序写错会静默产生 high<low 的帧。"""
        raw = '{"data":{"klines":["2026-09-26,10.5,10.7,10.8,10.4,2345"]}}'
        r = bj_daily._parse(raw).iloc[0]
        self.assertLessEqual(r["low"], r["open"])
        self.assertLessEqual(r["low"], r["close"])
        self.assertGreaterEqual(r["high"], r["open"])
        self.assertGreaterEqual(r["high"], r["close"])


class TestGmGivesUpAfterFirstEmptyBatch(unittest.TestCase):
    """2026-10-29（GUI 卡顿实报）：GM 一批拿不到 ⇒ **后续批直接走缓存**，不许逐批空等。

    实测那天一次扫描连打 13 批 `daily_many 超时(25s, 200只)`（≈5.5 分钟），
    `gm-call_0` 吃掉 39.7% 单核、GIL 被占满 ⇒ UI 线程心跳停 12~57s。
    """

    def test_后续批不再调GM(self):
        calls = {"n": 0}

        class _Fake:
            def daily_many(self, codes, days=0):
                calls["n"] += 1
                return {}

        from core.market_data import facade as _fd
        _orig = _fd.get_provider
        _fd.get_provider = lambda: _Fake()
        try:
            import gui
            api = gui.Api()
            api._GM_BATCH_RETRY_WAIT = 0
            api._bk_cache_covers = lambda codes, target, sample=80: 0.0   # 逼它先走 GM
            api._bk_cache_last = lambda code, target=None: None
            api._bk_cached_df = lambda code, days, target=None: None
            codes = [f"{600000 + i}" for i in range(600)]                  # 3 批（BATCH=200）
            api._scan_breakout(codes, {}, "2026-10-09")
        finally:
            _fd.get_provider = _orig
        self.assertEqual(calls["n"], 2,
                         f"只该打 1 批 + 1 次等窗重试，实际 {calls['n']} 次（逐批空等就是卡顿源）")


class TestScanFetchFailure(unittest.TestCase):
    """2026-10-09 事故：整池取数失败被当成"当日 0 突破"。锁定"失败不可信"判据。"""

    def _patch_provider(self, fake):
        from core.market_data import facade as _fd
        self._orig_gp = _fd.get_provider
        _fd.get_provider = lambda: fake

    def tearDown(self):
        if hasattr(self, "_orig_gp"):
            from core.market_data import facade as _fd
            _fd.get_provider = self._orig_gp

    def test_整池无帧判取数失败(self):
        class _Fake:
            def daily_many(self, codes, days=0):
                return {}
        self._patch_provider(_Fake())
        import gui
        api = gui.Api(); api._GM_BATCH_RETRY_WAIT = 0
        # 三处都要堵：覆盖率闸、末根日期、缓存取帧 —— 否则本地缓存会"顶上"，
        # 用例就不是在测"整池无数据"了（2026-10-29 修：本地缓存已覆盖该日）。
        api._bk_cache_covers = lambda codes, target, sample=80: 0.0
        api._bk_cache_last = lambda code, target=None: None
        api._bk_cached_df = lambda code, days, target=None: None
        st = {}
        out = api._scan_breakout(["600000", "000001"], st, "2026-10-09")
        self.assertEqual(out, [])
        self.assertTrue(st.get("fetch_failed"), "整池无帧必须判取数失败")
        self.assertEqual(st.get("ok"), 0)
        self.assertEqual(st.get("rest_no_data"), 2)
        self.assertEqual(st.get("bj_no_data"), 0)

    def test_有帧但无当日bar判取数失败(self):
        import pandas as pd
        df = pd.DataFrame({"date": ["2026-10-08"], "open": [1.0], "high": [1.0],
                           "low": [1.0], "close": [1.0], "volume": [1.0]})

        class _Fake:
            def daily_many(self, codes, days=0):
                return {c: df.copy() for c in codes}
        self._patch_provider(_Fake())
        import gui
        st = {}
        _api = gui.Api()
        _api._bk_cache_covers = lambda codes, target, sample=80: 0.0  # 同上：必须真的走 GM
        _api._scan_breakout(["600000"], st, "2026-10-09")
        self.assertEqual(st.get("stale"), 1, "有历史无当日 bar 应计 stale")
        self.assertEqual(st.get("ok"), 0)
        self.assertTrue(st.get("fetch_failed"))

    def test_北交所缺帧不误判为非北交所失败(self):
        import pandas as pd
        df = pd.DataFrame({"date": ["2026-10-09"], "open": [1.0], "high": [1.0],
                           "low": [1.0], "close": [1.0], "volume": [1.0]})

        class _Fake:
            def daily_many(self, codes, days=0):
                return {"600000": df.copy()}   # 北交所 430047 缺
        self._patch_provider(_Fake())
        import gui
        st = {}
        gui.Api()._scan_breakout(["600000", "430047"], st, "2026-10-09")
        self.assertEqual(st.get("bj_no_data"), 1)
        self.assertEqual(st.get("rest_no_data"), 0)
        self.assertFalse(st.get("fetch_failed"),
                         "仅北交所缺帧（非北交所有当日 bar）不得判为取数失败")


if __name__ == "__main__":
    unittest.main(verbosity=2)
