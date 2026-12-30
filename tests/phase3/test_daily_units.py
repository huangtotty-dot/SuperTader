# -*- coding: utf-8 -*-
"""日线成交量单位归一（core.daily_units，2026-11-29）。

背景：688757 胜科纳米的 K 线量柱最后一天是前面的 ~150 倍（科创板「股」被当「手」写入），
整幅图被压扁。normalize_rows 按**与既有历史的量级一致性**自动校正。
"""
import os
import sys
import unittest

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.daily_units import normalize_rows  # noqa: E402


def _rows(n=25, base=200000.0, last=None):
    out = []
    for i in range(n):
        v = base * (1 + (i % 5) * 0.05)
        if i == n - 1 and last is not None:
            v = last
        out.append({"date": f"2026-11-{i + 1:02d}", "open": 10, "close": 10,
                    "high": 10.1, "low": 9.9, "volume": v})
    return out


class TestNormalizeRows(unittest.TestCase):
    def test_股单位被归一为手(self):
        rows = _rows(last=38063683.0)          # 约 150 倍
        n = normalize_rows(rows)
        self.assertEqual(n, 1)
        self.assertAlmostEqual(rows[-1]["volume"], 380636.83, places=1)

    def test_正常行不动(self):
        rows = _rows(last=260000.0)
        self.assertEqual(normalize_rows(rows), 0)
        self.assertAlmostEqual(rows[-1]["volume"], 260000.0)

    def test_反向也修(self):
        rows = _rows(last=1500.0)              # 比中位数小两个数量级
        self.assertEqual(normalize_rows(rows), 1)
        self.assertAlmostEqual(rows[-1]["volume"], 150000.0, places=0)

    def test_参考历史优先(self):
        ref = [{"date": f"2026-10-{i + 1:02d}", "volume": 100000.0} for i in range(20)]
        rows = [{"date": "2026-11-27", "open": 1, "close": 1, "high": 1, "low": 1,
                 "volume": 10000000.0}]
        self.assertEqual(normalize_rows(rows, ref), 1)
        self.assertAlmostEqual(rows[0]["volume"], 100000.0)

    def test_688成交额反推把股改回手(self):
        rows = [{"date": "2026-12-30", "open": 38.0, "close": 39.54, "high": 40.07,
                 "low": 36.88, "volume": 72282898.0, "amount": 2795391703.0}]
        self.assertEqual(normalize_rows(rows), 1)
        self.assertAlmostEqual(rows[0]["volume"], 722828.98, delta=50)

    def test_主板成交额反推把万股改回手(self):
        rows = [{"date": "2026-12-30", "open": 11.02, "close": 10.43, "high": 11.28,
                 "low": 10.24, "volume": 55853.55, "amount": 6108316828.0}]
        self.assertEqual(normalize_rows(rows), 1)
        self.assertAlmostEqual(rows[0]["volume"] / 5585355.0, 1.0, places=2)

    def test_放量成长股的近期高量不被早期低量基数误除(self):
        # 旧实现：无 ref 时取最早 20 行中位 5 万，近期 230 万(46 倍)被误判 100 倍错而÷100
        rows = []
        for i in range(50):
            v = 50000.0 if i < 25 else 2000000.0
            rows.append({"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}",
                         "open": 10, "close": 10, "high": 10.1, "low": 9.9, "volume": v})
        rows[-1]["volume"] = 2300000.0
        before = [r["volume"] for r in rows]
        self.assertEqual(normalize_rows(rows), 0)
        self.assertEqual([r["volume"] for r in rows], before)

    def test_历史单行100倍偏小按邻行修复(self):
        rows = []
        for i in range(30):
            rows.append({"date": f"2026-12-{i + 1:02d}", "open": 10, "close": 10,
                         "high": 10.1, "low": 9.9, "volume": 1500000.0})
        rows[20]["volume"] = 23403.92   # 002439 启明星辰 12-28 事故形态
        n = normalize_rows(rows)
        self.assertEqual(n, 1)
        self.assertAlmostEqual(rows[20]["volume"], 2340392.0, places=0)
        self.assertAlmostEqual(rows[19]["volume"], 1500000.0)

    def test_合并旧行与带成交额今日行不改坏正常量(self):
        old = [{"date": f"2026-11-{i + 1:02d}", "volume": 50000.0 if i < 10 else 2000000.0}
               for i in range(25)]
        today = {"date": "2026-12-30", "open": 11.02, "close": 10.43, "high": 11.28,
                 "low": 10.24, "volume": 5585355.0, "amount": 6108316828.0}
        rows = old + [today]
        before = [r["volume"] for r in old]
        self.assertEqual(normalize_rows(rows, old), 0)
        self.assertEqual([r["volume"] for r in old], before)
        self.assertAlmostEqual(today["volume"], 5585355.0)


if __name__ == "__main__":
    unittest.main()
