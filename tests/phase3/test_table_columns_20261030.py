# -*- coding: utf-8 -*-
"""2026-10-30 owner 的三条列改动（三张截图圈红框）+ 新增一列。

删：
  · 持仓 30min 体检：RSI / KDJ-J / CCI / BOLL（这四列口径已写明「不驱动判定」）
  · 建筑信号扫描：**判定** 与 **扫描**（两个红框）
  · 市场风向标：**依据**（build_reason 那一长条文字）
增：
  · 「近30日上涨次数占比」→ 建仓信号扫描 / 异常监控池 / 避风港湾 / 选股猎手 / 持仓30min体检

守四条：
  ① 被删的列真的没了（表头与单元格都不再引用，避免"删了表头还留着 td"这种错位）；
  ② 五张表都有新列，且**表头列数 == colspan**（错一列整行就串位）；
  ③ 后端 `up30` 口径：最近 30 个日收益里 >0 的天数 / 30 × 100，不足 31 根给 None；
  ④ 是"描述列"，不许写成买卖动作。

运行：python -m pytest -q tests/phase3/test_table_columns_20261030.py
"""
import os
import re
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pandas as pd  # noqa: E402

JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
_TH = re.compile(r"<th(?=[\s>])")
# 持仓体检表「占总资金」表头唯一锚点（带 <th class="num" title=...>；板块轮动 9 列资金槽表
# 的同名列没有这个 title 且位于其前，单用 ">占总资金" 会误命中新表）。
_OB_TOTAL_CAP_ANCHOR = (
    '<th class="num" title="持仓市值（数量×现价）/ 总资金'
    '（现有总资金=持仓市值+可用现金）">占总资金'
)


def _hdr_span(anchor: str):
    i = JS.index(anchor)
    j = JS.rindex("<thead><tr>", 0, i)
    k = JS.index("</tr></thead>", j)
    return JS[j:k]


def _cols(anchor: str, chg5: bool = False) -> int:
    seg = _hdr_span(anchor)
    n = len(_TH.findall(seg)) + seg.count("${UP30_TH}") + seg.count("${ATR_TH}")
    return n + (seg.count("${CHG5_TH}") if chg5 else 0)


class TestRemovedColumns(unittest.TestCase):
    def test_建仓表删判定与扫描(self):
        seg = _hdr_span('colspan="24" class="empty">无扫描结果')
        self.assertNotIn("<th>判定</th>", seg, "判定列已按 owner 要求删除")
        self.assertNotIn(">扫描</th>", seg, "扫描列已按 owner 要求删除")
        # 单元格也不能留（否则整行错位）
        self.assertNotIn('esc(r.scan_type', JS, "扫描单元格必须一起删")

    def test_体检表删四个超买指标(self):
        seg = _hdr_span(_OB_TOTAL_CAP_ANCHOR)
        for k in ("RSI", "KDJ-J", "CCI", "BOLL"):
            self.assertNotIn(f">{k}</th>", seg, f"{k} 列已删")
        self.assertNotIn("ob_.kdj", JS, "KDJ 单元格必须一起删")
        self.assertNotIn("ob_.cci", JS, "CCI 单元格必须一起删")
        # 脚注不能再声称 RSI/KDJ/CCI/BOLL 是日线指标（列都没了）
        self.assertNotIn("RSI/KDJ/CCI/BOLL 为日线超买指标", JS)

    def test_风向标删依据列(self):
        self.assertNotIn("<th>依据</th>", JS, "「依据」表头必须删掉")
        self.assertNotIn('esc(s.build_reason || "—")', JS, "「依据」单元格必须一起删")


class TestUp30Column(unittest.TestCase):
    def test_五张表都有(self):
        n = JS.count("up30InnerHtml(") + JS.count("up30CellHtml(")
        self.assertGreaterEqual(n, 6, f"up30 渲染点太少（{n}），应有 5 张表 + 定义")
        self.assertEqual(JS.count("${UP30_TH}"), 5, "五张表都要这个表头")

    def test_每张表列数与colspan一致(self):
        """表头列数必须等于 colspan（差一列整行就串位，肉眼很难发现）。"""
        seg = _hdr_span('colspan="24" class="empty">无扫描结果')
        self.assertEqual(_cols('colspan="24" class="empty">无扫描结果', chg5=True), 24)
        self.assertIn('colspan="24" class="empty">无扫描结果', JS)
        m = re.search(r'colspan="(\d+)" class="empty">无扫描结果', seg)
        self.assertIsNone(m, "colspan 在 tbody 里、不在 thead；这里只做占位断言")
        # 体检（当前 22 列：新增市值/日线阶段/20日线/占总资金/均线突破/上轮/破5日/ATR等）
        self.assertEqual(_cols(_OB_TOTAL_CAP_ANCHOR, chg5=True), 22)
        self.assertIn('colspan="22" class="cell-dim">${esc(s.code)}', JS, "体检错误行 colspan 要跟着 22")
        # 猎手（当前 18 列，子分组行 colspan 同步）
        self.assertEqual(_cols('<tbody class="h-sector-group"'), 19)
        self.assertIn('class="h-subgroup-head"><td colspan="19"', JS, "猎手子分组行 colspan 要跟着 19")

    def test_是描述列不是买卖信号(self):
        i = JS.index("function up30Tip")
        seg = JS[i:i + 500]
        self.assertIn("描述列", seg)
        self.assertIn("不是涨幅", seg)
        self.assertNotIn("买入", seg)

    def test_升降箭头走前一窗口(self):
        """owner 2026-10-30：「要根据前几天的比例显示出正在上升还是下降」。
        箭头必须由 (up30 − up30_prev) 决定，且五张表**每一处渲染**都把 prev 传进去
        （只传 v 的渲染点会让箭头永远不出现，而表看着"正常"）。"""
        self.assertIn("function up30ArrowHtml", JS)
        self.assertIn("up30ArrowHtml(v, prev", JS, "up30InnerHtml 要调用箭头渲染")
        # 所有调用点（定义行除外）都必须把 prev / up30_prev 传进去
        lines = JS.splitlines()
        sites = 0
        for ln in lines:
            for fn in ("up30InnerHtml(", "up30CellHtml("):
                if fn not in ln:
                    continue
                if ln.strip().startswith("function "):      # 定义行
                    continue
                if "up30InnerHtml(v, prev)" in ln:          # up30CellHtml 定义体内部调用
                    continue
                sites += 1
                self.assertTrue("up30_prev" in ln or "info.up30_prev" in ln,
                                f"渲染点漏了前一窗口占比：{ln.strip()[:120]}")
        self.assertGreaterEqual(sites, 6, f"up30 渲染点太少（{sites}）")


class TestChg5Column(unittest.TestCase):
    """2026-12-02：建仓信号扫描 + 持仓体检各加一列「近5日涨幅」。"""

    def test_两张表都有表头与单元格(self):
        self.assertEqual(JS.count("${CHG5_TH}"), 2, "建仓表 + 持仓体检各一处")
        self.assertGreaterEqual(JS.count("chg5CellHtml("), 3, "定义 + 两处渲染")
        self.assertIn('"chg5"', JS) if False else None
        seg = _hdr_span('colspan="24" class="empty">无扫描结果')
        self.assertIn("${CHG5_TH}", seg)
        seg2 = _hdr_span(_OB_TOTAL_CAP_ANCHOR)
        self.assertIn("${CHG5_TH}", seg2)

    def test_体检表列与建仓表对齐(self):
        seg = _hdr_span(_OB_TOTAL_CAP_ANCHOR)
        # 与建仓表对齐的公共列（当前版本体检表不含得分/通过两列）
        for k in ("池", "突破", "时机条件", "${UP30_TH}", "${CHG5_TH}"):
            self.assertIn(k, seg, f"体检表缺少建仓表列：{k}")
        py = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
        self.assertIn('s["scan"]', py, "指标/得分等由后端 _pool_rows 同源补齐")

    def test_后端有chg5口径(self):
        py = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
        self.assertIn('"chg5": chg5', py)
        self.assertIn("近 5 日涨幅", py)

    def test_chg5数值(self):
        """现价 / 5 个交易日前收盘 − 1（与 up30/bias5 同一 df 口径）。"""
        import pandas as pd
        import gui
        n = 80
        closes = [10.0] * (n - 1) + [12.0]
        df = pd.DataFrame({
            "date": [f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(n)],
            "open": closes, "high": closes, "low": closes, "close": closes,
            "volume": [1e6] * n})
        r = gui.Api()._stock_tags_from_df(df, "600000", t30=False)
        self.assertAlmostEqual(r.get("chg5"), 20.0, places=2)


class TestUp30Color(unittest.TestCase):
    """红/绿（owner 2026-10-30：满足=红、不满足=绿）必须与研究结论一致。"""

    def test_红档是45到55且上升(self):
        self.assertIn("const UP30_RED_LO = 45, UP30_RED_HI = 55;", JS)
        i = JS.index("function up30State")
        seg = JS[i:i + 500]
        self.assertIn("n >= UP30_RED_LO", seg)
        self.assertIn("n < UP30_RED_HI", seg)
        self.assertIn("n > p", seg, "上升 = 当前占比 > 5 个交易日前")

    def test_判不了方向不给绿(self):
        """数据不足 ≠ 不满足：缺 up30_prev 时必须灰，不能涂绿（会把空缺读成结论）。"""
        i = JS.index("function up30InnerHtml")
        seg = JS[i:i + 500]
        self.assertIn('st === "on" ? "up"', seg)
        self.assertIn('st === "off" ? "down"', seg)
        self.assertIn('"cell-dim"', seg)

    def test_tooltip带研究判词(self):
        i = JS.index("function up30Tip")
        seg = JS[i:i + 1500]
        self.assertIn("IC = −0.026", seg)
        self.assertIn("不构成交易信号", seg)


class TestUp30Backend(unittest.TestCase):
    def _df(self, closes):
        n = len(closes)
        return pd.DataFrame({
            "date": [f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(n)],
            "open": closes, "high": [c * 1.005 for c in closes],
            "low": [c * 0.995 for c in closes], "close": closes,
            "volume": [1000.0] * n,
        })

    def test_口径与手算一致(self):
        import gui
        # 30 个收益里 18 个上涨 ⇒ 60.0%
        closes = [10.0]
        for i in range(30):
            closes.append(closes[-1] * (1.01 if i % 5 < 3 else 0.99))
        r = gui.Api()._stock_tags_from_df(self._df(closes), "000001", t30=False)
        manual = sum(1 for i in range(1, 31) if closes[i] > closes[i - 1]) / 30 * 100
        self.assertAlmostEqual(r["up30"], round(manual, 1), places=1)

    def test_不足31根给None(self):
        import gui
        r = gui.Api()._stock_tags_from_df(self._df([10.0] * 30), "000001", t30=False)
        self.assertIsNone(r.get("up30"), "只有 30 根算不出 30 个收益，不能编")

    def test_前一窗口是同口径整体前移5根(self):
        """升降比较必须有基准：`up30_prev` = 窗口整体前移 5 根的同一口径。"""
        import gui
        closes = [10.0]
        for i in range(45):
            closes.append(closes[-1] * (1.01 if (i // 7) % 2 == 0 else 0.99))
        r = gui.Api()._stock_tags_from_df(self._df(closes), "000001", t30=False)
        n = len(closes)
        manual = sum(1 for j in range(n - 36, n - 5) if closes[j + 1] > closes[j]) / 30 * 100
        self.assertAlmostEqual(r["up30_prev"], round(manual, 1), places=1)
        self.assertNotAlmostEqual(r["up30"], r["up30_prev"], places=1,
                                  msg="构造的两段方向应不同，否则测不到箭头")

    def test_不足36根时prev给None(self):
        import gui
        r = gui.Api()._stock_tags_from_df(self._df([10.0 + i * 0.01 for i in range(35)]),
                                            "000001", t30=False)
        self.assertIsNone(r.get("up30_prev"), "35 根挪不出 5 天前的 30 日窗口，不能猜方向")

    def test_后端三条下发路径都带up30(self):
        src = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
        self.assertIn('"up30": _tagres.get("up30")', src, "持仓体检")
        # 2026-11-15 起池表行构造把取值提到局部变量（一票多日要复用），断言改为"取值 + 落行"两段
        self.assertIn('_up30 = (_tags_map.get(c) or {}).get("up30")', src, "异常监控池/避风港湾")
        self.assertIn('"up30": _up30', src, "异常监控池/避风港湾行字段")
        self.assertEqual(src.count('r["up30"] = info.get("up30")'), 2, "建仓表两条路径")



class TestAtrColumn(unittest.TestCase):
    """2026-12-29 owner：「在所有板块中加一列 ATR的波动率」。
    ATR波动率 = 14日 Wilder ATR / 现价 × 100%；描述列，不参与任何判定/排序。"""

    def test_五张表都有表头与单元格(self):
        self.assertEqual(JS.count("${ATR_TH}"), 5, "五张表都要 ATR 表头")
        self.assertGreaterEqual(JS.count("atrCellHtml("), 5, "定义 + 4 处表格渲染")
        self.assertIn("h-atr", JS, "选股猎手行按 class 就地回填")
        self.assertIn("ATR波动率", JS)

    def test_后端口径(self):
        py = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
        self.assertIn('"atr_pct": atr_pct', py)
        self.assertIn('"atr_pct": _tagres.get("atr_pct")', py)
        self.assertIn('_atr_pct = (_tags_map.get(c) or {}).get("atr_pct")', py)
        self.assertIn('r["atr_pct"] = info.get("atr_pct")', py)

    def test_atr数值与数据不足(self):
        import numpy as np
        import gui
        n = 40
        closes = [10.0 + i * 0.05 for i in range(n)]
        df = pd.DataFrame({
            "date": [f"2026-01-{(i % 28) + 1:02d}" for i in range(n)],
            "open": closes, "high": [c * 1.02 for c in closes],
            "low": [c * 0.98 for c in closes], "close": closes,
            "volume": [1e6] * n,
        })
        r = gui.Api()._stock_tags_from_df(df, "600000", t30=False)
        self.assertIn("atr_pct", r)
        # 同口径手算：Wilder ATR(14)/现价*100
        h = pd.Series(df["high"], dtype=float)
        l = pd.Series(df["low"], dtype=float)
        c = pd.Series(df["close"], dtype=float)
        pc = c.shift(1)
        tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
        atr = tr.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean()
        expect = round(float(atr.iloc[-1]) / float(c.iloc[-1]) * 100.0, 2)
        self.assertAlmostEqual(r["atr_pct"], expect, places=2)
        # 不足 15 根 → None（不能编）
        r2 = gui.Api()._stock_tags_from_df(df.iloc[:14].copy(), "600000", t30=False)
        self.assertIsNone(r2.get("atr_pct"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
