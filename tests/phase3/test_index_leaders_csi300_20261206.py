# -*- coding: utf-8 -*-
"""风向标「指数方格」加沪深300 全成分守卫（2026-12-06）。

owner 实报：截图里的指数方格（上证指数/上证50/深证成指/创业板指/创业板50/科创50/
中证500/中证1000）**没有沪深300** —— 之前只加了页底板块卡，方格漏了。

契约：
  · `core/index_leaders._GM_INDICES` 含 ("沪深300", "SHSE.000300")，`_IDX_COUNTS` = 300（全部成分）；
  · 成员来自 `core.index_membership`（东财完整档），市值走 QuoteBus（东财 push2 被风控、
    GM 终端不可用）；GM 仍作第一优先；
  · 前端：沪深300 格子标「全部成分 N 只」、>60 行限高滚动（`.big`）；
  · `load_quotes_for` 上限必须 ≥1200，否则 300 只指数成分 + 936 只板块行会被**静默截断**。
"""
import os
import re
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core import index_leaders as il  # noqa: E402

GUI_SRC = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
APP_JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
CSS = (Path(_ROOT) / "web" / "style.css").read_text(encoding="utf-8")


class TestIndexLeadersCsi300(unittest.TestCase):
    def test_指数清单与数量(self):
        self.assertIn(("沪深300", "SHSE.000300"), il._GM_INDICES)
        self.assertEqual(il._IDX_COUNTS.get("沪深300"), 300)
        self.assertEqual(il._n_for("沪深300"), 300)

    def test_构建走成分档兜底(self):
        src = Path(_ROOT, "core", "index_leaders.py").read_text(encoding="utf-8")
        self.assertIn("rows = _membership_rows(name, n)", src)
        i = src.index("def _membership_rows")
        body = src[i:i + 1200]
        self.assertIn("members_of(index_name)", body)
        self.assertIn("_quotes_caps", body)

    def test_市值源不再依赖东财push2(self):
        src = Path(_ROOT, "core", "index_leaders.py").read_text(encoding="utf-8")
        i = src.index("def _csi_top")
        body = src[i:i + 1200]
        # 腾讯优先；东财 ulist 只在腾讯也空时兜底
        self.assertLess(body.index("_quotes_caps"), body.index("_em_caps"))

    def test_前端格子与限高滚动(self):
        self.assertIn('name === "沪深300"', APP_JS)
        self.assertIn("全部成分 ${n} 只", APP_JS)
        self.assertIn("n > 60", APP_JS)
        self.assertIn(".il-tile.big", CSS)
        self.assertIn("grid-column: 1 / -1", CSS, "大格子必须整行铺满，否则名称列会被压成 0 宽")
        self.assertIn("display: grid", CSS, "多列写法会横向溢出，必须用 grid")
        # 2026-12-06 owner：不要格内滚动，300 行一次性铺开（页面自身滚动）
        i = CSS.index(".il-tile.big .il-body")
        block = CSS[i:i + 400]
        self.assertNotIn("overflow-y", block, "大格子不许再有格内滚动条")
        self.assertNotIn("max-height", block, "大格子不许限高（限高=逼用户滚轮）")

    def test_科创板创业板配色加粗(self):
        """owner 2026-12-06：风向标里科创板/创业板要不同颜色 + 加粗。"""
        self.assertIn("function mktBoardCls", APP_JS)
        self.assertIn('return "mkt-star"', APP_JS)
        self.assertIn('return "mkt-gem"', APP_JS)
        self.assertIn(".mkt-star { color:", CSS)
        self.assertIn("font-weight: 700", CSS)
        # 板块卡与指数方格两处都要用上
        self.assertIn("mktNameHtml(s.name, s.code)", APP_JS)
        self.assertIn("mktNameHtml(r.name || code, code)", APP_JS)

    def test_行情上限覆盖三百只(self):
        m = re.search(r"_QUOTES_FOR_MAX\s*=\s*(\d+)", GUI_SRC)
        self.assertTrue(m)
        self.assertGreaterEqual(int(m.group(1)), 1200)


if __name__ == "__main__":
    unittest.main()
