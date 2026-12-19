# -*- coding: utf-8 -*-
"""OSC ORF-1 阶段 A：标签、同期对照、统计与冻结闸门测试。"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORE = ROOT / "core" / "osc_orf_1.py"
PHASE_A = ROOT / "core" / "osc_orf_1_phase_a.py"
SCRIPT = ROOT / "scripts" / "experiment" / "osc_orf_1_phase_a_20261218.py"
STAGE0_DIR = ROOT / "t_io" / "validation" / "osc_orf_1_data_audit_20261218"

sys.path.insert(0, str(ROOT))
from core import osc_orf_1 as S0  # noqa: E402
from core import osc_orf_1_phase_a as P  # noqa: E402

EVENT_DATE = "2026-12-01"
NEXT_DATE = "2026-12-02"


def _bar(date, clock, o, h, l, c):
    return {"time": f"{date} {clock}:00", "open": o, "high": h, "low": l,
            "close": c, "volume": 1000.0}


def _full_day_bars(date, close_map=None, high_map=None, low_map=None,
                   omit=(), invalid=()):
    close_map = close_map or {}
    high_map = high_map or {}
    low_map = low_map or {}
    rows = []
    for clock in S0.ALL_DAY_CLOCKS:
        if clock in omit:
            continue
        c = float(close_map.get(clock, 10.0))
        h = float(high_map.get(clock, max(10.2, c + 0.1)))
        l = float(low_map.get(clock, min(9.8, c - 0.1)))
        o = 10.0
        if o > h or o < l:
            o = (h + l) / 2.0
        if clock in invalid:
            h = l - 0.5 if l > 0.1 else l
        rows.append(_bar(date, clock, o, h, l, c))
    return rows


def _event(clock="10:00", event_date=EVENT_DATE, or_low=10.0):
    return {
        "entry_date": "2026-12-14", "code": "000001", "block": "E1",
        "event_date": event_date, "event_clock": clock,
        "event_time": f"{event_date} {clock}:00", "OR_LOW": or_low,
    }


def _run_train(out_dir: Path):
    cmd = [sys.executable, str(SCRIPT), "--stage", "train",
           "--root", str(ROOT), "--out-dir", str(out_dir)]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180)


def _tree_bytes(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


class OscOrf1PhaseACoreTests(unittest.TestCase):
    def test_01_main_label_strictly_uses_t_plus_1_to_t_plus_6(self):
        closes = {c: 10.0 + i * 0.1 for i, c in enumerate(S0.ALL_DAY_CLOCKS)}
        # event at 10:00: next six 10:05..10:30
        closes["10:00"] = 10.0
        closes["10:05"] = 10.2
        closes["10:30"] = 11.0
        closes["10:35"] = 99.0  # post-window must not affect label
        rows = _full_day_bars(EVENT_DATE, close_map=closes,
                              high_map={"10:05": 30.0, "10:35": 500.0})
        by = S0.index_bars(rows)
        lab = P.compute_event_label(_event("10:00"), by)
        self.assertEqual(lab["label_status"], "label_complete")
        self.assertAlmostEqual(lab["forward_close_return_30m"], 11.0 / 10.0 - 1.0, places=12)
        self.assertAlmostEqual(lab["forward_high_return_30m"], 30.0 / 10.0 - 1.0, places=12)
        self.assertEqual(lab["label_end_time"], f"{EVENT_DATE} 10:30:00")
        # current close is denominator; not included in future highs
        closes2 = dict(closes, **{"10:00": 20.0})
        lab2 = P.compute_event_label(_event("10:00"), S0.index_bars(
            _full_day_bars(EVENT_DATE, close_map=closes2)))
        self.assertAlmostEqual(lab2["forward_close_return_30m"], 11.0 / 20.0 - 1.0, places=12)

    def test_02_lunch_1130_to_1305_is_continuous_and_no_cross_day(self):
        self.assertEqual(P.next_label_clocks("11:25"),
                         ["11:30", "13:05", "13:10", "13:15", "13:20", "13:25"])
        closes = {c: 10.0 for c in S0.ALL_DAY_CLOCKS}
        closes["11:25"] = 10.0
        closes["13:25"] = 11.0
        closes["13:30"] = 99.0
        rows = _full_day_bars(EVENT_DATE, close_map=closes,
                              high_map={"13:30": 999.0})
        # next-day bars with huge prices must not be borrowed
        rows += _full_day_bars(NEXT_DATE, close_map={c: 999.0 for c in S0.ALL_DAY_CLOCKS})
        lab = P.compute_event_label(_event("11:25"), S0.index_bars(rows))
        self.assertEqual(lab["label_status"], "label_complete")
        self.assertAlmostEqual(lab["forward_close_return_30m"], 11.0 / 10.0 - 1.0, places=12)
        self.assertEqual(lab["label_end_time"], f"{EVENT_DATE} 13:25:00")
        self.assertLess(lab["forward_high_return_30m"], 1.0)  # not 999/10

    def test_03_1420_complete_1425_insufficient_and_1455_1500_not_used(self):
        self.assertEqual(P.next_label_clocks("14:20"),
                         ["14:25", "14:30", "14:35", "14:40", "14:45", "14:50"])
        for late in ("14:25", "14:30", "14:35"):
            self.assertEqual(P.next_label_clocks(late), [])
        closes = {c: 10.0 for c in S0.ALL_DAY_CLOCKS}
        closes["14:20"] = 10.0
        closes["14:50"] = 11.0
        rows = _full_day_bars(EVENT_DATE, close_map=closes)
        # overlay may contain 14:55/15:00 but sequence must not use them
        rows.append(_bar(EVENT_DATE, "14:55", 10, 99, 9, 20.0))
        rows.append(_bar(EVENT_DATE, "15:00", 10, 99, 9, 21.0))
        by = S0.index_bars(rows)
        lab = P.compute_event_label(_event("14:20"), by)
        self.assertEqual(lab["label_status"], "label_complete")
        self.assertAlmostEqual(lab["forward_close_return_30m"], 0.1, places=12)
        lab_late = P.compute_event_label(_event("14:25"), by)
        self.assertEqual(lab_late["label_status"], "label_insufficient_same_day")
        self.assertIsNone(lab_late["forward_close_return_30m"])
        row1425 = _full_day_bars(EVENT_DATE)
        row1425.append(_bar(EVENT_DATE, "14:55", 10, 99, 9, 20.0))
        row1425.append(_bar(EVENT_DATE, "15:00", 10, 99, 9, 21.0))
        lab_late2 = P.compute_event_label(_event("14:25"), S0.index_bars(row1425))
        self.assertEqual(lab_late2["label_status"], "label_insufficient_same_day")
        # simulation cutoff not passed
        lab_after = P.compute_event_label(_event("10:00"), S0.index_bars(
            _full_day_bars(EVENT_DATE)), simulation_time=f"{EVENT_DATE} 10:25:00")
        self.assertEqual(lab_after["label_status"], "label_after_simulation_time")

    def test_04_missing_duplicate_invalid_no_zero_fill_no_shrink(self):
        base = _full_day_bars(EVENT_DATE)
        # missing t+3 (10:20)
        by_missing = S0.index_bars([r for r in base if not r["time"].startswith(f"{EVENT_DATE} 10:20")])
        lab_m = P.compute_event_label(_event("10:00"), by_missing)
        self.assertEqual(lab_m["label_status"], "label_invalid_bar")
        self.assertIsNone(lab_m["forward_close_return_30m"])
        self.assertIsNone(lab_m["forward_high_return_30m"])
        # duplicate t+2 (10:15)
        rows_dup = base + [dict(r) for r in base if r["time"].startswith(f"{EVENT_DATE} 10:15")]
        lab_d = P.compute_event_label(_event("10:00"), S0.index_bars(rows_dup))
        self.assertEqual(lab_d["label_status"], "label_invalid_bar")
        self.assertIsNone(lab_d["forward_close_return_30m"])
        # invalid OHLC on t+1 (10:05)
        rows_inv = _full_day_bars(EVENT_DATE, invalid=("10:05",))
        lab_i = P.compute_event_label(_event("10:00"), S0.index_bars(rows_inv))
        self.assertEqual(lab_i["label_status"], "label_invalid_bar")
        self.assertIsNone(lab_i["forward_close_return_30m"])
        self.assertIn("future_10:05", lab_i["label_reason"])

    def test_05_control_orf_free_and_pre1000_mfe_causality(self):
        self.assertFalse(P.control_orf_free_as_of_t("2026-12-15 10:10:00", "2026-12-15 10:10:00"))
        self.assertFalse(P.control_orf_free_as_of_t("2026-12-15 10:05:00", "2026-12-15 10:10:00"))
        self.assertTrue(P.control_orf_free_as_of_t("2026-12-15 10:15:00", "2026-12-15 10:10:00"))
        self.assertTrue(P.control_orf_free_as_of_t(None, "2026-12-15 10:10:00"))
        entry = "2026-12-14"
        d1 = "2026-12-15"
        cal = [entry, d1, "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]
        cand = {"entry_date": entry, "code": "000001", "entry_ref": 10.0,
                "OR_LOW": 9.8}
        rows = _full_day_bars(d1, high_map={c: 10.0 for c in S0.ALL_DAY_CLOCKS})
        # pre1000 high 10.2 => 2% pop true
        rows = [r for r in rows if not r["time"].startswith(f"{d1} 09:40")]
        rows.append(_bar(d1, "09:40", 10.0, 10.2, 9.9, 10.0))
        by = S0.index_bars(rows)
        pre, reason = P.pre1000_pop_feature(cand, by, cal)
        self.assertTrue(pre)
        self.assertIsNone(reason)
        mfe, reason = P.mfe_to_time_feature(cand, by, cal, d1, "10:10")
        self.assertIsNotNone(mfe)
        # high after target t not included
        rows_after = rows + [_bar(d1, "10:15", 10.0, 50.0, 9.9, 10.0)]
        mfe2, _ = P.mfe_to_time_feature(cand, S0.index_bars(rows_after), cal, d1, "10:10")
        self.assertAlmostEqual(mfe, mfe2, places=12)
        self.assertAlmostEqual(mfe, 10.2 / 10.0 - 1.0, places=12)
        # missing bar in MFE path unavailable
        rows_missing = [r for r in rows if not r["time"].startswith(f"{d1} 10:00")]
        mfe3, reason3 = P.mfe_to_time_feature(cand, S0.index_bars(rows_missing), cal, d1, "10:10")
        self.assertIsNone(mfe3)
        self.assertIn("missing_bar", reason3)

    def test_06_stats_one_sided_p_zero_variance_and_fdr(self):
        pairs = [("2026-10-20", -0.02), ("2026-10-21", -0.01)]
        st = P.summarize_pairs(pairs)
        self.assertEqual(st["events_n"], 2)
        self.assertEqual(st["entry_dates_n"], 2)
        self.assertAlmostEqual(st["pooled_mean"], -0.015, places=12)
        self.assertAlmostEqual(st["entry_date_cluster_mean"], -0.015, places=12)
        self.assertIsNotNone(st["cluster_t"])
        self.assertLess(st["cluster_t"], 0)
        from scipy.stats import t as tdist
        self.assertAlmostEqual(st["p_negative"], float(tdist.cdf(st["cluster_t"], 1)), places=12)
        # single day / zero variance -> not estimable, not significant
        one = P.summarize_pairs([("2026-10-20", -0.02)])
        self.assertEqual(one["significance_status"], "SIGNIFICANCE_NOT_ESTIMABLE")
        self.assertIsNone(one["p_negative"])
        zero_var = P.summarize_pairs([("2026-10-20", -0.01), ("2026-10-21", -0.01)])
        self.assertEqual(zero_var["significance_status"], "SIGNIFICANCE_NOT_ESTIMABLE")
        self.assertIsNone(zero_var["p_negative"])
        self.assertTrue(P.bh_fdr_single(0.10, 0.10)["pass"])
        self.assertFalse(P.bh_fdr_single(0.100001, 0.10)["pass"])
        self.assertEqual(P.bh_fdr_single(0.05)["m"], 1)
        self.assertAlmostEqual(P.bh_fdr_single(0.05)["p_adjusted"], 0.05, places=12)

    def test_07_leave_most_favorable_removes_most_negative_day(self):
        pairs = [("A", -0.10), ("B", -0.01), ("C", 0.01)]
        st = P.summarize_pairs(pairs)
        self.assertEqual(st["most_favorable_entry_date"], "A")
        self.assertAlmostEqual(st["leave_most_favorable_entry_date_mean"], 0.0, places=12)
        # removing most positive instead would be -0.055; verify not used
        self.assertNotAlmostEqual(st["leave_most_favorable_entry_date_mean"], -0.055, places=6)

    def test_08_gate_logic_same_sign_low_mfe_and_validation_reversal(self):
        base = {"events_n": 10, "entry_dates_n": 5,
                "pooled_mean": -0.02, "entry_date_cluster_mean": -0.02,
                "p_negative": 0.05, "fdr_single": {"pass": True},
                "leave_most_favorable_entry_date_mean": -0.01}
        # pooled<0 but cluster>0 => not nominated
        mixed = dict(base, pooled_mean=-0.01, entry_date_cluster_mean=0.01)
        g = P.evaluate_train_gates(mixed, base, base, base, True, True, True, True)
        self.assertEqual(g["train_status"], "TRAIN_DISCOVERY_NEGATIVE")
        self.assertFalse(g["gates"]["raw_pooled_and_cluster_same_sign_negative"])
        # low MFE diff failure cannot be rescued by non-low MFE
        bad_low_diff = {"events_n": 5, "entry_dates_n": 3,
                        "pooled_mean": 0.01, "entry_date_cluster_mean": 0.01,
                        "p_negative": 0.8, "fdr_single": {"pass": False},
                        "leave_most_favorable_entry_date_mean": 0.01}
        g2 = P.evaluate_train_gates(base, base, base, bad_low_diff, True, True, True, True)
        self.assertEqual(g2["train_status"], "TRAIN_DISCOVERY_NEGATIVE")
        self.assertFalse(g2["gates"]["low_mfe_diff_cluster_mean_lt_0"])
        # validation E3 reversal cannot pass even if combined significant
        neg = {"pooled_mean": -0.02, "entry_date_cluster_mean": -0.02,
               "p_negative": 0.01, "leave_most_favorable_entry_date_mean": -0.01}
        pos = {"pooled_mean": 0.02, "entry_date_cluster_mean": 0.02,
               "p_negative": 0.99, "leave_most_favorable_entry_date_mean": 0.01}
        stats = {
            "E2": {"raw": neg, "diff": neg, "low_mfe_raw": neg, "low_mfe_diff": neg},
            "E3": {"raw": pos, "diff": neg, "low_mfe_raw": neg, "low_mfe_diff": neg},
            "VALIDATION": {"raw": neg, "diff": neg, "low_mfe_raw": neg, "low_mfe_diff": neg},
        }
        vg = P.evaluate_validation_gates(stats, True, True, True)
        self.assertEqual(vg["validation_status"], "VALIDATION_NOT_CONFIRMED")
        self.assertEqual(vg["a_stage_status"], "VALIDATION_NOT_CONFIRMED")
        self.assertFalse(vg["gates"]["e3_raw_pooled_and_cluster_negative"])
        # low MFE failure in validation cannot be rescued by non-low MFE/combined
        stats2 = {
            "E2": {"raw": neg, "diff": neg, "low_mfe_raw": neg, "low_mfe_diff": pos},
            "E3": {"raw": neg, "diff": neg, "low_mfe_raw": neg, "low_mfe_diff": neg},
            "VALIDATION": {"raw": neg, "diff": neg, "low_mfe_raw": neg, "low_mfe_diff": neg},
        }
        vg2 = P.evaluate_validation_gates(stats2, True, True, True)
        self.assertEqual(vg2["validation_status"], "VALIDATION_NOT_CONFIRMED")
        self.assertFalse(vg2["gates"]["e2_low_mfe_diff_cluster_negative"])
        # all pass -> confirmed
        stats_ok = {
            "E2": {"raw": neg, "diff": neg, "low_mfe_raw": neg, "low_mfe_diff": neg},
            "E3": {"raw": neg, "diff": neg, "low_mfe_raw": neg, "low_mfe_diff": neg},
            "VALIDATION": {"raw": neg, "diff": neg, "low_mfe_raw": neg, "low_mfe_diff": neg},
        }
        vg3 = P.evaluate_validation_gates(stats_ok, True, True, True)
        self.assertEqual(vg3["validation_status"], "VALIDATION_MECHANISM_CONFIRMED")
        self.assertEqual(vg3["a_stage_status"], "PHASE_A_NOMINATED_FOR_PHASE_B_REVIEW")

    def test_09_train_freeze_tamper_rejected(self):
        expected = {
            "stage0_digest": "d0",
            "minute_overlay_manifest_sha256": "m0",
            "qualified_pool_manifest_sha256": "p0",
            "config_sha256": "c0",
            "input_manifest_sha256": "i0",
            "event_input_sha256": "e0",
            "code_sha256": {"script": "s0"},
        }
        body = dict(expected, schema="x", stage="train",
                    train_status="TRAIN_NOMINATED")
        body["freeze_hash"] = P.freeze_payload_hash(body)
        self.assertTrue(P.validate_train_freeze(body, expected)["ok"])
        tampered_hash = dict(body, config_sha256="changed")
        self.assertFalse(P.validate_train_freeze(tampered_hash, expected)["ok"])
        tampered_body = dict(body, train_status="TRAIN_DISCOVERY_NEGATIVE")
        self.assertFalse(P.validate_train_freeze(tampered_body, expected)["ok"])
        missing_hash = {k: v for k, v in body.items() if k != "freeze_hash"}
        self.assertFalse(P.validate_train_freeze(missing_hash, expected)["ok"])


class OscOrf1PhaseAOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp_path = Path(cls._tmp.name)
        cls.out_dir = cls.tmp_path / "train1"
        proc = _run_train(cls.out_dir)
        if proc.returncode != 0:
            raise AssertionError("phase A train failed: " + proc.stderr + proc.stdout)
        cls.summary = json.loads((cls.out_dir / "summary.json").read_text(encoding="utf-8"))
        cls.train_decision = json.loads(
            (cls.out_dir / "train_decision.json").read_text(encoding="utf-8"))
        cls.validation_conf = json.loads(
            (cls.out_dir / "validation_confirmation.json").read_text(encoding="utf-8"))
        cls.config = json.loads((cls.out_dir / "config.json").read_text(encoding="utf-8"))
        cls.input_manifest = json.loads(
            (cls.out_dir / "input_manifest.json").read_text(encoding="utf-8"))
        with (cls.out_dir / "orf_event_labels.csv").open(encoding="utf-8") as f:
            cls.labels = list(csv.DictReader(f))
        with (cls.out_dir / "control_members.csv").open(encoding="utf-8") as f:
            cls.control_members = list(csv.DictReader(f))
        with (cls.out_dir / "matched_event_controls.csv").open(encoding="utf-8") as f:
            cls.matched = list(csv.DictReader(f))
        with (cls.out_dir / "label_coverage.csv").open(encoding="utf-8") as f:
            cls.label_coverage = list(csv.DictReader(f))
        with (cls.out_dir / "block_statistics.csv").open(encoding="utf-8") as f:
            cls.block_stats = list(csv.DictReader(f))
        with (cls.out_dir / "daily_statistics.csv").open(encoding="utf-8") as f:
            cls.daily = list(csv.DictReader(f))
        with (cls.out_dir / "subgroup_statistics.csv").open(encoding="utf-8") as f:
            cls.subgroups = list(csv.DictReader(f))
        with (cls.out_dir / "feature_label_causality_audit.csv").open(encoding="utf-8") as f:
            cls.causality = list(csv.DictReader(f))
        with (STAGE0_DIR / "orf_events.csv").open(encoding="utf-8") as f:
            cls.stage0_events = list(csv.DictReader(f))
        with (STAGE0_DIR / "opening_range_coverage.csv").open(encoding="utf-8") as f:
            cls.opening = list(csv.DictReader(f))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_10_174_events_all_preserved_with_explicit_label_reasons(self):
        self.assertEqual(len(self.labels), 174)
        keys = {(r["entry_date"], r["code"]) for r in self.labels}
        self.assertEqual(keys, {(r["entry_date"], r["code"]) for r in self.stage0_events})
        for r in self.labels:
            self.assertIn(r["label_status"], P.LABEL_STATUSES)
            if r["label_status"] != "label_complete":
                self.assertTrue(r["label_reason"], r)
                self.assertEqual(r["forward_close_return_30m"], "")
        status_counts = {}
        for r in self.labels:
            status_counts[r["label_status"]] = status_counts.get(r["label_status"], 0) + 1
        self.assertEqual(status_counts, {"label_complete": 165,
                                         "label_insufficient_same_day": 9})
        complete = [r for r in self.labels if r["label_status"] == "label_complete"]
        self.assertEqual(len({r["entry_date"] for r in complete}), 16)
        low_complete = [r for r in complete if r["low_mfe_to_event"] == "true"]
        self.assertEqual(len(low_complete), 118)
        self.assertEqual(len({r["entry_date"] for r in low_complete}), 11)
        # fixed sequence: 14:25+ incomplete events must have reason
        late = [r for r in self.labels if r["event_clock"] in ("14:25", "14:30", "14:35")]
        self.assertTrue(all(r["label_status"] == "label_insufficient_same_day" for r in late))

    def test_11_controls_exact_slices_orf_free_and_later_orf_allowed(self):
        ev_by_key = {(r["entry_date"], r["code"]): r for r in self.stage0_events}
        ev_time_by_key = {k: v["event_time"] for k, v in ev_by_key.items()}
        matched_by_key = {(r["entry_date"], r["code"]): r for r in self.matched}
        self.assertEqual(len(self.control_members), 2763)
        later_orf_seen = False
        for m in self.control_members:
            ekey = (m["event_entry_date"], m["event_code"])
            ckey = (m["control_entry_date"], m["control_code"])
            self.assertEqual(m["same_entry_date"], "true")
            self.assertEqual(m["same_event_date"], "true")
            self.assertEqual(m["same_event_time"], "true")
            self.assertEqual(m["control_entry_date"], m["event_entry_date"])
            self.assertEqual(m["event_date"], ev_by_key[ekey]["event_date"])
            self.assertEqual(m["event_time"], ev_by_key[ekey]["event_time"])
            ct = ev_time_by_key.get(ckey)
            if ct is not None:
                self.assertGreater(ct, m["event_time"], ckey)
                later_orf_seen = True
            # exact slice match
            mr = matched_by_key[ekey]
            self.assertEqual(m["pre1000_pop"], mr["pre1000_pop"])
            self.assertEqual(m["low_mfe_to_t"],
                             "true" if mr["low_mfe_to_event"] == "true" else "false")
            self.assertEqual(m["control_label_status"], "label_complete")
        self.assertTrue(later_orf_seen)
        # matched summary has one row per event, 174 total, unmatched reasons full
        self.assertEqual(len(self.matched), 174)
        e1_rows = [r for r in self.matched if r["block"] == "E1" and r["label_status"] == "label_complete"]
        self.assertEqual(len(e1_rows), 60)
        unmatched = [r for r in e1_rows if r["matched_status"] != "matched"]
        self.assertEqual(len(unmatched), 3)
        self.assertTrue(all(r["control_n"] == "0" for r in unmatched))
        self.assertTrue(all(r["unmatched_reason"] == "no_exact_causal_control" for r in unmatched))
        all_unmatched_reasons = set()
        for r in unmatched:
            reasons = json.loads(r["unmatched_reason_counts"])
            self.assertTrue(reasons)
            all_unmatched_reasons.update(reasons)
            detail = json.loads(r["unmatched_candidate_reasons"])
            self.assertTrue(detail)
        self.assertIn("orf_at_or_before_t", all_unmatched_reasons)
        self.assertIn("pre1000_pop_mismatch", all_unmatched_reasons)
        self.assertIn("low_mfe_to_t_mismatch", all_unmatched_reasons)
        for r in e1_rows:
            if r["matched_status"] == "matched":
                self.assertGreaterEqual(int(r["control_n"]), 1)
                self.assertNotEqual(r["orf_minus_control_30m"], "")
            else:
                self.assertEqual(r["orf_minus_control_30m"], "")

    def test_12_equal_weight_no_cartesian_and_reuse_recorded(self):
        # control mean recomputed from members equals matched_event_controls
        matched_by_key = {(r["entry_date"], r["code"]): r for r in self.matched}
        groups = {}
        for m in self.control_members:
            key = (m["event_entry_date"], m["event_code"], m["event_time"])
            groups.setdefault(key, []).append(m)
        self.assertEqual(len(groups), 57)
        total_members = sum(len(v) for v in groups.values())
        self.assertEqual(total_members, 2763)
        for (entry_date, code, event_time), members in groups.items():
            r = matched_by_key[(entry_date, code)]
            mean = sum(float(x["control_forward_close_return_30m"]) for x in members) / len(members)
            self.assertAlmostEqual(float(r["control_forward_close_return_30m"]), mean, places=9)
            self.assertAlmostEqual(float(r["orf_minus_control_30m"]),
                                   float(r["event_forward_close_return_30m"]) - mean, places=9)
        # block stats diff n counts events, not cartesian product
        e1 = next(r for r in self.block_stats if r["block"] == "E1")
        self.assertEqual(int(e1["raw_events_n"]), 60)
        self.assertEqual(int(e1["diff_events_n"]), 57)
        self.assertEqual(int(e1["low_mfe_raw_events_n"]), 45)
        self.assertEqual(int(e1["low_mfe_diff_events_n"]), 45)
        reuse_row = next(r for r in self.subgroups
                         if r["scope"] == "E1" and r["subgroup"] == "control_reuse")
        self.assertEqual(int(reuse_row["control_memberships_total"]), 2763)
        self.assertEqual(int(reuse_row["max_control_reuse_count"]), 38)
        self.assertAlmostEqual(float(reuse_row["max_control_reuse_concentration"]),
                               38 / 2763, places=9)
        # control_members reuse count matches
        self.assertEqual(max(int(m["control_reuse_count"]) for m in self.control_members), 38)

    def test_13_train_not_compute_validation_and_no_freeze_on_negative(self):
        self.assertEqual(self.summary["a_stage_status"], "TRAIN_DISCOVERY_NEGATIVE")
        self.assertEqual(self.summary["train_status"], "TRAIN_DISCOVERY_NEGATIVE")
        self.assertEqual(self.validation_conf["validation_status"],
                         "NOT_RUN_TRAIN_NO_NOMINATION")
        self.assertFalse(self.validation_conf["validation_executed"])
        self.assertFalse(self.summary["validation_statistics_computed"])
        self.assertFalse(self.summary["validation_controls_computed"])
        self.assertFalse((self.out_dir / "train_freeze.json").exists())
        # no E2/E3 stats computed in train stage
        for r in self.block_stats:
            if r["block"] != "E1":
                self.assertEqual(r["computed"], "false")
                self.assertEqual(r["raw_pooled_mean"], "")
                self.assertEqual(r["diff_entry_date_cluster_mean"], "")
        for r in self.matched:
            if r["block"] != "E1":
                self.assertEqual(r["processing_status"], "not_run_validation_stage")
                self.assertEqual(r["control_n"], "")
        for r in self.daily:
            if r["block"] != "E1":
                self.assertEqual(r["computed"], "false")
        self.assertTrue(all(P.block_for_date(m["event_entry_date"]) == "E1"
                            for m in self.control_members))
        # missing/tampered freeze refusal CLI
        with tempfile.TemporaryDirectory() as td:
            vout = Path(td) / "vout"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--stage", "validation",
                 "--train-freeze", str(Path(td) / "missing.json"),
                 "--out-dir", str(vout)],
                cwd=str(ROOT), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(vout.exists())

    def test_14_actual_train_gates_and_stats_expected(self):
        e1 = next(r for r in self.block_stats if r["block"] == "E1")
        self.assertAlmostEqual(float(e1["raw_pooled_mean"]), -0.000620064258, places=9)
        self.assertAlmostEqual(float(e1["raw_entry_date_cluster_mean"]), 0.002403161717, places=9)
        self.assertAlmostEqual(float(e1["raw_p_negative"]), 0.681176444699, places=9)
        self.assertAlmostEqual(float(e1["raw_leave_most_favorable_entry_date_mean"]),
                               0.004796501382, places=9)
        self.assertAlmostEqual(float(e1["diff_pooled_mean"]), 0.001722698002, places=9)
        self.assertAlmostEqual(float(e1["diff_entry_date_cluster_mean"]), 0.005380972708, places=9)
        self.assertAlmostEqual(float(e1["diff_leave_most_favorable_entry_date_mean"]),
                               0.007590560095, places=9)
        self.assertAlmostEqual(float(e1["low_mfe_raw_entry_date_cluster_mean"]),
                               -0.002025135, places=9)
        self.assertAlmostEqual(float(e1["low_mfe_diff_entry_date_cluster_mean"]),
                               0.001788761235, places=9)
        gates = self.train_decision["gates"]
        self.assertTrue(gates["data_integrity"])
        self.assertTrue(gates["label_coverage"])
        self.assertTrue(gates["control_coverage"])
        self.assertTrue(gates["raw_pooled_mean_lt_0"])
        self.assertFalse(gates["raw_entry_date_cluster_mean_lt_0"])
        self.assertFalse(gates["raw_p_negative_le_0_10_fdr_m1_q0_10"])
        self.assertFalse(gates["diff_pooled_mean_lt_0"])
        self.assertFalse(gates["diff_entry_date_cluster_mean_lt_0"])
        self.assertFalse(gates["raw_leave_most_favorable_negative"])
        self.assertFalse(gates["diff_leave_most_favorable_negative"])
        self.assertTrue(gates["low_mfe_raw_cluster_mean_lt_0"])
        self.assertFalse(gates["low_mfe_diff_cluster_mean_lt_0"])
        self.assertFalse(self.train_decision["all_gates_pass"])
        self.assertEqual(self.train_decision["train_status"], "TRAIN_DISCOVERY_NEGATIVE")
        # label coverage gates all pass
        self.assertTrue(self.summary["label_coverage_all_pass"])
        cov = {r["scope"]: r for r in self.label_coverage}
        self.assertEqual((cov["ALL"]["label_complete_n"], cov["ALL"]["label_complete_entry_dates_n"]),
                         ("165", "16"))
        self.assertEqual((cov["E1"]["label_complete_n"], cov["E1"]["label_complete_entry_dates_n"]),
                         ("60", "8"))
        self.assertEqual(cov["E2"]["label_complete_entry_dates_n"], "3")
        self.assertEqual(cov["E3"]["label_complete_entry_dates_n"], "5")
        self.assertEqual((cov["ALL"]["low_mfe_label_complete_n"],
                          cov["ALL"]["low_mfe_label_complete_entry_dates_n"]),
                         ("118", "11"))
        self.assertEqual(cov["E1"]["control_matched_coverage"], "0.95")
        self.assertEqual(cov["E1"]["control_coverage_pass"], "true")
        # fixed subgroups present and computed for E1
        e1_groups = {r["subgroup"] for r in self.subgroups
                     if r["scope"] == "E1" and r["computed"] == "true"}
        for required in ("low_mfe_to_event=true", "low_mfe_to_event=false",
                         "pre1000_pop=true", "pre1000_pop=false", "D+1",
                         "D+2~D+5", "大消费", "非大消费", "zero_range=true",
                         "zero_range=false", "leave_most_favorable_entry_date",
                         "control_reuse"):
            self.assertIn(required, e1_groups)

    def test_15_no_phase_b_performance_and_no_forbidden_inputs(self):
        self.assertFalse(self.summary["performance_executed"])
        self.assertIsNone(self.summary["performance"])
        self.assertFalse(self.summary["phase_b_authorized"])
        self.assertFalse(self.summary["phase_b_executed"])
        self.assertFalse(self.summary["production_modified"])
        self.assertTrue(self.summary["labels_computed"])
        self.assertTrue(self.summary["forward_label_statistics_computed"])
        self.assertEqual(self.summary["validation_status"], "NOT_RUN_TRAIN_NO_NOMINATION")
        forbidden_names = ("pairs.csv", "trades.csv", "equity.csv")
        files = {p.name for p in self.out_dir.iterdir()}
        for name in forbidden_names:
            self.assertNotIn(name, files)
        forbidden_inputs = ("outcome_panel", "delayed_entry_pairs", "trades.csv",
                            "equity", "paired_cohort", "p1_pairs", "v3")
        for inp in self.input_manifest["inputs"]:
            low = inp["path"].lower()
            self.assertFalse(any(x in low for x in forbidden_inputs), inp["path"])
        self.assertEqual(self.input_manifest["prohibited_return_inputs_used"], [])
        # output CSVs must not expose exit performance fields
        for p in self.out_dir.glob("*.csv"):
            with p.open(encoding="utf-8") as f:
                headers = csv.DictReader(f).fieldnames or []
            for h in headers:
                low = h.lower()
                self.assertFalse(any(x in low for x in
                                     ("net_return", "mdd", "pnl", "fee", "exit_price",
                                      "paired_t", "mean_delta", "pop_return")),
                                 (p.name, h))
        # input hashes match frozen expected
        self.assertEqual(self.input_manifest["observed_hashes"]["stage0_digest"],
                         P.STAGE0_DIGEST)
        self.assertEqual(self.input_manifest["observed_hashes"]["minute_overlay_manifest_sha256"],
                         P.OVERLAY_MANIFEST_SHA)
        self.assertEqual(self.input_manifest["observed_hashes"]["qualified_pool_manifest_sha256"],
                         P.POOL_MANIFEST_SHA)
        for cf in self.input_manifest["code_files"]:
            self.assertEqual(cf["sha256"],
                             hashlib.sha256((ROOT / cf["path"]).read_bytes()).hexdigest())

    def test_16_causality_audit_label_starts_after_event_and_cutoff(self):
        rows = {r["field"]: r for r in self.causality}
        self.assertIn("forward_close_return_30m", rows)
        main = rows["forward_close_return_30m"]
        self.assertEqual(main["feature_time_lt_label_time"], "true")
        self.assertEqual(main["used_for_selection"], "false")
        self.assertEqual(main["uses_future_price"], "true")
        self.assertIn("t+1", main["latest_input_time"] + main["notes"])
        self.assertEqual(rows["pre1000_pop"]["latest_input_time"], "D+1 10:00:00")
        self.assertEqual(rows["MFE_to_t/low_mfe_to_t"]["uses_future_price"], "false")
        self.assertEqual(rows["simulation_time_cutoff"]["latest_input_time"],
                         "simulation_time")

    def test_17_two_fresh_processes_real_replay_outputs_and_digest_identical(self):
        out2 = self.tmp_path / "train2"
        proc = _run_train(out2)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        d1 = _tree_bytes(self.out_dir)
        d2 = _tree_bytes(out2)
        self.assertEqual(sorted(d1), sorted(d2))
        self.assertEqual(d1, d2)
        digest1 = d1["deterministic_digest.txt"].decode("utf-8").strip()
        digest2 = d2["deterministic_digest.txt"].decode("utf-8").strip()
        self.assertEqual(digest1, digest2)
        self.assertEqual(len(digest1), 64)
        for rel in ("config.json", "input_manifest.json", "orf_event_labels.csv",
                    "control_members.csv", "matched_event_controls.csv",
                    "label_coverage.csv", "daily_statistics.csv",
                    "block_statistics.csv", "subgroup_statistics.csv",
                    "feature_label_causality_audit.csv", "train_decision.json",
                    "validation_confirmation.json", "summary.json",
                    "decision.md", "experiments.jsonl", "deterministic_digest.txt"):
            self.assertIn(rel, d1)

    def test_18_archived_fixed_site_matches_fresh_process_file_sha256(self):
        fixed_site = ROOT / "t_io" / "validation" / "osc_orf_1_phase_a_20261218_fixed"
        original_site = ROOT / "t_io" / "validation" / "osc_orf_1_phase_a_20261218"
        self.assertTrue(fixed_site.exists(), "required fixed archived TRAIN site missing")
        # 原正式现场保留为审计证据，不被覆盖
        self.assertEqual(
            (original_site / "deterministic_digest.txt").read_text(encoding="utf-8").strip(),
            "85b0115d7f67050d80d118d7b3d75097b2d67c567ef8674b4d732b2ebaac9b4c")
        out2 = self.tmp_path / "fresh_archived_replay"
        proc = _run_train(out2)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        def sha_tree(root):
            return {p.relative_to(root).as_posix():
                    hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted(root.rglob("*")) if p.is_file()}
        archived = sha_tree(fixed_site)
        fresh = sha_tree(out2)
        self.assertEqual(len(archived), 16)
        self.assertEqual(sorted(archived), sorted(fresh))
        self.assertEqual(archived, fresh)
        self.assertEqual(
            (fixed_site / "deterministic_digest.txt").read_text(encoding="utf-8").strip(),
            (out2 / "deterministic_digest.txt").read_text(encoding="utf-8").strip())
        # 除代码哈希/摘要/presentation 外，统计产物与原正式现场逐字节一致
        for rel in ("orf_event_labels.csv", "control_members.csv",
                    "matched_event_controls.csv", "label_coverage.csv",
                    "daily_statistics.csv", "block_statistics.csv",
                    "subgroup_statistics.csv", "feature_label_causality_audit.csv",
                    "config.json", "train_decision.json",
                    "validation_confirmation.json", "experiments.jsonl"):
            self.assertEqual((fixed_site / rel).read_bytes(),
                             (original_site / rel).read_bytes(), rel)


if __name__ == "__main__":
    unittest.main()
