# -*- coding: utf-8 -*-
"""strong_weak40 前向影子：自然起点/强区 kept vs removed/前向结算/冻结幂等（离线临时目录）。"""
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import sector_rotation_strong_weak40_shadow as S  # noqa: E402


def _weekdays(start, end):
    cur = date.fromisoformat(start); e = date.fromisoformat(end); out = []
    while cur <= e:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


class TestStrongWeak40Shadow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.days = _weekdays("2026-12-14", "2027-01-08")
        cal = self.root / S.CAL_REL
        cal.parent.mkdir(parents=True, exist_ok=True)
        cal.write_text(json.dumps({"rows": [{"date": d} for d in self.days]}), encoding="utf-8")
        kdir = self.root / S.KLINE_REL; kdir.mkdir(parents=True, exist_ok=True)
        # 000001 kept: prior close 10; 12-29 open 10 close 12; later breaks MA5 on 2027-01-01 -> 01-04 open 9.2
        spec1 = {}
        for d in self.days:
            if d <= "2026-12-28": spec1[d] = (10.0, 10.0)
        spec1.update({
            "2026-12-29": (10.0, 12.0), "2026-12-30": (11.8, 11.8),
            "2026-12-31": (11.8, 11.2), "2027-01-01": (11.2, 10.5),
            "2027-01-04": (11.0, 11.0), "2027-01-05": (11.0, 11.0),
        })
        rows1 = [{"date": d, "open": spec1[d][0], "close": spec1[d][1]} for d in self.days if d in spec1]
        (kdir / "000001.json").write_text(json.dumps({"rows": rows1}), encoding="utf-8")
        # 000002 removed: prior 10; 12-29 open 10 close 9.5 (<MA5) -> 12-30 open 9.4
        spec2 = {d: (10.0, 10.0) for d in self.days if d <= "2026-12-28"}
        spec2.update({"2026-12-29": (10.0, 9.5), "2026-12-30": (9.4, 9.4)})
        rows2 = [{"date": d, "open": spec2[d][0], "close": spec2[d][1]} for d in self.days if d in spec2]
        (kdir / "000002.json").write_text(json.dumps({"rows": rows2}), encoding="utf-8")
        sdir = self.root / S.STATE_REL; sdir.mkdir(parents=True, exist_ok=True)
        self._write_scan("2026-12-28", 70.0, [
            {"code": "000001", "name": "A", "board": "半导体", "board_rank": 1, "ret1": 10.0,
             "core": True, "relaxed_only": False, "pct_ret60_in_board": 0.5, "pct_ret20_in_board": 0.5},
            {"code": "000002", "name": "B", "board": "半导体", "board_rank": 1, "ret1": 8.0,
             "core": False, "relaxed_only": True, "pct_ret60_in_board": 0.1, "pct_ret20_in_board": 0.5},
            {"code": "601398", "name": "银行", "board": "银行", "board_rank": 99, "ret1": 1.0,
             "strategy": "defense_weak", "pct_ret60_in_board": 0.1, "pct_ret20_in_board": 0.1},
        ])

    def tearDown(self):
        self._tmp.cleanup()

    def _write_scan(self, day, comp, signals):
        sdir = self.root / S.STATE_REL
        (sdir / "scan_latest.json").write_text(json.dumps({
            "as_of": day, "sentiment": {"comp": comp}, "signals": signals,
            "top_boards": [], "diagnostics": {}}, ensure_ascii=False), encoding="utf-8")

    def _summary(self):
        return json.loads((S.out_dir(self.root) / "summary.json").read_text(encoding="utf-8"))

    def test_before_start_noop(self):
        r = S.record_day("2026-12-25", root=self.root)
        self.assertEqual(r["status"], "not_started")
        self.assertFalse((S.out_dir(self.root) / "summary.json").exists())

    def test_strong_zone_classification_forward_and_idempotent(self):
        r = S.record_day("2026-12-28", root=self.root)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["new_signals"], 2)  # defense excluded
        self.assertEqual(r["removed_signals_n"], 1)
        book = json.loads((S.out_dir(self.root) / "book.json").read_text(encoding="utf-8"))["entries"]
        by = {e["code"]: e for e in book.values()}
        self.assertEqual(set(by), {"000001", "000002"})
        self.assertEqual(by["000001"]["group"], "kept")
        self.assertEqual(by["000002"]["group"], "removed_by_strong_weak40")
        self.assertTrue(by["000002"]["strong_zone"])
        self.assertEqual(by["000001"]["status"], "pending_entry")
        self.assertTrue(by["000001"]["entry_date"] == "2026-12-29")

        # 12-29 scan empty but shadow仍更新既有样本：000002触发破MA5→pending_exit；000001 open
        self._write_scan("2026-12-29", 70.0, [])
        S.record_day("2026-12-29", root=self.root)
        book = json.loads((S.out_dir(self.root) / "book.json").read_text(encoding="utf-8"))["entries"]
        by = {e["code"]: e for e in book.values()}
        self.assertEqual(by["000001"]["status"], "open")
        self.assertEqual(by["000002"]["status"], "pending_exit")
        self.assertEqual(by["000002"]["trigger_date"], "2026-12-29")
        self.assertEqual(by["000002"]["entry_price"], 10.0)

        # 12-30：000002 结算 9.4
        self._write_scan("2026-12-30", 70.0, [])
        S.record_day("2026-12-30", root=self.root)
        book = json.loads((S.out_dir(self.root) / "book.json").read_text(encoding="utf-8"))["entries"]
        by = {e["code"]: e for e in book.values()}
        self.assertEqual(by["000002"]["status"], "settled")
        self.assertEqual(by["000002"]["exit_price"], 9.4)
        self.assertLess(by["000002"]["net_return_pct"], 0)

        # 2027-01-01 close 10.5 破 MA5; 01-04 开盘 9.2 结算
        for d in ("2026-12-31", "2027-01-01", "2027-01-04"):
            self._write_scan(d, 70.0, [])
            S.record_day(d, root=self.root)
        summ = self._summary()
        self.assertEqual(summ["sample"]["signals_n"], 2)
        self.assertEqual(summ["sample"]["kept_settled_n"], 1)
        self.assertEqual(summ["sample"]["removed_settled_n"], 1)
        self.assertEqual(summ["arms"]["kept_strong"]["settled_n"], 1)
        self.assertEqual(summ["arms"]["removed_by_strong_weak40"]["settled_n"], 1)
        self.assertGreater(summ["filter_effect"]["kept_strong_minus_removed_mean_pp"], 0)
        self.assertFalse(summ["production_change_authorized"])

        # 幂等/冻结：重跑同日且输入未变
        rec_fp = S.out_dir(self.root) / "records" / "2027-01-04.json"
        before = rec_fp.read_text(encoding="utf-8")
        r2 = S.record_day("2027-01-04", root=self.root)
        self.assertFalse(r2["written"])
        self.assertTrue(r2["idempotent"])
        self.assertEqual(rec_fp.read_text(encoding="utf-8"), before)

    def test_non_strong_zone_no_removal_and_stale_scan(self):
        # comp<60: pct0.1 也不应被标 removed
        self._write_scan("2026-12-28", 50.0, [
            {"code": "000002", "name": "B", "board": "半导体", "board_rank": 1, "ret1": 8.0,
             "core": False, "relaxed_only": True, "pct_ret60_in_board": 0.1, "pct_ret20_in_board": 0.5},
        ])
        r = S.record_day("2026-12-28", root=self.root)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["removed_signals_n"], 0)
        summ = self._summary()
        self.assertEqual(summ["sample"]["kept_signals_n"], 1)
        self.assertEqual(summ["sample"]["removed_signals_n"], 0)
        # stale scan as_of 前一天 → no_action
        self._write_scan("2026-12-25", 70.0, [])
        r2 = S.record_day("2026-12-29", root=self.root)
        self.assertEqual(r2["status"], "no_action")

    def test_late_input_freezes_natural_record(self):
        S.record_day("2026-12-28", root=self.root)
        rec_fp = S.out_dir(self.root) / "records" / "2026-12-28.json"
        before = rec_fp.read_text(encoding="utf-8")
        self._write_scan("2026-12-28", 70.0, [
            {"code": "000001", "name": "A", "pct_ret60_in_board": 0.5, "pct_ret20_in_board": 0.5},
            {"code": "000002", "name": "B", "pct_ret60_in_board": 0.1, "pct_ret20_in_board": 0.5},
            {"code": "000003", "name": "C", "pct_ret60_in_board": 0.5, "pct_ret20_in_board": 0.5},
        ])
        r2 = S.record_day("2026-12-28", root=self.root)
        self.assertFalse(r2["written"])
        self.assertTrue(r2["natural_sample_frozen"])
        self.assertTrue(r2["late_input_observed"])
        self.assertEqual(rec_fp.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
