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


if __name__ == "__main__":
    unittest.main()
