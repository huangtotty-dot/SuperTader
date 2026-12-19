# -*- coding: utf-8 -*-
import unittest

from scripts.experiment import osc_loss_opportunity_map_20261217 as M


class LossOpportunityMapTest(unittest.TestCase):
    def test_bucket_boundaries_and_missing(self):
        self.assertEqual(M.mfe_bucket(None), "missing")
        self.assertEqual(M.mfe_bucket(-0.01), "<0%")
        self.assertEqual(M.mfe_bucket(0), "0-2%")
        self.assertEqual(M.mfe_bucket(2), "2-5%")
        self.assertEqual(M.mfe_bucket(5), ">=5%")
        self.assertEqual(M.gap_bucket(None), "missing")
        self.assertEqual(M.gap_bucket(0.02), "2-5%")
        self.assertEqual(M.gap_bucket(0.05), "5-8%")
        self.assertEqual(M.gap_bucket(0.08), ">=8%")

    def test_frozen_main_sample_and_opportunity_split(self):
        common = M.read_csv(M.V3_DIR / "common_p1.csv")
        v0 = M.read_csv(M.V0_DIR / "pairs.csv")
        p1 = M.read_csv(M.P1_DIR / "p1_pairs.csv")
        calendar_raw = M.read_json(M.CALENDAR)
        calendar = [str(r["date"])[:10] for r in calendar_raw["rows"]
                    if str(r["date"])[:10] <= M.AS_OF]
        rows = M.build_rows(common, {M.key(r): r for r in v0}, {M.key(r): r for r in p1},
                            M.frozen_gap_map(M.read_json(M.FROZEN_BOOK)), calendar)
        self.assertEqual(len(rows), 42)
        self.assertTrue(all(r["freshness"] == "fresh" for r in rows))
        self.assertTrue(all(r["gap"] is not None for r in rows))
        groups = M.groups_for(rows)["opportunity_decomposition"]
        self.assertEqual(groups["nonpop_mfe_lt_2"]["n"], 15)
        self.assertEqual(groups["nonpop_mfe_lt_2"]["p1_changed_n"], 0)
        self.assertEqual(groups["nonpop_mfe_ge_2"]["n"], 8)
        self.assertEqual(groups["pop_all"]["n"], 19)

    def test_missing_oracle_is_not_zero(self):
        common = M.read_csv(M.V3_DIR / "common_p1.csv")[:1]
        source = common[0]
        v0 = {k: v for k, v in M.read_csv(M.V0_DIR / "pairs.csv")[0].items()}
        v0.update(code=source["code"], entry_date=source["entry_date"], a_net=source["a_net"],
                  oracle_return="", oracle_high="", oracle_time="", a_giveback_to_oracle_pp="")
        p1 = M.read_csv(M.P1_DIR / "p1_pairs.csv")
        p1 = next(r for r in p1 if M.key(r) == M.key(source))
        rows = M.build_rows(common, {M.key(source): v0}, {M.key(source): p1}, {}, ["2026-12-03"])
        self.assertIsNone(rows[0]["mfe_pct"])
        self.assertIsNone(rows[0]["actual_giveback_pp"])
        self.assertIsNone(rows[0]["p1_giveback_pp"])
        self.assertEqual(rows[0]["mfe_bucket"], "missing")
        self.assertIsNone(rows[0]["gap"])
        metrics = M.group_metrics(rows)
        self.assertEqual(metrics["oracle_label_n"], 0)
        self.assertEqual(metrics["oracle_missing_n"], 1)
        self.assertIsNone(metrics["mfe_mean_pct"])


if __name__ == "__main__":
    unittest.main()
