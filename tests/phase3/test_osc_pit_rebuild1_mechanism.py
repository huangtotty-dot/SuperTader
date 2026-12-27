# -*- coding: utf-8 -*-
"""OSC-PIT-REBUILD-1 机制臂测试（P1：B0~B4、预注册先于结果、固定切片）。"""
from __future__ import annotations

import copy
import csv
import json
import statistics
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_pit_rebuild1 as R  # noqa: E402

CFG_SYN = {"start_date": "2026-07-20", "end_date": "2026-07-31", "bootstrap_iters": 200}


def _read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def run_syn(bundle=None, out_dir=None, cfg=None):
    b = bundle if bundle is not None else R.synthetic_bundle()
    c = {**R.DEFAULT_CONFIG, **CFG_SYN, **(cfg or {})}
    return R.run_rebuild(b, c, out_dir=out_dir, run_id=Path(out_dir).name)


def _add_failed_control(bundle, new_code, ref_code, day1_close_factor=None,
                        day1_1000_factor=None):
    """新增同板块/同 dev20/同 gap 但 10:00 low<prev_close(gap_not_held) 的候选。"""
    b = copy.deepcopy(bundle)
    cal = b["calendar"]
    d0 = "2026-07-20"
    i0 = cal.index(d0)
    b["daily"][new_code] = [tuple(r) for r in b["daily"][ref_code]]
    # 修改 D+1 后的日线/分钟以控制控制组退出
    entry = next(x for x in b["mins30"][ref_code][d0] if x[0] == "10:00")[4]
    if day1_close_factor is not None:
        for k in range(1, 6):
            day = cal[i0 + k]
            c = entry * day1_close_factor
            b["daily"][new_code] = [r for r in b["daily"][new_code] if r[0] != day]
            b["daily"][new_code].append((day, c, c * 1.001, c * 0.999, c, 100000.0))
    b["mins30"][new_code] = {}
    for day, bars in b["mins30"][ref_code].items():
        bb = [tuple(x) for x in bars]
        if day == d0:
            pc = next(r[4] for r in b["daily"][new_code] if r[0] == cal[i0 - 1])
            hl = next(x for x in bb if x[0] == "10:00")
            close = hl[4]
            high = hl[2]
            low = pc * 0.99  # 10:00 low < prev_close → gap_not_held
            op = pc * 1.002
            bb = [(x[0], x[1], x[2], x[3], x[4], x[5]) for x in bb if x[0] not in ("09:30", "10:00")]
            bb = [("09:30", op, op, low, op, 1000.0),
                  ("10:00", op, high, low, close, 50000.0)] + bb
        elif day1_close_factor is not None and day == cal[i0 + 1]:
            bb = [("09:30", entry * 0.99, entry * 0.99, entry * 0.99, entry * 0.99, 100.0),
                  ("10:00", entry * 0.99, entry * 0.99, entry * 0.95, entry * 0.96, 40000.0),
                  ("10:30", entry * 0.96, entry * 0.96, entry * 0.96, entry * 0.96, 1000.0),
                  ("11:00", entry * 0.96, entry * 0.96, entry * 0.96, entry * 0.96, 1000.0),
                  ("11:30", entry * 0.96, entry * 0.96, entry * 0.96, entry * 0.96, 1000.0),
                  ("13:30", entry * 0.96, entry * 0.96, entry * 0.96, entry * 0.96, 1000.0),
                  ("14:00", entry * 0.96, entry * 0.96, entry * 0.96, entry * 0.96, 1000.0),
                  ("14:30", entry * 0.96, entry * 0.96, entry * 0.96, entry * 0.96, 1000.0),
                  ("15:00", entry * day1_close_factor, entry * day1_close_factor,
                   entry * day1_close_factor, entry * day1_close_factor, 1000.0)]
        b["mins30"][new_code][day] = bb
    b["boards"][new_code] = b["boards"][ref_code]
    b["meta"][new_code] = {"name": "对照" + new_code[-1]}
    b["sent_ma"] = dict(b["sent_ma"])
    return b


def _with_snapshot_pick(bundle):
    d0 = "2026-07-20"
    b = copy.deepcopy(bundle)
    b["snapshots"] = {d0: {
        "600001": {"prev_close": 9.68, "ma20": 11.724, "board": "测试板",
                   "low": 9.69, "close": 10.0, "vwap": 9.9, "open_gap": 0.01,
                   "gap": 0.033, "name": "合成1", "status": "picked", "reason": "ok"},
        "600002": {"prev_close": 10.60, "ma20": 10.93, "board": "测试板",
                   "low": 10.61, "close": 10.93, "vwap": 10.8, "open_gap": 0.01,
                   "gap": 0.031, "name": "合成2", "status": "picked", "reason": "ok"},
        "600003": {"prev_close": 10.20, "ma20": 10.91, "board": "测试板",
                   "low": 10.21, "close": 10.45, "vwap": 10.3, "open_gap": 0.01,
                   "gap": 0.0245, "name": "合成3", "status": "picked", "reason": "ok"},
        "600004": {"prev_close": 10.35, "ma20": 10.9175, "board": "测试板",
                   "low": 10.36, "close": 10.66, "vwap": 10.5, "open_gap": 0.01,
                   "gap": 0.030, "name": "合成4", "status": "picked", "reason": "ok"},
    }}
    b["snapshot_meta"] = {d0: {
        "picks": ["600001", "600002", "600003", "600004"],
        "picks_full": [
            {"code": "600001", "gap": 0.033, "rank": 1, "name": "合成1", "board": "测试板"},
            {"code": "600002", "gap": 0.031, "rank": 2, "name": "合成2", "board": "测试板"},
            {"code": "600003", "gap": 0.0245, "rank": 3, "name": "合成3", "board": "测试板"},
            {"code": "600004", "gap": 0.030, "rank": 4, "name": "合成4", "board": "测试板"},
        ],
        "generated_at": "2026-07-20 10:00:01",
        "source_file": "E:/superTrader/t_io/state/weak_strong_book/decision_2026-07-20.json",
        "source_sha256": "abc123",
    }}
    return b


class TestMechanismArms(unittest.TestCase):
    def test_b0_baseline_and_b1_fixed_exit(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            arms = res["arms"]
            b0 = arms["arm_rows"]["B0_baseline"]
            b1 = arms["arm_rows"]["B1_fixed_d1_1000"]
            self.assertEqual(b0["n_selected"], 4)
            self.assertEqual(b0["n_resolved"], 2)
            self.assertEqual(b1["n_selected"], 4)
            # B1 固定 D+1 10:00 退出：600002 不应再走 sl5_deep 收盘
            b1_rows = arms["b1_rows"]
            t2 = next(x for x in b1_rows if x["code"] == "600002")
            self.assertEqual(t2["status"], R.RESOLVED)
            self.assertEqual(t2["exit_reason"], "fixed_d1_1000")
            self.assertEqual(t2["exit_date"], "2026-07-21")
            self.assertAlmostEqual(t2["exit_price"], 10.93 * 0.98, places=6)
            t1 = next(x for x in b1_rows if x["code"] == "600001")
            self.assertEqual(t1["exit_reason"], "fixed_d1_1000")
            # 两者使用同一冻结 picks
            for row in b1_rows:
                self.assertEqual(row["freeze_digest"],
                                 res["selection"]["picks_by_date"]["2026-07-20"]["digest"])

    def test_b2_matched_control(self):
        b = R.synthetic_bundle()
        # 600006 匹配 600002（同历史、同缺口、gap_not_held 失败），D+1 收盘 −5%
        b = _add_failed_control(b, "600006", "600002", day1_close_factor=0.95)
        # 600005 匹配 600003（但不闭合）
        b = _add_failed_control(b, "600005", "600003")
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            picks = [p["code"] for p in res["selection"]["picks_by_date"]["2026-07-20"]["picks"]]
            self.assertEqual(len(picks), 4)
            self.assertNotIn("600005", picks)
            self.assertNotIn("600006", picks)
            b2 = res["arms"]["arm_rows"]["B2_matched_control"]
            self.assertEqual(b2["matched_pairs"], 2)
            self.assertEqual(b2["match_failed"], 2)
            self.assertEqual(b2["paired_n_resolved_both"], 1)
            self.assertIsNotNone(b2["paired_diff_mean_pct"])
            # 控制组原因均为 gap_not_held
            self.assertEqual(b2["control_reason_counts"].get("gap_not_held(low<prev_close)"), 2)
            self.assertTrue(any(m["code"] == "600001" for m in b2["match_failed_details"]))
            self.assertIsNotNone(b2["paired_diff_ci95_low"])
            self.assertIsNotNone(b2["paired_diff_ci95_high"])

    def test_b3_pullback_limit_fill_and_no_fill(self):
        b = R.synthetic_bundle()
        # 600001 D 日 10:30 棒 low 触及限价 9.95（entry 10.0 × (1-0.5%) = 9.95）
        bars = b["mins30"]["600001"]["2026-07-20"]
        b["mins30"]["600001"]["2026-07-20"] = [
            x if x[0] != "10:30" else ("10:30", x[1], x[2], 9.90, x[4], x[5]) for x in bars]
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            b3 = res["arms"]["arm_rows"]["B3_pullback_limit"]
            rows = res["arms"]["b3_rows"]
            r1 = next(x for x in rows if x["code"] == "600001")
            self.assertTrue(r1["b3_filled"])
            self.assertAlmostEqual(r1["entry"], 9.95, places=6)
            self.assertAlmostEqual(r1["b3_limit_price"], 9.95, places=6)
            self.assertEqual(r1["status"], R.RESOLVED)
            # 退出发生在 D+1（T+1），不是 D 日
            self.assertEqual(r1["exit_date"], "2026-07-21")
            self.assertEqual(b3["n_filled"], 1)
            self.assertEqual(b3["n_no_fill_limit_not_touched"], 3)
            # 未触限价的已闭合 B0 交易记录机会成本
            r2 = next(x for x in rows if x["code"] == "600002")
            self.assertEqual(r2["status"], R.NO_FILL)
            self.assertEqual(r2["exit_reason"], "no_fill_limit_not_touched")
            self.assertIsNone(r2["ret_net_pct"])
            self.assertIsNotNone(r2.get("opportunity_cost_ret_pct"))
            self.assertEqual(b3["opportunity_cost_n"], 1)
            self.assertIsNotNone(b3["opportunity_cost_mean_ret_pct"])
            # 未成交不得计为已成交/零收益
            self.assertIsNone(r2["exit_price"])

    def test_b3_pre1000_low_does_not_fill(self):
        b = R.synthetic_bundle()
        # 只有 10:00 棒（含 09:30–10:00 窗口）low 低于限价；10:00 后 30min 棒 high=low=close=entry
        bars = b["mins30"]["600001"]["2026-07-20"]
        b["mins30"]["600001"]["2026-07-20"] = [
            x if x[0] != "10:00" else ("10:00", x[1], x[2], 9.90, x[4], x[5]) for x in bars]
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            r1 = next(x for x in res["arms"]["b3_rows"] if x["code"] == "600001")
            self.assertFalse(r1["b3_filled"])
            self.assertEqual(r1["status"], R.NO_FILL)

    def test_b4_decomposition_additive_net_reconciles(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            rows = res["arms"]["b4_returns_by_period_rows"]
            self.assertEqual(len(rows), 2)  # 2 resolved; censored/missing excluded
            self.assertTrue(all(r["additive_net_reconciled"] for r in rows))
            self.assertTrue(all(r["reconciled"] for r in rows))
            self.assertTrue(all(r["multiplicative_gross_reconciled"] for r in rows))
            r1 = next(r for r in rows if r["code"] == "600001")
            self.assertEqual(r1["exit_reason"], "pop_sell")
            self.assertAlmostEqual(r1["contrib_residual_pct"], 0.0, places=9)
            self.assertAlmostEqual(r1["r_residual_multi_day_pct"], 0.0, places=9)
            self.assertAlmostEqual(r1["d0_close"], 10.0, places=6)
            r2 = next(r for r in rows if r["code"] == "600002")
            self.assertEqual(r2["exit_reason"], "sl5_deep")
            self.assertNotEqual(r2["contrib_residual_pct"], 0.0)
            self.assertLess(r2["net_ret_pct"], 0.0)
            for r in rows:
                # 加和净收益口径（统一 E 分母）
                s = (r["contrib_d0_after10_pct"] + r["contrib_overnight_pct"]
                     + r["contrib_d1_morning_pct"] + r["contrib_residual_pct"]
                     + r["fee_drag_pct"])
                self.assertAlmostEqual(s, r["net_ret_pct"], places=7)
                self.assertAlmostEqual(r["net_ret_pct"] - r["gross_ret_pct"],
                                       r["fee_drag_pct"], places=9)
                self.assertAlmostEqual(
                    r["compounded_components_gross_pct"], r["gross_ret_pct"], places=8)
                self.assertLessEqual(abs(r["additive_net_residual_pct"]), 1e-7)
            # 正收益/负收益/费用拖累均覆盖（600001 正、600002 负）
            rets = [r["net_ret_pct"] for r in rows]
            self.assertTrue(any(x > 0 for x in rets) and any(x < 0 for x in rets))
            self.assertTrue(all(r["fee_drag_pct"] < 0 for r in rows))
            b4 = res["arms"]["arm_rows"]["B4_period_decomp"]
            self.assertEqual(b4["n_decomposed"], 2)
            self.assertTrue(b4["all_additive_net_reconciled"])
            self.assertIsNotNone(b4["mean_components_pct"]["contrib_overnight_pct"])
            self.assertLessEqual(b4["max_abs_additive_net_residual_pct"], 1e-7)
            # 均值可由明细重算
            for k in ("contrib_d0_after10_pct", "contrib_overnight_pct",
                      "contrib_d1_morning_pct", "contrib_residual_pct", "fee_drag_pct"):
                self.assertAlmostEqual(b4["mean_components_pct"][k],
                                       statistics.mean(r[k] for r in rows), places=9)

    def test_b4_tampered_component_fails_reconciliation(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            row = res["arms"]["b4_returns_by_period_rows"][0]
            ok = R.additive_net_residual_pct(
                row["contrib_d0_after10_pct"], row["contrib_overnight_pct"],
                row["contrib_d1_morning_pct"], row["contrib_residual_pct"],
                row["fee_drag_pct"], row["net_ret_pct"])
            self.assertLessEqual(abs(ok), 1e-7)
            # 故意破坏任一分段 → 残差超过容差，对账必须失败（防恒真断言）
            bad = R.additive_net_residual_pct(
                row["contrib_d0_after10_pct"] + 0.01, row["contrib_overnight_pct"],
                row["contrib_d1_morning_pct"], row["contrib_residual_pct"],
                row["fee_drag_pct"], row["net_ret_pct"])
            self.assertGreater(abs(bad), 1e-7)

    def test_b1_paired_inference_common_sample(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            paired = res["arms"]["paired_b1_b0"]
            b0 = [t for t in res["trades"]]
            b1 = res["arms"]["b1_rows"]
            self.assertEqual(paired["selected_n_b0"], 4)
            self.assertEqual(paired["selected_n_b1"], 4)
            # 默认夹具：B0 600003 open_censored，而 B1 固定 D+1 10:00 闭合 → b1_only=1
            self.assertEqual(paired["common_resolved"], 2)
            self.assertEqual(paired["b1_only_resolved"], 1)
            self.assertEqual(paired["b0_only_resolved"], 0)
            self.assertEqual(paired["both_non_resolved"], 1)
            self.assertEqual(sum(sum(v.values()) for v in paired["transition_matrix"].values()), 4)
            pp = paired["paired_primary"]
            self.assertEqual(pp["ci_method"], "date_cluster_bootstrap_pooled_paired_diffs")
            self.assertEqual(pp["n"], 2)
            # 配对差可由明细重算
            m0 = {(t["date"], t["code"]): t for t in b0}
            diffs = [t["ret_net_pct"] - m0[(t["date"], t["code"])]["ret_net_pct"]
                     for t in b1
                     if t["status"] == R.RESOLVED and t.get("ret_net_pct") is not None
                     and m0[(t["date"], t["code"])]["status"] == R.RESOLVED
                     and m0[(t["date"], t["code"])].get("ret_net_pct") is not None]
            self.assertAlmostEqual(pp["mean_pct"], statistics.mean(diffs), places=9)
            self.assertAlmostEqual(pp["median_pct"], statistics.median(diffs), places=9)
            # 非共同样本保留清单、不补 0
            nc_codes = {x["code"] for x in paired["non_common_list"]}
            self.assertIn("600003", nc_codes)
            self.assertIn("600004", nc_codes)
            for x in paired["non_common_list"]:
                self.assertNotIn("paired_diff_pct", x)
            # 日等权配对敏感性独立给出
            ds = paired["paired_daily_equal_sensitivity"]
            self.assertEqual(ds["ci_method"], "date_cluster_bootstrap_daily_means")
            self.assertIsNotNone(ds["mean_pct"])
            self.assertIsNotNone(ds["block_ci95"])
            # 边界敏感性为假设界且明确标注
            bs = paired["boundary_sensitivity"]
            self.assertTrue(bs["hypothetical_only"])
            self.assertLessEqual(bs["lower_bound_mean_pct"], bs["upper_bound_mean_pct"])
            # 落盘文件与 arms 内一致
            fp = json.loads((Path(td) / "paired_mechanism_stats.json").read_text(encoding="utf-8"))
            self.assertEqual(fp["paired_primary"]["mean_pct"], pp["mean_pct"])
            # B1 arm 汇总携带配对字段（主口径）
            b1arm = res["arms"]["arm_rows"]["B1_fixed_d1_1000"]
            self.assertEqual(b1arm["common_resolved_n"], 2)
            self.assertAlmostEqual(b1arm["paired_diff_mean_pct"], pp["mean_pct"], places=9)
            self.assertIn("已撤回", fp["reference_retracted"])
            md = (Path(td) / "decision.md").read_text(encoding="utf-8")
            self.assertIn("B1 vs B0 配对差", md)
            self.assertIn("已撤回", md)

    def test_mechanism_trades_recompute_summaries(self):
        b = R.synthetic_bundle()
        b = _add_failed_control(b, "600006", "600002", day1_close_factor=0.95)
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            mt = _read_csv(Path(td) / "mechanism_trades.csv")
            self.assertTrue(mt)
            required = {"arm_id", "date", "code", "status", "entry", "exit_date",
                        "exit_price", "ret_net_pct", "fee_drag_pct", "no_fill_reason",
                        "opportunity_cost_pct", "match_id", "pool_source", "proxy_flag"}
            self.assertTrue(required.issubset(set(mt[0].keys())))
            mr = {r["arm"]: r for r in _read_csv(Path(td) / "mechanism_results.csv")}
            for arm in ("B0_baseline", "B1_fixed_d1_1000", "B2_matched_control",
                        "B3_pullback_limit"):
                rows = [r for r in mt if r["arm_id"] == arm]
                self.assertEqual(int(mr[arm]["n_selected"]), len(rows))
                resolved = [r for r in rows if r["status"] == R.RESOLVED
                            and r["ret_net_pct"] not in ("", None)]
                self.assertEqual(int(mr[arm]["n_resolved"]), len(resolved))
                if resolved:
                    mean_re = statistics.mean(float(r["ret_net_pct"]) for r in resolved)
                    self.assertAlmostEqual(float(mr[arm]["trade_weighted_mean_net_pct"]),
                                           mean_re, places=6)
                self.assertEqual(int(mr[arm]["n_no_fill"]),
                                 sum(1 for r in rows if r["status"] == R.NO_FILL))
                self.assertTrue(all(r["proxy_flag"] == "True" for r in rows))
            # B4 汇总可由 returns_by_period.csv 重算
            rp = _read_csv(Path(td) / "returns_by_period.csv")
            b4 = mr["B4_period_decomp"]
            self.assertEqual(int(b4["n_decomposed"]), len(rp))
            for k in ("contrib_d0_after10_pct", "contrib_overnight_pct",
                      "contrib_d1_morning_pct", "contrib_residual_pct", "fee_drag_pct"):
                self.assertAlmostEqual(float(b4["mean_comp_" + k]),
                                       statistics.mean(float(r[k]) for r in rp), places=6)
            self.assertTrue(all(r["additive_net_reconciled"] == "True" for r in rp))
            # B2 paired diff recomputable via match_id join to B0
            b0 = {(r["date"], r["code"]): r for r in mt if r["arm_id"] == "B0_baseline"}
            b2rows = [r for r in mt if r["arm_id"] == "B2_matched_control"]
            diffs = []
            for r in b2rows:
                if r["status"] != R.RESOLVED or not r["match_id"]:
                    continue
                d_, c_ = r["match_id"].split("|", 1)
                t0 = b0.get((d_, c_))
                if t0 and t0["status"] == R.RESOLVED:
                    diffs.append(float(t0["ret_net_pct"]) - float(r["ret_net_pct"]))
            if diffs:
                self.assertAlmostEqual(float(mr["B2_matched_control"]["paired_diff_mean_pct"]),
                                       statistics.mean(diffs), places=6)

    def test_execution_sensitivity_limit_up_proxy(self):
        b = R.synthetic_bundle()
        cfg = {**R.DEFAULT_CONFIG, **CFG_SYN}
        cal = b["calendar"]; d0 = "2026-07-20"; i0 = cal.index(d0)
        # 用 600001 构造两笔 NO_FILL：一笔 low<high=close（S1 可翻），一笔 low=high=close（一字板，S1 仍 no_fill）
        base = {"date": d0, "code": "600001", "name": "合成1", "board": "测试板",
                "prev_date": "2026-07-17", "prev_close": 9.0, "ma20": 11.0, "dev20": -0.10,
                "entry": 10.0, "vwap": 9.5, "vwap_source": "production_snapshot",
                "bar_source": "synthetic", "gap10": 0.11, "open_gap": 0.02,
                "data_grade": "proxy_replay", "production_ready": False,
                "degrade_reasons": "test", "temp": 30.0, "temp_source": "test",
                "freeze_digest": "x", "selection_rank": 1,
                "pool_source": "production_snapshot", "production_ready": False,
                "exit_date": None, "exit_price": None, "exit_reason": None,
                "exit_leg": None, "held_days": None, "halt_days": 0,
                "missing_reason": None, "missing_date": None,
                "gross_ret_pct": None, "ret_net_pct": None, "fee_buy_pct": None,
                "fee_sell_pct": None, "morning_plan_reasons": "", "close_plan_reasons": "",
                "status": R.NO_FILL, "missing_reason": "entry_no_fill_limit_up",
                "exit_reason": "entry_no_fill_limit_up", "held_days": 0}
        t_lh = dict(base, code="600001", low=9.9, high=10.0, close=10.0)
        t_op = dict(base, code="600002", low=10.0, high=10.0, close=10.0,
                    entry=10.0, name="合成2")
        selection = {"logs": [], "picks_by_date": {d0: {
            "date": d0, "prev_date": "2026-07-17", "pool_source": "production_snapshot",
            "picks": [{"code": "600001", "gap": 0.11}, {"code": "600002", "gap": 0.11}],
            "digest": "x"}},
            "date_stats": {}}
        b["_daily_prep"] = R.prepare_daily(b["daily"])
        view = R.MarketView(b, cfg)
        port0 = R.run_portfolio_replay(b, cfg, view, selection, [t_lh, t_op])
        rows, extra = R.build_execution_sensitivity(b, cfg, view, selection,
                                                    [t_lh, t_op], port0)
        self.assertEqual([r["scenario"] for r in rows], ["S0", "S1"])
        s0, s1 = rows
        self.assertEqual(s0["n_no_fill"], 2)
        self.assertEqual(s1["n_no_fill"], 1)
        self.assertEqual(s1["n_flipped_from_no_fill"], 1)
        self.assertEqual(s1["n_one_price_still_no_fill"], 1)
        # S1 新成交保留真实退出与费用（不是无风险收益）
        s1_trades = extra["s1_trades"]
        flipped = next(t for t in s1_trades if t["code"] == "600001")
        self.assertNotEqual(flipped["status"], R.NO_FILL)
        if flipped["status"] == R.RESOLVED:
            self.assertAlmostEqual(flipped["ret_net_pct"],
                                   R.net_return_pct(flipped["entry"], flipped["exit_price"]),
                                   places=9)
            self.assertLess(flipped["ret_net_pct"],
                            (flipped["exit_price"] / flipped["entry"] - 1.0) * 100.0)  # 扣费后小于毛收益
        one_price = next(t for t in s1_trades if t["code"] == "600002")
        self.assertEqual(one_price["status"], R.NO_FILL)
        self.assertIsNone(one_price["ret_net_pct"])
        # 落盘 CSV 两行
        with tempfile.TemporaryDirectory() as td:
            _, _, _ = None, None, None
            run_res = run_syn(b, td)  # 注：默认夹具无涨停 no_fill，仅验证字段存在
            f = Path(td) / "execution_sensitivity.csv"
            self.assertTrue(f.exists())
            rr = _read_csv(f)
            self.assertEqual([x["scenario"] for x in rr], ["S0", "S1"])
            self.assertIn("n_flipped_from_no_fill", rr[1])

    def test_pool_source_stratification_and_universe_provenance(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            trades = res["trades"]
            self.assertTrue(all(t["pool_source"] == "current_universe_reconstructed"
                                for t in trades))
            self.assertTrue(all(t["price_pit_pass"] is True for t in trades))
            self.assertTrue(all(t["universe_pit_pass"] is False for t in trades))
            self.assertTrue(all(t["universe_visible_time"] == "NA" for t in trades))
            self.assertTrue(all(t["universe_na_reason"] for t in trades))
            st = res["statistics"]
            bp = st["by_pool_source"]["current_universe_reconstructed"]
            self.assertEqual(bp["selected"], 4)
            self.assertEqual(bp["resolved"], 2)
            self.assertEqual(bp["no_fill"], 0)
            self.assertEqual(bp["missing_data"], 1)
            self.assertIsNotNone(bp["trade_weighted_mean_net_pct"])
            self.assertIsNotNone(bp["trade_weighted_ci95"])
            self.assertIsNotNone(bp["daily_equal_ci95"])
            # data_quality 逐日含血缘列
            dq = _read_csv(Path(td) / "data_quality.csv")
            row = next(r for r in dq if r["date"] == "2026-07-20")
            self.assertEqual(row["pool_source"], "current_universe_reconstructed")
            self.assertEqual(row["universe_pit_pass"], "False")
            self.assertEqual(row["universe_visible_time"], "NA")
            self.assertTrue(row["watchlist_source_path"])
            self.assertTrue(row["board_map_source_path"])
            # OOS 时间块同时披露 pool_source
            oos = json.loads((Path(td) / "oos_results.json").read_text(encoding="utf-8"))
            self.assertIn("current_universe_reconstructed", oos["blocks"][0]["by_pool_source"])
        # 快照日：pool_source=production_snapshot 且 universe_pit_pass=True
        b2 = _with_snapshot_pick(R.synthetic_bundle())
        with tempfile.TemporaryDirectory() as td:
            res2 = run_syn(b2, td)
            snt = [t for t in res2["trades"] if t["date"] == "2026-07-20"]
            self.assertTrue(snt)
            for t in snt:
                self.assertEqual(t["pool_source"], "production_snapshot")
                self.assertTrue(t["universe_pit_pass"])
                self.assertTrue(t["universe_source_path"])
                self.assertTrue(t["universe_source_sha256"])

    def test_prereg_written_before_mechanism_results_and_arm_validation(self):
        b = R.synthetic_bundle()
        seen = {}
        orig = R.run_mechanism_arms

        def spy(bundle, cfg, view, selection, trades, prereg_hash):
            out = Path(cfg["_out_dir_for_test"])
            seen["prereg_exists_at_arms"] = (out / "preregistration.json").exists()
            seen["no_results_yet"] = not (out / "mechanism_results.csv").exists()
            return orig(bundle, cfg, view, selection, trades, prereg_hash)

        R.run_mechanism_arms = spy
        try:
            with tempfile.TemporaryDirectory() as td:
                c = {**R.DEFAULT_CONFIG, **CFG_SYN, "_out_dir_for_test": td}
                res = R.run_rebuild(b, c, out_dir=td, run_id="t")
        finally:
            R.run_mechanism_arms = orig
        self.assertTrue(seen.get("prereg_exists_at_arms"))
        self.assertTrue(seen.get("no_results_yet"))
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            prereg_fp = Path(td) / "preregistration.json"
            actual_sha = R.sha256_file(prereg_fp)
            self.assertEqual(res["preregistration_sha256"], actual_sha)
            with (Path(td) / "mechanism_results.csv").open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertTrue(rows)
            for row in rows:
                self.assertEqual(row["preregistration_sha256"], actual_sha)
                self.assertEqual(row["preregistration_file_sha256"], actual_sha)
                self.assertEqual(row["production_ready"], "False")
        # 新增臂必须报错，不得混入本批
        with tempfile.TemporaryDirectory() as td:
            c = {**R.DEFAULT_CONFIG, **CFG_SYN,
                 "arms": R.DEFAULT_CONFIG["arms"] + ["B5_unregistered_scan"]}
            with self.assertRaises(ValueError) as cm:
                R.run_rebuild(b, c, out_dir=td, run_id="t")
            self.assertIn("NEW_ARM_REQUIRES_NEW_REVISION", str(cm.exception))
            self.assertFalse((Path(td) / "mechanism_results.csv").exists())

    def test_all_arms_share_same_frozen_slice(self):
        b = R.synthetic_bundle()
        with tempfile.TemporaryDirectory() as td:
            res = run_syn(b, td)
            arms = res["arms"]["arm_rows"]
            self.assertEqual(list(arms.keys()),
                             ["B0_baseline", "B1_fixed_d1_1000", "B2_matched_control",
                              "B3_pullback_limit", "B4_period_decomp"])
            for k in arms:
                if k == "B2_matched_control":
                    self.assertEqual(arms[k]["n_selected"], 0)  # 默认夹具无可匹配对照
                    self.assertEqual(arms[k]["matched_pairs"], 0)
                else:
                    self.assertEqual(arms[k]["n_selected"], 4)
                self.assertEqual(arms[k]["preregistration_sha256"],
                                 res["preregistration_sha256"])
                self.assertEqual(arms[k]["production_ready"], False)
                self.assertEqual(arms[k]["data_grade"], "proxy_replay")
            self.assertIn("economic_threshold", json.loads(
                (Path(td) / "preregistration.json").read_text(encoding="utf-8")))
            self.assertIn("oos_blocks", json.loads(
                (Path(td) / "preregistration.json").read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
