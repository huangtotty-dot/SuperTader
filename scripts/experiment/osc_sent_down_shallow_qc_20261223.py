# -*- coding: utf-8 -*-
"""OSC-SENT-DOWN-SHALLOW-1 交付前只读 QC。"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io/validation/osc_sent_down_shallow_1"


def load(name):
    return json.loads((OUT / name).read_text(encoding="utf-8"))


def coverage(name):
    with (OUT / name).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    dates = [r["date"] for r in rows]
    historical = [d for d in dates if d < "2026-12-22"]
    return {"rows": len(rows), "min": min(dates), "max": max(dates),
            "historical_max": max(historical) if historical else None}


def main():
    history = load("history_summary.json")
    e1 = load("e1_summary.json")
    actual = load("actual_recent_cycles.json")
    assert history["groups"]["PIT_DOWN2"]["n"] == 48
    assert history["groups"]["CONTROL_NO_DOWN1"]["n"] == 399
    assert e1["primary_shallow_rows"] == 14
    assert e1["groups"]["PIT_DOWN2"]["n"] == 4
    assert actual["groups"]["2026-11-16/20"]["actual_filled"] == 3
    assert actual["groups"]["2026-12-16/18"]["actual_filled"] == 4
    assert all(g["shallow_main"] == 0 for g in actual["groups"].values())
    required = [
        "doc/research/2026-12-23_OSC综合情绪连续走弱_浅超跌小缺口_预注册影子方案.md",
        "doc/research/2026-12-23_OSC综合情绪连续走弱_历史周期回顾.md",
        "doc/review/dailyReview/2026-12-23_复盘.md",
        "doc/review/复盘清单.md",
    ]
    assert all((ROOT / p).is_file() for p in required)
    result = {
        "status": "passed",
        "history_coverage": coverage("history_trades.csv"),
        "e1_coverage": coverage("e1_trades.csv"),
        "key_ties": {"history_down2_n": 48, "history_control_n": 399,
                     "e1_primary_n": 14, "e1_down2_n": 4,
                     "actual_nov_n": 3, "actual_dec_n": 4},
        "required_files": required,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
