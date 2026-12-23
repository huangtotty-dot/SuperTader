# -*- coding: utf-8 -*-
"""OSC 冰点加严入场门槛：预注册后只读检验，不改生产。"""
from __future__ import annotations

import csv
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1"
OUT = ROOT / "t_io" / "validation" / "osc_ice_entry_threshold_1"
HOLDOUT_START = "2026-12-22"
ICE_GROUPS = {"EXTREME_20": 20.0, "FORMAL_25": 25.0, "NEAR_30": 30.0}
PRIMARY_VARIANTS = ("GAP_MIN_2", "GAP_CAP_5", "DEV_3", "TOP2")
VARIANTS = (
    "BASE", "GAP_MIN_1", "GAP_MIN_2", "GAP_MIN_3", "GAP_CAP_5",
    "GAP_1_TO_5", "DEV_3", "DEV_5", "DEV_7", "DEV3_GAP1", "TOP2", "TOP1",
)


def pct(vals, q):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(len(vals) * q))] if vals else None


def agg(rows):
    vals = [r["ret_net"] for r in rows]
    if not vals:
        return {"n": 0, "days": 0, "mean": None, "sum": 0.0}
    ans = {
        "n": len(vals), "days": len({r["date"] for r in rows}),
        "mean": statistics.mean(vals), "sum": sum(vals),
        "median": statistics.median(vals),
        "win": sum(v > 0 for v in vals) / len(vals) * 100,
        "loss": sum(v < 0 for v in vals) / len(vals) * 100,
        "pop": sum(r["exit"] == "pop_sell" for r in rows) / len(rows) * 100,
        "p5": pct(vals, 0.05), "worst": min(vals),
    }
    if "legacy_ret" in rows[0]:
        ans["legacy_mean"] = statistics.mean([r["legacy_ret"] for r in rows])
        ans["d0_mean"] = statistics.mean([r["d0_ret"] for r in rows])
        ans["d0_pullback_rate"] = sum(r["d0_ret"] < 0 for r in rows) / len(rows) * 100
    return ans


def keep(row, variant):
    gap, dev = row["gap"], row["dev20"]
    if variant == "BASE":
        return True
    if variant == "GAP_MIN_1":
        return gap >= 0.01
    if variant == "GAP_MIN_2":
        return gap >= 0.02
    if variant == "GAP_MIN_3":
        return gap >= 0.03
    if variant == "GAP_CAP_5":
        return gap <= 0.05
    if variant == "GAP_1_TO_5":
        return 0.01 <= gap <= 0.05
    if variant == "DEV_3":
        return dev <= -0.03
    if variant == "DEV_5":
        return dev <= -0.05
    if variant == "DEV_7":
        return dev <= -0.07
    if variant == "DEV3_GAP1":
        return dev <= -0.03 and gap >= 0.01
    if variant == "TOP2":
        return row["gap_rank"] <= 2
    if variant == "TOP1":
        return row["gap_rank"] <= 1
    raise ValueError(variant)


def daily_delta(base, kept, iterations=3000):
    """日等权收益差；过滤后无交易日计0，包含删单机会成本。"""
    dates = sorted({r["date"] for r in base})
    bmap, kmap = defaultdict(list), defaultdict(list)
    for r in base:
        bmap[r["date"]].append(r["ret_net"])
    for r in kept:
        kmap[r["date"]].append(r["ret_net"])
    deltas = []
    for d in dates:
        b = statistics.mean(bmap[d])
        k = statistics.mean(kmap[d]) if kmap.get(d) else 0.0
        deltas.append(k - b)
    if not deltas:
        return None
    rng = random.Random(20261223)
    boot = []
    for _ in range(iterations):
        boot.append(statistics.mean(rng.choices(deltas, k=len(deltas))))
    boot.sort()
    return {
        "observed_pp": statistics.mean(deltas),
        "ci95_low": boot[int(len(boot) * 0.025)],
        "ci95_high": boot[min(len(boot) - 1, int(len(boot) * 0.975))],
        "entry_days": len(dates), "iterations": len(boot),
    }


def load_rows(name, gap_field):
    rows = []
    with (SRC / name).open(encoding="utf-8-sig", newline="") as f:
        for raw in csv.DictReader(f):
            if raw["date"] >= HOLDOUT_START or raw["exit"] == "open_end":
                continue
            r = {
                "date": raw["date"], "code": raw["code"], "board": raw["board"],
                "dev20": float(raw["dev20"]), "gap": float(raw[gap_field]),
                "prev_comp": float(raw["prev_comp"]), "ret_net": float(raw["ret_net"]),
                "exit": raw["exit"],
            }
            if "legacy_ret" in raw:
                r["legacy_ret"] = float(raw["legacy_ret"])
                r["d0_ret"] = float(raw["d0_ret"])
            rows.append(r)
    by_day = defaultdict(list)
    for r in rows:
        by_day[r["date"]].append(r)
    for day_rows in by_day.values():
        for rank, r in enumerate(sorted(day_rows, key=lambda x: -x["gap"]), 1):
            r["gap_rank"] = rank
    return rows


def evaluate(rows, variants=VARIANTS):
    base = list(rows)
    ans = {}
    for variant in variants:
        kept = [r for r in base if keep(r, variant)]
        removed = [r for r in base if not keep(r, variant)]
        a, b = agg(kept), agg(base)
        mean_improvement = None
        if a["n"] and b["n"]:
            mean_improvement = a["mean"] - b["mean"]
        delta = daily_delta(base, kept) if variant != "BASE" else {
            "observed_pp": 0.0, "ci95_low": 0.0, "ci95_high": 0.0,
            "entry_days": len({r["date"] for r in base}), "iterations": 0,
        }
        sufficient = a["n"] >= 30 and a["days"] >= 15
        if variant == "BASE":
            verdict = "baseline"
        elif not sufficient:
            verdict = "INSUFFICIENT_SAMPLE"
        elif mean_improvement > 0 and delta["observed_pp"] > 0 and delta["ci95_low"] > 0:
            verdict = "HISTORICAL_SUPPORT_SHADOW_ONLY"
        elif mean_improvement > 0 or delta["observed_pp"] > 0:
            verdict = "DIRECTION_ONLY_NOT_CONFIRMED"
        else:
            verdict = "NOT_IMPROVED"
        ans[variant] = {
            "kept": a, "removed": agg(removed), "baseline": b,
            "mean_improvement_pp": mean_improvement,
            "daily_equal_weight_delta": delta, "verdict": verdict,
        }
    return ans


def compact(ans):
    out = {}
    for k, v in ans.items():
        out[k] = {
            "n": v["kept"]["n"], "days": v["kept"]["days"],
            "mean": v["kept"]["mean"], "win": v["kept"].get("win"),
            "removed_n": v["removed"]["n"], "removed_mean": v["removed"]["mean"],
            "mean_improvement_pp": v["mean_improvement_pp"],
            "daily_delta": v["daily_equal_weight_delta"], "verdict": v["verdict"],
        }
    return out


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    datasets = {
        "daily_legacy": load_rows("history_trades.csv", "gap"),
        "e1_current": load_rows("e1_trades.csv", "gap10"),
    }
    summary = {
        "research_id": "OSC-ICE-ENTRY-THRESHOLD-1",
        "holdout_start": HOLDOUT_START,
        "ice_groups": ICE_GROUPS, "primary_variants": PRIMARY_VARIANTS,
        "all_variants": VARIANTS, "datasets": {},
        "production_change": False,
        "limitations": [
            "历史明细无完整逐候选买分，过滤代理不等于生产买分加阈。",
            "日线近似采用旧+3%卖侧；E1采用当前-0.5%卖侧，均非真实成交。",
            "过滤后不补位；日等权无交易记0，用于计入删单机会成本。",
            "12-22至12-23真实案例留出，不参与阈值拟合。",
        ],
    }
    flat = []
    for ds_name, rows in datasets.items():
        ds = {"rows": len(rows), "date_min": min(r["date"] for r in rows),
              "date_max": max(r["date"] for r in rows), "ice_groups": {}}
        for group_name, cap in ICE_GROUPS.items():
            selected = [r for r in rows if r["prev_comp"] <= cap]
            result = evaluate(selected)
            ds["ice_groups"][group_name] = {
                "cap": cap, "base_n": len(selected), "variants": result,
            }
            for variant, v in result.items():
                flat.append({
                    "dataset": ds_name, "ice_group": group_name, "variant": variant,
                    "n": v["kept"]["n"], "days": v["kept"]["days"],
                    "mean": v["kept"]["mean"], "win": v["kept"].get("win"),
                    "removed_n": v["removed"]["n"], "removed_mean": v["removed"]["mean"],
                    "mean_improvement_pp": v["mean_improvement_pp"],
                    "daily_delta_pp": v["daily_equal_weight_delta"]["observed_pp"],
                    "daily_ci95_low": v["daily_equal_weight_delta"]["ci95_low"],
                    "daily_ci95_high": v["daily_equal_weight_delta"]["ci95_high"],
                    "verdict": v["verdict"],
                })
        # 主冰点、主要变体的年度稳健性；不据年度结果另选阈值。
        by_year = {}
        for year in sorted({r["date"][:4] for r in rows}):
            yr = [r for r in rows if r["date"].startswith(year) and r["prev_comp"] <= 25]
            by_year[year] = compact(evaluate(yr, ("BASE",) + PRIMARY_VARIANTS))
        ds["formal_ice_by_year"] = by_year
        summary["datasets"][ds_name] = ds

    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT / "variants.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = list(flat[0])
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(flat)
    printable = {"research_id": summary["research_id"], "datasets": {}}
    for ds_name, ds in summary["datasets"].items():
        printable["datasets"][ds_name] = {
            g: {"base_n": x["base_n"], "variants": compact(x["variants"])}
            for g, x in ds["ice_groups"].items()
        }
    print(json.dumps(printable, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
