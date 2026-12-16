# -*- coding: utf-8 -*-
"""OSC V5：删失、时间隔离、低容量模型与评价口径守卫。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_heat_survival_v5 as C  # noqa: E402
from scripts.experiment import osc_heat_survival_v5_replay_20261216 as R  # noqa: E402


def rec(rank=1, heat=10.0, limit_up=2, breadth=50.0, turnover=2.0):
    return {"rank": rank, "heat": heat, "heat_source": "热度", "limit_up": limit_up,
            "breadth": breadth, "turnover_multiple": turnover}


def days(start, n):
    return [f"2026-01-{d:02d}" for d in range(start, start + n)]


class TestHeatSurvivalV5(unittest.TestCase):
    def test_summary_gap_is_right_censored_not_dropout(self):
        cal = days(1, 6)
        observed = [cal[0], cal[1], cal[3], cal[4]]
        panel = {cal[0]: {"A": rec(1)}, cal[1]: {"A": rec(2)},
                 cal[3]: {"A": rec(1)}, cal[4]: {"A": rec(9)}}
        episodes = C.build_episodes(cal, observed, panel, 5)
        self.assertEqual(len(episodes), 2)
        self.assertEqual(episodes[0]["end_reason"], "summary_gap")
        self.assertTrue(episodes[0]["right_censored"])
        self.assertTrue(episodes[0]["gap_censored"])
        self.assertEqual(episodes[1]["end_reason"], "dropped_out")
        self.assertFalse(episodes[1]["right_censored"])
        self.assertTrue(all(e["left_censored"] for e in episodes))

    def test_sample_start_left_censored_and_sample_end_right_censored(self):
        cal = days(1, 3)
        panel = {d: {"A": rec(1)} for d in cal}
        ep = C.build_episodes(cal, cal, panel, 5)[0]
        self.assertTrue(ep["left_censored"])
        self.assertTrue(ep["right_censored"])
        self.assertEqual(ep["end_reason"], "sample_end")

    def test_continuous_retention_labels_and_unknown_tail(self):
        cal = days(1, 5)
        panel = {cal[0]: {"A": rec(9)}, cal[1]: {"A": rec(1)}, cal[2]: {"A": rec(2)},
                 cal[3]: {"A": rec(9)}, cal[4]: {"A": rec(1)}}
        episodes = C.build_episodes(cal, cal, panel, 5)
        rows = C.build_board_day_rows(cal, cal, panel, episodes, 5)
        first = next(r for r in rows if r["day"] == cal[1])
        second = next(r for r in rows if r["day"] == cal[2])
        tail = next(r for r in rows if r["day"] == cal[4])
        self.assertEqual((first["h1_retained"], first["h2_retained"], first["h3_retained"]), (1, 0, 0))
        self.assertEqual((second["h1_retained"], second["h2_retained"]), (0, 0))
        self.assertIsNone(tail["h1_retained"])

    def test_gap_inside_future_window_is_unknown_not_failure(self):
        cal = days(1, 5)
        observed = [cal[0], cal[1], cal[2], cal[4]]
        panel = {d: {"A": rec(1)} for d in observed}
        episodes = C.build_episodes(cal, observed, panel, 5)
        rows = C.build_board_day_rows(cal, observed, panel, episodes, 5)
        row = next(r for r in rows if r["day"] == cal[1])
        self.assertEqual(row["h1_retained"], 1)
        self.assertIsNone(row["h2_retained"])
        self.assertIsNone(row["h3_retained"])

    def test_km_excludes_left_censored_and_uses_ge_definition(self):
        episodes = [
            {"duration": 1, "end_reason": "dropped_out", "left_censored": False},
            {"duration": 2, "end_reason": "dropped_out", "left_censored": False},
            {"duration": 4, "end_reason": "sample_end", "left_censored": False},
            {"duration": 10, "end_reason": "dropped_out", "left_censored": True},
        ]
        result = C.kaplan_meier(episodes)
        self.assertEqual(result["km_episodes"], 3)
        self.assertAlmostEqual(result["survival_probability"]["P_T_ge_2"], 2 / 3)
        self.assertAlmostEqual(result["survival_probability"]["P_T_ge_3"], 1 / 3)
        self.assertAlmostEqual(result["survival_probability"]["P_T_ge_4"], 1 / 3)
        self.assertEqual(result["complete_duration_days"]["mean"], 1.5)

    def test_crossing_episode_removed_from_both_sides(self):
        ds = days(1, 10)
        episodes = [
            {"episode_id": "train", "start": ds[0], "end": ds[4], "left_censored": False},
            {"episode_id": "cross", "start": ds[5], "end": ds[7], "left_censored": False},
            {"episode_id": "test", "start": ds[7], "end": ds[8], "left_censored": False},
            {"episode_id": "left", "start": ds[0], "end": ds[1], "left_censored": True},
        ]
        rows = [{"episode_id": e["episode_id"], "board": e["episode_id"], "day": e["start"]}
                for e in episodes]
        split, assignment = C.temporal_assignments(ds, episodes, rows)
        self.assertEqual(split["train_end"], ds[6])
        self.assertEqual(split["test_start"], ds[7])
        self.assertEqual(assignment[("train", "train", ds[0])], "train")
        self.assertEqual(assignment[("cross", "cross", ds[5])], "excluded_crossing_split")
        self.assertEqual(assignment[("test", "test", ds[7])], "test")
        self.assertEqual(assignment[("left", "left", ds[0])], "excluded_left_censored")

    def test_training_label_cannot_cross_training_end(self):
        split = {"train_end": "2026-01-07"}
        rows = [
            {"episode_id": "e", "board": "A", "day": "2026-01-05", "age_cap3": 1.0,
             "rank_delta": 1.0, "heat_delta": 1.0, "limit_up_delta": 1.0,
             "h1_retained": 1, "h1_label_end": "2026-01-07"},
            {"episode_id": "e", "board": "A", "day": "2026-01-06", "age_cap3": 2.0,
             "rank_delta": 1.0, "heat_delta": 1.0, "limit_up_delta": 1.0,
             "h1_retained": 0, "h1_label_end": "2026-01-08"},
        ]
        assignments = {("e", "A", "2026-01-05"): "train", ("e", "A", "2026-01-06"): "train"}
        sample = C.sample_for_horizon(rows, assignments, split, 1)
        self.assertEqual(len(sample["train"]), 1)
        self.assertEqual(sample["train"][0]["day"], "2026-01-05")

    def test_unknown_label_is_not_counted_as_dropout(self):
        split = {"train_end": "2026-01-07"}
        row = {"episode_id": "e", "board": "A", "day": "2026-01-06", "age_cap3": 1.0,
               "rank_delta": 0.0, "heat_delta": 0.0, "limit_up_delta": 0.0,
               "h1_retained": None, "h1_label_end": None}
        assignments = {("e", "A", "2026-01-06"): "train"}
        sample = C.sample_for_horizon([row], assignments, split, 1)
        self.assertEqual(sample["train"], [])

    def test_standardization_uses_training_only(self):
        mean, scale = C.fit_standardizer([[1.0], [3.0]])
        self.assertEqual(mean.tolist(), [2.0])
        self.assertEqual(scale.tolist(), [1.0])
        self.assertNotEqual(float(mean[0]), 34.0)  # 测试值100不得进入均值

    def test_logistic_fit_is_deterministic(self):
        x = np.asarray([[0.0], [0.2], [0.4], [0.8], [1.0], [1.2]])
        y = np.asarray([0, 0, 0, 1, 1, 1])
        one = C.fit_logistic(x, y)
        two = C.fit_logistic(x, y)
        self.assertTrue(one["converged"])
        self.assertTrue(np.array_equal(one["coefficients"], two["coefficients"]))

    def test_auc_handles_ties(self):
        self.assertEqual(C.auc([0, 0, 1, 1], [0.5, 0.5, 0.5, 0.5]), 0.5)
        self.assertAlmostEqual(C.auc([0, 0, 1, 1], [0.1, 0.2, 0.2, 0.9]), 0.875)
        self.assertIsNone(C.auc([0, 0], [0.1, 0.2]))

    def test_clustered_bootstrap_reproducible(self):
        rows = [{"day": f"d{i // 2}", "h1_retained": i % 2} for i in range(12)]
        p = np.repeat(0.5, 12)
        one = C.clustered_bootstrap_difference(rows, p, np.repeat(0.4, 12), 1, n_boot=50)
        two = C.clustered_bootstrap_difference(rows, p, np.repeat(0.4, 12), 1, n_boot=50)
        self.assertEqual(one, two)
        self.assertEqual(one["clusters"], 6)

    def test_extended_insufficient_coverage_is_not_evaluated(self):
        rows, assignments = [], {}
        for split_name, n in (("train", 12), ("test", 6)):
            for i in range(n):
                day = f"2026-{'01' if split_name == 'train' else '03'}-{i + 1:02d}"
                row = {"episode_id": f"{split_name}{i}", "board": str(i), "day": day,
                       "age": i % 3 + 1, "rank": i % 5 + 1,
                       "age_cap3": float(i % 3 + 1), "rank_delta": float(i % 4 - 1),
                       "heat_delta": float(i % 5 - 2), "limit_up_delta": float(i % 2),
                       "breadth_delta": None, "turnover_log": None}
                for h in C.HORIZONS:
                    row[f"h{h}_retained"] = i % 2
                    row[f"h{h}_label_end"] = "2026-01-07" if split_name == "train" else "2026-03-20"
                rows.append(row)
                assignments[(row["episode_id"], row["board"], day)] = split_name
        split = {"train_end": "2026-01-07", "test_start": "2026-03-01"}
        result = R.run_models(rows, assignments, split)
        self.assertFalse(result["coverage"]["H1"]["eligible"])
        self.assertEqual(result["coverage"]["H1"]["status"], "insufficient_coverage_not_evaluated")
        self.assertNotIn("Extended", result["metrics"]["H1"])

    def test_missing_rank_does_not_exclude_otherwise_valid_snapshot(self):
        ds = days(1, 20)
        items = [{"板块": f"B{i}", "排名": i + 1 if i < 15 else None, "平均分": 1.0}
                 for i in range(16)]
        summary = {d.replace("-", ""): items for d in ds}
        calendar = {"rows": [{"date": d} for d in ds]}

        def fake_read(path, *args, **kwargs):
            import json
            return json.dumps(calendar if path.name == "index_sh000001.json" else summary)

        with mock.patch("pathlib.Path.read_text", new=fake_read):
            cal, observed, panel, audit = C.load_panel(Path("summary.json"),
                                                       Path("index_sh000001.json"))
        self.assertEqual(len(observed), 20)
        self.assertEqual(len(cal), 20)
        self.assertEqual(panel[ds[0]]["B15"]["rank"], 9999)
        self.assertEqual(audit["missing_rank_set_outside_head"], 20)
        self.assertNotIn("excluded_insufficient_valid_boards", audit)

    def test_research_only_config(self):
        cfg = C.config()
        self.assertFalse(cfg["production_change_authorized"])
        self.assertFalse(cfg["future_labels_used_as_features"])
        self.assertEqual(cfg["bootstrap_seed"], 20261216)
        self.assertEqual(cfg["bootstrap_n"], 1000)


if __name__ == "__main__":
    unittest.main()
