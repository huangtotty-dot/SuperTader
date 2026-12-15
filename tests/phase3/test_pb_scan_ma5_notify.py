# -*- coding: utf-8 -*-
"""建仓信号扫描 · 刚站上5日线 飞书通知 单测（2026-12-15）。

覆盖：
  1) features_from_daily 的 reclaim5（昨收<昨MA5 且 价>今MA5）口径；
  2) collect_scan_ma5_events：隔夜回站 / 盘内 V 反转（先 below 再 above）/ 已在上方不算事件；
  3) maybe_push_scan_ma5_reclaim：推送一次 + 当日去重 + no_feishu 不推 + 开关关闭不推。
全程离线：mock send_feishu_payload，状态文件指到临时目录。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import core.position_builder as pb  # noqa: E402
import core.build_decision as bd  # noqa: E402
import pandas as pd  # noqa: E402


def _res(code, price, ma5, above, reclaim5=None, score=50):
    tf = {"price": price, "above_ma5": above, "ma5": ma5}
    if reclaim5 is not None:
        tf["reclaim5"] = reclaim5
    return {"code": code, "name": code, "verdict": "watch_signal",
            "composite_score": score, "timing_features": tf}


class TestReclaim5Feature(unittest.TestCase):
    def test_reclaim5_overnight(self):
        # 构造：前 60 天横盘 10 元；昨收 9.8 低于昨 MA5≈10；今日 10.5 站上
        n = 70
        closes = [10.0] * (n - 2) + [9.8, 10.5]
        dates = pd.date_range("2026-09-01", periods=n, freq="B").strftime("%Y-%m-%d")
        df = pd.DataFrame({"date": dates, "open": closes, "high": closes,
                           "low": closes, "close": closes, "volume": [1000] * n})
        f = bd.features_from_daily(df, dates[-1])
        self.assertTrue(f["reclaim5"])
        self.assertTrue(f["above_ma5"])
        self.assertGreater(f["ma5_prev"], 9.8)

    def test_no_reclaim_when_already_above(self):
        n = 70
        closes = [10.0] * (n - 2) + [10.4, 10.5]   # 昨收已在 MA5 上方
        dates = pd.date_range("2026-09-01", periods=n, freq="B").strftime("%Y-%m-%d")
        df = pd.DataFrame({"date": dates, "open": closes, "high": closes,
                           "low": closes, "close": closes, "volume": [1000] * n})
        f = bd.features_from_daily(df, dates[-1])
        self.assertFalse(f["reclaim5"])


class TestScanMa5Notify(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = self._tmp.name
        self._old_pushed = pb.SCAN_MA5_STATE_FILE
        self._old_below = pb.SCAN_MA5_BELOW_FILE
        self._old_feishu = pb._FEISHU_AVAILABLE
        pb.SCAN_MA5_STATE_FILE = pb.Path(self.td) / "pushed.json"
        pb.SCAN_MA5_BELOW_FILE = pb.Path(self.td) / "below.json"
        pb._FEISHU_AVAILABLE = True

    def tearDown(self):
        pb.SCAN_MA5_STATE_FILE = self._old_pushed
        pb.SCAN_MA5_BELOW_FILE = self._old_below
        pb._FEISHU_AVAILABLE = self._old_feishu
        self._tmp.cleanup()

    def test_overnight_event_detected(self):
        res = [_res("600001", 10.5, 10.2, True, reclaim5=True),
               _res("600002", 10.5, 10.2, True, reclaim5=False)]
        ev = pb.collect_scan_ma5_events(res, "2026-12-15")
        self.assertEqual([e["code"] for e in ev], ["600001"])
        self.assertEqual(ev[0]["kind"], "overnight")

    def test_vrev_event_requires_prior_below(self):
        # 第一轮：价在 MA5 下方 → 记录 below；第二轮：回到上方 → V 反转事件
        pb.collect_scan_ma5_events([_res("600003", 9.9, 10.2, False)], "2026-12-15")
        ev = pb.collect_scan_ma5_events([_res("600003", 10.4, 10.2, True, reclaim5=False)],
                                        "2026-12-15")
        self.assertEqual([e["code"] for e in ev], ["600003"])
        self.assertEqual(ev[0]["kind"], "vrev")

    def test_above_without_event_not_notified(self):
        ev = pb.collect_scan_ma5_events([_res("600004", 10.5, 10.2, True, reclaim5=False)],
                                        "2026-12-15")
        self.assertEqual(ev, [])

    def test_push_once_per_day(self):
        res = [_res("600001", 10.5, 10.2, True, reclaim5=True)]
        with mock.patch.object(pb, "_scan_ma5_feishu_enabled", return_value=True), \
             mock.patch.object(pb, "send_feishu_payload", return_value=True) as m_send:
            got = pb.maybe_push_scan_ma5_reclaim(res, "2026-12-15", no_feishu=False)
            self.assertEqual([e["code"] for e in got], ["600001"])
            self.assertEqual(m_send.call_count, 1)
            got2 = pb.maybe_push_scan_ma5_reclaim(res, "2026-12-15", no_feishu=False)
            self.assertEqual(got2, [])
            self.assertEqual(m_send.call_count, 1)

    def test_no_feishu_skips(self):
        res = [_res("600001", 10.5, 10.2, True, reclaim5=True)]
        with mock.patch.object(pb, "send_feishu_payload") as m_send:
            got = pb.maybe_push_scan_ma5_reclaim(res, "2026-12-15", no_feishu=True)
            self.assertEqual(got, [])
            self.assertEqual(m_send.call_count, 0)

    def test_switch_off_skips(self):
        res = [_res("600001", 10.5, 10.2, True, reclaim5=True)]
        with mock.patch.object(pb, "_scan_ma5_feishu_enabled", return_value=False), \
             mock.patch.object(pb, "send_feishu_payload") as m_send:
            got = pb.maybe_push_scan_ma5_reclaim(res, "2026-12-15", no_feishu=False)
            self.assertEqual(got, [])
            self.assertEqual(m_send.call_count, 0)


if __name__ == "__main__":
    unittest.main()
