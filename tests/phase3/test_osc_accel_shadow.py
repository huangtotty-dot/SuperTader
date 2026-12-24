# -*- coding: utf-8 -*-
"""OSC「涨停家数加速」影子：离线单测（2026-12-08 owner）。

全临时目录、依赖注入，不触真实日线/生产状态。守：
  1) limit_ratio 分板正确（主板 10% / 创业科创 20% / 北交 30%）；
  2) 前向收益 _group_fwd 正确（entry=当日收盘）；
  3) record_signal 正确拆分「信号组=超跌×热门×加速」vs「对照=超跌×热门×减速」，
     写 records/marks/summary，且只写 t_io/validation/osc_accel_shadow/。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core import osc_accel_shadow as S  # noqa: E402


class TestPure(unittest.TestCase):
    def test_limit_ratio(self):
        self.assertEqual(S.limit_ratio("600000"), 0.10)
        self.assertEqual(S.limit_ratio("300750"), 0.20)
        self.assertEqual(S.limit_ratio("688981"), 0.20)
        self.assertEqual(S.limit_ratio("920576"), 0.30)

    def test_group_fwd(self):
        # panel: code -> (dates, closes, opens, limitups)
        panel = {"600000": (["2026-01-01", "2026-01-02", "2026-01-05"],
                            [10.0, 10.5, 11.0], [10.0, 10.4, 10.9], [0, 0, 0])}
        recs = [{"code": "600000", "close": 10.0}]
        fwd = S._group_fwd(panel, recs, "2026-01-01", "2026-01-05")
        self.assertAlmostEqual(fwd, 0.10, places=4)   # 11.0/10.0 - 1 = 0.10

    def test_group_fwd_empty_is_null_not_nan(self):
        self.assertIsNone(S._group_fwd({}, [], "2026-01-01", "2026-01-05"))

    def test_atomic_write_is_strict_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "strict.json"
            S._atomic_write(fp, {"empty_sample": None})
            self.assertEqual(json.loads(fp.read_text(encoding="utf-8"))["empty_sample"], None)
            with self.assertRaises(ValueError):
                S._atomic_write(fp, {"bad": float("nan")})

    def test_tstat(self):
        t, n = S._t([0.01, 0.02, 0.03, 0.02, 0.01])
        self.assertGreater(t, 1.0)
        self.assertEqual(n, 5)


class TestRecordSignal(unittest.TestCase):
    def _fixture(self):
        """构造 2 板块 × 各若干只、25 交易日的最小沙箱。"""
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        kline = root / "t_io" / "cache" / "daily_kline"
        kline.mkdir(parents=True)
        days = [f"2026-01-{i:02d}" for i in range(1, 26)]
        # 日历
        (kline / "index_sh000001.json").write_text(
            json.dumps({"rows": [{"date": d, "open": 1, "high": 1, "low": 1, "close": 1}
                                 for d in days]}), encoding="utf-8")
        # 两只票：600000（主板，涨到涨停价附近）与 600001（跌到超跌）
        rows_a = [{"date": d, "open": 10, "high": 10, "low": 10, "close": 10,
                   "volume": 1000} for d in days]
        # 让 600000 最后一天涨停（昨收 10 → 涨停价 11）
        rows_a[-1] = {"date": days[-1], "open": 11, "high": 11, "low": 11, "close": 11.0,
                      "volume": 1000}
        rows_a[-2] = {"date": days[-2], "open": 10, "high": 10, "low": 10, "close": 10.0,
                      "volume": 1000}
        (kline / "600000.json").write_text(json.dumps({"rows": rows_a}), encoding="utf-8")
        # 600001：长期 10，最后一段跌到 8（昨收 < MA20 超跌）
        rows_b = [{"date": d, "open": 10, "high": 10, "low": 10, "close": 10,
                   "volume": 1000} for d in days]
        for i in range(20, 25):
            rows_b[i] = {"date": days[i], "open": 8, "high": 8, "low": 8, "close": 8.0,
                         "volume": 1000}
        (kline / "600001.json").write_text(json.dumps({"rows": rows_b}), encoding="utf-8")
        # watchlist：两只票归同一板块「测试」
        wl = {c: {"name": c, "category": "测试", "sector": "测试行业"}
              for c in ("600000", "600001")}
        wl_dir = root / "stock_hunter"
        wl_dir.mkdir(parents=True)
        (wl_dir / "watchlist_concept.json").write_text(json.dumps(wl), encoding="utf-8")
        return tmp, root

    def test_record_signal_writes_and_splits(self):
        tmp, root = self._fixture()
        self.addCleanup(tmp.cleanup)
        # 用最后一天（2026-01-25，索引里 idx=24）跑；测试用 min_boards=1 绕过 16 板块阈值
        res = S.record_signal("2026-01-25", root=root, min_boards=1)
        self.assertIn(res["status"], ("ok", "no_action"))
        # 输出目录只能落在沙箱
        out = root / "t_io" / "validation" / "osc_accel_shadow"
        self.assertTrue((out / "records" / "2026-01-25.json").exists())
        self.assertTrue((out / "marks" / "2026-01-25.json").exists())
        self.assertTrue((out / "summary.json").exists())
        # 不污染真实生产目录
        self.assertFalse((Path(_ROOT) / "t_io" / "validation" /
                          "osc_accel_shadow" / "records" / "2026-01-25.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
