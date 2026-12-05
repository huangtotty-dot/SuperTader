# -*- coding: utf-8 -*-
"""猎手历史行情缓存「分批补齐」守卫（2026-12-05）。

背景：池子从 3820 → 5937 后，`fetch_for_date` 复用 `market_YYYYMMDD.csv` 时只给
「缺 ≤600 只」的池子补票，缺 2900+ 只 > 600 ⇒ **整批不补** ⇒ 新板块行情全 0
（成交额 0、平均涨幅 None、热度 0、平均分被默认值抬高），星轨排名被顶到前列。

契约：缺票必须**分批**补（单批 600、总量不限），并把补齐结果**回写**缓存档。
"""
import os
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

SRC = (Path(_ROOT) / "stock_hunter" / "modules" / "market_data.py").read_text(encoding="utf-8")


class TestHunterMarketBackfill(unittest.TestCase):
    def test_缺票分批补而不是直接放弃(self):
        self.assertIn("for _i in range(0, len(_miss), 600)", SRC)
        # 旧写法（一次上限 600）必须消失，否则大池子又会整批跳过
        self.assertNotIn("if 0 < len(_miss) <= 600:", SRC)

    def test_补齐结果回写缓存档(self):
        idx = SRC.index("for _i in range(0, len(_miss), 600)")
        window = SRC[idx:idx + 1600]
        self.assertIn("to_csv(cache_path", window)


if __name__ == "__main__":
    unittest.main()
