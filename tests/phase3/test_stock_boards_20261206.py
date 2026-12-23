# -*- coding: utf-8 -*-
"""K线速查「所属板块概念」守卫（2026-12-06 owner）。

`Api.stock_boards` 的契约：
  · 6 位码 → 该股**全部** category/concept 槽位（一级板块 + 二级/三级概念）；
  · **指数前缀不串号**：`sh000001` 去掉字母就是 000001（平安银行），必须判成"不入池"，
    不能返回平安银行的银行板块（这是本文件最主要的回归点）；
  · 概念表外（ETF/场外）返回 ok=True + 空槽位 + 提示，永不抛；
  · js_api 线程零网络：只读本地概念表（按 mtime 缓存）。
"""
import os
import re
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402

GUI_SRC = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
APP_JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")


class TestStockBoards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = gui.Api()

    def test_股票返回全部槽位(self):
        r = self.api.stock_boards("600362")
        self.assertTrue(r["ok"])
        self.assertEqual(r["name"], "江西铜业")
        self.assertEqual(r["boards"], ["有色金属"])
        self.assertIn("工业金属-铜", r["slots"][0]["concepts"])
        self.assertTrue(r["slots"][0]["descs"].get("工业金属"), "二级概念要有注释")

    def test_多槽位股票按槽位分组(self):
        r = self.api.stock_boards("000858")
        self.assertIn("大消费", r["boards"])
        # 2026-12-11 消费二级收敛后当前槽位概念为「白酒 / 白酒-白酒」
        self.assertEqual(["白酒", "白酒-白酒"], r["slots"][0]["concepts"])
        self.assertEqual("大消费", r["slots"][0]["board"])

    def test_指数前缀不串号(self):
        """sh000001 ≠ 000001（平安银行）——去字母后查表会串到银行板块。"""
        r = self.api.stock_boards("sh000001")
        self.assertTrue(r["ok"])
        self.assertEqual(r["slots"], [])
        self.assertIn("指数", r["note"])
        # 对照组：裸 000001 仍是平安银行（该码在概念表里）
        r2 = self.api.stock_boards("000001")
        self.assertNotEqual(r2["slots"], [])

    def test_概念表外不抛(self):
        r = self.api.stock_boards("510300")
        self.assertTrue(r["ok"])
        self.assertEqual(r["slots"], [])
        self.assertTrue(r["note"])

    def test_调用线程零网络_只是本地读(self):
        """铁律②：方法体里不许出现出网调用。"""
        i = GUI_SRC.index("def stock_boards")
        body = GUI_SRC[i:i + 4000]
        for bad in ("urlopen(", "requests.get(", "requests.post(", "pooled_get("):
            self.assertNotIn(bad, body, f"stock_boards 不许出网：{bad}")

    def test_前端版本串与缓存已接(self):
        idx = Path(_ROOT, "web", "index.html").read_text(encoding="utf-8")
        m = re.search(r'app\.js\?v=([0-9A-Za-z]+)', idx)
        self.assertTrue(m, "index.html 缺少 app.js?v= 缓存版本引用")
        self.assertIn(f"app_boot_{m.group(1)}", APP_JS,
                      "app.js 的 app_boot_ 版本必须与 index.html 对齐")
        self.assertIn("apiCall(\"stock_boards\"", APP_JS)
        self.assertIn("_STOCK_BOARDS_TTL_MS", APP_JS)


if __name__ == "__main__":
    unittest.main()
