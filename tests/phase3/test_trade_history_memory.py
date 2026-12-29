# -*- coding: utf-8 -*-
"""手动盘盈亏分析「记忆功能」：反复上传近一年交割单，只更新变化信息（2026-12-29 owner）。

守三件事：
  1) 日期窗口外的旧历史永远保留（旧年份不会因为只传近一年被冲掉）；
  2) 窗口内同键行不重复计数、费用被券商修正的行按「更新」替换而不是叠加、
     新行按「新增」、窗口内旧文件已没有的行按「移除」；
  3) 导入记忆（文件指纹 + 每次 diff）落盘进台账，load_trade_history 可读、UI 展示。
全离线：临时目录 + mock 落盘路径。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402

HEAD = ["资金账号", "成交日期", "证券代码", "证券名称", "操作", "成交数量",
        "成交均价", "成交金额", "发生金额"]


def _xlsx(path: Path, rows):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(list(HEAD))
    for r in rows:
        ws.append(list(r))
    wb.save(path)
    return path


class TestRollingYearMemory(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        self.ledger = self.d / "trade_history_ledger.json"
        self.acc = self.d / "accounts_config.json"
        self.acc.write_text(json.dumps({"accounts": {}}), encoding="utf-8")
        self._patches = [
            patch.object(gui, "TRADE_HISTORY_LEDGER", self.ledger),
            patch.object(gui, "PORTFOLIO", self.acc),
            patch.object(gui, "PORTFOLIO_LEGACY", self.d / "none.json"),
            patch.object(gui, "_save_import_snapshot", lambda led: ""),
            patch.object(gui, "HOLDINGS_MANUAL", self.d / "holdings_manual.json"),
        ]
        for p in self._patches:
            p.start()
        self.api = gui.Api()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def test_旧年份保留_窗口内只更新变化信息(self):
        # ① 首次导入：含 2024 老历史 + 2025-06-02 一笔
        p1 = _xlsx(self.d / "old.xlsx", [
            ("东方", "2024-06-03", "600000", "甲", "买入", 100, 10.0, 1000, -1005),
            ("东方", "2025-06-02", "600000", "甲", "买入", 200, 11.0, 2200, -2205),
        ])
        r1 = self.api.import_trade_history(path=str(p1))
        self.assertTrue(r1["imported"], r1)
        self.assertEqual(r1["range"]["n_trades"], 2)
        self.assertEqual(r1["import_memory"]["total_trades"], 2)
        self.assertEqual(r1["import_memory"]["last_diff"]["added"], 2)
        self.assertEqual(len(r1["import_memory"]["files"]), 1)
        self.assertEqual(len(r1["import_memory"]["files"][0]["sha256"]), 64)

        # ② 上传「近一年」：2025-06-02~2026-06-01
        #    2024 老行在窗口外必须保留；含 1 笔相同 + 2 笔新增
        p2 = _xlsx(self.d / "last_year.xlsx", [
            ("东方", "2025-06-02", "600000", "甲", "买入", 200, 11.0, 2200, -2205),
            ("东方", "2025-09-01", "600001", "乙", "买入", 100, 20.0, 2000, -2005),
            ("东方", "2026-01-05", "600000", "甲", "卖出", 100, 12.0, 1200, 1194),
        ])
        r2 = self.api.import_trade_history(path=str(p2))
        self.assertTrue(r2["imported"], r2)
        self.assertEqual(r2["range"]["start"], "2024-06-03", "窗口外旧历史必须保留")
        self.assertEqual(r2["range"]["n_trades"], 4)
        d2 = r2["import_memory"]["last_diff"]
        self.assertEqual(d2["unchanged"], 1)
        self.assertEqual(d2["added"], 2)
        self.assertEqual(d2["updated"], 0)
        self.assertEqual(d2["removed"], 0)
        self.assertEqual(d2["retained"], 1, "2024 老行保留")

        # ③ 再传一次滚动近一年：券商修正了 2025-06-02 费用（-2205→-2206）、
        #    删掉 2025-09-01、新增 2026-05-01；2026-01-05 未变。
        p3 = _xlsx(self.d / "last_year_v2.xlsx", [
            ("东方", "2025-06-02", "600000", "甲", "买入", 200, 11.0, 2200, -2206),
            ("东方", "2026-01-05", "600000", "甲", "卖出", 100, 12.0, 1200, 1194),
            ("东方", "2026-05-01", "600001", "乙", "买入", 50, 21.0, 1050, -1055),
        ])
        r3 = self.api.import_trade_history(path=str(p3))
        self.assertTrue(r3["imported"], r3)
        self.assertEqual(r3["range"]["start"], "2024-06-03", "旧年份不能丢")
        self.assertEqual(r3["range"]["n_trades"], 4, "修正行替换旧行，不能叠加成 5 笔")
        d3 = r3["import_memory"]["last_diff"]
        self.assertEqual(d3["unchanged"], 1)
        self.assertEqual(d3["updated"], 1, "费用修正按更新处理")
        self.assertEqual(d3["added"], 1)
        self.assertEqual(d3["removed"], 1, "窗口内旧记录不再出现按移除处理")
        self.assertEqual(d3["retained"], 1)

        # 落盘记忆与原始成交行：修正后的费用生效、被移除的票不再在
        saved = json.loads(self.ledger.read_text(encoding="utf-8"))
        self.assertEqual(saved["range"]["n_trades"], 4)
        self.assertEqual(len(saved["import_memory"]["files"]), 3)
        self.assertEqual(saved["import_memory"]["last_diff"], d3)
        self.assertEqual(saved["import_memory"]["last_files"], ["last_year_v2.xlsx"])
        tr = [t for t in saved["trades"] if t["date"] == "2025-06-02"]
        self.assertEqual(len(tr), 1)
        self.assertAlmostEqual(tr[0]["occur"], -2206.0, places=2)
        self.assertFalse(any(t["date"] == "2025-09-01" for t in saved["trades"]))

        # load_trade_history 返回记忆摘要但不泄露原始 trades
        loaded = self.api.load_trade_history()
        self.assertIn("import_memory", loaded)
        self.assertNotIn("trades", loaded)
        self.assertEqual(loaded["import_memory"]["total_trades"], 4)

    def test_同文件重传零变化(self):
        p = _xlsx(self.d / "same.xlsx", [
            ("东方", "2025-06-02", "600000", "甲", "买入", 100, 10.0, 1000, -1005),
            ("东方", "2025-08-01", "600000", "甲", "卖出", 100, 11.0, 1100, 1094),
        ])
        r1 = self.api.import_trade_history(path=str(p))
        r2 = self.api.import_trade_history(path=str(p))
        d2 = r2["import_memory"]["last_diff"]
        self.assertEqual(d2["added"], 0)
        self.assertEqual(d2["updated"], 0)
        self.assertEqual(d2["removed"], 0)
        self.assertEqual(d2["unchanged"], 2)
        self.assertEqual(r2["range"]["n_trades"], 2)
        self.assertEqual(r2["import_memory"]["total_trades"], 2)
        # 记忆文件历史保留两次（可按 sha256 看出是同一份文件）
        hs = [f["sha256"] for f in r2["import_memory"]["files"]]
        self.assertEqual(len(hs), 2)
        self.assertEqual(hs[0], hs[1])


class TestMemoryUi(unittest.TestCase):
    def test_UI显示记忆与本次更新(self):
        root = Path(_ROOT)
        js = (root / "web" / "app.js").read_text(encoding="utf-8")
        html = (root / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("import_memory", js)
        self.assertIn("🧠 记忆", js)
        self.assertIn("每次上传「近一年交割单」即可", js)
        self.assertIn("last_diff", js)
        import re
        m = re.search(r"app\.js\?v=([0-9a-z]+)", html)
        self.assertTrue(m and f"app_boot_{m.group(1)}" in js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
