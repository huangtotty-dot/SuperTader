# -*- coding: utf-8 -*-
"""OSC ORF-1 阶段 0 数据预审与事件覆盖审计测试。"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORE_PATH = ROOT / "core" / "osc_orf_1.py"
SCRIPT_PATH = ROOT / "scripts" / "experiment" / "osc_orf_1_data_audit_20261218.py"
EXPECTED_OVERLAY = "0bbf474c49580383a4341b1dba409121c6b529878939ef2dca72c7fcc172416c"
EXPECTED_POOL = "44f80e363714293b299ec799df9de26e9f2543640f9e81ecfb42699f7b4f4828"
ENTRY = "2026-12-14"
DAYS = ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]
CAL = [ENTRY] + DAYS
BANNED_OUTPUT_KEY_PARTS = ("return", "pnl", "mdd", "paired_t", "mean_delta",
                           "net_delta", "pop_return", "forward_close",
                           "p_value", "fdr")


def _load_core():
    spec = importlib.util.spec_from_file_location("osc_orf_1_test_mod", CORE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _bar(date, clock, o, h, l, c):
    return {"time": f"{date} {clock}:00", "open": o, "high": h, "low": l,
            "close": c, "volume": 1000.0}


def _rows_for_day(date, base=10.2, overrides=None):
    overrides = overrides or {}
    rows = []
    for clock in A_mod.ACTION_CLOCKS:
        if clock in overrides and overrides[clock] is None:
            continue
        if clock in overrides:
            val = overrides[clock]
            if isinstance(val, list):
                rows.extend(val)
            else:
                rows.append(_bar(date, clock, *val))
        else:
            rows.append(_bar(date, clock, base, base, base, base))
    return rows


def _setup_bars(entry_overrides=None, day_overrides=None, remove=None, extra=None):
    """Synthetic unified-overlay bars: entry range OR_LOW=10, OR_HIGH=10.4, entry_ref=10."""
    rows = []
    entry_ov = {c: (10.0, 10.4, 10.0, 10.0) for c in A_mod.OPENING_CLOCKS}
    entry_ov = {**entry_ov, **(entry_overrides or {})}
    rows.extend(_rows_for_day(ENTRY, base=10.2, overrides=entry_ov))
    for day in DAYS:
        ov = (day_overrides or {}).get(day, {})
        rows.extend(_rows_for_day(day, base=10.2, overrides=ov))
    if remove:
        rows = [r for r in rows if not any(r["time"].startswith(f"{d} {c}") for d, c in remove)]
    if extra:
        rows.extend(extra)
    return A_mod.index_bars(rows)


A_mod = _load_core()


def _run_script(out_dir: Path) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(SCRIPT_PATH), "--root", str(ROOT),
           "--out-dir", str(out_dir)]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180)


def _tree_bytes(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _walk_keys(obj, ctx=""):
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.append((ctx + "." + str(k), str(k)))
            out.extend(_walk_keys(v, ctx + "." + str(k)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.extend(_walk_keys(v, ctx + f"[{i}]"))
    return out


class OscOrf1CoreTests(unittest.TestCase):
    def test_01_opening_range_only_entry_day_six_completed_bars(self):
        by = _setup_bars(
            entry_overrides={"09:35": (10.0, 10.6, 9.8, 10.1)},
            extra=[_bar(ENTRY, "09:30", 99, 99, 99, 99),
                   _bar(ENTRY, "10:05", 1, 50, 1, 50),
                   _bar(ENTRY, "14:35", 1, 80, 1, 80)],
        )
        res = A_mod.compute_opening_range(ENTRY, by)
        self.assertEqual(res["range_status"], "complete")
        self.assertEqual(res["OR_HIGH"], 10.6)
        self.assertEqual(res["OR_LOW"], 9.8)
        self.assertEqual(res["entry_ref"], 10.0)
        self.assertEqual(res["bars_found"], 6)
        self.assertEqual(res["bars_valid"], 6)
        self.assertFalse(res["zero_range"])
        # missing / duplicate / invalid / zero_range
        by_missing = _setup_bars(remove=[(ENTRY, "09:55")])
        miss = A_mod.compute_opening_range(ENTRY, by_missing)
        self.assertEqual(miss["range_status"], "insufficient")
        self.assertIn("missing_09:55", miss["status_reasons"])
        self.assertIsNone(miss["OR_LOW"])
        by_dup = _setup_bars(extra=[_bar(ENTRY, "09:40", 10, 10.4, 10, 10)])
        dup = A_mod.compute_opening_range(ENTRY, by_dup)
        self.assertEqual(dup["range_status"], "insufficient")
        self.assertIn("duplicate_09:40:n=2", dup["status_reasons"])
        valid_by = _setup_bars()
        rows_inv = []
        for key, vals in valid_by.items():
            if key == f"{ENTRY} 09:45":
                rows_inv.append(_bar(ENTRY, "09:45", 10.0, 9.9, 10.1, 10.0))
            else:
                rows_inv.extend(vals)
        inv = A_mod.compute_opening_range(ENTRY, A_mod.index_bars(rows_inv))
        self.assertEqual(inv["range_status"], "insufficient")
        self.assertTrue(inv["invalid_clocks"])
        self.assertIn("invalid_09:45:high_below_low", inv["status_reasons"])
        by_flat = _setup_bars(entry_overrides={c: (10, 10, 10, 10)
                                               for c in A_mod.OPENING_CLOCKS})
        flat = A_mod.compute_opening_range(ENTRY, by_flat)
        self.assertEqual(flat["range_status"], "complete")
        self.assertTrue(flat["zero_range"])
        self.assertEqual(flat["OR_HIGH"], flat["OR_LOW"])

    def test_02_post_entry_high_low_never_rewrites_opening_range(self):
        by = _setup_bars(day_overrides={
            DAYS[0]: {"10:05": (9.9, 9.95, 9.7, 9.8),
                      "10:10": (9.85, 100.0, 9.8, 9.9)},
        })
        opening = A_mod.compute_opening_range(ENTRY, by)
        before = dict(opening)
        sim = A_mod.simulate_candidate(ENTRY, "000001", by, CAL, opening_range=opening)
        self.assertEqual(opening, before)
        self.assertEqual(sim["opening_range"]["OR_HIGH"], before["OR_HIGH"])
        self.assertEqual(sim["opening_range"]["OR_LOW"], before["OR_LOW"])
        self.assertEqual(sim["event"]["OR_HIGH"], before["OR_HIGH"])
        self.assertEqual(sim["event"]["OR_LOW"], before["OR_LOW"])

    def test_03_break_bar_itself_is_not_reclaim_failure(self):
        by = _setup_bars(day_overrides={
            DAYS[0]: {"10:05": (9.9, 9.95, 9.7, 9.8),
                      # after break, flat 10.2 recovers; no reclaim-failure event
                      "10:10": (10.1, 10.3, 10.0, 10.2)},
        })
        sim = A_mod.simulate_candidate(ENTRY, "000001", by, CAL)
        self.assertIsNone(sim["event"])
        self.assertEqual(sim["break_count"], 1)
        self.assertEqual(sim["reclaim_success_count"], 1)
        self.assertEqual(sim["status"], "complete_no_event")

    def test_04_touch_with_close_reclaim_fails_only_when_close_below_or_low(self):
        by_wait = _setup_bars(day_overrides={
            DAYS[0]: {"10:05": (9.9, 9.95, 9.7, 9.8),
                      "10:10": (9.8, 9.9, 9.6, 9.7),   # high < OR_LOW wait
                      "10:15": (9.7, 10.01, 9.6, 9.9)},  # touch but close<10 -> event
        })
        sim = A_mod.simulate_candidate(ENTRY, "000001", by_wait, CAL)
        self.assertIsNotNone(sim["event"])
        self.assertEqual(sim["event"]["event_time"], f"{DAYS[0]} 10:15:00")
        self.assertEqual(sim["event"]["break_time"], f"{DAYS[0]} 10:05:00")
        self.assertEqual(sim["event"]["close_at_event"], 9.9)
        self.assertEqual(sim["event"]["high_at_event"], 10.01)
        # high reaches OR_LOW but close>=OR_LOW -> recovery, no event
        by_reclaim = _setup_bars(day_overrides={
            DAYS[0]: {"10:05": (9.9, 9.95, 9.7, 9.8),
                      "10:10": (9.9, 10.05, 9.8, 10.02)},
        })
        sim2 = A_mod.simulate_candidate(ENTRY, "000001", by_reclaim, CAL)
        self.assertIsNone(sim2["event"])
        self.assertEqual(sim2["reclaim_success_count"], 1)
        self.assertEqual(sim2["status"], "complete_no_event")

    def test_05_close_reclaim_resets_and_later_new_break_is_distinguishable(self):
        by = _setup_bars(day_overrides={
            DAYS[0]: {
                "10:05": (9.9, 9.95, 9.7, 9.8),     # break 1
                "10:10": (10.0, 10.05, 9.95, 10.02),  # recover
                "10:15": (9.95, 9.99, 9.7, 9.85),   # break 2
                "10:20": (9.9, 10.02, 9.8, 9.9),    # failure
            },
        })
        sim = A_mod.simulate_candidate(ENTRY, "000001", by, CAL)
        self.assertEqual(sim["break_count"], 2)
        self.assertEqual(sim["reclaim_success_count"], 1)
        self.assertEqual(sim["event"]["break_time"], f"{DAYS[0]} 10:15:00")
        self.assertEqual(sim["event"]["event_time"], f"{DAYS[0]} 10:20:00")

    def test_06_at_most_one_orf_per_candidate(self):
        by = _setup_bars(day_overrides={
            DAYS[0]: {
                "10:05": (9.9, 9.95, 9.7, 9.8),
                "10:10": (9.8, 10.02, 9.7, 9.9),   # first ORF
                "10:15": (9.9, 9.95, 9.6, 9.7),    # break again
                "10:20": (9.7, 10.02, 9.6, 9.8),   # would be second ORF
            },
        })
        sim = A_mod.simulate_candidate(ENTRY, "000001", by, CAL)
        self.assertIsNotNone(sim["event"])
        self.assertEqual(sim["event"]["event_time"], f"{DAYS[0]} 10:10:00")
        # simulate stops after first event: later bars do not rewrite or add event
        self.assertEqual(sim["status"], "complete_event")
        self.assertIsInstance(sim["event"], dict)

    def test_07_d1_before_1005_no_orf_and_after_1435_not_actionable(self):
        self.assertNotIn("10:00", A_mod.D1_STATE_CLOCKS)
        self.assertIn("10:05", A_mod.D1_STATE_CLOCKS)
        self.assertIn("09:35", A_mod.D2_D5_STATE_CLOCKS)
        self.assertEqual(A_mod.ACTION_CLOCKS[-1], "14:35")
        self.assertNotIn("14:40", A_mod.ACTION_CLOCKS)
        by = _setup_bars(day_overrides={
            DAYS[0]: {
                "09:35": (9.9, 9.95, 9.7, 9.8),  # pre-10:00, no state update
                "10:00": (9.9, 10.05, 9.7, 9.8),  # still before state start
                "10:05": (10.0, 10.05, 9.95, 10.02),
                "10:10": (9.95, 9.99, 9.8, 9.9),  # break at 10:10
                "10:15": (9.9, 10.01, 9.8, 9.9),  # ORF at 10:15
            },
        })
        sim = A_mod.simulate_candidate(ENTRY, "000001", by, CAL)
        self.assertEqual(sim["event"]["break_time"], f"{DAYS[0]} 10:10:00")
        self.assertEqual(sim["event"]["event_time"], f"{DAYS[0]} 10:15:00")
        # break at 14:35; 14:40 would reclaim-fail but is not actionable
        by_late = _setup_bars(day_overrides={
            DAYS[0]: {"14:35": (9.9, 9.95, 9.7, 9.8)},
            DAYS[1]: {"09:35": (10.1, 10.3, 10.0, 10.2)},
        }, extra=[_bar(DAYS[0], "14:40", 9.8, 10.05, 9.7, 9.9)])
        sim_late = A_mod.simulate_candidate(ENTRY, "000001", by_late, CAL)
        self.assertIsNone(sim_late["event"])
        self.assertEqual(sim_late["break_count"], 1)

    def test_08_mfe_to_event_includes_d1_pre1000_excludes_prebuy_and_post_event(self):
        by = _setup_bars(
            entry_overrides={"09:35": (10.0, 99.0, 10.0, 10.0)},  # pre-buy high ignored
            day_overrides={
                DAYS[0]: {
                    "09:40": (10.0, 10.5, 10.0, 10.1),  # included high 10.5
                    "10:05": (9.9, 9.95, 9.7, 9.8),      # break
                    "10:10": (9.9, 10.01, 9.7, 9.85),    # event high 10.01, close<10
                    "10:15": (9.8, 50.0, 9.7, 9.8),      # post-event high ignored
                },
            },
        )
        sim = A_mod.simulate_candidate(ENTRY, "000001", by, CAL)
        self.assertAlmostEqual(sim["event"]["mfe_to_event"], 0.05, places=12)
        self.assertFalse(sim["event"]["low_mfe_to_event"])
        pre_high = {c: (10.0, 10.15, 10.0, 10.0) for c in A_mod.OPENING_CLOCKS}
        by_low = _setup_bars(day_overrides={
            DAYS[0]: {**pre_high,
                      "10:05": (9.9, 9.95, 9.7, 9.8),
                      "10:10": (9.9, 10.01, 9.7, 9.85)},
        })
        sim_low = A_mod.simulate_candidate(ENTRY, "000001", by_low, CAL)
        self.assertAlmostEqual(sim_low["event"]["mfe_to_event"], 0.015, places=12)
        self.assertTrue(sim_low["event"]["low_mfe_to_event"])
        pre_high_hi = {c: (10.0, 10.3, 10.0, 10.0) for c in A_mod.OPENING_CLOCKS}
        by_hi = _setup_bars(day_overrides={
            DAYS[0]: {**pre_high_hi,
                      "10:05": (9.9, 9.95, 9.7, 9.8),
                      "10:10": (9.9, 10.01, 9.7, 9.85)},
        })
        sim_hi = A_mod.simulate_candidate(ENTRY, "000001", by_hi, CAL)
        self.assertAlmostEqual(sim_hi["event"]["mfe_to_event"], 0.03, places=12)
        self.assertFalse(sim_hi["event"]["low_mfe_to_event"])

    def test_09_missing_duplicate_invalid_open_censored_no_zero_fill(self):
        # missing opening range bar
        by_om = A_mod.index_bars([])
        sim_om = A_mod.simulate_candidate(ENTRY, "000001", by_om, CAL)
        self.assertEqual(sim_om["status"], "insufficient_opening_range")
        self.assertIsNone(sim_om["event"])
        self.assertIsNone(sim_om["opening_range"]["OR_LOW"])
        # missing state bar after break -> insufficient_after_gap, no event
        by_gap = _setup_bars(
            day_overrides={DAYS[0]: {"10:05": (9.9, 9.95, 9.7, 9.8)}},
            remove=[(DAYS[0], "10:10")],
        )
        sim_gap = A_mod.simulate_candidate(ENTRY, "000001", by_gap, CAL)
        self.assertEqual(sim_gap["status"], "insufficient_after_gap")
        self.assertIsNone(sim_gap["event"])
        self.assertIn("missing_bar", " ".join(r["sample_type"] for r in sim_gap["invalid_rows"]))
        # duplicate state bar
        ov_dup = _setup_bars(day_overrides={DAYS[0]: {"10:05": (9.9, 9.95, 9.7, 9.8)}})
        ts_key = f"{DAYS[0]} 10:10"
        ov_dup[ts_key].append(dict(ov_dup[ts_key][0]))
        sim_dup = A_mod.simulate_candidate(ENTRY, "000001", ov_dup, CAL)
        self.assertEqual(sim_dup["status"], "insufficient_after_gap")
        self.assertIn("duplicate_bar", " ".join(r["sample_type"] for r in sim_dup["invalid_rows"]))
        # invalid OHLC bar
        by_inv = _setup_bars(
            day_overrides={DAYS[0]: {"10:05": (9.9, 9.95, 9.7, 9.8)}},
            extra=[],
        )
        # replace 10:10 valid bar with high<low row
        rows = []
        for key, vals in by_inv.items():
            if key == f"{DAYS[0]} 10:10":
                rows.append(_bar(DAYS[0], "10:10", 9.9, 9.5, 10.0, 9.8))
            else:
                rows.extend(vals)
        sim_inv = A_mod.simulate_candidate(ENTRY, "000001", A_mod.index_bars(rows), CAL)
        self.assertEqual(sim_inv["status"], "insufficient_after_gap")
        self.assertIn("invalid_bar", " ".join(r["sample_type"] for r in sim_inv["invalid_rows"]))
        # open censored horizon: only 2 forward days formed -> open_censored, not no-event/zero
        by_oc = _setup_bars()
        sim_oc = A_mod.simulate_candidate(ENTRY, "000001", by_oc, [ENTRY, DAYS[0], DAYS[1]])
        self.assertEqual(sim_oc["status"], "open_censored")
        self.assertTrue(sim_oc["open_censored_tail"])
        self.assertIsNone(sim_oc["event"])
        # next bar missing is coverage false, not a return field
        by_nb = _setup_bars(
            day_overrides={DAYS[0]: {"10:05": (9.9, 9.95, 9.7, 9.8),
                                     "10:10": (9.85, 10.02, 9.7, 9.9)}},
            remove=[(DAYS[0], "10:15")],
        )
        sim_nb = A_mod.simulate_candidate(ENTRY, "000001", by_nb, CAL)
        self.assertEqual(sim_nb["status"], "complete_event")
        self.assertFalse(sim_nb["event"]["next_bar_exists"])
        self.assertNotIn("open", sim_nb["event"])
        self.assertTrue(any(r["sample_type"] == "next_bar_missing"
                            for r in sim_nb["invalid_rows"]))

    def test_10_status_gate_logic_never_auto_authorizes_phase_a(self):
        self.assertEqual(A_mod.decide_audit_status(True, True),
                         "READY_FOR_KIMI_PHASE_A_REVIEW")
        self.assertEqual(A_mod.decide_audit_status(True, False),
                         "INSUFFICIENT_EVENT_COVERAGE")
        self.assertEqual(A_mod.decide_audit_status(False, True), "BLOCKED_DATA")
        empty = A_mod.evaluate_coverage_gates([], ["2026-10-19"])
        self.assertFalse(empty["all_pass"])
        self.assertEqual(empty["actuals"]["all_events"], 0)
        self.assertEqual(empty["gates"]["all_events"]["pass"], False)


class OscOrf1AuditOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp_path = Path(cls._tmp.name)
        cls.out_dir = cls.tmp_path / "run1"
        proc = _run_script(cls.out_dir)
        if proc.returncode != 0:
            raise AssertionError("ORF audit script failed: " + proc.stderr + proc.stdout)
        cls.summary = json.loads((cls.out_dir / "summary.json").read_text(encoding="utf-8"))
        cls.coverage = json.loads((cls.out_dir / "coverage_summary.json").read_text(encoding="utf-8"))
        cls.proposed = json.loads(
            (cls.out_dir / "proposed_phase_a_freeze.json").read_text(encoding="utf-8"))
        cls.config = json.loads((cls.out_dir / "config.json").read_text(encoding="utf-8"))
        cls.input_manifest = json.loads(
            (cls.out_dir / "input_manifest.json").read_text(encoding="utf-8"))
        with (cls.out_dir / "orf_events.csv").open(encoding="utf-8") as f:
            cls.events = list(csv.DictReader(f))
        with (cls.out_dir / "opening_range_coverage.csv").open(encoding="utf-8") as f:
            cls.opening = list(csv.DictReader(f))
        with (cls.out_dir / "event_coverage_by_date.csv").open(encoding="utf-8") as f:
            cls.by_date = list(csv.DictReader(f))
        with (cls.out_dir / "invalid_samples.csv").open(encoding="utf-8") as f:
            cls.invalid = list(csv.DictReader(f))
        with (cls.out_dir / "novelty_audit.csv").open(encoding="utf-8") as f:
            cls.novelty = list(csv.DictReader(f))
        with (cls.out_dir / "feature_causality_audit.csv").open(encoding="utf-8") as f:
            cls.causality = list(csv.DictReader(f))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_11_train_validation_dates_disjoint_and_counts(self):
        self.assertEqual(self.summary["sample"]["strict_pit_dates_n"], 23)
        self.assertEqual(self.summary["sample"]["block_date_counts"],
                         {"E1": 13, "E2": 4, "E3": 6})
        blocks = self.config["blocks"]
        seen = []
        for b in blocks:
            self.assertEqual(len(b["dates"]), b["strict_days"])
            seen.extend(b["dates"])
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(sorted(seen), self.summary["sample"]["strict_pit_dates"])
        e1 = set(next(b["dates"] for b in blocks if b["name"] == "E1"))
        e2 = set(next(b["dates"] for b in blocks if b["name"] == "E2"))
        e3 = set(next(b["dates"] for b in blocks if b["name"] == "E3"))
        self.assertFalse(e1 & e2 or e1 & e3 or e2 & e3)
        self.assertEqual(len(e2) + len(e3), 10)
        self.assertEqual({r["entry_date"] for r in self.by_date}, set(seen))
        for r in self.by_date:
            expected_block = "E1" if r["entry_date"] in e1 else ("E2" if r["entry_date"] in e2 else "E3")
            self.assertEqual(r["block"], expected_block)

    def test_12_no_return_inputs_and_no_return_fields_in_products(self):
        forbidden_input_names = ("outcome_panel", "delayed_entry_pairs", "trades.csv",
                                 "paired_cohort", "cohort_daily_equity", "metrics.json",
                                 "returns.csv", "v3", "p1_pairs")
        paths = [x["path"].lower() for x in self.input_manifest["inputs"]]
        for path in paths:
            self.assertFalse(any(name in path for name in forbidden_input_names), path)
        self.assertEqual(self.input_manifest["prohibited_inputs_used"], [])
        csv_files = ["opening_range_coverage.csv", "orf_events.csv",
                     "event_coverage_by_date.csv", "invalid_samples.csv",
                     "novelty_audit.csv", "feature_causality_audit.csv"]
        for name in csv_files:
            with (self.out_dir / name).open(encoding="utf-8") as f:
                headers = csv.DictReader(f).fieldnames or []
            for h in headers:
                low = h.lower()
                self.assertFalse(any(part in low for part in BANNED_OUTPUT_KEY_PARTS), (name, h))
        for name in ("summary.json", "coverage_summary.json", "proposed_phase_a_freeze.json",
                     "config.json", "input_manifest.json"):
            obj = json.loads((self.out_dir / name).read_text(encoding="utf-8"))
            for _ctx, key in _walk_keys(obj):
                if key in ("performance_executed", "performance"):
                    continue
                low = key.lower()
                self.assertFalse(any(part in low for part in BANNED_OUTPUT_KEY_PARTS),
                                 (name, key))
                self.assertFalse(low == "t_stat" or low.startswith("t_stat_"),
                                 (name, key))
                self.assertFalse(low == "ic" or low.startswith("ic_") or "_ic_" in low,
                                 (name, key))
        self.assertFalse(self.summary["performance_executed"])
        self.assertIsNone(self.summary["performance"])
        self.assertFalse(self.summary["phase_a_authorized"])
        self.assertFalse(self.summary["phase_b_authorized"])

    def test_13_two_fresh_process_outputs_and_digest_identical(self):
        out2 = self.tmp_path / "run2"
        proc = _run_script(out2)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        d1 = _tree_bytes(self.out_dir)
        d2 = _tree_bytes(out2)
        self.assertEqual(sorted(d1), sorted(d2))
        self.assertEqual(d1, d2)
        digest1 = d1["deterministic_digest.txt"].decode("utf-8").strip()
        digest2 = d2["deterministic_digest.txt"].decode("utf-8").strip()
        self.assertEqual(digest1, digest2)
        self.assertEqual(len(digest1), 64)
        self.assertEqual(self.coverage["data_integrity"]["overlay_manifest_sha256_actual"],
                         EXPECTED_OVERLAY)
        self.assertEqual(self.coverage["data_integrity"]["qualified_pool_manifest_sha256_actual"],
                         EXPECTED_POOL)
        for cf in self.input_manifest["code_files"]:
            self.assertEqual(
                cf["sha256"],
                hashlib.sha256((ROOT / cf["path"]).read_bytes()).hexdigest())
        self.assertTrue(self.coverage["data_integrity"]["candidate_set_archived_crosscheck"]["pass"])
        self.assertEqual(self.coverage["data_integrity"]["candidate_set_archived_crosscheck"]["matches"], 23)

    def test_14_required_artifacts_and_all_section9_gates(self):
        required = {"config.json", "input_manifest.json", "opening_range_coverage.csv",
                    "orf_events.csv", "event_coverage_by_date.csv", "invalid_samples.csv",
                    "novelty_audit.csv", "feature_causality_audit.csv",
                    "coverage_summary.json", "proposed_phase_a_freeze.json",
                    "summary.json", "decision.md", "deterministic_digest.txt"}
        self.assertEqual(set(p.name for p in self.out_dir.iterdir()), required)
        self.assertEqual(len(self.opening), 513)
        self.assertTrue(all(r["range_status"] == "complete" for r in self.opening))
        self.assertGreaterEqual(self.coverage["data_integrity"]["opening_range_computable_rate"], 0.95)
        self.assertEqual(self.summary["audit_status"], "READY_FOR_KIMI_PHASE_A_REVIEW")
        self.assertTrue(self.coverage["data_integrity"]["all_pass"])
        self.assertTrue(self.coverage["event_coverage"]["all_pass"])
        self.assertTrue(self.coverage["all_section9_gates_pass"])
        self.assertEqual(self.summary["events"]["total"], 174)
        self.assertEqual(self.summary["events"]["low_mfe_events_n"], 126)
        self.assertEqual(len(self.events), 174)
        self.assertEqual(len({(r["entry_date"], r["code"]) for r in self.events}), len(self.events))
        for r in self.events:
            self.assertEqual(r["event_name"], "ORF_RECLAIM_FAILURE")
            self.assertEqual(r["source_manifest_sha256"], EXPECTED_OVERLAY)
            self.assertLessEqual(r["event_clock"], "14:35")
            if r["day_offset"] == "1":
                self.assertGreaterEqual(r["event_clock"], "10:05")
            self.assertIn(r["next_bar_exists"], ("true", "false"))
            self.assertIn(r["low_mfe_to_event"], ("true", "false"))
        self.assertEqual(self.summary["candidate_path_status_counts"],
                         {"complete_event": 174, "complete_no_event": 277,
                          "insufficient_after_gap": 1, "open_censored": 61})
        self.assertEqual(self.summary["invalid_sample_counts"],
                         {"missing_bar": 1, "open_censored": 61})
        self.assertEqual(sum(int(r["candidates_n"]) for r in self.by_date), 513)
        self.assertEqual(sum(int(r["orf_events_n"]) for r in self.by_date), 174)
        self.assertEqual(sum(int(r["low_mfe_events_n"]) for r in self.by_date), 126)
        self.assertEqual(sum(int(r["open_censored_n"]) for r in self.by_date), 61)
        self.assertFalse(self.proposed["authorization"]["phase_a_authorized"])
        self.assertFalse(self.proposed["authorization"]["phase_b_authorized"])
        self.assertEqual(len(self.novelty), 10)
        self.assertTrue(all(r["novelty_pass"] == "true" for r in self.novelty))
        comps = {r["comparator"] for r in self.novelty}
        for required_comp in ("range_position_30m", "ATTACK F1~F6/AS1",
                              "REPAIR R1~R5/RA1", "BE1", "V0", "V1/V2", "V3", "V4",
                              "V5", "V6"):
            self.assertIn(required_comp, comps)
        self.assertGreaterEqual(len(self.causality), 8)
        for row in self.causality:
            self.assertIn(row["feature_time_lt_event_time"], ("true", "false"))
            self.assertIn(row["uses_future_price"], ("false",))
        text = (self.out_dir / "decision.md").read_text(encoding="utf-8")
        for banned in ("DISCOVERY_PASS", "HISTORICAL_PASS_TO_PAPER"):
            self.assertNotIn(banned, text)
            self.assertNotIn(banned, (self.out_dir / "summary.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
