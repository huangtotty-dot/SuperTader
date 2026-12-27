# -*- coding: utf-8 -*-
"""板块轮动主策略 TP20 止盈前向影子：起点/剔除防御/两臂结算/冻结幂等（离线临时目录）。"""
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import sector_rotation_tp20_shadow as S  # noqa: E402


def _weekdays(start, end):
    cur = date.fromisoformat(start); e = date.fromisoformat(end); out = []
    while cur <= e:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


class TestSectorRotationTp20Shadow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.days = _weekdays("2026-12-14", "2027-01-08")
        cal = self.root / S.CAL_REL
        cal.parent.mkdir(parents=True, exist_ok=True)
        cal.write_text(json.dumps({"rows": [{"date": d} for d in self.days]}), encoding="utf-8")
        kdir = self.root / S.KLINE_REL
        kdir.mkdir(parents=True, exist_ok=True)
        # main 000001: 12-28 open 10 -> close 12 (+20% TP20 触发), 12-29 open 12.5;
        # 12-31 close 10.5 < MA5 触发基线破 MA5, 次日 2027-01-01 open 9.2
        spec = {
            "2026-12-14": (10.0, 10.0), "2026-12-15": (10.0, 10.0),
            "2026-12-16": (10.0, 10.0), "2026-12-17": (10.0, 10.0),
            "2026-12-18": (10.0, 10.0), "2026-12-21": (10.0, 10.0),
            "2026-12-22": (10.0, 10.0), "2026-12-23": (10.0, 10.0),
            "2026-12-24": (10.0, 10.0), "2026-12-25": (10.0, 10.0),
            "2026-12-28": (10.0, 12.0), "2026-12-29": (12.5, 11.8),
            "2026-12-30": (11.8, 11.2), "2026-12-31": (11.2, 10.5),
            "2027-01-01": (9.2, 9.2), "2027-01-04": (9.2, 9.2),
        }
        rows = [{"date": d, "open": o, "close": c}
                for d, (o, c) in sorted(spec.items()) if d in self.days]
        (kdir / "000001.json").write_text(json.dumps({"rows": rows}), encoding="utf-8")
        # defense 601398 should be ignored even though its kline has a big gain
        drows = [{"date": d, "open": 10.0, "close": 13.0 if d >= "2026-12-28" else 10.0}
                 for d in self.days]
        (kdir / "601398.json").write_text(json.dumps({"rows": drows}), encoding="utf-8")
        sdir = self.root / S.STATE_REL
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "slot_ledger.json").write_text(json.dumps({"entries": [
            {"date": "2026-12-25", "code": "000001", "slot": 1, "qty": 10, "price": 10.0,
             "strategy": "main", "note": "before start must be ignored"},
            {"date": "2026-12-28", "code": "000001", "slot": 1, "qty": 100, "price": 10.2,
             "strategy": "main"},
            {"date": "2026-12-28", "code": "601398", "slot": 5, "qty": 100, "price": 10.2,
             "strategy": "defense_weak"},
        ]}, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _summary(self):
        return json.loads((S.out_dir(self.root) / "summary.json").read_text(encoding="utf-8"))

    def test_before_start_noop_no_files(self):
        r = S.record_day("2026-12-25", root=self.root)
        self.assertEqual(r["status"], "not_started")
        self.assertFalse((S.out_dir(self.root) / "summary.json").exists())

    def test_forward_two_arm_settlement_excludes_defense_and_is_idempotent(self):
        # 12-28 首日：只纳入 main，TP20 收盘 +20% 触发但次日开盘未到 → pending
        r = S.record_day("2026-12-28", root=self.root)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["new_entries"], 1)
        self.assertEqual(r["entries_n"], 1)
        self.assertEqual(r["settled_pairs_n"], 0)
        book = json.loads((S.out_dir(self.root) / "book.json").read_text(encoding="utf-8"))
        self.assertEqual(len(book["entries"]), 1)
        e = next(iter(book["entries"].values()))
        self.assertEqual(e["code"], "000001")
        self.assertEqual(e["entry_price"], 10.0)
        self.assertEqual(e["baseline"]["status"], "open")
        self.assertEqual(e["tp20"]["status"], "pending_exit")
        self.assertEqual(e["tp20"]["reason"], "tp20")
        self.assertTrue(e["tp20_early"])

        # 12-29：TP20 臂次日开盘 12.5 成交；基线仍持有
        r = S.record_day("2026-12-29", root=self.root)
        self.assertEqual(r["settled_pairs_n"], 0)
        e = next(iter(json.loads((S.out_dir(self.root) / "book.json").read_text(encoding="utf-8"))["entries"].values()))
        self.assertEqual(e["status"], "tp20_exited_baseline_open")
        self.assertEqual(e["tp20"]["status"], "settled")
        self.assertEqual(e["tp20"]["exit_price"], 12.5)
        self.assertAlmostEqual(e["tp20"]["net_return_pct"], (12.5 * (1 - S.FEE_SELL) - 10.0 * (1 + S.FEE_BUY)) / 10.0 * 100.0, places=3)
        self.assertEqual(e["baseline"]["status"], "open")

        # 12-31：基线收盘 10.5 < MA5 触发；2027-01-01 开盘 9.2 结算
        S.record_day("2026-12-30", root=self.root)
        S.record_day("2026-12-31", root=self.root)
        r = S.record_day("2027-01-01", root=self.root)
        self.assertEqual(r["settled_pairs_n"], 1)
        summ = self._summary()
        self.assertEqual(summ["sample"]["entries_n"], 1)
        self.assertEqual(summ["sample"]["settled_pairs_n"], 1)
        self.assertEqual(summ["sample"]["early_tp20_entries_n"], 1)
        self.assertEqual(summ["paired"]["improved_n"], 1)
        self.assertEqual(summ["paired"]["worsened_n"], 0)
        self.assertGreater(summ["paired"]["mean_diff_pp"], 0)
        self.assertEqual(summ["production_change_authorized"], False)
        e = next(iter(json.loads((S.out_dir(self.root) / "book.json").read_text(encoding="utf-8"))["entries"].values()))
        self.assertEqual(e["status"], "settled")
        self.assertEqual(e["baseline"]["trigger_date"], "2026-12-31")
        self.assertEqual(e["baseline"]["exit_date"], "2027-01-01")
        self.assertEqual(e["baseline"]["exit_price"], 9.2)
        self.assertAlmostEqual(e["paired_diff_pp"],
                               round(e["tp20"]["net_return_pct"] - e["baseline"]["net_return_pct"], 4), places=4)

        # 幂等：同日重跑不覆盖自然记录
        rec_fp = S.out_dir(self.root) / "records" / "2027-01-01.json"
        before = rec_fp.read_text(encoding="utf-8")
        r2 = S.record_day("2027-01-01", root=self.root)
        self.assertFalse(r2["written"])
        self.assertTrue(r2["idempotent"])
        self.assertEqual(rec_fp.read_text(encoding="utf-8"), before)

    def test_late_input_never_rewrites_frozen_natural_record(self):
        S.record_day("2026-12-28", root=self.root)
        rec_fp = S.out_dir(self.root) / "records" / "2026-12-28.json"
        before = rec_fp.read_text(encoding="utf-8")
        lp = self.root / S.STATE_REL / "slot_ledger.json"
        led = json.loads(lp.read_text(encoding="utf-8"))
        led["entries"].append({"date": "2026-12-28", "code": "000001", "slot": 2,
                               "qty": 50, "price": 10.2, "strategy": "main"})
        lp.write_text(json.dumps(led, ensure_ascii=False), encoding="utf-8")
        r2 = S.record_day("2026-12-28", root=self.root)
        self.assertFalse(r2["written"])
        self.assertTrue(r2["natural_sample_frozen"])
        self.assertTrue(r2["late_input_observed"])
        self.assertEqual(rec_fp.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
