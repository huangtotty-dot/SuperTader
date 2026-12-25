# -*- coding: utf-8 -*-
"""OSC 综合情绪冰点双臂与机会成本（纯离线合成测试，不产生真实自然样本）。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_sentiment_entry_shadow as S  # noqa: E402


class TestOscSentimentEntryShadow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.days = ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24",
                     "2026-12-25", "2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31")
        cal = self.root / "t_io" / "cache" / "daily_kline"
        cal.mkdir(parents=True)
        (cal / "index_sh000001.json").write_text(
            json.dumps({"rows": [{"date": d} for d in self.days]}), encoding="utf-8")
        (self.root / "t_io" / "state" / "weak_strong_book").mkdir(parents=True)
        (self.root / "t_io" / "index_regime").mkdir(parents=True)
        self.set_comp(45.0, 46.0, 47.0, 48.0)

    def tearDown(self):
        self._tmp.cleanup()

    def set_comp(self, c0, c1, c2, c3):
        payload = {
            "2026-12-24": {"comp": c0}, "2026-12-23": {"comp": c1},
            "2026-12-22": {"comp": c2}, "2026-12-21": {"comp": c3},
        }
        (self.root / "t_io" / "index_regime" / "composite_temp.json").write_text(
            json.dumps(payload), encoding="utf-8")

    def write_day(self, day="2026-12-24", gaps=None, devs=None):
        gaps = gaps or [0.06, 0.05, 0.04, 0.03]
        devs = devs or [-0.02, -0.04, -0.01, -0.05]
        codes = [f"00000{i}" for i in range(1, 5)]
        stocks = [{"code": c, "name": f"股票{c}", "board": "测试", "gap": gaps[i],
                   "reason": "ok", "status": "picked", "rank": i + 1}
                  for i, c in enumerate(codes)]
        dec = {"date": day, "generated_at": f"{day} 10:00:05",
               "strategy": "oversold_gap_confirm", "funnel": {"n_tradable": 4},
               "stocks": stocks, "picks": [dict(x) for x in stocks]}
        pre = {"date": day, "candidates": {
            c: {"prev_close": 10.0, "ma20": 10.0 / (1.0 + devs[i]),
                "name": f"股票{c}", "board": "测试"} for i, c in enumerate(codes)}}
        state = self.root / "t_io" / "state" / "weak_strong_book"
        (state / f"decision_{day}.json").write_text(json.dumps(dec, ensure_ascii=False), encoding="utf-8")
        (state / f"prescreen_{day}.json").write_text(json.dumps(pre, ensure_ascii=False), encoding="utf-8")

    def fake_bars(self, code, d0, d5, pop=True, deep_stop=False, drop_entry=False):
        i = self.days.index(d0)
        out = {}
        for j in range(i, min(i + 6, len(self.days))):
            d = self.days[j]
            out[d] = {}
            if j == i:
                if not drop_entry:
                    out[d]["10:00"] = {"open": 9.9, "close": 10.0, "high": 10.1, "low": 9.8}
                out[d]["15:00"] = {"open": 10.0, "close": 10.1, "high": 10.2, "low": 9.8}
                continue
            high = 10.0 if pop else 9.90
            close1000 = 9.98 if pop else 9.90
            for clock in S.D1_CLOCKS:
                if j == i + 1:
                    out[d][clock] = {"open": 9.9, "close": close1000, "high": high, "low": 9.8}
            close1450 = 9.4 if deep_stop and j == i + 1 else 9.9
            out[d]["14:50"] = {"open": 9.9, "close": close1450, "high": high, "low": 9.3}
        return out

    def test_before_start_refused_without_files(self):
        self.write_day("2026-12-23")
        rec, info = S.build_record("2026-12-23", root=self.root)
        self.assertEqual(rec["status"], "not_started")
        self.assertFalse(info["written"])
        self.assertFalse((self.root / S.OUT_REL).exists())

    def test_near_ice_filters_without_replacement_and_records_pit_eod(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day()
        rec, info = S.build_record("2026-12-24", root=self.root)
        self.assertEqual(rec["status"], "ok")
        self.assertTrue(info["written"])
        self.assertEqual(rec["sentiment"]["ice_band"], "NEAR_30")
        self.assertTrue(rec["sentiment"]["pit_down1"])
        self.assertTrue(rec["sentiment"]["pit_down2"])
        self.assertTrue(rec["sentiment"]["eod_down2"])
        base = [p["code"] for p in rec["arms"]["baseline"]["picks"]]
        self.assertEqual(base, ["000001", "000002", "000003", "000004"])
        self.assertEqual([p["code"] for p in rec["arms"]["gap_cap5"]["picks"]],
                         ["000002", "000003", "000004"])
        self.assertEqual([p["code"] for p in rec["arms"]["gap_cap5"]["removed"]], ["000001"])
        self.assertEqual([p["code"] for p in rec["arms"]["dev3"]["picks"]], ["000002", "000004"])
        self.assertEqual([p["code"] for p in rec["arms"]["dev3"]["removed"]], ["000001", "000003"])
        self.assertFalse(rec["arms"]["gap_cap5"]["no_trade"])
        self.assertTrue(rec["baseline_matches_decision_picks"])
        rec2, info2 = S.build_record("2026-12-24", root=self.root)
        self.assertTrue(info2["idempotent"])
        self.assertEqual(rec["recorded_at"], rec2["recorded_at"])

    def test_formal_ice_sublayer(self):
        self.set_comp(24.0, 24.5, 30.0, 35.0)
        self.write_day()
        rec, _ = S.build_record("2026-12-24", root=self.root)
        self.assertEqual(rec["sentiment"]["ice_band"], "FORMAL_25")
        self.assertTrue(rec["arms"]["gap_cap5"]["applied"])

    def test_non_ice_does_not_apply_filters(self):
        self.write_day()
        rec, _ = S.build_record("2026-12-24", root=self.root)
        self.assertEqual(rec["sentiment"]["ice_band"], "NONE")
        for a in S.OBS_ARMS:
            self.assertFalse(rec["arms"][a]["applied"])
            self.assertEqual(rec["arms"][a]["reason"], "outside_comp30")
            self.assertEqual(rec["arms"][a]["picks"], rec["arms"]["baseline"]["picks"])
            self.assertEqual(rec["arms"][a]["removed"], [])

    def test_missing_decision_near_ice_uses_input_reason_not_outside_comp30(self):
        self.set_comp(25.0, 28.9, 33.3, 39.8)
        rec, info = S.build_record("2026-12-24", root=self.root)
        self.assertEqual(rec["status"], "missing_decision")
        self.assertTrue(info["written"])
        self.assertEqual(rec["sentiment"]["ice_band"], "NEAR_30")
        self.assertEqual(rec["signal_n"], 0)
        for arm in S.OBS_ARMS:
            self.assertFalse(rec["arms"][arm]["applied"])
            self.assertEqual(rec["arms"][arm]["reason"], "decision_file_missing")
            self.assertEqual(rec["arms"][arm]["picks"], [])
            self.assertEqual(rec["arms"][arm]["removed"], [])
        self.assertFalse((self.root / S.OUT_REL / "marks" / "2026-12-24.json").exists())

    def test_missing_prescreen_reason_is_distinct_and_never_a_sample(self):
        self.set_comp(25.0, 28.9, 33.3, 39.8)
        self.write_day()
        (self.root / "t_io" / "state" / "weak_strong_book" /
         "prescreen_2026-12-24.json").unlink()
        rec, info = S.build_record("2026-12-24", root=self.root)
        self.assertEqual(rec["status"], "missing_prescreen")
        self.assertTrue(info["written"])
        self.assertEqual(rec["warnings"], ["prescreen_file_missing"])
        for arm in S.OBS_ARMS:
            self.assertEqual(rec["arms"][arm]["reason"], "prescreen_file_missing")
            self.assertFalse(rec["arms"][arm]["applied"])
            self.assertEqual(rec["arms"][arm]["picks"], [])
        summary = S.build_summary(self.root)
        self.assertEqual(summary["sample"]["n_settled"], 0)
        self.assertEqual(summary["sample"]["n_issue_days"], 1)
        self.assertFalse(summary["sample"]["production_change_authorized"])

    def test_late_decision_never_backfills_frozen_natural_sample(self):
        self.set_comp(25.0, 28.9, 33.3, 39.8)
        first, _ = S.build_record("2026-12-24", root=self.root)
        self.assertEqual(first["status"], "missing_decision")
        fp = self.root / S.OUT_REL / "records" / "2026-12-24.json"
        before = fp.read_bytes()
        self.write_day()
        second, info = S.build_record("2026-12-24", root=self.root)
        self.assertEqual(second["status"], "missing_decision")
        self.assertEqual(second["signal_n"], 0)
        self.assertFalse(info["written"])
        self.assertTrue(info["natural_sample_frozen"])
        self.assertEqual(fp.read_bytes(), before)
        for arm in S.OBS_ARMS:
            self.assertEqual(second["arms"][arm]["reason"], "decision_file_missing")
        public = S.record_day("2026-12-24", root=self.root)
        self.assertTrue(public["late_input_observed"])
        self.assertTrue(public["natural_sample_frozen"])

    def test_old_wrong_reason_version_is_rewritten_without_fabricating_sample(self):
        self.set_comp(25.0, 28.9, 33.3, 39.8)
        rec, _ = S.build_record("2026-12-24", root=self.root)
        fp = self.root / S.OUT_REL / "records" / "2026-12-24.json"
        rec["version"] = "osc-sentiment-entry-shadow-v1.0"
        for arm in S.OBS_ARMS:
            rec["arms"][arm]["reason"] = "outside_comp30"
        fp.write_text(json.dumps(rec), encoding="utf-8")
        fixed, info = S.build_record("2026-12-24", root=self.root)
        self.assertTrue(info["written"])
        self.assertFalse(info.get("idempotent", False))
        self.assertEqual(fixed["version"], S.VERSION)
        self.assertEqual(fixed["status"], "missing_decision")
        self.assertEqual(fixed["signal_n"], 0)
        for arm in S.OBS_ARMS:
            self.assertEqual(fixed["arms"][arm]["reason"], "decision_file_missing")
        self.assertFalse((self.root / S.OUT_REL / "marks" / "2026-12-24.json").exists())

    def test_missing_comp_is_unknown_not_false_or_filter(self):
        self.set_comp(None, None, 33.3, 39.8)
        self.write_day()
        rec, _ = S.build_record("2026-12-24", root=self.root)
        self.assertEqual(rec["sentiment_status"], "missing_comp")
        self.assertIsNone(rec["sentiment"]["pit_down1"])
        self.assertIsNone(rec["sentiment"]["pit_down2"])
        self.assertIsNone(rec["sentiment"]["eod_down2"])
        for a in S.OBS_ARMS:
            self.assertFalse(rec["arms"][a]["applied"])
            self.assertEqual(rec["arms"][a]["reason"], "missing_comp")

    def test_d0_record_and_settle_then_d1_settled_idempotent(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day()
        requested = []

        def fetch(code, d0, d5):
            requested.append((code, d0, d5))
            return self.fake_bars(code, d0, d5, pop=True)

        result = S.record_and_settle("2026-12-24", root=self.root, fetch_fn=fetch)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["settle"], [{"record_date": "2026-12-24", "status": "pending_open"}])
        self.assertTrue(all(end == "2026-12-24" for _, _, end in requested))
        mark_fp = self.root / S.OUT_REL / "marks" / "2026-12-24.json"
        mark = json.loads(mark_fp.read_text(encoding="utf-8"))
        self.assertEqual(mark["status"], "pending_open")
        self.assertEqual(mark["target_d1"], "2026-12-25")
        self.assertIsNotNone(mark["groups"]["baseline"]["daily"]["d0_close"])
        self.assertIsNone(mark["groups"]["baseline"]["daily"]["d1_1000"])
        self.assertIsNone(mark["groups"]["baseline"]["daily"]["full_hold"])
        self.assertEqual(S.build_summary(self.root)["sample"]["n_settled"], 0)

        settled = S.settle_record("2026-12-24", "2026-12-25", root=self.root, fetch_fn=fetch)
        self.assertEqual(settled["status"], "settled")
        self.assertTrue(all(end <= "2026-12-25" for _, _, end in requested))
        settled_bytes = mark_fp.read_bytes()
        n_calls = len(requested)
        again = S.settle_record("2026-12-24", "2026-12-31", root=self.root, fetch_fn=fetch)
        self.assertEqual(again["status"], "settled")
        self.assertEqual(len(requested), n_calls)
        self.assertEqual(mark_fp.read_bytes(), settled_bytes)

    def test_d0_missing_bars_is_pending_not_zero_or_settled(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day()
        S.build_record("2026-12-24", root=self.root)
        result = S.settle_record("2026-12-24", "2026-12-24", root=self.root,
                                 fetch_fn=lambda c, a, b: {})
        self.assertEqual(result["status"], "pending_bars")
        summary = S.build_summary(self.root)
        self.assertEqual(summary["sample"]["n_settled"], 0)
        self.assertEqual(summary["sample"]["n_pending"], 1)

    def test_retrospective_d0_repair_is_late_and_preserves_record(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day()
        S.build_record("2026-12-24", root=self.root)
        record_fp = self.root / S.OUT_REL / "records" / "2026-12-24.json"
        before = record_fp.read_bytes()
        result = S.settle_record(
            "2026-12-24", "2026-12-24", root=self.root, repair_mode=True,
            fetch_fn=lambda c, a, b: self.fake_bars(c, a, b, pop=False))
        self.assertEqual(result["status"], "pending_open")
        self.assertTrue(result["late_mark"])
        self.assertEqual(result["availability_mode"], "retrospective_repair")
        self.assertEqual(record_fp.read_bytes(), before)
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-24.json").read_text(encoding="utf-8"))
        self.assertEqual(mark["repair_reason"], "late_mark_repair")
        self.assertEqual(mark["as_of"], "2026-12-24")

    def test_pop_settles_at_d1_1000_and_records_removed_opportunity_cost(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day()
        S.build_record("2026-12-24", root=self.root)
        calls = []

        def fetch(code, d0, d5):
            calls.append(code)
            return self.fake_bars(code, d0, d5, pop=True)

        result = S.settle_record("2026-12-24", "2026-12-25", root=self.root, fetch_fn=fetch)
        self.assertEqual(result["status"], "settled")
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-24.json").read_text(encoding="utf-8"))
        for row in mark["groups"]["baseline"]["picks"]:
            self.assertEqual(row["exit_reason"], "pop_sell")
            self.assertAlmostEqual(row["exit_px"], 9.98)
            self.assertAlmostEqual(row["pop_threshold"], 9.95)
        removed = mark["groups"]["gap_cap5_removed"]
        self.assertEqual(removed["n_trades"], 1)
        self.assertAlmostEqual(removed["daily"]["full_hold"], removed["picks"][0]["ret_full_hold"] / 4.0)
        self.assertIsNotNone(mark["gap_cap5_opportunity_cost"]["removed_daily"]["full_hold"])
        self.assertAlmostEqual(mark["groups"]["baseline"]["daily"]["full_hold"],
                               sum(x["ret_full_hold"] for x in mark["groups"]["baseline"]["picks"]) / 4.0)
        n_calls = len(calls)
        settled_at = mark["settled_at"]
        again = S.settle_record("2026-12-24", "2026-12-31", root=self.root, fetch_fn=fetch)
        self.assertEqual(again["status"], "settled")
        self.assertEqual(len(calls), n_calls)
        self.assertEqual(json.loads((self.root / S.OUT_REL / "marks" / "2026-12-24.json").read_text(encoding="utf-8"))["settled_at"], settled_at)
        summary = S.build_summary(self.root)
        self.assertEqual(summary["sample"]["n_settled"], 1)
        self.assertFalse(summary["sample"]["production_change_authorized"])
        self.assertEqual(summary["arms"]["gap_cap5"]["n_removed_trades"], 1)
        self.assertFalse((self.root / S.STATE_REL / "fills_2026-12-24.json").exists())
        self.assertFalse((self.root / S.STATE_REL / "positions.json").exists())

    def test_d1_pop_can_settle_before_d5_calendar_is_known(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day()
        S.build_record("2026-12-24", root=self.root)
        cal = self.root / S.CAL_REL
        cal.write_text(json.dumps({"rows": [{"date": d} for d in self.days[:5]]}), encoding="utf-8")
        result = S.settle_record("2026-12-24", "2026-12-25", root=self.root,
                                 fetch_fn=lambda c, a, b: self.fake_bars(c, a, b, pop=True))
        self.assertEqual(result["status"], "settled")
        self.assertIsNone(result["target_d5"])

    def test_all_filtered_is_zero_daily_but_removed_keeps_real_return(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day(gaps=[0.08, 0.07, 0.06, 0.055])
        S.build_record("2026-12-24", root=self.root)
        S.settle_record("2026-12-24", "2026-12-25", root=self.root,
                        fetch_fn=lambda c, a, b: self.fake_bars(c, a, b, pop=True))
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-24.json").read_text(encoding="utf-8"))
        kept = mark["groups"]["gap_cap5_kept"]
        removed = mark["groups"]["gap_cap5_removed"]
        self.assertEqual(kept["n_trades"], 0)
        self.assertEqual(kept["daily"]["full_hold"], 0.0)
        self.assertIsNone(kept["mean_trade"]["full_hold"])
        self.assertEqual(removed["n_trades"], 4)
        self.assertIsNotNone(removed["daily"]["full_hold"])
        self.assertNotEqual(removed["daily"]["full_hold"], 0.0)

    def test_missing_bars_pending_then_retry_without_zero_fill(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day()
        S.build_record("2026-12-24", root=self.root)

        def bad(code, d0, d5):
            return {} if code == "000002" else self.fake_bars(code, d0, d5)

        first = S.settle_record("2026-12-24", "2026-12-25", root=self.root, fetch_fn=bad)
        self.assertEqual(first["status"], "pending_bars")
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-24.json").read_text(encoding="utf-8"))
        self.assertIsNone(mark["groups"]["baseline"]["daily"]["full_hold"])
        second = S.settle_record("2026-12-24", "2026-12-25", root=self.root,
                                 fetch_fn=lambda c, a, b: self.fake_bars(c, a, b))
        self.assertEqual(second["status"], "settled")

    def test_nonpop_open_censored_then_d5_expiry(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day(devs=[-0.02, -0.02, -0.02, -0.02])
        S.build_record("2026-12-24", root=self.root)
        fetch = lambda c, a, b: self.fake_bars(c, a, b, pop=False)
        first = S.settle_record("2026-12-24", "2026-12-25", root=self.root, fetch_fn=fetch)
        self.assertEqual(first["status"], "pending_open")
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-24.json").read_text(encoding="utf-8"))
        self.assertIsNone(mark["groups"]["baseline"]["daily"]["full_hold"])
        self.assertIsNotNone(mark["groups"]["baseline"]["daily"]["d0_close"])
        self.assertIsNotNone(mark["groups"]["baseline"]["daily"]["d1_1000"])
        final = S.settle_record("2026-12-24", "2026-12-31", root=self.root, fetch_fn=fetch)
        self.assertEqual(final["status"], "settled")
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-24.json").read_text(encoding="utf-8"))
        self.assertTrue(all(p["exit_reason"] == "horizon_expired" for p in mark["groups"]["baseline"]["picks"]))
        self.assertTrue(all(p["exit_date"] == "2026-12-31" for p in mark["groups"]["baseline"]["picks"]))

    def test_deep_only_stop_and_entry_fallback(self):
        self.set_comp(25.5, 26.1, 33.3, 39.8)
        self.write_day(devs=[-0.08, -0.08, -0.08, -0.08])
        S.build_record("2026-12-24", root=self.root)
        S.settle_record("2026-12-24", "2026-12-25", root=self.root,
                        fetch_fn=lambda c, a, b: self.fake_bars(c, a, b, pop=False,
                                                               deep_stop=True, drop_entry=True))
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-24.json").read_text(encoding="utf-8"))
        for p in mark["groups"]["baseline"]["picks"]:
            self.assertEqual(p["entry_source"], "decision_ref")
            self.assertEqual(p["exit_reason"], "sl5_deep")
            self.assertAlmostEqual(p["exit_px"], 9.4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
