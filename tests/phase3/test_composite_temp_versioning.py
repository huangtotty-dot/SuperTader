# -*- coding: utf-8 -*-
"""综合温度 as-of、NA 行与双实验臂版本元数据（不写生产文件）。"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ops import rebuild_composite_temp as R  # noqa: E402


def _sha(fp):
    return hashlib.sha256(Path(fp).read_bytes()).hexdigest()


class TestCompositeTempVersioning(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.rows = [
            {"date": "2026-12-03", "sent_ma": None, "t2_ma": None,
             "up": None, "dn": None, "vol_temp": None, "comp": None},
            {"date": "2026-12-04", "sent_ma": 99, "t2_ma": 99,
             "up": 1, "dn": 1, "vol_temp": 99, "comp": 99},
            {"date": "2026-12-02", "sent_ma": 10, "t2_ma": 20,
             "up": 30, "dn": 70, "vol_temp": 40, "comp": 25.6},
        ]

    def tearDown(self):
        self._tmp.cleanup()

    def test_build_snapshot_sorts_and_truncates_future(self):
        calls = []

        def loader(limit):
            calls.append(limit)
            return {"series": self.rows}

        got = R.build_snapshot(as_of="2026-12-03", loader=loader)
        self.assertEqual(calls, [1200])
        self.assertEqual([r["date"] for r in got], ["2026-12-02", "2026-12-03"])
        self.assertIsNone(got[-1]["comp"])

    def test_default_target_is_last_row_and_na_is_not_ready(self):
        producer = self.root / "scripts" / "experiment" / "composite_temp_screen_20261125.py"
        producer.parent.mkdir(parents=True)
        producer.write_text("# frozen composite producer\n", encoding="utf-8")
        hypothesis = self.root / "scripts" / "experiment" / "h_hypothesis_daily.py"
        hypothesis.write_text("# frozen MA5 producer\n", encoding="utf-8")
        (self.root / "gui.py").write_text("# frozen GUI formula\n", encoding="utf-8")
        rows = R.build_snapshot(as_of="2026-12-03", loader=lambda n: {"series": self.rows})

        result = R.persist_series(rows, root=self.root, producer=producer)
        self.assertEqual(result["as_of"], "2026-12-03")
        self.assertEqual(result["target_status"], "na")
        self.assertEqual(result["status"], "partial_na")

        series = json.loads(Path(result["series_path"]).read_text(encoding="utf-8"))
        self.assertEqual(list(series), ["2026-12-02", "2026-12-03"])
        self.assertIn("2026-12-03", series, "NA 行必须保留，不能删行冒充末日就绪")
        self.assertIsNone(series["2026-12-03"]["comp"])
        self.assertNotIn("2026-12-04", series)
        self.assertEqual(series["2026-12-02"]["up_ratio"], 30.0)

        meta = json.loads(Path(result["meta_path"]).read_text(encoding="utf-8"))
        raw = json.dumps(series, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
        self.assertEqual(meta["series_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(meta["arms"]["original"]["version"], R.ORIGINAL_VERSION)
        self.assertEqual(meta["arms"]["original"]["smooth_days"], 5)
        self.assertEqual(meta["arms"]["composite"]["version"], R.COMPOSITE_VERSION)
        self.assertEqual(meta["arms"]["composite"]["component_smooth_days"], 3)
        self.assertFalse(meta["arms"]["original"]["mixing_allowed"])
        self.assertFalse(meta["arms"]["composite"]["mixing_allowed"])
        self.assertEqual(meta["arms"]["original"]["code_sha256"], _sha(hypothesis))
        self.assertEqual(meta["arms"]["composite"]["code_sha256"], _sha(producer))
        self.assertIn("2026-12-03", meta["rows"]["na_dates"])

    def test_rebuild_as_of_persists_only_cutoff_and_ready_target(self):
        result = R.rebuild(as_of="2026-12-02", root=self.root,
                           loader=lambda n: {"series": self.rows})
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["target_status"], "ready")
        self.assertEqual(result["as_of"], "2026-12-02")
        series = json.loads(Path(result["series_path"]).read_text(encoding="utf-8"))
        self.assertEqual(list(series), ["2026-12-02"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
