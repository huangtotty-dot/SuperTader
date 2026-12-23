# -*- coding: utf-8 -*-
"""OSC 冰点入场门槛：独立复核、日期集中度与交付 QC。"""
from __future__ import annotations

import csv
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1"
OUT = ROOT / "t_io" / "validation" / "osc_ice_entry_threshold_1"


def read_rows(name, gap_field):
    rows = []
    with (SRC / name).open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["date"] >= "2026-12-22" or r["exit"] == "open_end":
                continue
            rows.append({"date": r["date"], "code": r["code"],
                         "dev20": float(r["dev20"]), "gap": float(r[gap_field]),
                         "prev_comp": float(r["prev_comp"]), "ret_net": float(r["ret_net"])})
    return rows


def mean(rows):
    return statistics.mean([r["ret_net"] for r in rows]) if rows else None


def by_date(rows):
    out = []
    groups = defaultdict(list)
    for r in rows:
        groups[r["date"]].append(r)
    for d in sorted(groups):
        rs = groups[d]
        out.append({"date": d, "n": len(rs), "mean": mean(rs),
                    "sum": sum(r["ret_net"] for r in rs),
                    "codes": [r["code"] for r in rs]})
    return out


def close(a, b):
    return a is not None and b is not None and math.isclose(a, b, abs_tol=1e-10)


def variant_stats(rows, predicate):
    kept = [r for r in rows if predicate(r)]
    dates = sorted({r["date"] for r in rows})
    deltas = []
    for d in dates:
        base_day = [r for r in rows if r["date"] == d]
        kept_day = [r for r in base_day if predicate(r)]
        deltas.append((mean(kept_day) if kept_day else 0.0) - mean(base_day))
    return {
        "kept_n": len(kept), "kept_mean": mean(kept), "base_mean": mean(rows),
        "mean_improvement_pp": (mean(kept) - mean(rows)) if kept and rows else None,
        "daily_delta_pp": statistics.mean(deltas) if deltas else None,
    }


def leave_one_date_out(rows, predicate):
    dates = sorted({r["date"] for r in rows})
    runs = []
    for omitted in dates:
        remaining = [r for r in rows if r["date"] != omitted]
        runs.append({"omitted_date": omitted, **variant_stats(remaining, predicate)})
    return {
        "all": variant_stats(rows, predicate),
        "runs": runs,
        "daily_delta_min": min(r["daily_delta_pp"] for r in runs),
        "daily_delta_max": max(r["daily_delta_pp"] for r in runs),
        "mean_improvement_min": min(r["mean_improvement_pp"] for r in runs),
        "mean_improvement_max": max(r["mean_improvement_pp"] for r in runs),
        "omit_2026_07_10": next(r for r in runs if r["omitted_date"] == "2026-07-10"),
    }


def main():
    summary = json.loads((OUT / "summary.json").read_text(encoding="utf-8"))
    daily = read_rows("history_trades.csv", "gap")
    e1 = read_rows("e1_trades.csv", "gap10")
    checks = {
        "daily_rows": len(daily) == 2474 == summary["datasets"]["daily_legacy"]["rows"],
        "e1_rows": len(e1) == 443 == summary["datasets"]["e1_current"]["rows"],
        "daily_formal_base": len([r for r in daily if r["prev_comp"] <= 25]) == 124,
        "e1_formal_base": len([r for r in e1 if r["prev_comp"] <= 25]) == 37,
        "daily_near_base": len([r for r in daily if r["prev_comp"] <= 30]) == 308,
        "e1_near_base": len([r for r in e1 if r["prev_comp"] <= 30]) == 80,
        "required_pre_registration": (ROOT / "doc/research/2026-12-23_OSC综合情绪冰点_提高买入门槛_预注册.md").is_file(),
        "required_result_report": (ROOT / "doc/research/2026-12-23_OSC综合情绪冰点_提高买入门槛_检验结果.md").is_file(),
        "shadow_plan_updated": "PARTIAL_DIRECTIONAL_IMPROVEMENT / NOT_CONFIRMED / NO_PRODUCTION_CHANGE" in (ROOT / "doc/research/2026-12-23_OSC综合情绪连续走弱_浅超跌小缺口_预注册影子方案.md").read_text(encoding="utf-8"),
    }
    formal = [r for r in e1 if r["prev_comp"] <= 25]
    removed_dev3 = [r for r in formal if r["dev20"] > -0.03]
    kept_dev3 = [r for r in formal if r["dev20"] <= -0.03]
    removed_gap5 = [r for r in formal if r["gap"] > 0.05]
    kept_gap5 = [r for r in formal if r["gap"] <= 0.05]
    stored = summary["datasets"]["e1_current"]["ice_groups"]["FORMAL_25"]["variants"]
    checks["e1_dev3_mean_recompute"] = close(mean(kept_dev3), stored["DEV_3"]["kept"]["mean"])
    checks["e1_gap5_mean_recompute"] = close(mean(kept_gap5), stored["GAP_CAP_5"]["kept"]["mean"])
    removed_days = by_date(removed_dev3)
    total_removed = sum(r["ret_net"] for r in removed_dev3)
    concentration = {
        "e1_formal_dev3_removed": {
            "n": len(removed_dev3), "mean": mean(removed_dev3),
            "by_date": removed_days,
            "largest_loss_date": min(removed_days, key=lambda x: x["sum"]),
            "largest_loss_date_share_of_removed_net_loss":
                min(x["sum"] for x in removed_days) / total_removed if total_removed < 0 else None,
        },
        "e1_formal_gap5_removed": {"n": len(removed_gap5), "mean": mean(removed_gap5),
                                   "by_date": by_date(removed_gap5)},
        "leave_one_date_out_post_hoc": {
            "DEV_3": leave_one_date_out(formal, lambda r: r["dev20"] <= -0.03),
            "GAP_CAP_5": leave_one_date_out(formal, lambda r: r["gap"] <= 0.05),
            "GAP_MIN_2": leave_one_date_out(formal, lambda r: r["gap"] >= 0.02),
        },
        "interpretation": "集中度与逐日剔除只用于稳健性披露，不据单日期改口径或删除样本。",
    }
    (OUT / "concentration.json").write_text(json.dumps(concentration, ensure_ascii=False, indent=2), encoding="utf-8")
    result = {"status": "passed" if all(checks.values()) else "failed",
              "checks": checks, "concentration_file": "concentration.json"}
    (OUT / "qc.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"qc": result, "concentration": concentration}, ensure_ascii=False, indent=2))
    assert result["status"] == "passed"


if __name__ == "__main__":
    main()
