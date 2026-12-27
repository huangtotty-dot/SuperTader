# -*- coding: utf-8 -*-
"""独立、只读复核 OSC-REALISTIC-EXPECTANCY-1；不覆盖原研究产物。"""
from __future__ import annotations

import csv
import glob
import hashlib
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(r"E:\superTrader")
E1 = ROOT / "t_io/validation/osc_sent_down_shallow_1/e1_trades.csv"
ORIG = ROOT / "t_io/validation/osc_realistic_expectancy_1"
MINS = ROOT / "t_io/cache/tushare_mins"
COMP = ROOT / "t_io/index_regime/composite_temp.json"
LIVE = ROOT / "t_io/validation/osc_live_attribution_1"
OUT = ROOT / ".agent_tmp/osc_expectancy_independent_review.json"
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
SEED = 20261225
ITERS = 10000


def net(buy, sell, fb=FEE_BUY, fs=FEE_SELL):
    return (sell * (1.0 - fs) - buy * (1.0 + fb)) / buy * 100.0


def read_csv(fp):
    with Path(fp).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def fnum(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def desc(vals):
    vals = [float(x) for x in vals if x is not None and math.isfinite(float(x))]
    if not vals:
        return {"n": 0}
    a = np.asarray(vals, dtype=float)
    return {
        "n": len(vals),
        "mean": float(a.mean()),
        "median": float(np.median(a)),
        "std": float(a.std(ddof=1)) if len(a) > 1 else 0.0,
        "win_rate": float((a > 0).mean() * 100),
        "p05": float(np.quantile(a, 0.05)),
        "p25": float(np.quantile(a, 0.25)),
        "p75": float(np.quantile(a, 0.75)),
        "p95": float(np.quantile(a, 0.95)),
        "min": float(a.min()),
        "max": float(a.max()),
    }


def q2(x):
    return None if x is None else round(float(x), 6)


def compact(d):
    if not d.get("n"):
        return d
    return {k: q2(v) if isinstance(v, float) else v for k, v in d.items()}


_CACHE = {}
RAW_ORDER_ISSUES = Counter()
AMOUNT_FIELDS = Counter()


def load30(code):
    if code in _CACHE:
        return _CACHE[code]
    suffix = ".SH" if code[:1] in ("6", "9") else ".SZ"
    files = glob.glob(str(MINS / f"{code}.{suffix[1:]}_30min.json"))
    parsed = []
    for fp in files:
        try:
            payload = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        for r in payload.get("rows") or []:
            try:
                t = str(r["time"])
                parsed.append((t, {
                    "open": float(r["open"]), "high": float(r["high"]),
                    "low": float(r["low"]), "close": float(r["close"]),
                    "volume": fnum(r.get("volume")), "amount": fnum(r.get("amount")),
                }))
            except (KeyError, TypeError, ValueError):
                continue
    by_day = defaultdict(list)
    for t, r in parsed:
        if len(t) >= 19:
            by_day[t[:10]].append((t, r))
    days = {}
    for day, items in by_day.items():
        original = [r for _, r in items]
        ordered_items = sorted(items, key=lambda x: x[0])
        ordered = [r for _, r in ordered_items]
        if original != ordered:
            RAW_ORDER_ISSUES["days_unsorted"] += 1
        exact10 = [r for t, r in ordered_items if t[11:16] == "10:00"]
        exact15 = [r for t, r in ordered_items if t[11:16] == "15:00"]
        first10_fallback = ordered[0] if ordered else None
        if not exact10 and first10_fallback:
            RAW_ORDER_ISSUES["missing_10_fallback_days"] += 1
        b10 = exact10[0] if exact10 else None
        b15 = exact15[-1] if exact15 else None
        if b10 and b10.get("amount") is not None:
            AMOUNT_FIELDS["entry_rows_with_amount"] += 1
        else:
            AMOUNT_FIELDS["entry_rows_without_amount"] += 1
        days[day] = {
            "o": ordered[0]["open"] if ordered else None,
            "h": max(r["high"] for r in ordered) if ordered else None,
            "l": min(r["low"] for r in ordered) if ordered else None,
            "c": ordered[-1]["close"] if ordered else None,
            "b10": b10,
            "b10_fallback": first10_fallback,
            "b15": b15,
            "n_bars": len(ordered),
        }
        if ordered and (original[0] != ordered[0] or original[-1] != ordered[-1]):
            RAW_ORDER_ISSUES["open_or_close_order_sensitive"] += 1
    dates = sorted(days)
    _CACHE[code] = (days, dates)
    return days, dates


def live_exit(days, dates, i, entry, temp, dev20, version):
    if version == "D":
        pop = -0.005
        if temp is not None and temp <= 40:
            hold, stop, universal, deep_only = 3, 0.03, True, False
        else:
            hold, stop, universal, deep_only = 5, 0.05, False, True
    elif version == "E":
        if temp is not None and temp <= 40:
            pop, hold, stop, universal, deep_only = 0.02, 3, 0.03, True, False
        elif temp is not None and temp > 60:
            pop, hold, stop, universal, deep_only = 0.05, 5, 0.05, False, True
        else:
            pop, hold, stop, universal, deep_only = 0.03, 5, 0.05, False, True
    elif version == "C":
        pop, hold, stop, universal, deep_only = 0.03, 5, 0.05, False, True
    elif version == "F":
        pop, hold, stop, universal, deep_only = -0.005, 5, 0.05, False, False
    else:
        raise ValueError(version)
    deep = dev20 is not None and dev20 < -0.07
    for h in range(1, hold + 1):
        j = i + h
        if j >= len(dates):
            return None, "right_censored"
        d = days[dates[j]]
        if h == 1:
            b = d["b10"]
            if b is None:
                return None, "missing_d1_1000"
            if b["high"] >= entry * (1 + pop):
                return net(entry, b["close"]), "pop_sell"
        b15 = d["b15"]
        if b15 is None:
            return None, "missing_close"
        close = b15["close"]
        if h >= hold:
            return net(entry, close), "horizon_expired"
        if (universal or (deep_only and deep)) and close < entry * (1 - stop):
            return net(entry, close), "sl5_deep"
    return None, "right_censored"


def legacy_exit(days, dates, i, entry, dev20):
    deep = dev20 is not None and dev20 < -0.07
    for h in range(1, 6):
        j = i + h
        if j >= len(dates):
            return None, "right_censored"
        d = days[dates[j]]
        if d["h"] is not None and d["h"] >= entry * 1.03:
            op = d["o"] if d["o"] else entry * 1.03
            return net(entry, max(entry * 1.03, op)), "pop_sell"
        if deep and d["c"] is not None and d["c"] < entry * 0.95:
            return net(entry, d["c"]), "sl5_deep"
        if h == 5:
            if d["c"] is None:
                return None, "missing_close"
            return net(entry, d["c"]), "horizon_expired"
    return None, "right_censored"


def bootstrap(rows, key, mode="trade_cluster", block=5):
    bydate = defaultdict(list)
    for r in rows:
        if r.get(key) is not None:
            bydate[r["date"]].append(float(r[key]))
    dates = sorted(bydate)
    if not dates:
        return None
    rng = random.Random(SEED)
    daily = [statistics.mean(bydate[d]) for d in dates]
    observed_daily = statistics.mean(daily)
    all_vals = [v for d in dates for v in bydate[d]]
    observed_trade = statistics.mean(all_vals)
    samples = []
    if mode == "circular_block":
        n = len(dates)
        for _ in range(ITERS):
            vals = []
            while len(vals) < n:
                start = rng.randrange(n)
                vals.extend(daily[(start + k) % n] for k in range(block))
            samples.append(statistics.mean(vals[:n]))
    else:
        for _ in range(ITERS):
            picked = rng.choices(dates, k=len(dates))
            if mode == "daily_cluster":
                samples.append(statistics.mean(statistics.mean(bydate[d]) for d in picked))
            elif mode == "trade_cluster":
                vals = [v for d in picked for v in bydate[d]]
                samples.append(statistics.mean(vals))
            else:
                raise ValueError(mode)
    samples.sort()
    lo = samples[int(ITERS * 0.025)]
    hi = samples[min(ITERS - 1, int(ITERS * 0.975))]
    return {
        "mode": mode, "iterations": ITERS, "block": block if mode == "circular_block" else None,
        "observed_trade_mean": observed_trade, "observed_daily_equal_mean": observed_daily,
        "ci95": [lo, hi], "n_dates": len(dates), "n_trades": len(all_vals),
    }


def file_meta(fp):
    p = Path(fp)
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    st = p.stat()
    return {"path": str(p), "size": st.st_size, "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(),
            "sha256": h.hexdigest()}


def main():
    e1 = read_csv(E1)
    comp_raw = json.loads(COMP.read_text(encoding="utf-8"))
    sent = {d: v.get("sent_ma") for d, v in comp_raw.items() if isinstance(v, dict)}
    rows, skipped = [], Counter()
    entry_checks = Counter()
    fallback_diffs = []
    for r in e1:
        code = r["code"].zfill(6)
        days, dates = load30(code)
        day = r["date"]
        if day not in days or days[day]["b10"] is None:
            skipped["missing_exact_entry_1000"] += 1
            continue
        i = dates.index(day)
        entry = days[day]["b10"]["close"]
        if abs(entry - float(r["entry"])) > 1e-8:
            entry_checks["entry_differs_from_e1"] += 1
        else:
            entry_checks["entry_matches_e1"] += 1
        prev_close = entry / (1.0 + float(r["gap10"]))
        temp = fnum(sent.get(r["prev_date"]))
        dev20 = fnum(r["dev20"])
        out = dict(r)
        out.update({"code": code, "temp": temp, "dev20_num": dev20,
                    "open_gap_calc": (days[day]["o"] / prev_close - 1) * 100 if days[day]["o"] else None,
                    "gap_held_calc": days[day]["b10"]["low"] >= prev_close,
                    "amount_available": days[day]["b10"].get("amount") is not None})
        a, aw = legacy_exit(days, dates, i, days[day]["o"], dev20)
        b, bw = legacy_exit(days, dates, i, entry, dev20)
        out["A_ind"], out["A_why"] = a, aw
        out["B_ind"], out["B_why"] = b, bw
        for v in ("C", "E", "D", "F"):
            val, why = live_exit(days, dates, i, entry, temp, dev20, v)
            out[f"{v}_ind"], out[f"{v}_why"] = val, why
        out["e1_ret_num"] = float(r["ret_net"])
        if out["F_ind"] is not None:
            delta = out["F_ind"] - out["e1_ret_num"]
            out["F_minus_e1"] = delta
            if abs(delta) > 0.01:
                fallback_diffs.append({"date": day, "code": code, "delta": delta,
                                       "F": out["F_ind"], "e1": out["e1_ret_num"]})
        rows.append(out)

    orig_summary = json.loads((ORIG / "summary.json").read_text(encoding="utf-8"))
    orig_trades = read_csv(ORIG / "trades.csv")
    orig_cols = {"A_ind": "A_legacy_open", "B_ind": "B_legacy_10am", "C_ind": "C_live_old_10am",
                 "E_ind": "E_tcombo_v1", "D_ind": "D_tcombo_pop05", "F_ind": "F_e1_hold5_recalc",
                 "e1_ret_num": "e1_ret"}
    independent = {}
    report_diff = {}
    for ours, theirs in orig_cols.items():
        stats = desc([r[ours] for r in rows if r.get(ours) is not None])
        independent[ours] = compact(stats)
        old = orig_summary["variants"][theirs]
        report_diff[ours] = {"n_diff": stats["n"] - old["n"],
                             "mean_diff_pp": stats.get("mean", 0) - old.get("mean", 0)}

    drows = [r for r in rows if r.get("D_ind") is not None]
    stats_d = desc([r["D_ind"] for r in drows])
    ci = {mode: bootstrap(drows, "D_ind", mode=mode)
          for mode in ("trade_cluster", "daily_cluster", "circular_block")}

    periods = {}
    all_dates = sorted({r["date"] for r in drows})
    cut_last5 = all_dates[-5]
    period_defs = {
        "jul_sep": lambda d: d < "2026-10-01",
        "oct_dec": lambda d: d >= "2026-10-01",
        "through_dec18": lambda d: d <= "2026-12-18",
        "exclude_last_5_entry_dates": lambda d: d < cut_last5,
        "before_dec20": lambda d: d < "2026-12-20",
        "dec20_onward": lambda d: d >= "2026-12-20",
    }
    for name, pred in period_defs.items():
        rr = [r for r in drows if pred(r["date"])]
        periods[name] = compact(desc([r["D_ind"] for r in rr]))
        periods[name]["date_range"] = [min((r["date"] for r in rr), default=None),
                                       max((r["date"] for r in rr), default=None)]

    monthly = {}
    for m in sorted({r["date"][:7] for r in drows}):
        monthly[m] = compact(desc([r["D_ind"] for r in drows if r["date"].startswith(m)]))
    recent_daily = []
    for d in sorted({r["date"] for r in drows})[-12:]:
        rr = [r for r in drows if r["date"] == d]
        recent_daily.append({"date": d, **compact(desc([r["D_ind"] for r in rr]))})

    vals = np.asarray([r["D_ind"] for r in drows], dtype=float)
    order = np.argsort(vals)
    robustness = {
        "drop_best_1pct_mean": float(np.delete(vals, order[-max(1, len(vals)//100):]).mean()),
        "drop_worst_1pct_mean": float(np.delete(vals, order[:max(1, len(vals)//100)]).mean()),
        "winsor_5_95_mean": float(np.clip(vals, np.quantile(vals, .05), np.quantile(vals, .95)).mean()),
        "trim_5pct_each_tail_mean": float(np.sort(vals)[int(len(vals)*.05):int(len(vals)*.95)].mean()),
        "positive_contribution_sum": float(vals[vals > 0].sum()),
        "negative_contribution_sum": float(vals[vals < 0].sum()),
    }
    sensitivity = {}
    for bp in (0, 10, 20, 40, 62.172, 100):
        sensitivity[f"extra_roundtrip_{bp}_bp"] = float(vals.mean() - bp / 100.0)

    mismatch_vs_saved = Counter()
    max_saved_delta = 0.0
    saved_map = {(r["date"], r["code"].zfill(6)): r for r in orig_trades}
    for r in rows:
        old = saved_map.get((r["date"], r["code"]))
        if not old:
            mismatch_vs_saved["missing_saved_row"] += 1
            continue
        for ours, theirs in orig_cols.items():
            if r.get(ours) is None and old.get(theirs) in (None, ""):
                continue
            ov = fnum(old.get(theirs))
            if r.get(ours) is None or ov is None:
                mismatch_vs_saved[f"{ours}_presence_diff"] += 1
                continue
            delta = abs(r[ours] - ov)
            max_saved_delta = max(max_saved_delta, delta)
            if delta > 0.001:  # saved trades.csv is rounded to 4 decimals
                mismatch_vs_saved[f"{ours}_delta_gt_0.001pp"] += 1

    gate_audit = {
        "n": len(rows),
        "gap_not_held_at_1000": sum(not r["gap_held_calc"] for r in rows),
        "open_gap_gt_8pct": sum(r["open_gap_calc"] is not None and r["open_gap_calc"] > 8 for r in rows),
        "entry_amount_available": sum(r["amount_available"] for r in rows),
        "entry_amount_unavailable": sum(not r["amount_available"] for r in rows),
        "duplicate_code_dates": len(rows) - len({(r["date"], r["code"]) for r in rows}),
    }

    live_summary = json.loads((LIVE / "summary.json").read_text(encoding="utf-8"))
    live_closed = read_csv(LIVE / "closed_attribution.csv")
    current_closed = [float(r["actual_ret"]) for r in live_closed if r["period"] == "tcombo_pop05"]
    current_open = [float(r["ret_pct"]) for r in live_summary["open_positions"]
                    if (r.get("entry_date") or "") >= "2026-12-20"]
    live_check = {
        "closed_by_version": {k: compact(desc([float(r["actual_ret"]) for r in live_closed if r["period"] == k]))
                              for k in ("legacy", "tcombo_v1", "tcombo_pop05")},
        "current_open_marks_not_final": compact(desc(current_open)),
        "current_closed_plus_open_marks_not_final": compact(desc(current_closed + current_open)),
        "all_open_marks_not_final": compact(desc([float(r["ret_pct"]) for r in live_summary["open_positions"]])),
        "fills": live_summary["fills"],
        "entry_timing": live_summary["entry_timing"],
    }

    top_f_diffs = sorted(fallback_diffs, key=lambda x: abs(x["delta"]), reverse=True)[:15]
    result = {
        "review_id": "OSC-EXPECTANCY-INDEPENDENT-REVIEW-1",
        "generated_at": datetime.now().isoformat(),
        "source_files": [file_meta(p) for p in (E1, ORIG / "summary.json", ORIG / "trades.csv",
                                                LIVE / "summary.json", LIVE / "closed_attribution.csv")],
        "sample": {"e1_rows": len(e1), "independent_rows": len(rows), "skipped": dict(skipped),
                   "entry_checks": dict(entry_checks)},
        "independent_variants": independent,
        "difference_from_report_summary": report_diff,
        "rounded_saved_trades_comparison": {"counts": dict(mismatch_vs_saved),
                                             "max_abs_delta_pp_including_rounding": max_saved_delta},
        "raw_order_issues": dict(RAW_ORDER_ISSUES),
        "amount_field_scan_on_loaded_days": dict(AMOUNT_FIELDS),
        "D_distribution": compact(stats_d),
        "D_confidence_intervals": ci,
        "D_periods": periods,
        "D_monthly": monthly,
        "D_recent_daily": recent_daily,
        "D_robustness": robustness,
        "D_cost_sensitivity": sensitivity,
        "F_minus_e1": {**compact(desc(fallback_diffs and [x["delta"] for x in fallback_diffs] or [0])),
                       "n_abs_gt_0.01pp": len(fallback_diffs), "largest": top_f_diffs},
        "production_gate_audit_of_report_sample": gate_audit,
        "live_check": live_check,
        "limitations": [
            "复算沿用报告的非生产E1样本，仅验证其内部算术及敏感性，不把修正CI解释为生产真实收益区间。",
            "30分钟缓存多数缺amount，无法完整重放生产VWAP门槛。",
            "当前未平仓按12-25收盘标记，不是最终收益，不与闭合样本混作正式绩效。",
        ],
    }
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({
        "sample": result["sample"], "variants": independent,
        "D_CI": ci, "D_periods": periods, "D_robustness": robustness,
        "cost_sensitivity": sensitivity, "gate_audit": gate_audit,
        "F_minus_e1_n": len(fallback_diffs), "raw_order_issues": dict(RAW_ORDER_ISSUES),
        "live_current": live_check["current_closed_plus_open_marks_not_final"],
        "output": str(OUT),
    }, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
