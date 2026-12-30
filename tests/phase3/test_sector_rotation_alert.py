# -*- coding: utf-8 -*-
"""板块轮动成交飞书通知（core.sector_rotation_alert）单测（离线临时目录）。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TestSectorRotationAlert(unittest.TestCase):
    def setUp(self):
        from core import sector_rotation_alert as SA
        self.SA = SA
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.buy = {"side": "BUY", "code": "601665", "name": "齐鲁银行", "board": "金融",
                    "slot": 1, "strategy": "defense_weak", "qty": 13800, "price": 7.07,
                    "amount": 97566.0, "pct_of_total": 19.91, "reason": "开盘买入"}

    def test_卡片包含关键词与成交明细(self):
        c = self.SA.build_trade_card([self.buy], date="2026-12-30",
                                     executed_at="09:30:59", source="开盘执行")
        txt = json.dumps(c, ensure_ascii=False)
        self.assertIn("掘金模拟盘", txt)
        self.assertIn("齐鲁银行", txt)
        self.assertIn("601665", txt)
        self.assertIn("金融", txt)
        self.assertIn("槽 1", txt)
        self.assertIn("defense_weak", txt)
        self.assertIn("13,800", txt)
        self.assertIn("7.070", txt)
        self.assertIn("19.91%", txt)
        self.assertIn("板块轮动成交", txt)

    def test_推送去重与失败重试(self):
        SA = self.SA
        calls = []

        def fake_send(payload, **kw):
            calls.append((payload, kw))
            return (True, "")

        with mock.patch.object(SA, "send_feishu_payload_ex", side_effect=fake_send):
            r1 = SA.push_trades([self.buy], date="2026-12-30", executed_at="09:30:59",
                                source="开盘执行", root=self.root)
            self.assertTrue(r1["sent"])
            self.assertEqual(r1["new_keys"], ["BUY:601665"])
            self.assertEqual(len(calls), 1)
            self.assertIn("srot-trade-2026-12-30-BUY:601665", calls[0][1].get("message_id", ""))
            # 同日同方向同代码不重复推
            r2 = SA.push_trades([self.buy], date="2026-12-30", executed_at="09:30:59",
                                source="开盘执行", root=self.root)
            self.assertFalse(r2["sent"])
            self.assertEqual(r2["reason"], "already_pushed")
            self.assertEqual(len(calls), 1)
            # 同日卖出不同方向可推
            sell = dict(self.buy, side="SELL", qty=1000, reason="盘中破MA5")
            r3 = SA.push_trades([sell], date="2026-12-30", executed_at="10:15:00",
                                source="盘中破MA5离场", root=self.root)
            self.assertTrue(r3["sent"])
            self.assertEqual(len(calls), 2)
            # 次日重新推
            r4 = SA.push_trades([self.buy], date="2026-12-31", executed_at="09:30:59",
                                source="开盘执行", root=self.root)
            self.assertTrue(r4["sent"])
            self.assertEqual(len(calls), 3)

        # dry_run 不发网络
        r5 = SA.push_trades([self.buy], date="2027-01-04", executed_at="09:30:59",
                            source="开盘执行", root=self.root, dry_run=True)
        self.assertEqual(r5["reason"], "dry_run")
        # 失败不写去重，可重试
        with mock.patch.object(SA, "send_feishu_payload_ex", return_value=(False, "timeout")):
            r6 = SA.push_trades([self.buy], date="2027-01-05", executed_at="09:30:59",
                                source="开盘执行", root=self.root)
            self.assertFalse(r6["sent"])
        with mock.patch.object(SA, "send_feishu_payload_ex", return_value=(True, "")):
            r7 = SA.push_trades([self.buy], date="2027-01-05", executed_at="09:30:59",
                                source="开盘执行", root=self.root)
            self.assertTrue(r7["sent"])

    def test_无成交不推送(self):
        r = self.SA.push_trades([], date="2026-12-30", root=self.root)
        self.assertFalse(r["sent"])
        self.assertEqual(r["reason"], "no_trade")


if __name__ == "__main__":
    unittest.main()
