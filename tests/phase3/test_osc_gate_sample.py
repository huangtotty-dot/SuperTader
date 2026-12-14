# -*- coding: utf-8 -*-
"""门控样本（gate_samples）落盘单测（2026-12-14，P1）。

背景：gap 升/降序预注册研究长期 insufficient_data —— 本地分钟缓存当日 10:00
覆盖不足；引擎 10:00 已取齐全池 10:00 棒，新增原样落盘为 PIT 研究样本。
铁律：纯写盘、原子、fail-open；任何失败不得影响交易主链。

运行：python -m unittest tests.phase3.test_osc_gate_sample -v
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_AUTO = os.path.join(_ROOT, "execution", "auto")
for _p in (_ROOT, _AUTO):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from oversold_gap_confirm import hooks  # noqa: E402


class _RT:
    def __init__(self, book_dir):
        self.book_dir = book_dir


class TestGateSample(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        # 模拟生产布局：<base>/t_io/state/weak_strong_book
        self.book = os.path.join(self.root, "t_io", "state", "weak_strong_book")
        os.makedirs(self.book, exist_ok=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_path_maps_to_validation_dir(self):
        p = hooks.gate_sample_path(self.book, "2026-12-14")
        want = os.path.join(self.root, "t_io", "validation", "gate_samples", "2026-12-14.json")
        self.assertEqual(os.path.normpath(p), os.path.normpath(want))

    def test_path_never_raises_on_bad_input(self):
        self.assertIsNone(hooks.gate_sample_path(None, "2026-12-14"))

    def test_write_persists_bars_and_metadata(self):
        now = datetime(2026, 12, 14, 10, 0, 3)
        bars = {"300097": {"open": 7.80, "high": 7.90, "low": 7.78, "close": 7.85,
                           "volume": 123456.0, "amount": 9700000.0}}
        pc = {"300097": 7.64}
        ma = {"300097": 8.20}
        board = {"300097": "机器人"}
        ok = hooks._persist_gate_sample(
            _RT(self.book), now, bars, pc, ma, board, "range",
            {"attempts": 1, "retry_rounds": 0, "incomplete": []})
        self.assertTrue(ok)
        fp = hooks.gate_sample_path(self.book, "2026-12-14")
        with open(fp, encoding="utf-8") as f:
            d = json.load(f)
        self.assertEqual(d["date"], "2026-12-14")
        self.assertEqual(d["source"], "gm_history_1800s_adjust_prev_eob_1000")
        self.assertEqual(d["regime"], "range")
        self.assertAlmostEqual(d["bars"]["300097"]["close"], 7.85)
        self.assertAlmostEqual(d["candidates"]["300097"]["prev_close"], 7.64)
        self.assertEqual(d["candidates"]["300097"]["board"], "机器人")

    def test_write_is_atomic_no_tmp_left(self):
        now = datetime(2026, 12, 14, 10, 0, 3)
        hooks._persist_gate_sample(_RT(self.book), now, {"600000": {"close": 1.0}},
                                    {}, {}, {}, "range", {})
        d = os.path.dirname(hooks.gate_sample_path(self.book, "2026-12-14"))
        leftovers = [f for f in os.listdir(d) if f.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_bad_book_dir_fails_silently(self):
        now = datetime(2026, 12, 14, 10, 0, 3)
        # book_dir 为空串 → 路径无效 → 返回 False，但绝不抛
        self.assertFalse(hooks._persist_gate_sample(
            _RT(""), now, {}, {}, {}, {}, None, {}))


if __name__ == "__main__":
    unittest.main()
