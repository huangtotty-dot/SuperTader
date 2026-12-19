# -*- coding: utf-8 -*-
"""GAP-PIT-1 全候选覆盖、预筛勾稽与同核决策重放测试。"""
import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "execution" / "auto",
             ROOT / "execution" / "auto" / "_gm" / "gm_bridge"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import osc_gap_pit1 as G  # noqa: E402
from execution.auto.oversold_gap_confirm import decision  # noqa: E402

DATE = "2026-12-18"
CODES = ["000001", "000002", "000003", "000004", "000005"]


def _bar(index):
    close = 10.0 + index / 10.0
    return {"open": close, "high": close + 0.1, "low": 10.0, "close": close,
            "volume": 10000.0, "amount": 10000.0 * (close - 0.01)}


def _recorded(snapshot):
    candidates = snapshot["candidates"]
    params = snapshot["execution_params"]
    full = decision.evaluate(
        {c: r["prev_close"] for c, r in candidates.items()},
        {c: r["ma20"] for c, r in candidates.items()}, snapshot["bars"],
        board={c: r["board"] for c, r in candidates.items()},
        top_n=params["top_n"], gap_cap=params["gap_cap"])
    picks = full["picks"]
    pick_codes = {r["code"] for r in picks}
    tradable = [r for r in full["signals"] if r["decision"] == "trade"]
    spares = [r for r in tradable if r["code"] not in pick_codes]
    capped = [r for r in full["signals"] if r["reason"] == "gap_capped"]
    stocks = []
    for rank, row in enumerate(picks, 1):
        stocks.append({"code": row["code"], "gap": row["gap"], "open_gap": row["open_gap"],
                       "reason": "ok", "status": "picked", "rank": rank})
    for row in spares:
        stocks.append({"code": row["code"], "gap": row["gap"], "open_gap": row["open_gap"],
                       "reason": "ok", "status": "spare", "rank": None})
    for row in capped:
        stocks.append({"code": row["code"], "gap": row["gap"], "reason": "gap_capped",
                       "status": "rejected", "rank": None})
    stocks.extend(full["diag"]["failures"])
    return {
        "date": DATE, "funnel": {"pool_n": full["pool_n"], **full["diag"]["gates"],
                                  "n_tradable": full["n_tradable"],
                                  "n_failures": full["diag"]["n_failures"]},
        "reason_counts": full["diag"]["reasons"], "rejected_gap": full["rejected_gap"],
        "picks": [{"code": r["code"], "gap": r["gap"], "open_gap": r["open_gap"]} for r in picks],
        "gap_capped": [{"code": r["code"]} for r in capped], "stocks": stocks,
    }


def _case():
    candidates = {code: {"prev_close": 10.0, "ma20": 12.0, "board": "测试"}
                  for code in CODES}
    bars = {code: _bar(i + 1) for i, code in enumerate(CODES)}
    snapshot = {
        "schema": 2, "date": DATE, "captured_at": DATE + " 10:00:00",
        "source": G.EXPECTED_SOURCE, "regime": "range",
        "candidates": candidates, "bars": bars,
        "data_status": {
            "requested": CODES, "requested_count": len(CODES),
            "valid": CODES, "valid_count": len(CODES),
            "incomplete": [], "missing": [], "invalid": {}, "duplicates": [],
            "errors": [], "row_errors": [], "source": "gm.history",
            "window": {"frequency": "1800s", "fields": G.EXPECTED_FIELD_STR,
                       "adjust": "ADJUST_PREV"},
        },
        "execution_params": {"top_n": 2, "gap_cap": 0.08},
        "board_gate": {"allowed": CODES, "blocked": [], "unavailable": []},
    }
    prescreen = {"date": DATE, "ok": True, "universe": "full_market",
                 "candidates_n": len(CODES),
                 "candidates": {code: dict(rec, name=code) for code, rec in candidates.items()}}
    day_state = {"board_gate": {"input_proof": {
        "date": DATE, "last_index_regime": "range",
        "market": {"requested_date": DATE, "regime": "range", "mode": "morning",
                   "forming_bar_removed": "True"}}}}
    return snapshot, _recorded(snapshot), prescreen, day_state


class TestGapPit1(unittest.TestCase):
    def test_complete_snapshot_replays_full_pool_and_stays_open_censored(self):
        snapshot, recorded, prescreen, day_state = _case()
        result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
        self.assertTrue(result["entry_snapshot_ready"], result["reasons"])
        self.assertEqual(result["status"], "entry_snapshot_ready/open_censored")
        self.assertEqual(result["decision_replay"]["qualified_n"], 5)
        self.assertEqual(result["decision_replay"]["picks"], ["000005", "000004"])
        self.assertEqual(result["round_trip_status"], "open_censored")
        self.assertEqual(result["closed_round_trips_constructed"], 0)
        self.assertTrue(result["independent_sample_eligible"])
        self.assertEqual(result["performance_comparison"], "not_run/readiness_only")

    def test_one_missing_bar_rejects_entire_day(self):
        snapshot, recorded, prescreen, day_state = _case()
        del snapshot["bars"]["000003"]
        status = snapshot["data_status"]
        status.update(valid=["000001", "000002", "000004", "000005"], valid_count=4,
                      incomplete=["000003"], missing=["000003"])
        result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
        self.assertFalse(result["coverage"]["complete"])
        self.assertEqual(result["coverage"]["missing_bars"], ["000003"])
        self.assertEqual(result["status"], "not_run/insufficient_data")
        self.assertEqual(result["round_trip_status"], "not_constructed")

    def test_invalid_ohlc_and_vwap_reject_day(self):
        for changes, reason in (({"high": 9.0}, "high_low_invalid"),
                                ({"amount": 1000000.0}, "vwap_out_of_range")):
            with self.subTest(reason=reason):
                snapshot, recorded, prescreen, day_state = _case()
                snapshot["bars"]["000002"].update(changes)
                result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
                self.assertEqual(result["coverage"]["invalid_bars"]["000002"], reason)
                self.assertFalse(result["entry_snapshot_ready"])

    def test_nonpositive_prev_close_rejects_day(self):
        snapshot, recorded, prescreen, day_state = _case()
        snapshot["candidates"]["000001"]["prev_close"] = 0
        result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
        self.assertIn("prev_close_missing_or_nonpositive",
                      result["coverage"]["invalid_metadata"]["000001"])
        self.assertFalse(result["entry_snapshot_ready"])

    def test_requested_set_mismatch_rejects_day(self):
        snapshot, recorded, prescreen, day_state = _case()
        snapshot["data_status"]["requested"] = CODES[:-1]
        snapshot["data_status"]["requested_count"] = len(CODES) - 1
        result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
        self.assertEqual(result["coverage"]["requested_missing_candidates"], ["000005"])
        self.assertIn("candidate_bar_requested_set_mismatch", result["reasons"])
        self.assertFalse(result["entry_snapshot_ready"])

    def test_decision_funnel_or_pick_mismatch_rejects_day(self):
        for mutation in ("funnel", "picks"):
            with self.subTest(mutation=mutation):
                snapshot, recorded, prescreen, day_state = _case()
                if mutation == "funnel":
                    recorded["funnel"]["n_tradable"] += 1
                else:
                    recorded["picks"].reverse()
                result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
                self.assertFalse(result["decision_replay"]["ok"])
                self.assertEqual(result["status"], "not_run/insufficient_data")

    def test_schema1_coverage_is_readable_but_params_are_never_guessed(self):
        snapshot, recorded, prescreen, day_state = _case()
        snapshot["schema"] = 1
        del snapshot["execution_params"]
        result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
        self.assertTrue(result["coverage"]["complete"])
        self.assertEqual(result["decision_replay"]["reason"], "missing_historical_decision_params")
        self.assertEqual(result["status"], "not_run/insufficient_data")

    def test_board_filter_union_must_explain_every_prescreen_candidate(self):
        snapshot, recorded, prescreen, day_state = _case()
        snapshot["board_gate"]["blocked"] = [{"code": "000006", "reason": "board_regime_uni_down"}]
        result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
        self.assertIn("board_gate_union_not_equal_prescreen", result["reasons"])
        self.assertFalse(result["entry_snapshot_ready"])

    def test_gap_cap_and_board_exclusion_reconcile(self):
        snapshot, _, prescreen, day_state = _case()
        snapshot["bars"]["000005"].update(open=11.0, high=11.1)
        prescreen["candidates"]["000006"] = {"prev_close": 20.0, "ma20": 22.0,
                                               "board": "测试", "name": "000006"}
        prescreen["candidates_n"] = 6
        snapshot["board_gate"]["blocked"] = [{"code": "000006", "reason": "board_regime_uni_down"}]
        recorded = _recorded(snapshot)
        result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
        self.assertTrue(result["entry_snapshot_ready"],
                        {"reasons": result["reasons"], "identity": result["identity"],
                         "coverage": result["coverage"]["complete"], "pre": result["prescreen"],
                         "range": result["range_proof"], "replay": result["decision_replay"]})
        self.assertEqual(result["decision_replay"]["gap_capped"], ["000005"])
        self.assertEqual(result["decision_replay"]["qualified_n"], 4)
        self.assertEqual(result["prescreen"]["excluded_count"], 1)

    def test_non_range_is_not_applicable_not_performance_sample(self):
        snapshot, recorded, prescreen, day_state = _case()
        snapshot["regime"] = "uni_up"
        day_state["board_gate"]["input_proof"]["last_index_regime"] = "uni_up"
        day_state["board_gate"]["input_proof"]["market"]["regime"] = "uni_up"
        result = G.audit_day(snapshot, recorded, prescreen, day_state, DATE)
        self.assertEqual(result["status"], "not_applicable/non_range")
        self.assertFalse(result["entry_snapshot_ready"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
