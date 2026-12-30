# -*- coding: utf-8 -*-
"""主升浪 V14 探索（2026-12-30 owner）：第一买点之后的「第二买点」研究。

问题：三未信安 2026-11-30 触发后不深回踩（当前第一买点永远等不到 -8~-25%），
      但 12/7~12/18 高位横盘后 12/21 再突破。研究这类「触发 → 已走出一段 → 高位整理/回踩
      → 再启动」的第二买点是否可机械化、是否有正超额、与第一买点相比如何。

预注册信号族（2018-06-01~2026-12-25 全 A；触发池 20日冷却/90日有效；T+1开盘买）：
  A1 plat_break: 触发后 runup>=30%，前10日振幅<=15%，v5/20<=1.0，收盘突破前10日高，收盘>MA20
  A2 plat_break_big: runup>=50%，前10日振幅<=20%，v5/20<=1.0，收盘突破前10日高，收盘>MA20
  A3 plat_break_tight: runup>=30%，前5日振幅<=12%，v5/20<=1.0，收盘突破前5日高，收盘>MA10
  B1 pullback_ma10: runup>=30%，当日最低触及MA10(<=1.02×)，收盘>MA5且>=MA20，MA10>MA20，v5/20<=1.0
  B2 pullback_ma20: runup>=30%，当日最低触及MA20(<=1.02×)，收盘>=MA20，MA10>MA20，v5/20<=1.0
  C1 platform_hold5: runup>=30%，前5日振幅<=12%，收盘>MA10且>MA20，v5/20<=1.0
  C2 platform_hold10: runup>=30%，前10日振幅<=20%，收盘>MA10且>MA20，v5/20<=1.0
每个触发池每族只取首次信号；评估 20/40/60 日净收益、同日期等权超额、60日 MFE>=30%、
20日 MAE、MA10 移动离场；训练 2019-2022 / 检验 2023-2026，月聚类 bootstrap CI。

输出：t_io/validation/main_wave_second_entry_v14_20261230/
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
PANEL = ROOT / "t_io" / "validation" / "main_wave_timing_v06_20261228" / "ext_panel_ext_20261225.npz"
OUT = ROOT / "t_io" / "validation" / "main_wave_second_entry_v14_20261230"
COST = 0.0000954 + 0.0005954 + 2 * 0.001
MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
TRIG_LOOKBACK = 20
POOL_LEN = 90
SEED = 20261230
BOOT_N = 400


def month_ci(v, months):
    v = np.asarray(v, float); m = np.asarray(months, object)
    ok = np.isfinite(v); v, m = v[ok], m[ok]
    if len(v) == 0:
        return None, None, 0
    codes, uniq = pd.factorize(pd.Series(m)); M = len(uniq)
    if M < 3:
        return None, None, M
    sums = np.bincount(codes, weights=v, minlength=M)
    cnts = np.bincount(codes, minlength=M).astype(float)
    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, M, size=(BOOT_N, M))
    boot = sums[idx].sum(axis=1) / np.maximum(cnts[idx].sum(axis=1), 1e-9)
    boot = boot[np.isfinite(boot)]
    if len(boot) < 20:
        return None, None, M
    return round(float(np.quantile(boot, .025)), 2), round(float(np.quantile(boot, .975)), 2), int(M)


def stat(sub, col, date_col="signal_date", hit_col="hit30_60", mfe_col="mfe60_pct", mae_col="mae20_pct"):
    if col not in sub or len(sub) == 0:
        return None
    v = pd.to_numeric(sub[col], errors="coerce").dropna()
    if len(v) == 0:
        return None
    lo, hi, M = month_ci(v.values, sub.loc[v.index, date_col].astype(str).str[:7].values)
    d = {"n": int(len(v)), "mean": round(float(v.mean()), 2), "median": round(float(v.median()), 2),
         "win_pct": round(float((v > 0).mean() * 100), 1), "ci_lo": lo, "ci_hi": hi}
    if hit_col in sub:
        d["hit30_pct"] = round(float(sub[hit_col].dropna().mean() * 100), 1)
    if mfe_col in sub:
        d["mfe60_median"] = round(float(sub[mfe_col].dropna().median()), 1)
    if mae_col in sub:
        d["mae20_median"] = round(float(sub[mae_col].dropna().median()), 1)
    return d


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    z = np.load(PANEL, allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]]); T = len(dates)
    codes = [str(x) for x in z["codes"]]; N = len(codes)
    close = z["close"].astype(np.float32); open_ = z["open"].astype(np.float32)
    high = z["high"].astype(np.float32); low = z["low"].astype(np.float32)
    vol = np.where(np.isfinite(z["volume"].astype(np.float32)), z["volume"].astype(np.float32), 0).astype(np.float64)
    amt_raw = z["amount"].astype(np.float32); bar_ok = np.isfinite(close) & (close > 0)
    hist = np.cumsum(bar_ok, axis=1)
    amt = np.where(np.isfinite(amt_raw) & (amt_raw > 0), amt_raw, close * vol)
    amt = np.where(np.isfinite(amt) & (amt > 0), amt, 0).astype(np.float64)
    cff = pd.DataFrame(close.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    highf = pd.DataFrame(high.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    lowf = pd.DataFrame(low.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    cs = np.concatenate([np.zeros((N, 1)), np.cumsum(amt, axis=1)], axis=1)
    a20 = np.full((N, T), np.nan, np.float32); a20[:, 19:] = ((cs[:, 20:] - cs[:, :-20]) / 20).astype(np.float32)
    elig = bar_ok & (hist >= MIN_HISTORY) & (a20 >= MIN_AMOUNT20)
    lim_rate = np.array([0.20 if c.startswith(("30", "68")) else 0.10 for c in codes])
    rm = lambda w: pd.DataFrame(cff.T, copy=False).rolling(w, min_periods=w).mean().to_numpy(dtype=np.float32).T
    ma5 = rm(5); ma10 = rm(10); ma20 = rm(20); ma60 = rm(60)
    vma3 = pd.DataFrame(vol.T, copy=False).rolling(3, min_periods=3).mean().to_numpy(dtype=np.float32).T
    vma5 = pd.DataFrame(vol.T, copy=False).rolling(5, min_periods=5).mean().to_numpy(dtype=np.float32).T
    vma20 = pd.DataFrame(vol.T, copy=False).rolling(20, min_periods=20).mean().to_numpy(dtype=np.float32).T
    vprior20 = np.full((N, T), np.nan, np.float32); vprior20[:, 3:] = vma20[:, :-3]
    with np.errstate(invalid="ignore", divide="ignore"):
        ret1 = cff / np.roll(cff, 1, axis=1) - 1
        ret3 = cff / np.roll(cff, 3, axis=1) - 1
        v520 = vma5 / vma20
        vr3 = vma3 / vprior20
    ret1[:, 0] = np.nan; ret3[:, :3] = np.nan
    maxret3 = np.maximum.reduce([ret1, np.roll(ret1, 1), np.roll(ret1, 2)])
    maxret3[:, :2] = np.nan
    trig_mask = elig & (ret3 >= 0.20) & (vr3 >= 2.0) & (maxret3 >= 0.095) & (cff > ma60)
    # prior rolling high/low for platforms
    hmax5 = pd.DataFrame(highf.T, copy=False).rolling(5, min_periods=5).max().shift(1).to_numpy(dtype=np.float32).T
    hmax10 = pd.DataFrame(highf.T, copy=False).rolling(10, min_periods=10).max().shift(1).to_numpy(dtype=np.float32).T
    rng5 = ((pd.DataFrame(highf.T, copy=False).rolling(5, min_periods=5).max().shift(1).to_numpy(dtype=np.float32).T
             - pd.DataFrame(lowf.T, copy=False).rolling(5, min_periods=5).min().shift(1).to_numpy(dtype=np.float32).T)
            / np.where(cff > 0, cff, np.nan))
    rng10 = ((pd.DataFrame(highf.T, copy=False).rolling(10, min_periods=10).max().shift(1).to_numpy(dtype=np.float32).T
              - pd.DataFrame(lowf.T, copy=False).rolling(10, min_periods=10).min().shift(1).to_numpy(dtype=np.float32).T)
             / np.where(cff > 0, cff, np.nan))
    # bench
    entry_ok = np.zeros((N, T), bool); e_idx = np.arange(1, T)
    with np.errstate(invalid="ignore", divide="ignore"):
        gap = open_[:, e_idx] / close[:, e_idx - 1] - 1
    entry_ok[:, e_idx] = (elig[:, e_idx - 1] & bar_ok[:, e_idx - 1]
                          & np.isfinite(open_[:, e_idx]) & (open_[:, e_idx] > 0)
                          & np.isfinite(gap) & (gap < (lim_rate[:, None] - 0.005)))
    bench = {}
    for H in (20, 40, 60):
        le = T - H + 1
        with np.errstate(invalid="ignore", divide="ignore"):
            rH = cff[:, H - 1:] / open_[:, :le] - 1
        m = entry_ok[:, :le] & np.isfinite(rH) & (np.abs(rH) <= 3.0)
        b = np.full(T, np.nan); b[:le] = np.where(m, rH, 0).sum(axis=0) / np.maximum(m.sum(axis=0), 1)
        bench[H] = b.astype(np.float32); del rH, m
    print(f"[load/bench] {time.time()-t0:.1f}s", flush=True)

    def next_below(c, ma):
        cond = np.isfinite(c) & np.isfinite(ma) & (c < ma)
        idx = np.where(cond, np.arange(T), T)
        return np.minimum.accumulate(idx[::-1])[::-1]

    rows = []
    # family masks evaluated inside each trigger pool window
    for j, code in enumerate(codes):
        if hist[j, -1] < MIN_HISTORY or not trig_mask[j].any():
            continue
        c = cff[j]; o = open_[j]; hf = highf[j]; lf = lowf[j]
        ts = np.nonzero(trig_mask[j])[0]
        kept = []; last = -10**9
        for tt in ts:
            if tt - last >= TRIG_LOOKBACK:
                kept.append(int(tt)); last = int(tt)
        if not kept:
            continue
        nb = next_below(c, ma10[j])
        for T0 in kept:
            p0 = T0 + 3; p1 = min(T0 + POOL_LEN, T - 2)
            if p1 <= p0:
                continue
            idxs = np.arange(p0, p1 + 1)
            if len(idxs) == 0:
                continue
            base_c = float(c[T0]) if c[T0] > 0 else np.nan
            # runup from T0 close at each T
            runup = (c[idxs] / base_c - 1.0) * 100.0
            vals = {
                "A1_plat_break": (runup >= 30) & (rng10[j, idxs] <= 0.15) & (v520[j, idxs] <= 1.0)
                                 & (c[idxs] > hmax10[j, idxs]) & (c[idxs] > ma20[j, idxs]),
                "A2_plat_break_big": (runup >= 50) & (rng10[j, idxs] <= 0.20) & (v520[j, idxs] <= 1.0)
                                     & (c[idxs] > hmax10[j, idxs]) & (c[idxs] > ma20[j, idxs]),
                "A3_plat_break_tight": (runup >= 30) & (rng5[j, idxs] <= 0.12) & (v520[j, idxs] <= 1.0)
                                       & (c[idxs] > hmax5[j, idxs]) & (c[idxs] > ma10[j, idxs]),
                "B1_pullback_ma10": (runup >= 30) & (lf[idxs] <= ma10[j, idxs] * 1.02)
                                    & (c[idxs] > ma5[j, idxs]) & (c[idxs] >= ma20[j, idxs])
                                    & (ma10[j, idxs] > ma20[j, idxs]) & (v520[j, idxs] <= 1.0),
                "B2_pullback_ma20": (runup >= 30) & (lf[idxs] <= ma20[j, idxs] * 1.02)
                                    & (c[idxs] >= ma20[j, idxs]) & (ma10[j, idxs] > ma20[j, idxs])
                                    & (v520[j, idxs] <= 1.0),
                "C1_platform_hold5": (runup >= 30) & (rng5[j, idxs] <= 0.12)
                                     & (c[idxs] > ma10[j, idxs]) & (c[idxs] > ma20[j, idxs])
                                     & (v520[j, idxs] <= 1.0),
                "C2_platform_hold10": (runup >= 30) & (rng10[j, idxs] <= 0.20)
                                      & (c[idxs] > ma10[j, idxs]) & (c[idxs] > ma20[j, idxs])
                                      & (v520[j, idxs] <= 1.0),
                "A4_plat_break_loose": (runup >= 30) & (rng10[j, idxs] <= 0.25) & (v520[j, idxs] <= 1.2)
                                       & (c[idxs] > hmax10[j, idxs]) & (c[idxs] > ma20[j, idxs]),
                "B3_pullback_ma10_loose": (runup >= 30) & (lf[idxs] <= ma10[j, idxs] * 1.02)
                                          & (c[idxs] > ma5[j, idxs]) & (c[idxs] >= ma20[j, idxs])
                                          & (ma10[j, idxs] > ma20[j, idxs]) & (v520[j, idxs] <= 1.2),
                "B4_pullback_ma10_strong": (runup >= 50) & (lf[idxs] <= ma10[j, idxs] * 1.02)
                                           & (c[idxs] > ma5[j, idxs]) & (c[idxs] >= ma20[j, idxs])
                                           & (ma10[j, idxs] > ma20[j, idxs]) & (v520[j, idxs] <= 1.2),
                "C3_platform_hold_loose": (runup >= 30) & (rng10[j, idxs] <= 0.25)
                                          & (c[idxs] > ma10[j, idxs]) & (c[idxs] > ma20[j, idxs])
                                          & (v520[j, idxs] <= 1.2),
            }
            for fam, mask in vals.items():
                if not mask.any():
                    continue
                t_sig = int(idxs[np.nonzero(mask)[0][0]])   # first signal in pool per family
                e = t_sig + 1
                if e >= T - 1 or not entry_ok[j, e]:
                    continue
                op = float(o[e])
                if not (np.isfinite(op) and op > 0):
                    continue
                row = {"family": fam, "code": code, "trigger_date": str(dates[T0]),
                       "signal_date": str(dates[t_sig]), "entry_date": str(dates[e]),
                       "days_since_trig": int(t_sig - T0), "runup_pct": round(float(runup[t_sig - p0]), 2),
                       "v520": round(float(v520[j, t_sig]), 3) if np.isfinite(v520[j, t_sig]) else None,
                       "rng5_pct": round(float(rng5[j, t_sig]) * 100, 1) if np.isfinite(rng5[j, t_sig]) else None,
                       "rng10_pct": round(float(rng10[j, t_sig]) * 100, 1) if np.isfinite(rng10[j, t_sig]) else None}
                for H in (20, 40, 60):
                    ex = e + H - 1
                    if ex < T and np.isfinite(c[ex]) and c[ex] > 0:
                        nf = (float(c[ex]) / op - 1.0) * 100.0 - COST * 100.0
                    else:
                        nf = np.nan
                    b = bench[H][t_sig] if t_sig < len(bench[H]) else np.nan
                    row[f"net_f{H}"] = nf
                    row[f"ex_f{H}"] = nf - (float(b) * 100.0 if np.isfinite(b) else np.nan)
                u = nb[e]
                if u < T - 1 and (u - e) <= 119:
                    sell = float(o[u + 1]); hold = (u - e) + 1
                else:
                    ex = min(e + 119, T - 1); sell = float(c[ex]); hold = ex - e + 1
                row["net_ma10"] = (sell / op - 1.0) * 100.0 - COST * 100.0 if (np.isfinite(sell) and sell > 0) else np.nan
                row["days_ma10"] = int(hold)
                ex60 = min(e + 59, T - 1)
                row["mfe60_pct"] = (float(np.nanmax(hf[e:ex60 + 1])) / op - 1.0) * 100.0
                ex20 = min(e + 19, T - 1)
                row["mae20_pct"] = (float(np.nanmin(lf[e:ex20 + 1])) / op - 1.0) * 100.0
                row["hit30_60"] = bool(row["mfe60_pct"] >= 30.0)
                rows.append(row)
        if (j + 1) % 1500 == 0:
            print(f"[scan] {j+1}/{N} rows={len(rows)} ({time.time()-t0:.0f}s)", flush=True)
    df = pd.DataFrame(rows)
    df["year"] = df["trigger_date"].astype(str).str[:4]
    df.to_parquet(OUT / "second_entry_events_v14.parquet", index=False)
    summary = {"schema": "main-wave-second-entry-v14", "events": len(df),
               "date_range": [str(dates[0]), str(dates[-1])], "families": {}}
    for fam, g in df.groupby("family"):
        tr = g[g.year.between("2019", "2022")]; te = g[g.year.between("2023", "2026")]
        summary["families"][fam] = {
            "n": int(len(g)),
            "net_f40": stat(g, "net_f40"), "ex_f40": stat(g, "ex_f40"),
            "net_f20": stat(g, "net_f20"), "ex_f20": stat(g, "ex_f20"),
            "net_f60": stat(g, "net_f60"), "ex_f60": stat(g, "ex_f60"),
            "net_ma10": stat(g, "net_ma10"),
            "train_ex_f40": stat(tr, "ex_f40"), "test_ex_f40": stat(te, "ex_f40"),
        }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] rows={len(df)} ({time.time()-t0:.1f}s)", flush=True)
    for fam, s in summary["families"].items():
        print(fam, "n=", s["n"], "net40=", s["net_f40"]["mean"] if s["net_f40"] else None,
              "ex40=", s["ex_f40"]["mean"] if s["ex_f40"] else None,
              "train=", s["train_ex_f40"]["mean"] if s["train_ex_f40"] else None,
              "test=", s["test_ex_f40"]["mean"] if s["test_ex_f40"] else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
