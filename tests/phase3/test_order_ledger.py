# -*- coding: utf-8 -*-
"""券商成交账本辅助（core.order_ledger）单测：B3 计划/实际分离、幂等、费用缺失/卖出。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import order_ledger as OL  # noqa: E402


class TestOrderLedger(unittest.TestCase):
    def _ledger(self):
        led = {"entries": [], "orders": []}
        rec = OL.record_order_submitted(
            led, order_id="o1", code="601665", side="BUY", date="2026-12-30",
            strategy="defense_weak", slot=1, reason="slot=1",
            order_limit_price=7.21, planned_qty=1000, planned_amount=7210.0,
            planned_fee=3.61, planned_total_cost=7213.61, submitted_at="2026-12-30 09:30:59")
        ent = {"date": "2026-12-30", "code": "601665", "slot": 1, "qty": 1000,
               "price": 7.21, "amount": 7210.0, "fee": 3.61, "total_cost": 7213.61,
               "strategy": "defense_weak", "side": "BUY"}
        ent.update(OL.planned_fields(order_id="o1", order_limit_price=7.21, planned_qty=1000,
                                     planned_amount=7210.0, planned_fee=3.61,
                                     planned_total_cost=7213.61))
        led["entries"].append(ent)
        self.assertIs(rec, led["orders"][0])
        return led

    def test_submitted_is_not_actual_fill(self):
        led = self._ledger()
        ent = led["entries"][0]
        self.assertEqual(ent["fill_status"], "submitted")
        self.assertEqual(ent["actual_fill_qty"], 0)
        self.assertIsNone(ent["actual_fill_price"])
        self.assertEqual(ent["actual_fee"], "NA")
        self.assertEqual(ent["actual_total_cost"], "NA")
        self.assertEqual(ent["planned_qty"], 1000)

    def test_partial_fills_then_duplicate_filled_idempotent(self):
        led = self._ledger()
        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 2, "volume": 1000,
            "filled_volume": 400, "filled_vwap": 7.10, "id": "o1"}, code="601665",
            side="BUY", now_str="2026-12-30 09:31:00")
        ent = led["entries"][0]
        self.assertEqual(ent["fill_status"], "partial")
        self.assertEqual(ent["actual_fill_qty"], 400)
        self.assertAlmostEqual(ent["actual_fill_price"], 7.10)
        self.assertAlmostEqual(ent["actual_gross_amount"], 2840.0)
        self.assertEqual(ent["actual_fee"], "NA")
        self.assertEqual(ent["actual_total_cost"], "NA")

        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 2, "volume": 1000,
            "filled_volume": 1000, "filled_vwap": 7.15, "id": "o1"}, code="601665",
            side="BUY", now_str="2026-12-30 09:31:01")
        ent = led["entries"][0]
        self.assertEqual(ent["actual_fill_qty"], 1000)
        self.assertAlmostEqual(ent["actual_fill_price"], 7.15)
        self.assertAlmostEqual(ent["actual_gross_amount"], 7150.0)
        self.assertEqual(ent["fill_status"], "filled")
        self.assertEqual(ent["actual_fee"], "NA")

        # 重复 status=3：不累加数量/金额；券商费用写入并计算总成本
        for _ in range(2):
            OL.apply_order_status(led, {
                "symbol": "SHSE.601665", "side": 1, "status": 3, "volume": 1000,
                "filled_volume": 1000, "filled_vwap": 7.15, "commission": 3.57,
                "id": "o1"}, code="601665", side="BUY", now_str="2026-12-30 09:31:02")
        ent = led["entries"][0]
        self.assertEqual(ent["actual_fill_qty"], 1000)
        self.assertAlmostEqual(ent["actual_gross_amount"], 7150.0)
        self.assertAlmostEqual(ent["actual_fee"], 3.57)
        self.assertAlmostEqual(ent["actual_total_cost"], 7153.57)
        self.assertEqual(ent["fill_status"], "filled")
        self.assertEqual(len(led["orders"]), 1)

    def test_higher_cumulative_then_late_lower_partial_keeps_all_actual_fields(self):
        led = self._ledger()
        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 2, "volume": 1000,
            "filled_volume": 600, "filled_vwap": 10.0, "filled_turnover": 6000.0,
            "commission": 6.0, "id": "o1"}, code="601665", side="BUY",
            now_str="2026-12-30 09:31:02")
        ent = led["entries"][0]
        before = {k: ent.get(k) for k in ("actual_fill_qty", "actual_fill_price",
                                          "actual_gross_amount", "actual_fee",
                                          "actual_total_cost", "fill_status", "last_order_status")}
        # 晚到低累计部成（300 股/9 元/2700/3）不得覆盖任何实际字段/状态
        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 2, "volume": 1000,
            "filled_volume": 300, "filled_vwap": 9.0, "filled_turnover": 2700.0,
            "commission": 3.0, "id": "o1"}, code="601665", side="BUY",
            now_str="2026-12-30 09:31:01")
        after = {k: ent.get(k) for k in before}
        self.assertEqual(after, before)
        self.assertEqual(after["actual_fill_qty"], 600)
        self.assertAlmostEqual(after["actual_fill_price"], 10.0)
        self.assertAlmostEqual(after["actual_gross_amount"], 6000.0)
        self.assertAlmostEqual(after["actual_fee"], 6.0)
        self.assertAlmostEqual(after["actual_total_cost"], 6006.0)
        self.assertEqual(after["fill_status"], "partial")
        self.assertEqual(after["last_order_status"], 2)
        self.assertTrue(ent.get("stale_order_status_ignored"))
        # 委托记录 orders 同口径
        orec = led["orders"][0]
        self.assertEqual(orec.get("actual_fill_qty"), 600)
        self.assertAlmostEqual(orec.get("actual_total_cost"), 6006.0)

    def test_late_lower_cumulative_status3_does_not_upgrade_or_overwrite(self):
        led = self._ledger()
        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 2, "volume": 1000,
            "filled_volume": 600, "filled_vwap": 10.0, "filled_turnover": 6000.0,
            "commission": 6.0, "id": "o1"}, code="601665", side="BUY",
            now_str="2026-12-30 09:31:02")
        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 3, "volume": 1000,
            "filled_volume": 300, "filled_vwap": 9.0, "filled_turnover": 2700.0,
            "commission": 3.0, "id": "o1"}, code="601665", side="BUY",
            now_str="2026-12-30 09:31:01")
        ent = led["entries"][0]
        self.assertEqual(ent["fill_status"], "partial")
        self.assertEqual(ent["last_order_status"], 2)
        self.assertEqual(ent["actual_fill_qty"], 600)
        self.assertAlmostEqual(ent["actual_fill_price"], 10.0)
        self.assertAlmostEqual(ent["actual_gross_amount"], 6000.0)
        self.assertAlmostEqual(ent["actual_fee"], 6.0)
        self.assertAlmostEqual(ent["actual_total_cost"], 6006.0)

    def test_same_cumulative_can_backfill_fee_but_never_overwrite_conflict(self):
        led = self._ledger()
        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 2, "volume": 1000,
            "filled_volume": 600, "filled_vwap": 10.0, "filled_turnover": 6000.0,
            "id": "o1"}, code="601665", side="BUY", now_str="2026-12-30 09:31:00")
        ent = led["entries"][0]
        self.assertEqual(ent["actual_fee"], "NA")
        self.assertEqual(ent["actual_total_cost"], "NA")
        # 相同累计量重复，补券商费用 → 允许补齐
        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 2, "volume": 1000,
            "filled_volume": 600, "filled_vwap": 10.0, "filled_turnover": 6000.0,
            "commission": 6.0, "id": "o1"}, code="601665", side="BUY",
            now_str="2026-12-30 09:31:01")
        self.assertAlmostEqual(ent["actual_fee"], 6.0)
        self.assertAlmostEqual(ent["actual_total_cost"], 6006.0)
        # 同累计量冲突值不得覆盖已有 actual
        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 2, "volume": 1000,
            "filled_volume": 600, "filled_vwap": 9.0, "filled_turnover": 5400.0,
            "commission": 3.0, "id": "o1"}, code="601665", side="BUY",
            now_str="2026-12-30 09:31:02")
        self.assertAlmostEqual(ent["actual_fill_price"], 10.0)
        self.assertAlmostEqual(ent["actual_gross_amount"], 6000.0)
        self.assertAlmostEqual(ent["actual_fee"], 6.0)
        self.assertAlmostEqual(ent["actual_total_cost"], 6006.0)
        # 正常 600→1000 递增且最终全成
        OL.apply_order_status(led, {
            "symbol": "SHSE.601665", "side": 1, "status": 3, "volume": 1000,
            "filled_volume": 1000, "filled_vwap": 10.2, "filled_turnover": 10200.0,
            "commission": 10.2, "id": "o1"}, code="601665", side="BUY",
            now_str="2026-12-30 09:31:03")
        self.assertEqual(ent["fill_status"], "filled")
        self.assertEqual(ent["actual_fill_qty"], 1000)
        self.assertAlmostEqual(ent["actual_fill_price"], 10.2)
        self.assertAlmostEqual(ent["actual_total_cost"], 10210.2)

    def test_newer_cumulative_without_fee_resets_stale_fee_for_buy_and_sell(self):
        """新累计量缺费用时，当前费用/总成本必须为 NA；不得拼接旧累计费用。"""
        for side in ("BUY", "SELL"):
            with self.subTest(side=side):
                rec = OL.new_order_record(order_id="fee-" + side, code="601665",
                                          side=side, planned_qty=1000)
                OL.merge_order_status(rec, {
                    "status": 2, "filled_qty": 300, "fill_price": 10.0,
                    "gross_amount": 3000.0, "fee": 3.0, "fee_key": "commission",
                }, now_str="2026-12-30 09:31:00")
                self.assertEqual(rec["actual_fee"], 3.0)
                self.assertEqual(rec["actual_total_cost"],
                                 3003.0 if side == "BUY" else 2997.0)

                OL.merge_order_status(rec, {
                    "status": 2, "filled_qty": 600, "fill_price": 10.0,
                    "gross_amount": 6000.0, "fee": None,
                }, now_str="2026-12-30 09:31:01")
                self.assertEqual(rec["actual_fill_qty"], 600)
                self.assertEqual(rec["actual_gross_amount"], 6000.0)
                self.assertEqual(rec["actual_fee"], "NA")
                self.assertEqual(rec["actual_total_cost"], "NA")
                self.assertEqual(rec["fee_basis"], "broker_not_provided")
                self.assertEqual(rec["fee_source_field"], "")

                # 同一累计量后补合法费用仍可恢复精确总成本。
                OL.merge_order_status(rec, {
                    "status": 2, "filled_qty": 600, "fill_price": 10.0,
                    "gross_amount": 6000.0, "fee": 6.0, "fee_key": "commission",
                }, now_str="2026-12-30 09:31:02")
                self.assertEqual(rec["actual_fee"], 6.0)
                self.assertEqual(rec["actual_total_cost"],
                                 6006.0 if side == "BUY" else 5994.0)
                # 后续正常全成且费用存在，继续按最新累计快照更新。
                OL.merge_order_status(rec, {
                    "status": 3, "filled_qty": 1000, "fill_price": 10.0,
                    "gross_amount": 10000.0, "fee": 10.0, "fee_key": "commission",
                }, now_str="2026-12-30 09:31:03")
                self.assertEqual(rec["fill_status"], "filled")
                self.assertEqual(rec["actual_fee"], 10.0)
                self.assertEqual(rec["actual_total_cost"],
                                 10010.0 if side == "BUY" else 9990.0)

    def test_filled_ignores_late_zero_qty_cancel_or_reject(self):
        """已成交后撤单/拒单只留历史，不改当前状态来源、时间或实际成交。"""
        for late_status in (4, 8):
            with self.subTest(late_status=late_status):
                rec = OL.new_order_record(order_id="terminal", code="601665", planned_qty=1000)
                OL.merge_order_status(rec, {
                    "status": 3, "filled_qty": 1000, "fill_price": 10.0,
                    "gross_amount": 10000.0, "fee": 6.0,
                }, now_str="2026-12-30 09:31:02")
                before = {k: rec.get(k) for k in (
                    "fill_status", "last_order_status", "last_order_status_at",
                    "actual_fill_qty", "actual_fill_price", "actual_gross_amount",
                    "actual_fee", "actual_total_cost")}
                OL.merge_order_status(rec, {"status": late_status, "filled_qty": 0},
                                      now_str="2026-12-30 09:31:01")
                after = {k: rec.get(k) for k in before}
                self.assertEqual(after, before)
                self.assertEqual(rec["last_order_status"], 3)
                self.assertEqual(rec["last_order_status_at"], "2026-12-30 09:31:02")
                self.assertTrue(rec.get("terminal_order_status_ignored"))
                self.assertEqual(len(rec.get("order_status_history") or []), 2)

    def test_out_of_order_old_report_does_not_downgrade(self):
        led = self._ledger()
        OL.apply_order_status(led, {"symbol": "SHSE.601665", "side": 1, "status": 3,
                                    "volume": 1000, "filled_volume": 1000,
                                    "filled_vwap": 7.0, "id": "o1"}, code="601665",
                              side="BUY", now_str="2026-12-30 09:32:00")
        OL.apply_order_status(led, {"symbol": "SHSE.601665", "side": 1, "status": 1,
                                    "volume": 1000, "price": 0, "id": "o1"}, code="601665",
                              side="BUY", now_str="2026-12-30 09:31:00")
        ent = led["entries"][0]
        self.assertEqual(ent["fill_status"], "filled")
        self.assertEqual(ent["actual_fill_qty"], 1000)
        self.assertEqual(ent["last_order_status"], 3)

    def test_reject_and_cancel_unfilled_no_fake_actual(self):
        led = self._ledger()
        OL.apply_order_status(led, {"symbol": "SHSE.601665", "side": 1, "status": 8,
                                    "volume": 1000, "filled_volume": 0, "id": "o1"},
                              code="601665", side="BUY", now_str="2026-12-30 09:31:00")
        ent = led["entries"][0]
        self.assertEqual(ent["fill_status"], "rejected")
        self.assertEqual(ent["actual_fill_qty"], 0)
        self.assertIsNone(ent["actual_fill_price"])
        self.assertEqual(ent["actual_fee"], "NA")
        self.assertEqual(ent["actual_total_cost"], "NA")

        led2 = self._ledger()
        OL.apply_order_status(led2, {"symbol": "SHSE.601665", "side": 1, "status": 4,
                                     "volume": 1000, "id": "o1"}, code="601665",
                              side="BUY", now_str="2026-12-30 09:31:00")
        ent2 = led2["entries"][0]
        self.assertEqual(ent2["fill_status"], "canceled")
        self.assertEqual(ent2["actual_fill_qty"], 0)
        self.assertEqual(ent2["actual_fee"], "NA")

    def test_partial_then_cancel_and_sell_fee(self):
        led = self._ledger()
        OL.apply_order_status(led, {"symbol": "SHSE.601665", "side": 1, "status": 2,
                                    "volume": 1000, "filled_volume": 300,
                                    "filled_vwap": 7.0, "id": "o1"}, code="601665",
                              side="BUY", now_str="2026-12-30 09:31:00")
        OL.apply_order_status(led, {"symbol": "SHSE.601665", "side": 1, "status": 4,
                                    "volume": 1000, "id": "o1"}, code="601665",
                              side="BUY", now_str="2026-12-30 09:32:00")
        ent = led["entries"][0]
        self.assertEqual(ent["fill_status"], "partially_canceled")
        self.assertEqual(ent["actual_fill_qty"], 300)

        led2 = {"entries": [], "orders": []}
        OL.record_order_submitted(led2, order_id="s1", code="601665", side="SELL",
                                  date="2026-12-30", strategy="defense_weak", planned_qty=300)
        OL.apply_order_status(led2, {"symbol": "SHSE.601665", "side": 2, "status": 3,
                                     "volume": 300, "filled_volume": 300,
                                     "filled_vwap": 7.5, "commission": 1.34, "id": "s1"},
                              code="601665", side="SELL", now_str="2026-12-30 10:00:00")
        srec = led2["orders"][0]
        self.assertEqual(srec["side"], "SELL")
        self.assertEqual(srec["fill_status"], "filled")
        self.assertEqual(srec["actual_fill_qty"], 300)
        self.assertAlmostEqual(srec["actual_gross_amount"], 2250.0)
        self.assertAlmostEqual(srec["actual_fee"], 1.34)
        self.assertAlmostEqual(srec["actual_total_cost"], 2248.66)


if __name__ == "__main__":
    unittest.main()
