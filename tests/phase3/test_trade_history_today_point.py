# -*- coding: utf-8 -*-
"""台账「今日点」补点（2026-10-23 owner：「累计收益趋势的图没更新到今天」）。

背景：`core.trade_history` 的 `cum`/`cum_all` 是**按成交日**逐日累计的 ⇒ 最后一点 =
最后一个**成交日**。今天没成交时，那张「含浮动」的曲线就停在昨天，可浮动明明每天都变。

`gui.Api._ledger_append_today` 在**收盘后**、且台账里还没有今天的成交时，补一个点：
已实现/累计买入不变，`cum_total = 已实现 + 浮动`（浮动取台账里的 `unrealized`）。
盘中不补（台账里的 `last_price` 不是今天的收盘价）。

运行：python -m pytest tests/phase3/test_trade_history_today_point.py -q
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402

APPEND = gui.Api._ledger_append_today


def _ledger():
    return {
        "data_through": "2026-10-22",
        "cum": [{"account": "A", "date": "2026-10-22", "cum_realized": -100.0,
                 "cum_buy": 1000.0, "pct": -10.0, "cum_total": -150.0}],
        "cum_all": [{"date": "2026-10-22", "cum_realized": -100.0, "cum_buy": 1000.0,
                     "pct": -10.0, "cum_total": -150.0, "pct_total": -15.0, "delta_total": 0.0}],
        "stocks": [{"account": "A", "unrealized": -20.0}],
        "total_realized": -100.0, "total_unrealized": -20.0,
    }


class TestLedgerTodayPoint(unittest.TestCase):
    def setUp(self):
        days = ("2026-10-22", "2026-10-23")

        def target(now):
            cutoff = (now.date() if now.strftime("%H:%M") >= "15:00"
                      else now.date() - timedelta(days=1)).isoformat()
            return max((day for day in days if day <= cutoff), default=None)

        patcher = patch.object(gui.Api, "_ledger_eod_target", side_effect=target)
        patcher.start()
        self.addCleanup(patcher.stop)
        # 2026-12-08：`_ledger_append_today` 会读 holdings_manual.json 叠「券商口径」，
        # 测试必须指向空文件（否则读真实持仓、断言随实盘漂移）。
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.holdings = Path(self._tmp.name) / "holdings_manual.json"
        self.holdings.write_text("{}", encoding="utf-8")
        hp = patch.object(gui, "HOLDINGS_MANUAL", self.holdings)
        hp.start()
        self.addCleanup(hp.stop)

    def test_收盘后补今日点(self):
        d = _ledger()
        APPEND(d, datetime(2026, 10, 23, 16, 30))
        self.assertEqual(d["cum"][-1]["date"], "2026-10-23")
        self.assertAlmostEqual(d["cum"][-1]["cum_total"], -120.0)      # 已实现 −100 + 浮动 −20
        self.assertTrue(d["cum"][-1]["today_est"])
        self.assertEqual(d["cum"][-1]["price_date"], "2026-10-23")
        self.assertAlmostEqual(d["cum_all"][-1]["cum_total"], -120.0)
        self.assertAlmostEqual(d["cum_all"][-1]["delta_total"], 30.0)  # 比 10-22 的 −150 好了 30
        self.assertAlmostEqual(d["cum_all"][-1]["pct_total"], -12.0)
        self.assertAlmostEqual(d["total_pnl"], -120.0)
        self.assertEqual(d["curve_through"], "2026-10-23")

    def test_周六也回补周五且末值与总盈亏一致(self):
        d = _ledger()
        APPEND(d, datetime(2026, 10, 24, 12, 20))
        self.assertEqual(d["cum_all"][-1]["date"], "2026-10-23")
        self.assertEqual(d["cum_all"][-1]["price_date"], "2026-10-23")
        self.assertAlmostEqual(d["cum_all"][-1]["cum_total"], d["total_pnl"])
        self.assertEqual(d["curve_through"], "2026-10-23")

    def test_盘中不补(self):
        d = _ledger()
        APPEND(d, datetime(2026, 10, 23, 10, 30))
        self.assertEqual(len(d["cum"]), 1, "盘中台账的 last_price 不是今日收盘 ⇒ 补了就是假数")

    def test_今天已有成交不补(self):
        d = _ledger()
        d["data_through"] = "2026-10-23"
        APPEND(d, datetime(2026, 10, 23, 16, 30))
        self.assertEqual(len(d["cum"]), 1)

    def test_幂等(self):
        d = _ledger()
        APPEND(d, datetime(2026, 10, 23, 16, 30))
        APPEND(d, datetime(2026, 10, 23, 16, 40))
        self.assertEqual(len(d["cum"]), 2, "重复调用不能补出第二个今日点")
        self.assertEqual(len(d["cum_all"]), 2)

    def test_空台账不炸(self):
        APPEND({}, datetime(2026, 10, 23, 16, 30))
        APPEND({"cum": []}, datetime(2026, 10, 23, 16, 30))

    def test_导入已到目标日也刷新浮动(self):
        """2026-12-08：`data_through >= target` 时原先整体 return ⇒ 导入后台账浮动永远不刷新。

        现在浮动刷新与补点解耦：仍按日线缓存最后一根重算在场持仓，只是**不补曲线点**。
        """
        d = _ledger()
        d["data_through"] = "2026-10-23"
        d["total_realized"], d["total_unrealized"] = 5.0, 0.0
        d["stocks"] = [{"account": "A", "code": "600000", "open_qty": 100,
                        "cost_basis": 900.0, "realized": 5.0, "unrealized": 0.0,
                        "market_value": 0.0, "total_pnl": 5.0}]
        with patch("core.trade_history.daily_last_close", return_value=10.0):
            APPEND(d, datetime(2026, 10, 23, 10, 30))
        s = d["stocks"][0]
        self.assertAlmostEqual(s["unrealized"], 100.0)      # 10 × 100 − 900
        self.assertAlmostEqual(s["total_pnl"], 105.0)
        self.assertAlmostEqual(d["total_unrealized"], 100.0)
        self.assertAlmostEqual(d["total_pnl"], 105.0)
        self.assertEqual(len(d["cum"]), 1, "盘中仍不补今日点，只刷浮动")

    def test_券商口径按实持股数与摊薄成本(self):
        """2026-12-08 owner：「拓维盈亏还是不对」——券商「参考盈亏」只算当前持仓段。"""
        self.holdings.write_text(json.dumps({
            "600000": {"qty": 600, "cost": 32.197},
            "600001": {"qty": 100, "cost": 5.0},
        }), encoding="utf-8")
        d = _ledger()
        d["stocks"] = [{"account": "A", "code": "600000", "open_qty": 300,
                        "cost_basis": 300 * 32.5767, "realized": -5113.52,
                        "unrealized": 0.0, "market_value": 0.0, "total_pnl": -5113.52}]
        with patch("core.trade_history.daily_last_close", return_value=34.37):
            APPEND(d, datetime(2026, 10, 23, 10, 30))
        s = d["stocks"][0]
        self.assertEqual(s["pos_qty"], 600)
        self.assertAlmostEqual(s["pos_cost"], 32.197, places=4)
        self.assertEqual(s["pos_gap"], 300, "当日买入 300 股还没导入 ⇒ 差额 +300")
        self.assertAlmostEqual(s["broker_pnl"], round(600 * 34.37 - 600 * 32.197, 2), places=2)
        # 台账口径**不受影响**：浮动仍按台账 open_qty=300 与移动加权成本算
        self.assertAlmostEqual(s["unrealized"], round(300 * 34.37 - 300 * 32.5767, 2), places=2)
        self.assertAlmostEqual(s["total_pnl"], round(-5113.52 + s["unrealized"], 2), places=2)

    def test_多账户台账不叠加券商口径(self):
        """holdings_manual 是不分账户的一张表 ⇒ 台账多账户时无法归属，宁可不给（不猜）。"""
        self.holdings.write_text(json.dumps({"600000": {"qty": 600, "cost": 32.197}}),
                                 encoding="utf-8")
        d = _ledger()
        d["stocks"] = [{"account": "A", "code": "600000", "open_qty": 300,
                        "cost_basis": 9000.0, "realized": 0.0, "unrealized": 0.0,
                        "market_value": 0.0, "total_pnl": 0.0},
                       {"account": "B", "code": "600000", "open_qty": 100,
                        "cost_basis": 3000.0, "realized": 0.0, "unrealized": 0.0,
                        "market_value": 0.0, "total_pnl": 0.0}]
        with patch("core.trade_history.daily_last_close", return_value=10.0):
            APPEND(d, datetime(2026, 10, 23, 10, 30))
        for s in d["stocks"]:
            self.assertNotIn("broker_pnl", s)
            self.assertNotIn("pos_qty", s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
