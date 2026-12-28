# -*- coding: utf-8 -*-
"""主升浪 V0.11：comp 滞回 / 5 日趋势确认，降低 2020 类 whipsaw。

背景（2026-12-28）：
  V0.10 用全A日线重建 comp（与正式 comp r=0.9972，阈值45一致率97.3%），
  在 2019-2026 长历史上：S1+comp45 全周期 +237.6% / MDD -19.25% vs S1 基线 +84.0% / -37.0%；
  2019-2022 新样本外 +53.6% vs +40.4%、回撤 -19.3% vs -31.6%，但严格日收益差 CI 闸门未过，
  且 2020 年 comp45 -5.3% vs 基线 +13.4%（阈值反复穿越、10 次进出）。
  本轮预注册检验两个降 whipsaw 的机制，不调其他参数：
    1. 滞回：入场 comp≥45，退出条件放宽为 comp≤40（或 ≤35），不再一跌破45就卖；
    2. 5日趋势确认：入场要求 S1 且 comp≥45 且 comp[t] > comp[t-5]；
    3. 组合：入场 45 + 5日上升，退出 ≤40。
  同时保留 V0.10 的 comp45（45入/<45退）与 S1 基线作对照。

预注册闸门（相对于 S1 基线，与 V0.10 相同）：
  训练 2019–2022 与检验 2023–2026 两段均满足：
  (a) 总收益 > 基线；(b) 最大回撤不差于基线；(c) 日收益差月份聚类 bootstrap 95% CI 下限 > 0。
  另报告相对 V0.10 comp45 的日收益差 CI，用于判断是否真的降低 whipsaw。
  仅研究，零生产改动。

输入：t_io/validation/main_wave_v10_comp_history_20261228/{ew_daily_returns.csv,comp_synth_2018_2026.csv}
输出：t_io/validation/main_wave_v11_comp_hysteresis_20261228/
      preregister.json, daily_sim_results.csv, yearly_returns.csv,
      arm_compare_vs_base.csv, arm_compare_vs_comp45.csv, trades_all.csv, summary.json
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
V10 = ROOT / "t_io" / "validation" / "main_wave_v10_comp_history_20261228"
OUT = ROOT / "t_io" / "validation" / "main_wave_v11_comp_hysteresis_20261228"
SIDE = 0.0013454
SEED = 20261228
BOOT_N = 1000


def month_ci(values: np.ndarray, months: np.ndarray, seed: int = SEED, n_boot: int = BOOT_N):
    values = np.asarray(values, dtype=float)
    months = np.asarray(months, dtype=object)
    ok = np.isfinite(values)
    values, months = values[ok], months[ok]
    if len(values) == 0:
        return math.nan, math.nan, 0
    codes, uniq = pd.factorize(pd.Series(months))
    M = len(uniq)
    if M < 3:
        return math.nan, math.nan, int(M)
    sums = np.bincount(codes, weights=values, minlength=M)
    cnts = np.bincount(codes, minlength=M).astype(float)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, M, size=(n_boot, M))
    sb = sums[idx].sum(axis=1)
    cb = cnts[idx].sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        boot = sb / cb
    boot = boot[np.isfinite(boot)]
    if len(boot) < 50:
        return math.nan, math.nan, int(M)
    return float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975)), int(M)


def sim_arm(dates, R, S1, comp_vals, comp_map, *, start_date, end_date, H=20,
            entry_X=None, entry_trend5=False, exit_X=None, exit_le=False):
    """日度 close-to-close 仓位状态机，返回 eq/act/trades。R[j]=close[j]->close[j+1]。"""
    idxs = np.nonzero((dates >= start_date) & (dates <= end_date))[0]
    si, ei = int(idxs[0]), int(idxs[-1])
    n = ei - si + 1
    eq = np.ones(n + 1)
    act = np.zeros(n)
    pos = False
    hold = 0
    trades = []
    entry_t = None
    entry_eq = None
    for k, t in enumerate(range(si, ei + 1)):
        # day t return = close[t-1] -> close[t] = R[t-1]
        if pos:
            r = float(R[t - 1]) if t - 1 >= 0 and np.isfinite(R[t - 1]) else 0.0
            eq[k + 1] = eq[k] * (1.0 + r)
            act[k] = 1.0
            hold += 1
        else:
            eq[k + 1] = eq[k]
        c = comp_map.get(dates[t])
        c_ok = c is not None and np.isfinite(c)
        if pos:
            exit_now = False
            if exit_X is not None:
                if not c_ok:
                    exit_now = True
                elif exit_le:
                    exit_now = c <= exit_X
                else:
                    exit_now = c < exit_X
            if hold >= H:
                exit_now = True
            if exit_now:
                eq[k + 1] *= (1.0 - SIDE)
                trades.append({
                    "entry_date": dates[entry_t], "exit_date": dates[t],
                    "hold_days": int(t - entry_t),
                    "net_return_pct": float((eq[k + 1] / entry_eq - 1.0) * 100.0),
                })
                pos = False; hold = 0; entry_t = None; entry_eq = None
                continue
        else:
            entry_ok = bool(S1[t])
            if entry_ok and entry_X is not None:
                entry_ok = bool(c_ok and c >= entry_X)
            if entry_ok and entry_trend5:
                if t - 5 < 0 or not c_ok:
                    entry_ok = False
                else:
                    c5 = comp_vals[t - 5]
                    entry_ok = bool(np.isfinite(c5) and c > c5)
            if entry_ok:
                eq[k + 1] *= (1.0 - SIDE)
                pos = True; hold = 0; entry_t = t; entry_eq = eq[k + 1]
    return {"eq": eq, "act": act, "trades": trades, "si": si, "ei": ei}


def metrics(eq, act):
    total = (eq[-1] / eq[0] - 1.0) * 100.0
    peak = np.maximum.accumulate(eq)
    mdd = float(np.min(eq / peak - 1.0) * 100.0)
    rr = eq[1:] / eq[:-1] - 1.0
    sharpe = float(rr.mean() / rr.std() * math.sqrt(252.0)) if rr.std() > 0 else 0.0
    cagr = ((eq[-1] / eq[0]) ** (252.0 / max(len(act), 1)) - 1.0) * 100.0 if eq[-1] > 0 else math.nan
    return {"total_pct": total, "cagr_pct": cagr, "mdd_pct": mdd, "sharpe": sharpe,
            "in_mkt_pct": float(act.mean() * 100.0) if len(act) else math.nan}


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    daily = pd.read_csv(V10 / "ew_daily_returns.csv")
    syn = pd.read_csv(V10 / "comp_synth_2018_2026.csv")
    dates = daily["date"].astype(str).to_numpy()
    T = len(dates)
    S1 = daily["S1"].astype(int).astype(bool).to_numpy()
    # R[j] = close[j]->close[j+1] = saved r_daily_pct 的后一天
    rpct = daily["r_daily_pct"].to_numpy(dtype=float)
    R = np.concatenate([rpct[1:] / 100.0, [0.0]])
    comp_series = pd.to_numeric(daily["comp_syn"], errors="coerce")
    comp_vals = comp_series.to_numpy(dtype=float)
    comp_map = {str(d): (float(v) if np.isfinite(v) else None) for d, v in zip(dates, comp_vals)}
    print(f"[load] {T} days S1={int(S1.sum())} comp_valid={int(np.isfinite(comp_vals).sum())}", flush=True)

    ARMS = {
        "base_S1": dict(entry_X=None, entry_trend5=False, exit_X=None, exit_le=False, H=20),
        "comp45_ref": dict(entry_X=45.0, entry_trend5=False, exit_X=45.0, exit_le=False, H=20),
        "hyst_45_40_H20": dict(entry_X=45.0, entry_trend5=False, exit_X=40.0, exit_le=True, H=20),
        "hyst_45_35_H20": dict(entry_X=45.0, entry_trend5=False, exit_X=35.0, exit_le=True, H=20),
        "hyst_45_40_nocap": dict(entry_X=45.0, entry_trend5=False, exit_X=40.0, exit_le=True, H=10**9),
        "trend5_45_H20": dict(entry_X=45.0, entry_trend5=True, exit_X=45.0, exit_le=False, H=20),
        "trend5_hyst45_40_H20": dict(entry_X=45.0, entry_trend5=True, exit_X=40.0, exit_le=True, H=20),
        "trend5_45_nocap": dict(entry_X=45.0, entry_trend5=True, exit_X=45.0, exit_le=False, H=10**9),
        "trend5_hyst_45_40_nocap": dict(entry_X=45.0, entry_trend5=True, exit_X=40.0, exit_le=True, H=10**9),
    }
    START, END = "2019-01-02", "2026-12-25"
    prereg = {
        "schema": "main-wave-v11-comp-hysteresis-preregister",
        "date": "2026-12-28",
        "question": "comp 滞回/5日趋势确认能否降低 V0.10 comp45 的 whipsaw，并通过两段闸门",
        "arms": list(ARMS.keys()),
        "arm_defs": ARMS,
        "primary_candidates": ["hyst_45_40_H20", "trend5_hyst45_40_H20"],
        "gate_vs_base": "both train 2019-2022 & test 2023-2026: total > base_S1, MDD >= base_S1, daily diff CI95 low > 0 (cluster month bootstrap 1000, seed 20261228)",
        "secondary": "vs comp45_ref daily diff CI; yearly returns especially 2020; all arms reported; no threshold tuning",
        "data": "V0.10 synthetic comp (all-A daily reconstruction; validated r=0.9972 vs official comp)",
    }
    (OUT / "preregister.json").write_text(json.dumps(prereg, ensure_ascii=False, indent=2), encoding="utf-8")

    results = {}
    rows = []
    yearly = []
    trade_rows = []
    for name, kw in ARMS.items():
        r = sim_arm(dates, R, S1, comp_vals, comp_map, start_date=START, end_date=END, **kw)
        results[name] = r
        met = metrics(r["eq"], r["act"])
        tr = r["trades"]
        rows.append({
            "arm": name, "n_days": r["ei"] - r["si"] + 1, "trades": len(tr),
            "trade_win_pct": (float(np.mean([x["net_return_pct"] > 0 for x in tr])) * 100.0) if tr else math.nan,
            "trade_mean_net_pct": float(np.mean([x["net_return_pct"] for x in tr])) if tr else math.nan,
            "trade_median_net_pct": float(np.median([x["net_return_pct"] for x in tr])) if tr else math.nan,
            "trade_avg_hold": float(np.mean([x["hold_days"] for x in tr])) if tr else math.nan,
            **met,
        })
        for y in range(2019, 2027):
            ks = [k for k, t in enumerate(range(r["si"], r["ei"] + 1)) if dates[t].startswith(str(y))]
            if not ks:
                continue
            e = r["eq"][ks[0]:ks[-1] + 2]
            a = r["act"][ks[0]:ks[-1] + 1]
            peak = np.maximum.accumulate(e)
            yearly.append({
                "arm": name, "year": y,
                "return_pct": float((e[-1] / e[0] - 1.0) * 100.0),
                "mdd_pct": float(np.min(e / peak - 1.0) * 100.0),
                "in_mkt_pct": float(a.mean() * 100.0),
                "trades": int(sum(1 for x in tr if x["exit_date"].startswith(str(y)))),
            })
        for x in tr:
            trade_rows.append({"arm": name, **x})
    resdf = pd.DataFrame(rows)
    resdf.to_csv(OUT / "daily_sim_results.csv", index=False, encoding="utf-8-sig")
    ydf = pd.DataFrame(yearly)
    ydf.to_csv(OUT / "yearly_returns.csv", index=False, encoding="utf-8-sig")
    trdf = pd.DataFrame(trade_rows)
    trdf.to_csv(OUT / "trades_all.csv", index=False, encoding="utf-8-sig")
    print("\n[results]\n", resdf.round(2).to_string(index=False), flush=True)
    print("\n[yearly comp45/hyst/trend]\n",
          ydf[ydf.arm.isin(["base_S1", "comp45_ref", "hyst_45_40_H20", "trend5_45_H20", "trend5_hyst45_40_H20"])]
          .pivot(index="year", columns="arm", values="return_pct").round(2).to_string(), flush=True)

    def compare_vs(base_name, target_name, d0, d1, pname):
        ra, rb = results[target_name], results[base_name]
        assert ra["si"] == rb["si"] and ra["ei"] == rb["ei"]
        dts = dates[ra["si"]:ra["ei"] + 1]
        mask = (dts >= d0) & (dts <= d1)
        da = ra["eq"][1:] / ra["eq"][:-1] - 1.0
        db = rb["eq"][1:] / rb["eq"][:-1] - 1.0
        diff = (da - db)[mask]
        months = np.array([str(x)[:7] for x in dts[mask]], dtype=object)
        lo, hi, nm = month_ci(diff, months)
        idx = np.nonzero(mask)[0]
        k0, k1 = int(idx[0]), int(idx[-1])
        def sub(r):
            e = r["eq"][k0:k1 + 2]
            peak = np.maximum.accumulate(e)
            return (float((e[-1] / e[0] - 1.0) * 100.0), float(np.min(e / peak - 1.0) * 100.0),
                    float(r["act"][k0:k1 + 1].mean() * 100.0))
        ta, ma, ia = sub(ra)
        tb, mb, ib = sub(rb)
        return {
            "target": target_name, "base": base_name, "period": pname, "n_days": int(mask.sum()),
            "target_total_pct": ta, "base_total_pct": tb,
            "target_mdd_pct": ma, "base_mdd_pct": mb,
            "target_in_mkt_pct": ia, "base_in_mkt_pct": ib,
            "mean_daily_diff_pct": float(diff.mean() * 100.0),
            "diff_ci_lo_pct": lo * 100.0 if np.isfinite(lo) else math.nan,
            "diff_ci_hi_pct": hi * 100.0 if np.isfinite(hi) else math.nan,
            "diff_months": nm,
        }

    periods = [("full", "2019-01-02", "2026-12-25"), ("train", "2019-01-02", "2022-12-31"),
               ("test", "2023-01-02", "2026-12-25"), ("v07_window", "2023-10-11", "2026-12-25")]
    cmp_rows = []
    for arm in ARMS:
        if arm in ("base_S1", "comp45_ref"):
            continue
        for pname, d0, d1 in periods:
            cmp_rows.append(compare_vs("base_S1", arm, d0, d1, pname))
    cmp = pd.DataFrame(cmp_rows)
    cmp.to_csv(OUT / "arm_compare_vs_base.csv", index=False, encoding="utf-8-sig")
    cmp2_rows = []
    for arm in ARMS:
        if arm in ("base_S1", "comp45_ref"):
            continue
        for pname, d0, d1 in periods:
            cmp2_rows.append(compare_vs("comp45_ref", arm, d0, d1, pname))
    cmp2 = pd.DataFrame(cmp2_rows)
    cmp2.to_csv(OUT / "arm_compare_vs_comp45.csv", index=False, encoding="utf-8-sig")
    print("\n[vs base]\n", cmp.round(2).to_string(index=False), flush=True)
    print("\n[vs comp45]\n", cmp2[cmp2.period.isin(["train", "test"])].round(2).to_string(index=False), flush=True)

    def gate(cmp_df, arm):
        out = {}
        for period in ("train", "test"):
            q = cmp_df[(cmp_df.target == arm) & (cmp_df.period == period)].iloc[0]
            out[period] = {
                "target_total_pct": q.target_total_pct, "base_total_pct": q.base_total_pct,
                "target_mdd_pct": q.target_mdd_pct, "base_mdd_pct": q.base_mdd_pct,
                "total_pass": bool(q.target_total_pct > q.base_total_pct),
                "mdd_pass": bool(q.target_mdd_pct >= q.base_mdd_pct),
                "ci_pass": bool(np.isfinite(q.diff_ci_lo_pct) and q.diff_ci_lo_pct > 0),
            }
        return out

    gates = {}
    for arm in ARMS:
        if arm in ("base_S1", "comp45_ref"):
            continue
        g = gate(cmp, arm)
        gates[arm] = {"vs_base": g, "pass_base": all(all(v) for v in [list(x.values())[-3:] for x in g.values()])}
        # cleaner pass check
        gates[arm]["pass_base"] = all(g[p]["total_pass"] and g[p]["mdd_pass"] and g[p]["ci_pass"] for p in ("train", "test"))
    print("\n[gates]\n", json.dumps(gates, ensure_ascii=False, indent=1), flush=True)
    summary = {"gates": gates, "results": resdf.to_dict("records")}
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[done] elapsed={time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
