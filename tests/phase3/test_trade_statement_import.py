# -*- coding: utf-8 -*-
"""「添加历史交割单」导入链（2026-12-08 owner）。

背景：券商同时提供「历史成交」和「交割单」，**互为补充、同属一个账户** ⇒ 双按钮：
`import_trade_history`（历史成交）与 `import_trade_statement`（追加交割单）。
本测试守四件事：

  1) 台账只有一个账户时，交割单**默认并入该账户**（不问账户名、不另立账户）；
  2) 两份来源各自打 `_src`：重导「历史成交」只替换 history 行，**不冲掉交割单补的行**；
  3) 台账里已有**多个账户**且文件无资金账号列时，才返回 `needs_account` + 账户候选；
  4) `core.build_from_files(account=...)` 覆盖旧区间时按**全量重导**替换该账户旧流水，
     不会把同一段历史算两遍。

全离线：不读真实台账、不联网（导入写盘全部指向临时目录）。

运行：python -m pytest tests/phase3/test_trade_statement_import.py -q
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

import core.trade_history as j  # noqa: E402
import gui  # noqa: E402

HEAD = ["成交日期", "证券代码", "证券名称", "操作", "成交数量", "成交均价", "成交金额", "发生金额"]


def _xlsx(path: Path, header, rows):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    wb.save(path)
    return path


class TestForceAccount(unittest.TestCase):
    """core.build_from_files(account=...) —— 强制归户 + 全量重导。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_无账户列按强制账户另立一本(self):
        p1 = _xlsx(self.d / "东方.xlsx", HEAD,
                   [("2026-01-02", "600000", "测试甲", "买入", 100, 10, 1000, -1005)])
        led0 = j.build_from_files([p1])
        self.assertEqual([a["account"] for a in led0["accounts"]], ["东方"])

        # 另一账号的交割单：没有资金账号列（PDF 交割单就是这种）
        p2 = _xlsx(self.d / "交割单.xlsx", HEAD, [
            ("2026-01-03", "600000", "测试甲", "买入", 200, 11, 2200, -2205),
            ("2026-01-04", "600000", "测试甲", "卖出", 200, 12, 2400, 2390),
        ])
        led = j.build_from_files([p2], prev_trades=led0["trades"], account="国盛")
        self.assertEqual(sorted(a["account"] for a in led["accounts"]), ["东方", "国盛"])
        by = {(s["account"], s["code"]): s for s in led["stocks"]}
        self.assertEqual(by[("东方", "600000")]["open_qty"], 100)      # 主账户没被并脏
        self.assertEqual(by[("东方", "600000")]["realized"], 0.0)
        self.assertAlmostEqual(by[("国盛", "600000")]["realized"], 185.0, places=2)

    def test_强制账户全量重导替换旧流水(self):
        p1 = _xlsx(self.d / "a.xlsx", HEAD,
                   [("2026-01-02", "600000", "测试甲", "买入", 100, 10, 1000, -1005)])
        led0 = j.build_from_files([p1], account="国盛")
        # 全量重导：同一笔的费率不同（去重键对不上），但区间覆盖了旧区间 ⇒ 必须替换而非叠加
        p2 = _xlsx(self.d / "b.xlsx", HEAD, [
            ("2026-01-02", "600000", "测试甲", "买入", 100, 10, 1000, -1006),
            ("2026-01-03", "600000", "测试甲", "卖出", 100, 11, 1100, 1090),
        ])
        led = j.build_from_files([p2], prev_trades=led0["trades"], account="国盛")
        self.assertEqual(led["range"]["n_trades"], 2, "全量重导不能把旧流水再算一遍")
        s = led["stocks"][0]
        self.assertEqual(s["open_qty"], 0)
        self.assertAlmostEqual(s["realized"], 84.0, places=2)          # 1090 − 1006

    def test_两份来源互补_重导历史成交不冲掉交割单(self):
        """交割单与历史成交同属一个账户、互为补充：各自全量重导只替换自己那份。"""
        p_hist = _xlsx(self.d / "东方.xlsx", HEAD,
                       [("2026-01-02", "600000", "测试甲", "买入", 100, 10, 1000, -1005)])
        led1 = j.build_from_files([p_hist])                            # 来源=history
        self.assertEqual([a["account"] for a in led1["accounts"]], ["东方"])

        p_stmt = _xlsx(self.d / "交割单.xlsx", HEAD, [
            ("2026-01-03", "600000", "测试甲", "买入", 200, 11, 2200, -2205),
            ("2026-01-04", "600000", "测试甲", "卖出", 200, 12, 2400, 2390),
        ])
        led2 = j.build_from_files([p_stmt], prev_trades=led1["trades"], source="statement")
        self.assertEqual(led2["range"]["n_trades"], 3)
        self.assertEqual({t["_src"] for t in led2["trades"]}, {"history", "statement"})

        # 重导「历史成交」：新文件覆盖了 history 旧区间（01-02 ~ 01-05）⇒ 只替换 history 行，
        # 交割单补进来的 01-03/01-04 必须原样保留
        p_hist2 = _xlsx(self.d / "东方.xlsx", HEAD, [
            ("2026-01-02", "600000", "测试甲", "买入", 100, 10, 1000, -1005),
            ("2026-01-05", "600000", "测试甲", "买入", 50, 13, 650, -655),
        ])
        led3 = j.build_from_files([p_hist2], prev_trades=led2["trades"], source="history")
        self.assertEqual(led3["range"]["n_trades"], 4, "交割单的两笔不能被历史成交重导冲掉")
        srcs = sorted(t["_src"] for t in led3["trades"])
        self.assertEqual(srcs, ["history", "history", "statement", "statement"])
        # 仓位：+100(01-02) +200(01-03) −200(01-04) +50(01-05) = 150
        self.assertEqual(led3["stocks"][0]["open_qty"], 150)


class TestImportStatementApi(unittest.TestCase):
    """gui.Api.import_trade_statement —— 默认并入同一账户；多账户且无账号列才问。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        self.ledger = self.d / "trade_history_ledger.json"
        self.acc = self.d / "accounts_config.json"
        self.acc.write_text(json.dumps({"accounts": {}}), encoding="utf-8")
        self.p_main = _xlsx(self.d / "东方.xlsx", HEAD,
                            [("2026-01-02", "600000", "测试甲", "买入", 100, 10, 1000, -1005)])
        self.p_stmt = _xlsx(self.d / "交割单.xlsx", HEAD, [
            ("2026-01-03", "600000", "测试甲", "买入", 200, 11, 2200, -2205),
            ("2026-01-04", "600000", "测试甲", "卖出", 200, 12, 2400, 2390),
        ])
        self._patches = [
            patch.object(gui, "TRADE_HISTORY_LEDGER", self.ledger),
            patch.object(gui, "PORTFOLIO", self.acc),
            patch.object(gui, "PORTFOLIO_LEGACY", self.d / "none.json"),
            patch.object(gui, "_save_import_snapshot", lambda led: ""),
            # 「券商口径」会读持仓截图对账文件；测试必须指向不存在的临时路径
            patch.object(gui, "HOLDINGS_MANUAL", self.d / "holdings_manual.json"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def test_交割单默认并入同一账户(self):
        """交割单与历史成交互为补充、同属一个账户 ⇒ 不弹账户名，按来源各自维护。"""
        api = gui.Api()
        r0 = api.import_trade_history(path=str(self.p_main))
        self.assertTrue(r0.get("imported"), r0)

        # 台账只有一个账户 ⇒ 直接并入，不再问账户名
        r1 = api.import_trade_statement(path=str(self.p_stmt))
        self.assertTrue(r1.get("imported"), r1)
        self.assertFalse(r1.get("needs_account"))
        self.assertEqual([a["account"] for a in r1["accounts"]], ["东方"])
        self.assertEqual(r1["range"]["n_trades"], 3)
        by = {(s["account"], s["code"]): s for s in r1["stocks"]}
        self.assertEqual(by[("东方", "600000")]["open_qty"], 100)      # +100 +200 −200
        # 同一账户的移动加权：成本 (1005+2205)/300=10.70，卖 200 净 2390（均价 11.95）
        self.assertAlmostEqual(by[("东方", "600000")]["realized"], 250.0, places=2)
        self.assertEqual(r1["import_mode"], "statement")
        # 落盘后的成交行带来源标记：两份导出各自维护，重导一份不冲掉另一份
        saved = json.loads(self.ledger.read_text(encoding="utf-8"))
        self.assertEqual({t.get("_src") for t in saved["trades"]}, {"history", "statement"})

    def test_多账户且无账号列才问账户名(self):
        p2 = _xlsx(self.d / "东莞.xlsx", HEAD,
                   [("2026-01-06", "600001", "测试乙", "买入", 100, 5, 500, -505)])
        api = gui.Api()
        r0 = api.import_trade_history(path=[str(self.p_main), str(p2)])
        self.assertEqual(sorted(a["account"] for a in r0["accounts"]), ["东方", "东莞"])

        r1 = api.import_trade_statement(path=str(self.p_stmt))
        self.assertFalse(r1.get("imported"))
        self.assertTrue(r1.get("needs_account"), r1)
        self.assertEqual(sorted(r1.get("choices") or []), ["东方", "东莞"])
        self.assertEqual(r1.get("suggest"), "", "交割单/table 这类泛名不该被当成账户名")

        r2 = api.import_trade_statement(path=r1["files"], account="东方")
        self.assertTrue(r2.get("imported"), r2)
        self.assertEqual(r2["range"]["n_trades"], 4)                   # 东方 1+2 笔 + 东莞 1 笔
        self.assertEqual(sorted(a["account"] for a in r2["accounts"]), ["东方", "东莞"])

    def test_两份文件互补_合并后台账自检通过(self):
        """2026-12-08 owner 的目标流程：只上传「历史成交 + 交割单」就能得出准数。

        两份文件各带「可用余额」列（券商导出普遍有）⇒ 合并后的重放持仓要能与表内余额
        逐笔对上（`recon.mismatch == 0`），这时已实现/浮动才允许直接采信。
        """
        head_b = ["成交日期", "证券代码", "证券名称", "操作", "成交数量", "成交均价",
                  "成交金额", "可用余额", "发生金额"]
        p_hist = _xlsx(self.d / "hist.xlsx", head_b, [
            ("2026-01-02", "600002", "测试丙", "买入", 100, 10, 1000, 100, -1005),
            ("2026-01-05", "600002", "测试丙", "买入", 200, 9, 1800, 300, -1805),
        ])
        p_stmt = _xlsx(self.d / "stmt.xlsx", head_b, [
            ("2026-03-01", "600002", "测试丙", "卖出", 300, 12, 3600, 0, 3585),
        ])
        api = gui.Api()
        r0 = api.import_trade_history(path=str(p_hist))
        self.assertTrue(r0.get("imported"), r0)
        self.assertTrue(r0["recon"]["is_share_balance"])
        self.assertEqual(r0["recon"]["mismatch"], 0, r0["recon"]["samples"])
        self.assertEqual(r0["range"]["n_trades"], 2)

        r1 = api.import_trade_statement(path=str(p_stmt))
        self.assertTrue(r1.get("imported"), r1)
        self.assertEqual(r1["range"]["n_trades"], 3, "交割单必须并进去，不能另立账户")
        self.assertEqual([a["account"] for a in r1["accounts"]],
                         [a["account"] for a in r0["accounts"]], "两份文件必须归同一个账户")
        # 自检：合并后重放持仓与表内余额逐笔相等（3 笔都有余额列）
        self.assertEqual(r1["recon"]["checked"], 3)
        self.assertEqual(r1["recon"]["mismatch"], 0, r1["recon"]["samples"])
        self.assertEqual(r1["recon"]["orphan"], [])
        s = r1["stocks"][0]
        self.assertEqual(s["open_qty"], 0)
        self.assertAlmostEqual(s["realized"], 775.0, places=2)     # 3585 − (1005 + 1805)
        self.assertAlmostEqual(r1["total_realized"], 775.0, places=2)

    def test_文件自带资金账号则直接归户(self):
        head = ["资金账号"] + HEAD
        p = _xlsx(self.d / "doc.xlsx", head, [
            ("国盛", "2026-01-05", "600000", "测试甲", "买入", 100, 10, 1000, -1005),
        ])
        r = gui.Api().import_trade_statement(path=str(p))
        self.assertTrue(r.get("imported"), r)
        self.assertEqual([a["account"] for a in r["accounts"]], ["国盛"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
