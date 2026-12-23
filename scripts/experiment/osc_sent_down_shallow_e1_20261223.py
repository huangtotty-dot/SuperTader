# -*- coding: utf-8 -*-
"""OSC-SENT-DOWN-SHALLOW-1：2026 年 30 分钟 E1 与当前卖侧复核。"""
from __future__ import annotations

import csv
import importlib.util as ilu
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK
from scripts.experiment.osc_sent_down_shallow_history_20261223 import cluster_bootstrap

OUT = ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1"
CACHE = ROOT / "t_io" / "cache" / "daily_kline"
D30 = ROOT / "t_io" / "cache" / "tushare_mins"
HOLDOUT_START = "2026-12-22"
TOP_N = 4
BOARD_TOP_N = 5
BASE_GAPCAP = 0.08
LU_PCT = 0.095

_spec = ilu.spec_from_file_location("osc_sent_down_base", ROOT / "scripts/experiment/composite_temp_gate_e1.py")
base = ilu.module_from_spec(_spec)
_spec.loader.exec_module(base)


def net(buy, sell):
    return (sell * (1 - FEE_SELL_STOCK) - buy * (1 + FEE_BUY_STOCK)) / buy * 100.0


def pct(vals, q):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(len(vals) * q))] if vals else None


def agg(rows):
    vals = [r["ret_net"] for r in rows]
    if not vals:
        return {"n": 0, "days": 0, "episodes": 0}
    return {
        "n": len(vals), "days": len({r["date"] for r in rows}),
        "episodes": len({r["episode"] for r in rows if r["episode"] is not None}),
        "current_mean": statistics.mean(vals),
        "current_median": statistics.median(vals),
        "legacy_mean": statistics.mean([r["legacy_ret"] for r in rows]),
        "d0_mean": statistics.mean([r["d0_ret"] for r in rows]),
        "d0_pullback_rate": sum(r["d0_ret"] < 0 for r in rows) / len(rows) * 100,
        "d1_1000_mean": statistics.mean([r["d1_1000_ret"] for r in rows]),
        "win": sum(v > 0 for v in vals) / len(vals) * 100,
        "loss": sum(v < 0 for v in vals) / len(vals) * 100,
        "pop": sum(r["exit"] == "pop_sell" for r in rows) / len(rows) * 100,
        "p5": pct(vals, 0.05), "worst": min(vals),
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    raw = json.loads((ROOT / "t_io/index_regime/composite_temp.json").read_text(encoding="utf-8"))
    comp = {d: v.get("comp") for d, v in raw.items()}
    sent = {d: v.get("sent_ma") for d, v in raw.items()}
    idx_rows = json.loads((CACHE / "index_sh000300.json").read_text(encoding="utf-8"))["rows"]
    cal = sorted({r["date"] for r in idx_rows if r.get("date")} | set(comp))
    pos = {d: i for i, d in enumerate(cal)}

    def prev_dates(d, n=3):
        i = pos.get(d)
        return [cal[i - k] for k in range(1, n + 1)] if i is not None and i >= n else []

    eod_down2 = {}
    for d in cal:
        ps = prev_dates(d, 2)
        vals = [comp.get(d)] + [comp.get(x) for x in ps]
        eod_down2[d] = bool(len(ps) == 2 and None not in vals and vals[0] < 40 and vals[0] < vals[1] < vals[2])
    episodes_by_date = {}
    episode = None
    episodes = []
    for d in cal:
        if d >= HOLDOUT_START:
            break
        if eod_down2.get(d):
            if episode is None:
                episode = {"id": len(episodes) + 1, "start": d, "end": d, "dates": []}
                episodes.append(episode)
            episode["end"] = d
            episode["dates"].append(d)
            episodes_by_date[d] = episode["id"]
        else:
            episode = None

    meta = base.full_market_meta()
    bmap = base.universe_board_map(full_market=True)
    lu_cnt = defaultdict(Counter)
    candidates = []
    for code in sorted(meta):
        fp = CACHE / f"{code}.json"
        if not fp.exists():
            continue
        try:
            rows = [r for r in (json.loads(fp.read_text(encoding="utf-8")) or {}).get("rows") or [] if r.get("date")]
        except Exception:
            continue
        rows.sort(key=lambda r: r["date"])
        if len(rows) < 30:
            continue
        dates = [r["date"] for r in rows]
        opens = [float(r["open"]) for r in rows]
        closes = [float(r["close"]) for r in rows]
        board = bmap.get(code, "")
        for i in range(21, len(rows)):
            d = dates[i]
            if d < "2026-01-01":
                continue
            change = closes[i] / closes[i - 1] - 1
            if board and change >= LU_PCT:
                lu_cnt[d][board] += 1
            ma20 = sum(closes[i - 20:i]) / 20
            if not (closes[i - 1] < ma20):
                continue
            if not (opens[i] > closes[i - 1] and closes[i] > closes[i - 1]):
                continue
            candidates.append({"date": d, "code": code, "board": board,
                               "prev_close": closes[i - 1], "dev20": closes[i - 1] / ma20 - 1})

    def board_ok(date, board):
        i = pos.get(date)
        if i is None or i < 1 or not board:
            return False
        top = [b for b, _ in lu_cnt.get(cal[i - 1], Counter()).most_common(BOARD_TOP_N)]
        return board in top

    minute = {}
    for r in candidates:
        if r["code"] not in minute:
            minute[r["code"]] = base._load30(r["code"])

    records = []
    for r in candidates:
        if not board_ok(r["date"], r["board"]):
            continue
        bars = minute[r["code"]]
        b0 = bars.get(r["date"])
        if not b0 or "c1000" not in b0 or "c1500" not in b0:
            continue
        entry = b0["c1000"]
        if entry <= r["prev_close"]:
            continue
        gap10 = entry / r["prev_close"] - 1
        if gap10 > BASE_GAPCAP:
            continue
        ps = prev_dates(r["date"], 3)
        later = [d for d in cal if d > r["date"]]
        if len(ps) < 3 or not later:
            continue
        d1 = later[0]
        b1 = bars.get(d1)
        if not b1 or "c1000" not in b1:
            continue
        vals = [comp.get(d) for d in ps]
        if None in vals:
            continue

        def simulate(pop_pct, deep_enabled):
            h1 = b1.get("h1000", b1["c1000"])
            if h1 >= entry * (1 + pop_pct):
                return net(entry, b1["c1000"]), "pop_sell"
            for hold in range(1, 6):
                if hold >= len(later):
                    break
                close = (bars.get(later[hold]) or {}).get("c1500")
                if close is None:
                    break
                if deep_enabled and r["dev20"] < -0.07 and close < entry * 0.95:
                    return net(entry, close), "sl5_deep"
                if hold == 5:
                    return net(entry, close), "horizon_expired"
            return None, "open_end"

        current_ret, current_exit = simulate(-0.005, False)
        legacy_k = base.pol_tcombo(sent.get(ps[0]))
        legacy_ret, legacy_exit = simulate(legacy_k[0], legacy_k[3])
        if current_ret is None or legacy_ret is None:
            continue
        records.append({
            "date": r["date"], "code": r["code"], "board": r["board"],
            "dev20": r["dev20"], "gap10": gap10, "entry": entry,
            "prev_date": ps[0], "prev_comp": vals[0],
            "pit_down1": vals[0] < 40 and vals[0] < vals[1],
            "pit_down2": vals[0] < 40 and vals[0] < vals[1] < vals[2],
            "weak_not_down1": vals[0] < 40 and not (vals[0] < vals[1]),
            "eod_down2": eod_down2.get(r["date"], False),
            "episode": episodes_by_date.get(ps[0]),
            "d0_ret": (b0["c1500"] - entry * (1 + FEE_BUY_STOCK)) / entry * 100,
            "d1_1000_ret": net(entry, b1["c1000"]),
            "ret_net": current_ret, "exit": current_exit,
            "legacy_ret": legacy_ret, "legacy_exit": legacy_exit,
        })

    by_day = defaultdict(list)
    for r in records:
        by_day[r["date"]].append(r)
    held = []
    for _, rows in by_day.items():
        held.extend(sorted(rows, key=lambda x: -x["gap10"])[:TOP_N])
    historical = [r for r in held if r["date"] < HOLDOUT_START]
    primary = [r for r in historical if -0.03 <= r["dev20"] < 0 and 0 < r["gap10"] <= 0.015]
    wide = [r for r in historical if -0.05 <= r["dev20"] < 0 and 0 < r["gap10"] <= 0.02]
    groups = {
        "PIT_DOWN2": [r for r in primary if r["pit_down2"]],
        "PIT_DOWN1": [r for r in primary if r["pit_down1"]],
        "CONTROL_NO_DOWN1": [r for r in primary if not r["pit_down1"]],
        "WEAK_NOT_DOWN1": [r for r in primary if r["weak_not_down1"]],
        "EOD_DOWN2_DESCRIPTIVE_ONLY": [r for r in primary if r["eod_down2"]],
    }
    summary = {
        "research_id": "OSC-SENT-DOWN-SHALLOW-1",
        "dataset": "2026 30-minute E1, 10:00 entry, current -0.5% and legacy exits separated",
        "history_end": "2026-12-21", "holdout_start": HOLDOUT_START,
        "all_e1_top4_historical": len(historical), "primary_shallow_rows": len(primary),
        "groups": {k: agg(v) for k, v in groups.items()},
        "bootstrap_down2_vs_control_current": cluster_bootstrap(groups["PIT_DOWN2"], groups["CONTROL_NO_DOWN1"]),
        "wide_sensitivity": {
            "PIT_DOWN2": agg([r for r in wide if r["pit_down2"]]),
            "PIT_DOWN1": agg([r for r in wide if r["pit_down1"]]),
            "CONTROL_NO_DOWN1": agg([r for r in wide if not r["pit_down1"]]),
        },
        "recent_episodes": [],
        "limitations": [
            "30分钟E1为历史仿真，不含真实逐笔流动性和完整VWAP生产确认。",
            "当前-0.5%与旧分层pop分列；均不是实际成交收益。",
            "本地分钟覆盖和当前股票元数据存在覆盖/幸存者偏差。",
            "12-22至12-23真实案例留出，不参与本汇总。",
        ],
    }
    for ep in episodes[-5:]:
        rs = [r for r in primary if r["pit_down2"] and r["prev_date"] in ep["dates"]]
        summary["recent_episodes"].append({**ep, "pit_trades": agg(rs)})

    (OUT / "e1_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = ["date", "code", "board", "dev20", "gap10", "entry", "prev_date", "prev_comp",
              "pit_down1", "pit_down2", "weak_not_down1", "eod_down2", "episode", "d0_ret",
              "d1_1000_ret", "ret_net", "exit", "legacy_ret", "legacy_exit"]
    with (OUT / "e1_trades.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows({k: r[k] for k in fields} for r in held)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
