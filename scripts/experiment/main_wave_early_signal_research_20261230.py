# -*- coding: utf-8 -*-
"""主升浪 V13 探索（2026-12-30 owner）：刚有苗头阶段的早期入场与「确信度」研究。

问题：
  · 生产 v0.2 是「触发 → 缩量回踩 → 站上MA5/10」的埋伏式买点，能过滤假突破，
    但会错过像三未信安 2026-11-30 触发后不回踩直接走强的龙头；
  · 本次在 2018-06-01~2026-12-25 全 A 历史上，研究「刚有苗头」（触发日 T0 /
    触发后 1~3 日确认）阶段：
      1) 若 T0 次日开盘直接买（早期入场），收益/胜率/走成主升浪(60日 MFE>=30%) 如何；
      2) T0+1、T0+3 确认后再买是否提高命中率、减少假突破；
      3) 有哪些 T0 时点可观测特征（粘合/波动/放量/位置/板块/市场）能提升确信度，
         且通过训练(2019-2022)/检验(2023-2026) 两段与月份聚类 bootstrap 检验。
  · 只读离线研究，不碰生产代码与状态。

输出：t_io/validation/main_wave_early_signal_v13_20261230/
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
PANEL = ROOT / "t_io" / "validation" / "main_wave_timing_v06_20261228" / "ext_panel_ext_20261225.npz"
SRC = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
OUT = ROOT / "t_io" / "validation" / "main_wave_early_signal_v13_20261230"
SEED = 20261230
BOOT_N = 600
COST = 0.0000954 + 0.0005954 + 2 * 0.001
MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
TRIG_LOOKBACK = 20
MAX_HOLD = 120


def roll_mean_mat(a, w):
    return pd.DataFrame(a.T, copy=False).rolling(w, min_periods=w).mean().to_numpy(dtype=np.float32).T


def roll_std_arr(x, w):
    s = pd.Series(x)
    return s.rolling(w, min_periods=w).std().to_numpy(dtype=np.float64)


def month_ci(vals, months):
    vals = np.asarray(vals, dtype=float)
    months = np.asarray(months, dtype=object)
    ok = np.isfinite(vals)
    vals, months = vals[ok], months[ok]
    if len(vals) == 0:
        return math.nan, math.nan, 0
    codes, uniq = pd.factorize(pd.Series(months))
    M = len(uniq)
    if M < 3:
        return math.nan, math.nan, M
    sums = np.bincount(codes, weights=vals, minlength=M)
    cnts = np.bincount(codes, minlength=M).astype(float)
    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, M, size=(BOOT_N, M))
    boot = sums[idx].sum(axis=1) / np.maximum(cnts[idx].sum(axis=1), 1e-9)
    boot = boot[np.isfinite(boot)]
    if len(boot) < 30:
        return math.nan, math.nan, M
    return float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975)), int(M)


def _next_below_close_ma10(c, ma10):
    """每个 e：从 e 起首个 close<ma10 的 t（返回 t）；无返回 T。"""
    T = len(c)
    cond = np.isfinite(c) & np.isfinite(ma10) & (c < ma10)
    idx = np.where(cond, np.arange(T), T)
    return np.minimum.accumulate(idx[::-1])[::-1]


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    z = np.load(PANEL, allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]])
    T = len(dates)
    codes = [str(x) for x in z["codes"]]
    N = len(codes)
    close = z["close"].astype(np.float32)
    open_ = z["open"].astype(np.float32)
    high = z["high"].astype(np.float32)
    low = z["low"].astype(np.float32)
    vol = np.where(np.isfinite(z["volume"].astype(np.float32)), z["volume"].astype(np.float32), 0.0).astype(np.float64)
    amt_raw = z["amount"].astype(np.float32)
    bar_ok = np.isfinite(close) & (close > 0)
    hist = np.cumsum(bar_ok, axis=1)
    amt = np.where(np.isfinite(amt_raw) & (amt_raw > 0), amt_raw, close * vol)
    amt = np.where(np.isfinite(amt) & (amt > 0), amt, 0.0).astype(np.float64)
    cff = pd.DataFrame(close.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    highf = pd.DataFrame(high.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    lowf = pd.DataFrame(low.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    cs_amt = np.concatenate([np.zeros((N, 1)), np.cumsum(amt, axis=1)], axis=1)
    a20 = np.full((N, T), np.nan, dtype=np.float32)
    a20[:, 19:] = ((cs_amt[:, 20:] - cs_amt[:, :-20]) / 20.0).astype(np.float32)
    del cs_amt
    elig = bar_ok & (hist >= MIN_HISTORY) & (a20 >= MIN_AMOUNT20)
    lim_rate = np.array([0.20 if c.startswith(("30", "68")) else 0.10 for c in codes], dtype=np.float64)

    ma5 = roll_mean_mat(cff, 5); ma10 = roll_mean_mat(cff, 10)
    ma20 = roll_mean_mat(cff, 20); ma60 = roll_mean_mat(cff, 60)
    vma3 = roll_mean_mat(vol.astype(np.float32), 3)
    vma5 = roll_mean_mat(vol.astype(np.float32), 5)
    vma20 = roll_mean_mat(vol.astype(np.float32), 20)
    vprior20 = np.full((N, T), np.nan, dtype=np.float32)
    vprior20[:, 3:] = vma20[:, :-3]
    with np.errstate(invalid="ignore", divide="ignore"):
        ret1 = cff / np.roll(cff, 1, axis=1) - 1.0
        ret3 = cff / np.roll(cff, 3, axis=1) - 1.0
        v520 = vma5 / vma20
        vr3 = vma3 / np.where(vprior20 > 0, vprior20, np.nan)
    ret1[:, 0] = np.nan; ret3[:, :3] = np.nan
    maxret3 = np.maximum(np.maximum(ret1, np.roll(ret1, 1, axis=1)), np.roll(ret1, 2, axis=1))
    maxret3[:, :2] = np.nan
    spread = (np.maximum(np.maximum(ma5, ma10), np.maximum(ma20, ma60))
              - np.minimum(np.minimum(ma5, ma10), np.minimum(ma20, ma60))) / np.where(cff > 0, cff, np.nan)
    trig_mask = elig & (ret3 >= 0.20) & (vr3 >= 2.0) & (maxret3 >= 0.095) & (cff > ma60)
    print(f"[load] {N}x{T} {dates[0]}~{dates[-1]} trig_raw={int(trig_mask.sum())} ({time.time()-t0:.1f}s)", flush=True)

    # 市场环境
    rmat = np.full((N, T), np.nan, dtype=np.float32)
    with np.errstate(invalid="ignore", divide="ignore"):
        rmat[:, 1:] = (cff[:, 1:] / cff[:, :-1] - 1.0)
    rmat = np.where(bar_ok & np.isfinite(rmat) & (np.abs(rmat) <= 0.30), rmat, np.nan)
    mkt_d = np.nanmean(rmat, axis=0)
    mkt_d = np.nan_to_num(mkt_d, nan=0.0)
    mkt_idx = np.cumprod(1.0 + mkt_d)
    mkt_ret20 = np.full(T, np.nan); mkt_ret20[20:] = mkt_idx[20:] / mkt_idx[:-20] - 1.0
    mkt_ret60 = np.full(T, np.nan); mkt_ret60[60:] = mkt_idx[60:] / mkt_idx[:-60] - 1.0
    mkt_vol20 = roll_std_arr(mkt_d, 20) * math.sqrt(252.0) * 100.0
    mkt_breadth_ma20 = np.nanmean((cff > ma20).astype(np.float32), axis=0)
    mkt_hot = np.nanmean((rmat >= 0.095).astype(np.float32), axis=0)

    # SW 行业时点
    meta = json.loads((SRC / "ext_meta.json").read_text(encoding="utf-8"))
    sw = meta["board_systems"]["sw"]
    sw_names = list(sw["names"])
    sw_c2i = sw.get("code_to_idx") or {}
    sw_idx = np.array([int(sw_c2i.get(c, -1)) for c in codes], dtype=np.int32)
    nsec = len(sw_names)
    sec_ret = np.full((nsec, T), np.nan, dtype=np.float32)
    for s in range(nsec):
        m = sw_idx == s
        if m.any():
            with np.errstate(invalid="ignore"):
                sec_ret[s] = np.nanmean(rmat[m], axis=0)
    sec_idx = np.ones((nsec, T), dtype=np.float64) * 100.0
    for t in range(1, T):
        sec_idx[:, t] = sec_idx[:, t - 1] * (1.0 + np.nan_to_num(sec_ret[:, t], nan=0.0))
    sec20 = np.full((nsec, T), np.nan, dtype=np.float32)
    sec20[:, 20:] = (sec_idx[:, 20:] / sec_idx[:, :-20] - 1.0).astype(np.float32)
    sec_ma20 = pd.DataFrame(sec_idx.T, copy=False).rolling(20, min_periods=20).mean().to_numpy().T
    sec_above = sec_idx > sec_ma20
    sec_rank20 = np.full((nsec, T), np.nan, dtype=np.float32)
    for t in range(T):
        v = sec20[:, t]; ok = np.isfinite(v)
        if ok.sum() > 0:
            r = pd.Series(v).rank(pct=True).to_numpy()
            sec_rank20[ok, t] = r[ok].astype(np.float32)

    # 同日期等权基准（开→H日收盘）
    entry_ok = np.zeros((N, T), dtype=bool)
    e_idx = np.arange(1, T)
    with np.errstate(invalid="ignore", divide="ignore"):
        gap = open_[:, e_idx] / close[:, e_idx - 1] - 1.0
    entry_ok[:, e_idx] = (elig[:, e_idx - 1] & bar_ok[:, e_idx - 1]
                          & np.isfinite(open_[:, e_idx]) & (open_[:, e_idx] > 0)
                          & np.isfinite(close[:, e_idx - 1]) & (close[:, e_idx - 1] > 0)
                          & np.isfinite(gap) & (gap < (lim_rate[:, None] - 0.005)))
    bench = {}
    for H in (20, 40, 60):
        len_e = T - H + 1
        with np.errstate(invalid="ignore", divide="ignore"):
            rH = cff[:, H - 1:] / open_[:, :len_e] - 1.0
        m = entry_ok[:, :len_e] & np.isfinite(rH) & (np.abs(rH) <= 3.0)
        b = np.full(T, np.nan, dtype=np.float64)
        b[:len_e] = np.where(m, rH, 0.0).sum(axis=0) / np.maximum(m.sum(axis=0), 1)
        bench[H] = b
        del rH, m
        print(f"[bench H={H}] {time.time()-t0:.1f}s", flush=True)

    # 预先批量算指标
    dd60 = np.full((N, T), np.nan, dtype=np.float32)
    hmax60 = pd.DataFrame(highf.T, copy=False).rolling(60, min_periods=60).max().to_numpy().T
    lmin60 = pd.DataFrame(lowf.T, copy=False).rolling(60, min_periods=60).min().to_numpy().T
    with np.errstate(invalid="ignore", divide="ignore"):
        dd60 = (cff / hmax60 - 1.0).astype(np.float32)
    pos60 = np.where(hmax60 > lmin60, (cff - lmin60) / (hmax60 - lmin60), np.nan).astype(np.float32)
    limit_hit = (ret1 >= (lim_rate[:, None] - 0.005)) & bar_ok
    limit3 = np.zeros((N, T), dtype=np.int8)
    for k in range(3):
        limit3[:, k:] += limit_hit[:, :T - k] if k else limit_hit
    # pre20 统计数组（按 T0 取窗口 T0-20..T0-1）
    rows = []

    def _out(entry_e, T0, j):
        if entry_e >= T - 1 or not entry_ok[j, entry_e]:
            return None
        op = float(open_[j, entry_e])
        if not (np.isfinite(op) and op > 0):
            return None
        res = {}
        for H in (20, 40, 60):
            ex = entry_e + H - 1
            if ex < T and np.isfinite(cff[j, ex]) and cff[j, ex] > 0:
                res[f"net_f{H}"] = (float(cff[j, ex]) / op - 1.0) * 100.0 - COST * 100.0
                if H in bench and np.isfinite(bench[H][T0 if H == 20 else entry_e - 1]):
                    pass
            else:
                res[f"net_f{H}"] = np.nan
        # 基准用信号日 T0（entry=T0+1）
        sig_t = entry_e - 1
        for H in (20, 40, 60):
            b = bench[H][sig_t] if sig_t < len(bench[H]) else np.nan
            res[f"bench_f{H}"] = float(b) * 100.0 if np.isfinite(b) else np.nan
            res[f"ex_f{H}"] = res[f"net_f{H}"] - res[f"bench_f{H}"]
        # MA10 trailing exit (从 entry_e 起首次收盘<MA10 的次日开盘卖)
        u = _next_below_close_ma10(cff[j], ma10[j])[entry_e]
        if u < T - 1 and (u - entry_e) <= MAX_HOLD - 1:
            sell = float(open_[j, u + 1]); hold = (u - entry_e) + 1
        else:
            ex = min(entry_e + MAX_HOLD - 1, T - 1)
            sell = float(cff[j, ex]); hold = ex - entry_e + 1
        if np.isfinite(sell) and sell > 0:
            res["net_ma10"] = (sell / op - 1.0) * 100.0 - COST * 100.0
            res["days_ma10"] = int(hold)
        else:
            res["net_ma10"] = np.nan; res["days_ma10"] = np.nan
        # MFE/MAE
        ex60 = min(entry_e + 59, T - 1)
        hi60 = float(np.nanmax(highf[j, entry_e:ex60 + 1]))
        res["mfe60_pct"] = (hi60 / op - 1.0) * 100.0 if np.isfinite(hi60) else np.nan
        ex20 = min(entry_e + 19, T - 1)
        lo20 = float(np.nanmin(lowf[j, entry_e:ex20 + 1]))
        res["mae20_pct"] = (lo20 / op - 1.0) * 100.0 if np.isfinite(lo20) else np.nan
        res["hit30_60"] = bool(np.isfinite(res["mfe60_pct"]) and res["mfe60_pct"] >= 30.0)
        res["entry_open"] = op
        return res

    for j, code in enumerate(codes):
        if hist[j, -1] < MIN_HISTORY or not trig_mask[j].any():
            continue
        c = cff[j]
        ts = np.nonzero(trig_mask[j])[0]
        kept = []; last = -10**9
        for tt in ts:
            if tt - last >= TRIG_LOOKBACK:
                kept.append(int(tt)); last = int(tt)
        for T0 in kept:
            if T0 < 120 or T0 + 2 >= T:
                continue
            # entry T0+1
            if not entry_ok[j, T0 + 1]:
                continue
            out1 = _out(T0 + 1, T0, j)
            if out1 is None:
                continue
            pre_sp = spread[j, max(0, T0 - 5):T0]
            pre_sp_min5 = float(np.nanmin(pre_sp)) * 100.0 if np.isfinite(pre_sp).any() else np.nan
            pre_high = float(np.nanmax(highf[j, T0 - 20:T0]))
            pre_low = float(np.nanmin(lowf[j, T0 - 20:T0]))
            pre20_range = (pre_high - pre_low) / float(c[T0 - 1]) * 100.0 if c[T0 - 1] > 0 else np.nan
            pre20_ret = (float(c[T0 - 1]) / float(c[T0 - 21]) - 1.0) * 100.0 if T0 >= 21 and c[T0 - 21] > 0 else np.nan
            rng_t0 = float(highf[j, T0] - lowf[j, T0])
            close_loc = (float(c[T0] - lowf[j, T0]) / rng_t0) if rng_t0 > 0 else 0.5
            r1_t0 = float(ret1[j, T0]) * 100.0 if np.isfinite(ret1[j, T0]) else np.nan
            vratio_t0 = float(vol[j, T0] / vma20[j, T0]) if vma20[j, T0] > 0 else np.nan
            # T0+1/T0+3 确认（仅记录，用于后续确认入场）
            d1_ret = (float(c[T0 + 1]) / float(c[T0]) - 1.0) * 100.0 if c[T0] > 0 and T0 + 1 < T else np.nan
            d1_above_low = bool(T0 + 1 < T and lowf[j, T0 + 1] >= lowf[j, T0])
            e2_ok = bool(T0 + 2 < T and entry_ok[j, T0 + 2] and c[T0 + 1] > c[T0]
                         and d1_above_low)
            out2 = _out(T0 + 2, T0, j) if e2_ok else None
            e3_ok = bool(T0 + 4 < T and entry_ok[j, T0 + 4]
                         and np.all(c[T0 + 1:T0 + 4] > lowf[j, T0])
                         and c[T0 + 3] > c[T0])
            out3 = _out(T0 + 4, T0, j) if e3_ok else None
            sec_i = int(sw_idx[j])
            row = {
                "code": code, "trigger_date": str(dates[T0]),
                "trigger_year": str(dates[T0])[:4],
                "entry_date": str(dates[T0 + 1]),
                "trig_ret3_pct": float(ret3[j, T0]) * 100.0,
                "trig_vr3": float(vr3[j, T0]),
                "trig_maxret_pct": float(maxret3[j, T0]) * 100.0,
                "t0_ret_pct": r1_t0,
                "t0_close_loc": close_loc,
                "t0_vol_ratio20": vratio_t0,
                "pre_spread_min5_pct": pre_sp_min5,
                "pre_spread_prev_pct": float(spread[j, T0 - 1]) * 100.0 if T0 >= 1 and np.isfinite(spread[j, T0 - 1]) else np.nan,
                "pre20_range_pct": pre20_range,
                "pre20_ret_pct": pre20_ret,
                "pre_limitup3": int(limit3[j, T0]),
                "dist_ma20_pct": (float(c[T0] / ma20[j, T0] - 1.0) * 100.0) if ma20[j, T0] > 0 else np.nan,
                "dist_ma60_pct": (float(c[T0] / ma60[j, T0] - 1.0) * 100.0) if ma60[j, T0] > 0 else np.nan,
                "dd60_pct": float(dd60[j, T0]) * 100.0 if np.isfinite(dd60[j, T0]) else np.nan,
                "pos60": float(pos60[j, T0]) if np.isfinite(pos60[j, T0]) else np.nan,
                "amount20_log10": math.log10(float(a20[j, T0])) if a20[j, T0] > 0 else np.nan,
                "mkt_ret20_pct": float(mkt_ret20[T0]) * 100.0 if np.isfinite(mkt_ret20[T0]) else np.nan,
                "mkt_ret60_pct": float(mkt_ret60[T0]) * 100.0 if np.isfinite(mkt_ret60[T0]) else np.nan,
                "mkt_breadth_ma20": float(mkt_breadth_ma20[T0]) if np.isfinite(mkt_breadth_ma20[T0]) else np.nan,
                "mkt_vol20": float(mkt_vol20[T0]) if np.isfinite(mkt_vol20[T0]) else np.nan,
                "mkt_hot": float(mkt_hot[T0]) if np.isfinite(mkt_hot[T0]) else np.nan,
                "sec_rank20": float(sec_rank20[sec_i, T0]) if sec_i >= 0 and np.isfinite(sec_rank20[sec_i, T0]) else np.nan,
                "sec_above_ma20": bool(sec_i >= 0 and sec_above[sec_i, T0]),
                "d1_ret_pct": d1_ret,
                "e2_ok": e2_ok, "e3_ok": e3_ok,
            }
            row.update(out1)
            if out2:
                row.update({f"e2_{k}": v for k, v in out2.items() if k in (
                    "net_f20", "net_f40", "net_f60", "ex_f40", "net_ma10",
                    "mfe60_pct", "mae20_pct", "hit30_60")})
            if out3:
                row.update({f"e3_{k}": v for k, v in out3.items() if k in (
                    "net_f40", "ex_f40", "net_ma10", "mfe60_pct", "hit30_60")})
            rows.append(row)
        if (j + 1) % 1000 == 0:
            print(f"[scan] {j+1}/{N} events={len(rows)} ({time.time()-t0:.0f}s)", flush=True)
    df = pd.DataFrame(rows)
    df.to_parquet(OUT / "early_events_v13.parquet", index=False)
    print(f"[done] events={len(df)} years={df['trigger_year'].value_counts().sort_index().to_dict()} ({time.time()-t0:.1f}s)", flush=True)

    # ---------- summaries ----------
    def stat_block(sub, col="ex_f40"):
        if len(sub) == 0:
            return {"n": 0}
        v = sub[col].dropna()
        if len(v) == 0:
            return {"n": 0}
        lo, hi, nm = month_ci(v.to_numpy(), sub.loc[v.index, "trigger_date"].astype(str).str[:7].to_numpy())
        return {"n": int(len(v)), "mean": round(float(v.mean()), 3),
                "median": round(float(v.median()), 3),
                "win_pct": round(float((v > 0).mean() * 100.0), 1),
                "ci_lo": round(lo, 3) if np.isfinite(lo) else None,
                "ci_hi": round(hi, 3) if np.isfinite(hi) else None, "months": nm}

    summary = {"events": len(df), "date_range": [str(dates[0]), str(dates[-1])],
               "baseline_e1": {}, "baseline_e2": {}, "baseline_e3": {}}
    for key, col in (("baseline_e1", "net_f40"),):
        s = df[df[col].notna()]
        summary[key] = {k: stat_block(s, col) for k in ("net_f20", "net_f40", "net_f60", "ex_f20", "ex_f40", "ex_f60", "net_ma10")}
        summary[key]["hit30_60_pct"] = round(float(s["hit30_60"].mean() * 100.0), 1) if len(s) else None
        summary[key]["mfe60_median"] = round(float(s["mfe60_pct"].median()), 2) if len(s) else None
        summary[key]["mae20_median"] = round(float(s["mae20_pct"].median()), 2) if len(s) else None
    s2 = df[df["e2_net_f40"].notna()] if "e2_net_f40" in df else pd.DataFrame()
    s3 = df[df["e3_net_f40"].notna()] if "e3_net_f40" in df else pd.DataFrame()
    if len(s2):
        summary["baseline_e2"] = {k: stat_block(s2, f"e2_{k}") for k in ("net_f40", "net_ma10")}
        summary["baseline_e2"]["hit30_60_pct"] = round(float(s2["e2_hit30_60"].mean() * 100.0), 1)
    if len(s3):
        summary["baseline_e3"] = {k: stat_block(s3, f"e3_{k}") for k in ("net_f40", "net_ma10")}
        summary["baseline_e3"]["hit30_60_pct"] = round(float(s3["e3_hit30_60"].mean() * 100.0), 1)
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2)[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
