# -*- coding: utf-8 -*-
"""OSC-SENT-DOWN-SHALLOW-1：长历史日线近似检验（预注册后只读运行）。"""
from __future__ import annotations

import csv
import json
import math
import random
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1"
HOLDOUT_START = "2026-12-22"


def load_json(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def pct(values, q):
    vals = sorted(values)
    if not vals:
        return None
    return vals[min(len(vals) - 1, int(len(vals) * q))]


def agg(rows, episodes_by_date):
    vals = [r["ret_net"] for r in rows if r["exit"] != "open_end"]
    if not vals:
        return {"n": 0, "days": 0, "episodes": 0}
    episodes = set()
    for r in rows:
        ep = episodes_by_date.get(r["prev_date"])
        if ep is not None:
            episodes.add(ep)
    return {
        "n": len(vals),
        "days": len({r["date"] for r in rows}),
        "episodes": len(episodes),
        "mean": statistics.mean(vals),
        "median": statistics.median(vals),
        "win": sum(v > 0 for v in vals) / len(vals) * 100,
        "loss": sum(v < 0 for v in vals) / len(vals) * 100,
        "pop": sum(r["exit"] == "pop_sell" for r in rows) / len(rows) * 100,
        "p5": pct(vals, 0.05),
        "worst": min(vals),
    }


def cluster_bootstrap(rows_a, rows_b, iterations=2000):
    """A-B 单笔均值差；按入场日有放回聚簇重采样。"""
    if not rows_a or not rows_b:
        return None
    by_date = defaultdict(lambda: [[], []])
    for r in rows_a:
        by_date[r["date"]][0].append(r["ret_net"])
    for r in rows_b:
        by_date[r["date"]][1].append(r["ret_net"])
    dates = sorted(by_date)
    rng = random.Random(20261223)
    diffs = []
    for _ in range(iterations):
        a, b = [], []
        for d in rng.choices(dates, k=len(dates)):
            a.extend(by_date[d][0])
            b.extend(by_date[d][1])
        if a and b:
            diffs.append(statistics.mean(a) - statistics.mean(b))
    if not diffs:
        return None
    diffs.sort()
    return {
        "observed": statistics.mean([r["ret_net"] for r in rows_a]) - statistics.mean([r["ret_net"] for r in rows_b]),
        "ci95_low": diffs[int(len(diffs) * 0.025)],
        "ci95_high": diffs[min(len(diffs) - 1, int(len(diffs) * 0.975))],
        "iterations": len(diffs),
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    comp = load_json("t_io/index_regime/composite_temp.json")
    idx = load_json("t_io/cache/daily_kline/index_sh000300.json")["rows"]
    calendar = sorted({r["date"] for r in idx if r.get("date")})
    pos = {d: i for i, d in enumerate(calendar)}

    def prev_dates(date, n=3):
        i = pos.get(date)
        if i is None or i < n:
            return []
        return [calendar[i - k] for k in range(1, n + 1)]

    def value(date):
        return (comp.get(date) or {}).get("comp")

    eod_flags = {}
    for d in calendar:
        ps = prev_dates(d, 2)
        v = value(d)
        eod_flags[d] = bool(len(ps) == 2 and None not in (v, value(ps[0]), value(ps[1]))
                            and v < 40 and v < value(ps[0]) < value(ps[1]))

    episodes = []
    episodes_by_date = {}
    current = None
    for d in calendar:
        if d >= HOLDOUT_START:
            break
        if eod_flags.get(d):
            if current is None:
                current = {"id": len(episodes) + 1, "start": d, "end": d, "dates": []}
                episodes.append(current)
            current["end"] = d
            current["dates"].append(d)
            episodes_by_date[d] = current["id"]
        else:
            current = None

    rows = []
    with (ROOT / "t_io/validation/h1h2_osc_timing/trades.csv").open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["top4"] != "1" or not (HOLDOUT_START > r["date"]):
                continue
            ps = prev_dates(r["date"], 3)
            if len(ps) < 3:
                continue
            v1, v2, v3 = (value(d) for d in ps)
            if None in (v1, v2, v3):
                continue
            dev, gap = float(r["dev20"]), float(r["gap"])
            x = {
                "date": r["date"], "code": r["code"], "board": r["board"],
                "dev20": dev, "gap": gap, "exit": r["exit"], "ret_net": float(r["ret_net"]),
                "prev_date": ps[0], "prev_comp": v1,
                "pit_down1": v1 < 40 and v1 < v2,
                "pit_down2": v1 < 40 and v1 < v2 < v3,
                "weak_not_down1": v1 < 40 and not (v1 < v2),
                "shallow_main": -0.03 <= dev < 0 and 0 < gap <= 0.015,
                "shallow_wide": -0.05 <= dev < 0 and 0 < gap <= 0.02,
                "eod_down2": eod_flags.get(r["date"], False),
                "episode": episodes_by_date.get(ps[0]),
            }
            rows.append(x)

    primary = [r for r in rows if r["shallow_main"]]
    groups = {
        "PIT_DOWN2": [r for r in primary if r["pit_down2"]],
        "PIT_DOWN1": [r for r in primary if r["pit_down1"]],
        "CONTROL_NO_DOWN1": [r for r in primary if not r["pit_down1"]],
        "WEAK_NOT_DOWN1": [r for r in primary if r["weak_not_down1"]],
        "EOD_DOWN2_DESCRIPTIVE_ONLY": [r for r in primary if r["eod_down2"]],
    }
    summary = {
        "research_id": "OSC-SENT-DOWN-SHALLOW-1",
        "dataset": "h1h2_osc_timing daily-open approximation, legacy pop3 exit",
        "configured_history_end": "2026-12-21",
        "actual_trade_date_min": min(r["date"] for r in rows),
        "actual_trade_date_max": max(r["date"] for r in rows),
        "holdout_start": HOLDOUT_START,
        "top4_rows_with_pit_comp": len(rows),
        "primary_shallow_rows": len(primary),
        "groups": {k: agg(v, episodes_by_date) for k, v in groups.items()},
        "bootstrap_down2_vs_control": cluster_bootstrap(groups["PIT_DOWN2"], groups["CONTROL_NO_DOWN1"]),
        "bootstrap_down1_vs_control": cluster_bootstrap(groups["PIT_DOWN1"], groups["CONTROL_NO_DOWN1"]),
        "wide_sensitivity": {},
        "by_year": {},
        "recent_episodes": [],
        "limitations": [
            "日线开盘入场且省略VWAP，不等于生产10:00信号。",
            "旧+3% pop/SL5/5日卖侧，只用于买侧相对分组。",
            "当前元数据和本地缓存存在幸存者及历史覆盖偏差。",
            "12-22至12-23真实案例留出，不参与历史阈值拟合。",
        ],
    }
    wide = [r for r in rows if r["shallow_wide"]]
    for name, pred in (("PIT_DOWN2", lambda r: r["pit_down2"]),
                       ("PIT_DOWN1", lambda r: r["pit_down1"]),
                       ("CONTROL_NO_DOWN1", lambda r: not r["pit_down1"])):
        summary["wide_sensitivity"][name] = agg([r for r in wide if pred(r)], episodes_by_date)
    for year in sorted({r["date"][:4] for r in primary}):
        yr = [r for r in primary if r["date"].startswith(year)]
        summary["by_year"][year] = {
            "PIT_DOWN2": agg([r for r in yr if r["pit_down2"]], episodes_by_date),
            "PIT_DOWN1": agg([r for r in yr if r["pit_down1"]], episodes_by_date),
            "CONTROL_NO_DOWN1": agg([r for r in yr if not r["pit_down1"]], episodes_by_date),
        }

    for ep in episodes[-5:]:
        rs = [r for r in primary if r["pit_down2"] and r["prev_date"] in ep["dates"]]
        summary["recent_episodes"].append({**ep, "pit_trades": agg(rs, episodes_by_date)})

    (OUT / "history_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = ["date", "code", "board", "dev20", "gap", "prev_date", "prev_comp", "pit_down1",
              "pit_down2", "weak_not_down1", "shallow_main", "shallow_wide", "eod_down2", "episode", "exit", "ret_net"]
    with (OUT / "history_trades.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows({k: r[k] for k in fields} for r in rows)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
