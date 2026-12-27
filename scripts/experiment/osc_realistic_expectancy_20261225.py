# -*- coding: utf-8 -*-
"""OSC 真实口径期望重算：10:00 入场 + 30 分钟退出，拆解“追价/早盘路径”与卖侧口径。

样本：t_io/validation/osc_sent_down_shallow_1/e1_trades.csv（2026-07-01~2026-12-22，444 个 top4 信号，
     10:00 入场；30 分钟数据覆盖 2026-07-17 起）。用 tushare_mins 30min 原始价构造逐日 OHLC（raw，
     与 10:00 价同口径），重算多种口径：
  A legacy_open_target : D 开盘入场 + 旧回测出场（D+1 全天高>=+3%→目标价成交，SL5只深，D+5）
  B legacy_10am_target : D 10:00 入场 + 同上旧回测出场（只改入场口径）
  C live_old_10am      : D 10:00 入场 + 旧实盘出场（早盘09:30-10:00高>=+3%→10:00收盘价；5日/SL5只深）
  D tcombo_pop05       : D 10:00 入场 + 现行生产 Tcombo（pop -0.5%；弱<=40:3日/-3%普适；中:5日/-5%只深；强>60:5日/-5%只深）
  E tcombo_v1          : 11-26~12-19 旧 Tcombo（弱 pop2%/3日/-3%普适；中 pop3%；强 pop5%）
  F e1_hold5           : E1 脚本口径（pop-0.5%、5日、无止损；= e1_trades.ret_net 复核）
并输出 gap10 / open_gap / 追价(premium=c1000/open-1) / 早盘回落(c1000/h1000-1) / 温度 / 月份 分桶期望。

输出 t_io/validation/osc_realistic_expectancy_1/{summary.json,trades.csv,buckets.csv,run.log}
"""
from __future__ import annotations

import collections
import csv
import glob
import json
import math
import random
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
E1_FP = ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1" / "e1_trades.csv"
MINS = ROOT / "t_io" / "cache" / "tushare_mins"
COMP_FP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
OUT = ROOT / "t_io" / "validation" / "osc_realistic_expectancy_1"
FEE_BUY, FEE_SELL = 0.0000954, 0.0005954
SEED = 20261225


def net(b, s):
    return (s * (1 - FEE_SELL) - b * (1 + FEE_BUY)) / b * 100.0


_K30 = {}


def load_code_30(code):
    """从 tushare_mins 30min 构造逐日 raw OHLC + 10:00 棒。"""
    if code in _K30:
        return _K30[code]
    days = {}
    suf = ".SH" if code[:1] in ("6", "9") else ".SZ"
    for fp in glob.glob(str(MINS / f"{code}.{suf[1:]}_30min.json")):
        try:
            x = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        for r in (x.get("rows") or []):
            t = str(r.get("time") or "")
            if len(t) < 16:
                continue
            day, hm = t[:10], t[11:16]
            d = days.setdefault(day, {"o": None, "h": None, "l": None, "c": None, "bars": []})
            try:
                o, h, l, c = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
            except Exception:
                continue
            if d["o"] is None:
                d["o"] = o
            d["h"] = h if d["h"] is None else max(d["h"], h)
            d["l"] = l if d["l"] is None else min(d["l"], l)
            d["c"] = c
            d["bars"].append((hm, o, h, l, c))
    out = {}
    for day, d in days.items():
        bar10 = None
        for hm, o, h, l, c in d["bars"]:
            if hm == "10:00":
                bar10 = {"h": h, "l": l, "c": c}
                break
        if bar10 is None and d["bars"]:
            hm, o, h, l, c = d["bars"][0]
            bar10 = {"h": h, "l": l, "c": c}
        out[day] = {"o": d["o"], "h": d["h"], "l": d["l"], "c": d["c"],
                    "h1000": bar10["h"] if bar10 else None,
                    "l1000": bar10["l"] if bar10 else None,
                    "c1000": bar10["c"] if bar10 else None}
    _K30[code] = out
    return out


def legacy_exit(days, i, entry, deep):
    """旧回测出场：D+1 全天高>=entry*1.03 → max(target, open)；SL5只深；D+5 close。"""
    for hold in range(1, 6):
        j = i + hold
        if j >= len(days):
            return None
        d = days[j]
        if d["h"] is not None and d["h"] >= entry * 1.03:
            return net(entry, max(entry * 1.03, d["o"] if d["o"] else entry * 1.03)), "pop_sell"
        if deep and d["c"] is not None and d["c"] < entry * 0.95:
            return net(entry, d["c"]), "sl5_deep"
        if hold == 5:
            return net(entry, d["c"]), "horizon_expired"
    return None


def live_rule_exit(days, i, entry, temp, dev20, pop, hold_days, stop_pct, stop_univ, deep_only):
    deep = dev20 is not None and dev20 < -0.07
    for hold in range(1, hold_days + 1):
        j = i + hold
        if j >= len(days):
            return None, None
        d = days[j]
        if hold == 1:
            h1000 = d.get("h1000")
            if h1000 is not None and h1000 >= entry * (1 + pop):
                c1000 = d.get("c1000")
                if c1000 is None:
                    return None, None
                return net(entry, c1000), "pop_sell"
        cj = d.get("c")
        if cj is None:
            return None, None
        if hold >= hold_days:
            return net(entry, cj), "horizon_expired"
        if (stop_univ or (deep_only and deep)) and cj < entry * (1 - stop_pct):
            return net(entry, cj), "sl5_deep"
    return None, None


def tcombo_params(version, temp):
    if version == "tcombo_pop05":
        if temp is not None and temp <= 40:
            return -0.005, 3, 0.03, True, False
        return -0.005, 5, 0.05, False, True
    if version == "tcombo_v1":
        if temp is not None and temp <= 40:
            return 0.02, 3, 0.03, True, False
        if temp is not None and temp > 60:
            return 0.05, 5, 0.05, False, True
        return 0.03, 5, 0.05, False, True
    raise ValueError(version)


def e1_hold5_exit(days, i, entry, dev20):
    # E1: pop -0.005; hold 5; 无止损
    return live_rule_exit(days, i, entry, None, dev20, -0.005, 5, 0.05, False, False)


def cluster_boot_ci(vals_by_date, iters=3000, seed=SEED):
    dates = sorted(vals_by_date)
    if not dates:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(iters):
        s = 0.0; n = 0
        for d in rng.choices(dates, k=len(dates)):
            v = vals_by_date[d]
            s += v; n += 1
        means.append(s / n)
    means.sort()
    obs = statistics.mean(vals_by_date[d] for d in dates)
    return {"mean": obs, "ci95_low": means[int(len(means) * 0.025)],
            "ci95_high": means[min(len(means) - 1, int(len(means) * 0.975))],
            "n_dates": len(dates)}


def agg(rows, key):
    vals = [r[key] for r in rows if r.get(key) is not None]
    if not vals:
        return {"n": 0}
    by_date = collections.defaultdict(list)
    for r in rows:
        if r.get(key) is not None:
            by_date[r["date"]].append(r[key])
    date_means = {d: statistics.mean(v) for d, v in by_date.items()}
    ci = cluster_boot_ci(date_means)
    return {
        "n": len(vals), "days": len(by_date),
        "mean": statistics.mean(vals), "median": statistics.median(vals),
        "win_rate": sum(1 for v in vals if v > 0) / len(vals) * 100.0,
        "min": min(vals), "max": max(vals),
        "cluster_ci95": [ci["ci95_low"], ci["ci95_high"]] if ci else None,
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    comp_raw = json.loads(COMP_FP.read_text(encoding="utf-8"))
    sent = {d: v.get("sent_ma") for d, v in comp_raw.items() if isinstance(v, dict)}
    with E1_FP.open(encoding="utf-8-sig", newline="") as f:
        e1 = list(csv.DictReader(f))
    rows = []
    skipped = collections.Counter()
    for r in e1:
        code = r["code"].zfill(6)
        day = r["date"]
        prev_date = r["prev_date"]
        days_map = load_code_30(code)
        if day not in days_map or days_map[day].get("c1000") is None:
            skipped["missing_entry_bar"] += 1
            continue
        # 逐日序列（只取该票 30min 有的日期，与本票交易日一致）
        dates = sorted(days_map)
        try:
            i = dates.index(day)
        except ValueError:
            skipped["entry_date_missing"] += 1
            continue
        days = [days_map[d] for d in dates]
        entry_1000 = days_map[day]["c1000"]
        open_d = days_map[day]["o"]
        prev_close = (days_map.get(prev_date) or {}).get("c")
        if not prev_close:
            prev_close = entry_1000 / (1 + float(r["gap10"])) if float(r["gap10"]) != -1 else None
        temp = sent.get(prev_date)
        dev20 = float(r["dev20"]) if r.get("dev20") not in (None, "") else None
        row = {
            "date": day, "code": code, "board": r["board"], "temp": temp,
            "dev20": dev20, "gap10": float(r["gap10"]) * 100.0,
            "open_gap": (open_d / prev_close - 1) * 100 if (open_d and prev_close) else None,
            "chase": (entry_1000 / open_d - 1) * 100 if (open_d) else None,
            "h1000_ret": ((days_map[day]["h1000"] / prev_close - 1) * 100
                          if days_map[day].get("h1000") and prev_close else None),
            "l1000_ret": ((days_map[day]["l1000"] / prev_close - 1) * 100
                          if days_map[day].get("l1000") and prev_close else None),
            "fade": ((entry_1000 / days_map[day]["h1000"] - 1) * 100
                     if days_map[day].get("h1000") else None),
            "e1_ret": float(r["ret_net"]),
            "e1_exit": r.get("exit"),
            "d0_ret": float(r["d0_ret"]) if r.get("d0_ret") not in (None, "") else None,
            "d1_1000_ret": float(r["d1_1000_ret"]) if r.get("d1_1000_ret") not in (None, "") else None,
            "prev_comp": float(r["prev_comp"]) if r.get("prev_comp") not in (None, "") else None,
        }
        # A: legacy D-open entry + legacy exit
        if i + 1 < len(days) and days[i].get("o"):
            a = legacy_exit(days, i, days[i]["o"], dev20)
            row["A_legacy_open"] = a[0] if a else None
            row["A_exit"] = a[1] if a else None
        else:
            row["A_legacy_open"] = None; row["A_exit"] = None
        # B: 10:00 entry + legacy exit
        b = legacy_exit(days, i, entry_1000, dev20)
        row["B_legacy_10am"] = b[0] if b else None
        row["B_exit"] = b[1] if b else None
        # C: 10:00 entry + old live pop3/morning-10:00-close/5日/SL5只深
        c = live_rule_exit(days, i, entry_1000, temp, dev20, 0.03, 5, 0.05, False, True)
        row["C_live_old_10am"] = c[0]; row["C_exit"] = c[1]
        # E: tcombo_v1
        ep = tcombo_params("tcombo_v1", temp)
        ev = live_rule_exit(days, i, entry_1000, temp, dev20, *ep)
        row["E_tcombo_v1"] = ev[0]; row["E_exit"] = ev[1]
        # D: current tcombo_pop05
        dp = tcombo_params("tcombo_pop05", temp)
        dv = live_rule_exit(days, i, entry_1000, temp, dev20, *dp)
        row["D_tcombo_pop05"] = dv[0]; row["D_exit"] = dv[1]
        # F: e1 hold5 recompute
        fv = e1_hold5_exit(days, i, entry_1000, dev20)
        row["F_e1_hold5_recalc"] = fv[0]; row["F_exit"] = fv[1]
        rows.append(row)

    # 汇总
    variants = ["A_legacy_open", "B_legacy_10am", "C_live_old_10am",
                "E_tcombo_v1", "D_tcombo_pop05", "F_e1_hold5_recalc", "e1_ret"]
    summary = {"research_id": "OSC-REALISTIC-EXPECTANCY-1", "date": "2026-12-25",
               "sample": {"n_signals": len(rows), "n_dates": len({r['date'] for r in rows}),
                          "date_range": [min(r['date'] for r in rows), max(r['date'] for r in rows)],
                          "skipped": dict(skipped)},
               "variants": {}, "by_month": {}, "buckets": {}, "checks": {}}
    for v in variants:
        summary["variants"][v] = agg(rows, v)
    # 逐笔差值分解
    def mean_diff(k1, k2):
        vals = [r[k1] - r[k2] for r in rows if r.get(k1) is not None and r.get(k2) is not None]
        return statistics.mean(vals) if vals else None
    summary["checks"] = {
        "mean_A_minus_B_entry_timing": mean_diff("A_legacy_open", "B_legacy_10am"),
        "mean_B_minus_C_exit_convention_pop3": mean_diff("B_legacy_10am", "C_live_old_10am"),
        "mean_C_minus_D_rule_v1_to_pop05": mean_diff("C_live_old_10am", "D_tcombo_pop05"),
        "mean_E1_recalc_minus_e1_col": mean_diff("F_e1_hold5_recalc", "e1_ret"),
        "chase_premium_mean_pct": statistics.mean(r["chase"] for r in rows if r["chase"] is not None),
        "chase_premium_median_pct": statistics.median(r["chase"] for r in rows if r["chase"] is not None),
        "open_gap_mean_pct": statistics.mean(r["open_gap"] for r in rows if r["open_gap"] is not None),
        "gap10_mean_pct": statistics.mean(r["gap10"] for r in rows),
    }
    # 月度
    for m in sorted({r["date"][:7] for r in rows}):
        rs = [r for r in rows if r["date"].startswith(m)]
        summary["by_month"][m] = {v: agg(rs, v)["mean"] for v in ("A_legacy_open", "B_legacy_10am",
                                                                  "C_live_old_10am", "D_tcombo_pop05",
                                                                  "E_tcombo_v1", "e1_ret")}
        summary["by_month"][m]["n"] = len(rs)

    # 分桶函数
    def bucket_of(val, edges):
        if val is None:
            return None
        for name, lo, hi in edges:
            if lo <= val < hi:
                return name
        return edges[-1][0]

    BUCKETS = {
        "open_gap": [("0~1%", 0, 1), ("1~2%", 1, 2), ("2~3%", 2, 3), ("3~5%", 3, 5), ("5~8%", 5, 99)],
        "gap10": [("0~1%", 0, 1), ("1~2%", 1, 2), ("2~3%", 2, 3), ("3~5%", 3, 5), ("5~8%", 5, 99)],
        "chase": [("<=0", -99, 0.0001), ("0~1%", 0.0001, 1), ("1~3%", 1, 3),
                  ("3~5%", 3, 5), ("5~8%", 5, 8), (">8%", 8, 999)],
        "fade": [("<=-5%", -99, -5), ("-5~-3%", -5, -3), ("-3~-1.5%", -3, -1.5),
                 ("-1.5~-0.5%", -1.5, -0.5), (">-0.5%", -0.5, 999)],
        "temp": [("weak<=40", -999, 40.0001), ("mid40~60", 40.0001, 60.0001), ("hot>60", 60.0001, 999)],
    }
    b_rows = []
    for bname, edges in BUCKETS.items():
        groups = collections.defaultdict(list)
        for r in rows:
            key = bucket_of(r.get(bname), edges)
            if key is not None:
                groups[key].append(r)
        summary["buckets"][bname] = {}
        for key in [e[0] for e in edges]:
            rs = groups.get(key) or []
            if not rs:
                continue
            st = {v: agg(rs, v) for v in ("A_legacy_open", "B_legacy_10am", "C_live_old_10am",
                                           "E_tcombo_v1", "D_tcombo_pop05", "e1_ret")}
            summary["buckets"][bname][key] = st
            for v in st:
                if st[v].get("n"):
                    b_rows.append({"bucket": bname, "group": key, "variant": v,
                                   "n": st[v]["n"], "days": st[v]["days"],
                                   "mean_ret": round(st[v]["mean"], 4),
                                   "win_rate": round(st[v]["win_rate"], 2),
                                   "median": round(st[v]["median"], 4),
                                   "ci_low": round(st[v]["cluster_ci95"][0], 4),
                                   "ci_high": round(st[v]["cluster_ci95"][1], 4)})

    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    with (OUT / "trades.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["date", "code", "board", "temp", "dev20", "gap10", "open_gap", "chase",
                  "fade", "h1000_ret", "l1000_ret", "d0_ret", "d1_1000_ret",
                  "A_legacy_open", "A_exit", "B_legacy_10am", "B_exit",
                  "C_live_old_10am", "C_exit", "E_tcombo_v1", "E_exit",
                  "D_tcombo_pop05", "D_exit", "F_e1_hold5_recalc", "F_exit", "e1_ret", "e1_exit"]
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()})
    with (OUT / "buckets.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["bucket", "group", "variant", "n", "days", "mean_ret", "win_rate",
                  "median", "ci_low", "ci_high"]
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(b_rows)

    # 控制台摘要
    print("== sample ==", summary["sample"])
    print("\n== variants ==")
    for v in variants:
        s = summary["variants"][v]
        ci = s.get("cluster_ci95") or [None, None]
        print(f"{v:22s} n={s['n']:3d} mean={s['mean']:+.3f}% med={s['median']:+.3f}% "
              f"win={s['win_rate']:.1f}% CI=[{ci[0]:+.2f},{ci[1]:+.2f}]"
              if s.get('n') else f"{v}: n=0")
    print("\n== comparison checks ==")
    for k, v in summary["checks"].items():
        print(k, round(v, 3) if isinstance(v, float) else v)
    print("\n== by month (D=tcombo_pop05, A=legacy_open) ==")
    for m, d in summary["by_month"].items():
        print(m, {k: (round(v, 2) if isinstance(v, float) else v) for k, v in d.items()})
    print("\n== key buckets (D_tcombo_pop05 / A_legacy_open) ==")
    for bname in ("open_gap", "chase", "fade", "temp"):
        print(f"-- {bname} --")
        for g, st in summary["buckets"].get(bname, {}).items():
            print(f"  {g:10s} n={st['D_tcombo_pop05']['n']:3d} "
                  f"D={st['D_tcombo_pop05']['mean']:+.2f}% "
                  f"C={st['C_live_old_10am']['mean'] if st['C_live_old_10am'].get('mean') is not None else 0:+.2f}% "
                  f"A={st['A_legacy_open']['mean'] if st['A_legacy_open'].get('mean') is not None else 0:+.2f}% "
                  f"F={st['e1_ret']['mean'] if st['e1_ret'].get('mean') is not None else 0:+.2f}%")


if __name__ == "__main__":
    main()
