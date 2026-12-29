# -*- coding: utf-8 -*-
"""持仓组合风险（ATR波动率 + |5日乖离率|）与「框住两列」的离线单测（2026-12-29）。"""
import re
import unittest
from pathlib import Path

import gui

_ROOT = Path(__file__).resolve().parents[2]
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_HTML = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
_CSS = (_ROOT / "web" / "style.css").read_text(encoding="utf-8")


class TestHoldingsCombinedRisk(unittest.TestCase):
    def test_组合风险分数和阈值(self):
        self.assertEqual(gui.HOLDINGS_RISK_THRESHOLD, 10.0)
        # ATR 8% + |乖离 −5%| = 13 ≥ 10 → 警报
        self.assertEqual(gui.holdings_combined_risk(-5.0, 8.0), (13.0, True, True))
        # ATR 4.9% + |乖离 +5%| = 9.9 < 10 → 不警报
        self.assertEqual(gui.holdings_combined_risk(5.0, 4.9), (9.9, False, True))
        # 边界正好 10 → 警报
        self.assertEqual(gui.holdings_combined_risk(4.0, 6.0), (10.0, True, True))
        # 缺数据/NaN 不猜、不报警
        self.assertEqual(gui.holdings_combined_risk(None, 5.0), (None, False, False))
        self.assertEqual(gui.holdings_combined_risk(float("nan"), 5.0), (None, False, False))

    def test_体检行带风险字段(self):
        py = (_ROOT / "gui.py").read_text(encoding="utf-8")
        self.assertIn('"risk_score": _risk_score', py)
        self.assertIn('"risk_alert": _risk_alert', py)
        self.assertIn('"risk_threshold": HOLDINGS_RISK_THRESHOLD', py)
        self.assertIn("holdings_combined_risk(", py)

    def test_UI特别警报(self):
        self.assertIn("const HOLDINGS_RISK_TH = 10", _JS)
        self.assertIn("function holdingsRiskOf(", _JS)
        self.assertIn("ob-risk-banner", _JS)
        self.assertIn("ob-risk-row", _JS)
        self.assertIn("ob-risk-badge", _JS)
        self.assertIn('playAlert("HOLDINGS_RISK")', _JS)
        self.assertIn('kind === "HOLDINGS_RISK"', _JS)
        self.assertIn("_obRiskSound(_riskRows)", _JS)
        self.assertIn(".ob-risk-banner", _CSS)
        self.assertIn("tr.ob-risk-row", _CSS)
        m = re.search(r"app\.js\?v=([0-9a-z]+)", _HTML)
        self.assertTrue(m and f"app_boot_{m.group(1)}" in _JS, "app.js 版本串需对齐")


class TestRiskBoxColumns(unittest.TestCase):
    """2026-12-29 owner：「5日乖离率和ATR用框框出来」——两列并排套一个框。"""

    def test_五张表都套框(self):
        self.assertEqual(_JS.count('class="num riskbox-l" title="${BIAS5_TH_TITLE}"'), 5)
        self.assertIn('const ATR_TH = `<th class="num riskbox-r"', _JS)
        self.assertIn('class="num riskbox-l ${cls || ""}"', _JS)
        self.assertIn('class="num riskbox-r ${cls || ""}"', _JS)
        self.assertIn("h-bias5 riskbox-l", _JS)
        self.assertIn("h-atr riskbox-r", _JS)

    def test_CSS边框(self):
        self.assertIn("table th.riskbox-l, table td.riskbox-l", _CSS)
        self.assertIn("table th.riskbox-r, table td.riskbox-r", _CSS)
        self.assertIn("border-left: 2px solid var(--accent)", _CSS)
        self.assertIn("border-right: 2px solid var(--accent)", _CSS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
