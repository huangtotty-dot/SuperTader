# -*- coding: utf-8 -*-
"""主升浪 V0.9 探索：减少失败入场的选股/承接/板块时点相对强度强筛选。

研究问题（用户 2026-12-28）：
  在 V0.8 两段式候选池（放量突破→缩量回踩→站上MA5/MA10）基础上：
    1. 加入时点板块相对强度（申万行业等权指数 5/10/20/60 日收益与排名、板块广度、板块量能）；
    2. 加入资金承接结构（缩量深度、缩量占比、放量收复、K线下影/收盘位置、站上短期平台、
       底部反弹幅度、信号日量能、MA20/60 斜率）；
    3. 加入市场环境指标（全市场等权收益/均线/广度/热度）与 comp（仅 2023-10 后可用）；
    4. 预注册筛选假设，逐一评估事件层 fixed20/40/60 净收益及其相对同日期等权基准超额，
       用月份聚类 bootstrap 95% CI，要求训练 2018-2022 与检验 2023-2026 两段
       excess CI > 0（且两段样本量 >= 200）；
    5. 仅作研究，不改生产。

输入：
  t_io/validation/main_wave_v08_pattern_20261228/candidates.csv
  t_io/validation/main_wave_timing_v06_20261228/ext_panel_ext_20261225.npz
  t_io/validation/sector_rotation_ma5_ext_20261226/ext_meta.json
  t_io/index_regime/composite_temp.json
输出：
  t_io/validation/main_wave_v09_entry_filters_20261228/
    candidates_v09.parquet
    filter_eval.csv
    stratum_eval.csv
    preregister.json
    summary.json
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CAND = ROOT / "t_io" / "validation" / "main_wave_v08_pattern_20261228" / "candidates.csv"
PANEL = ROOT / "t_io" / "validation" / "main_wave_timing_v06_20261228" / "ext_panel_ext_20261225.npz"
SRC = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
COMP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
OUT = ROOT / "t_io" / "validation" / "main_wave_v09_entry_filters_20261228"

MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
COST = 0.0000954 + 0.0005954 + 2 * 0.001
SEED = 20261228
BOOTSTRAP_N = 1000


def rmean_pd(x: np.ndarray, w: int) -> np.ndarray:
    """因果滚动均值：需要窗口内 w 个有效值；前导 NaN 后窗口满 w 个即恢复。"""
    return pd.DataFrame(x.T, copy=False).rolling(w, min_periods=w).mean().to_numpy(dtype=np.float32).T


def month_ci(values: np.ndarray, months: np.ndarray, seed: int = SEED, n_boot: int = BOOTSTRAP_N):
    values = np.asarray(values, dtype=np.float64)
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


def main() -> None:
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    df0 = pd.read_csv(CAND, dtype={"code": str})
    df0["code"] = df0["code"].str.zfill(6)
    print(f"[cand] rows={len(df0)} pools={df0['pool_id'].nunique()} ({time.time()-t0:.1f}s)", flush=True)

    z = np.load(PANEL, allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]])
    T = len(dates)
    codes = [str(x) for x in z["codes"]]
    N = len(codes)
    code_to_j = {c: j for j, c in enumerate(codes)}
    date_to_t = {d: i for i, d in enumerate(dates)}

    close = z["close"].astype(np.float32)
    open_ = z["open"].astype(np.float32)
    high = z["high"].astype(np.float32)
    low = z["low"].astype(np.float32)
    vol_raw = z["volume"].astype(np.float32)
    amt_raw = z["amount"].astype(np.float32)
    bar_ok = np.isfinite(close) & (close > 0)
    hist = np.cumsum(bar_ok, axis=1)
    vol = np.where(np.isfinite(vol_raw), vol_raw, 0.0).astype(np.float64)
    amt = np.where(np.isfinite(amt_raw) & (amt_raw > 0), amt_raw, close * vol)
    amt = np.where(np.isfinite(amt) & (amt > 0), amt, 0.0).astype(np.float64)
    cff = pd.DataFrame(close.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    print(f"[panel] {N}x{T} {dates[0]}~{dates[-1]} ({time.time()-t0:.1f}s)", flush=True)

    # 资格 & 基准
    cs_amt = np.concatenate([np.zeros((N, 1)), np.cumsum(amt, axis=1)], axis=1)
    a20 = np.full((N, T), np.nan, dtype=np.float32)
    a20[:, 19:] = ((cs_amt[:, 20:] - cs_amt[:, :-20]) / 20.0).astype(np.float32)
    elig = bar_ok & (hist >= MIN_HISTORY) & (a20 >= MIN_AMOUNT20)
    lim_rate = np.array([0.20 if c.startswith(("30", "68")) else 0.10 for c in codes], dtype=np.float64)

    # 同日期匹配等权基准：信号日 t 在资格池内，次日 e=t+1 开盘买，持有 H 日收盘卖（不含成本）
    e_idx = np.arange(1, T)
    sig_idx = e_idx - 1
    with np.errstate(invalid="ignore", divide="ignore"):
        gap = open_[:, e_idx] / close[:, sig_idx] - 1.0
    entry_ok = np.zeros((N, T), dtype=bool)
    entry_ok[:, 1:] = (elig[:, sig_idx] & bar_ok[:, sig_idx] & np.isfinite(open_[:, e_idx]) & (open_[:, e_idx] > 0)
                       & np.isfinite(close[:, sig_idx]) & (close[:, sig_idx] > 0)
                       & np.isfinite(gap) & (gap < (lim_rate[:, None] - 0.005)))
    bench = {}
    for H in (20, 40, 60):
        len_e = T - H + 1
        with np.errstate(invalid="ignore", divide="ignore"):
            rH = cff[:, H - 1:] / open_[:, :len_e] - 1.0
        m = entry_ok[:, :len_e] & np.isfinite(rH) & (np.abs(rH) <= 3.0)
        b = np.full(T, np.nan, dtype=np.float64)
        b[:len_e] = np.where(m, rH, 0.0).sum(axis=0) / np.maximum(m.sum(axis=0), 1)
        bench[H] = b.astype(np.float32)
        print(f"[bench] H={H} mean(2019+)={np.nanmean(b[200:]):.4f} ({time.time()-t0:.1f}s)", flush=True)
        del rH, m, b

    # 均线/量能
    ma5 = rmean_pd(cff, 5); ma10 = rmean_pd(cff, 10); ma20 = rmean_pd(cff, 20); ma60 = rmean_pd(cff, 60)
    vma5 = rmean_pd(vol, 5); vma20 = rmean_pd(vol, 20)
    v520 = (vma5 / np.where(vma20 > 0, vma20, np.nan)).astype(np.float32)
    a5 = rmean_pd(amt.astype(np.float32), 5)
    a520 = (a5 / np.where(a20 > 0, a20, np.nan)).astype(np.float32)
    with np.errstate(invalid="ignore", divide="ignore"):
        spread = ((np.maximum(np.maximum(ma5, ma10), np.maximum(ma20, ma60))
                   - np.minimum(np.minimum(ma5, ma10), np.minimum(ma20, ma60)))
                  / np.where(cff > 0, cff, np.nan)).astype(np.float32)
    print(f"[ma] done ({time.time()-t0:.1f}s)", flush=True)

    # 板块与市场：申万行业静态映射（时点收益用历史行情计算）
    meta = json.loads((SRC / "ext_meta.json").read_text(encoding="utf-8"))
    sw = meta["board_systems"]["sw"]
    sw_names = list(sw["names"])
    sw_c2i = sw.get("code_to_idx") or {}
    sw_idx = np.array([int(sw_c2i.get(c, -1)) for c in codes], dtype=np.int32)
    nsec = len(sw_names)
    with np.errstate(invalid="ignore", divide="ignore"):
        rmat = cff[:, 1:] / cff[:, :-1] - 1.0
    rmat = np.where(bar_ok[:, 1:] & np.isfinite(rmat) & (np.abs(rmat) <= 0.30), rmat, np.nan).astype(np.float32)
    rmat_full = np.full((N, T), np.nan, dtype=np.float32)
    rmat_full[:, 1:] = rmat
    del rmat
    mkt_ret_d = np.nanmean(rmat_full, axis=0)
    mkt_ret_d = np.nan_to_num(mkt_ret_d, nan=0.0)
    # 市场环境
    mkt_idx = np.cumprod(1.0 + mkt_ret_d)
    mkt_ma20 = pd.Series(mkt_idx).rolling(20, min_periods=20).mean().to_numpy()
    mkt_ma60 = pd.Series(mkt_idx).rolling(60, min_periods=60).mean().to_numpy()
    mkt_ret20 = np.full(T, np.nan); mkt_ret60 = np.full(T, np.nan)
    mkt_ret20[20:] = mkt_idx[20:] / mkt_idx[:-20] - 1.0
    mkt_ret60[60:] = mkt_idx[60:] / mkt_idx[:-60] - 1.0
    mkt_vol20 = pd.Series(mkt_ret_d).rolling(20, min_periods=20).std().to_numpy() * math.sqrt(252.0) * 100.0
    hot = np.nanmean((rmat_full >= 0.095).astype(np.float32), axis=0)
    mkt_breadth_ma20 = np.nanmean((cff > ma20).astype(np.float32), axis=0)
    mkt_breadth_ret20 = np.nanmean((cff[:, 20:] / cff[:, :-20] - 1.0 > 0).astype(np.float32), axis=0)
    mkt_breadth_ret20 = np.concatenate([np.full(20, np.nan), mkt_breadth_ret20]) if len(mkt_breadth_ret20) == T - 20 else np.full(T, np.nan)
    # 板块日收益、指数、动量、排名
    sec_ret_d = np.full((nsec, T), np.nan, dtype=np.float32)
    sec_breadth_ma20 = np.full((nsec, T), np.nan, dtype=np.float32)
    sec_breadth_ret20 = np.full((nsec, T), np.nan, dtype=np.float32)
    sec_vol_sum = np.zeros((nsec, T), dtype=np.float64)
    for s in range(nsec):
        m = sw_idx == s
        if not m.any():
            continue
        sec_ret_d[s] = np.nanmean(rmat_full[m], axis=0)
        sec_breadth_ma20[s] = np.nanmean((cff[m] > ma20[m]).astype(np.float32), axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            r20m = cff[m][:, 20:] / cff[m][:, :-20] - 1.0
        sec_breadth_ret20[s, 20:] = np.nanmean((r20m > 0).astype(np.float32), axis=0)
        sec_vol_sum[s] = vol[m].sum(axis=0)
    sec_idx = np.ones((nsec, T), dtype=np.float64) * 100.0
    for t in range(1, T):
        sec_idx[:, t] = sec_idx[:, t - 1] * (1.0 + np.nan_to_num(sec_ret_d[:, t], nan=0.0))
    sec_ma20 = np.vstack([pd.Series(sec_idx[s]).rolling(20, min_periods=20).mean().to_numpy() for s in range(nsec)])
    sec_ma60 = np.vstack([pd.Series(sec_idx[s]).rolling(60, min_periods=60).mean().to_numpy() for s in range(nsec)])
    sec_h = {}
    sec_rank_h = {}
    for H in (5, 10, 20, 60):
        arr = np.full((nsec, T), np.nan, dtype=np.float32)
        arr[:, H:] = (sec_idx[:, H:] / sec_idx[:, :-H] - 1.0).astype(np.float32)
        sec_h[H] = arr
        rk = np.full((nsec, T), np.nan, dtype=np.float32)
        for t in range(T):
            v = arr[:, t]
            ok = np.isfinite(v)
            if ok.sum() > 0:
                r = pd.Series(v).rank(pct=True).to_numpy()
                rk[ok, t] = r[ok].astype(np.float32)
        sec_rank_h[H] = rk
    sec_above20 = sec_idx > sec_ma20
    sec_above60 = sec_idx > sec_ma60
    sec_vol_ma5 = np.vstack([pd.Series(sec_vol_sum[s]).rolling(5, min_periods=5).mean().to_numpy() for s in range(nsec)])
    sec_vol_ma20 = np.vstack([pd.Series(sec_vol_sum[s]).rolling(20, min_periods=20).mean().to_numpy() for s in range(nsec)])
    with np.errstate(invalid="ignore", divide="ignore"):
        sec_v520 = (sec_vol_ma5 / np.where(sec_vol_ma20 > 0, sec_vol_ma20, np.nan)).astype(np.float32)
    print(f"[sector/mkt] done ({time.time()-t0:.1f}s)", flush=True)

    # 个股收益与相对
    stk_h = {}
    for H in (5, 20, 60):
        a = np.full((N, T), np.nan, dtype=np.float32)
        a[:, H:] = (cff[:, H:] / cff[:, :-H] - 1.0).astype(np.float32)
        stk_h[H] = a
    # 逐行特征
    nrows = len(df0)
    new = {k: np.full(nrows, np.nan, dtype=np.float32) for k in [
        "sec_ret5_pct", "sec_ret10_pct", "sec_ret20_pct", "sec_ret60_pct",
        "sec_rank5", "sec_rank10", "sec_rank20", "sec_rank60",
        "sec_rel_mkt20_pct", "sec_rel_mkt5_pct", "sec_breadth_ma20", "sec_breadth_ret20",
        "sec_v520", "sec_above_ma60", "stk_ret5_pct", "stk_ret20_pct", "stk_ret60_pct",
        "stk_rel_sec20_pct", "stk_rel_sec5_pct", "stk_rel_mkt20_pct", "stk_rank_in_sec20",
        "vol_min_v520", "vol_min_v520_days", "shrink_frac50", "shrink_frac70",
        "vol_turn_up_pct", "buy_a520", "amt_v1_20", "buy_v1_5",
        "bottom_rebound_pct", "days_since_bottom", "down_frac",
        "sig_ret_pct", "sig_lower_shadow", "sig_close_loc", "sig_upper_shadow",
        "sig_gap_pct", "sig_amplitude_pct", "close_above_prev_high", "sig_close_gt_open",
        "spread_now_pct", "ma20_slope5_pct", "ma60_slope20_pct",
        "mkt_ret20_pct", "mkt_ret60_pct", "mkt_above_ma20", "mkt_breadth_ma20",
        "mkt_breadth_ret20", "mkt_hot", "mkt_vol20", "trig_peak_vol", "days_since_trig_v",
    ]}
    bool_cols = {"sec_above_ma60", "close_above_prev_high", "mkt_above_ma20", "sig_close_gt_open"}
    sec_members = [np.where(sw_idx == s)[0] for s in range(nsec)]
    # 释放不再需要的中间矩阵
    del ma5, ma10, rmat_full, sec_ret_d, sec_ma20, sec_ma60, sec_vol_sum, sec_vol_ma5, sec_vol_ma20, a5
    # 预取行索引
    js = df0["code"].map(code_to_j).to_numpy(dtype=np.int32)
    if not np.isfinite(js).all():
        raise SystemExit("unmapped code")
    ts = df0["t_idx"].to_numpy(dtype=np.int32)
    t0s = df0["trigger_date"].map(date_to_t).to_numpy(dtype=np.int32)
    if not np.isfinite(t0s).all():
        raise SystemExit("unmapped trigger_date")
    for k, (lname, j, t, T0) in enumerate(zip(range(nrows), js, ts, t0s)):
        sec = sw_idx[j]
        # 板块/市场
        new["sec_ret5_pct"][k] = sec_h[5][sec, t] * 100.0
        new["sec_ret10_pct"][k] = sec_h[10][sec, t] * 100.0
        new["sec_ret20_pct"][k] = sec_h[20][sec, t] * 100.0
        new["sec_ret60_pct"][k] = sec_h[60][sec, t] * 100.0
        new["sec_rank5"][k] = sec_rank_h[5][sec, t]
        new["sec_rank10"][k] = sec_rank_h[10][sec, t]
        new["sec_rank20"][k] = sec_rank_h[20][sec, t]
        new["sec_rank60"][k] = sec_rank_h[60][sec, t]
        if np.isfinite(sec_h[20][sec, t]) and np.isfinite(mkt_ret20[t]):
            new["sec_rel_mkt20_pct"][k] = (sec_h[20][sec, t] - mkt_ret20[t]) * 100.0
        if np.isfinite(sec_h[5][sec, t]) and np.isfinite(mkt_ret20[t]):
            new["sec_rel_mkt5_pct"][k] = sec_h[5][sec, t] * 100.0 - (mkt_idx[t] / mkt_idx[t - 5] - 1.0) * 100.0
        new["sec_breadth_ma20"][k] = sec_breadth_ma20[sec, t]
        new["sec_breadth_ret20"][k] = sec_breadth_ret20[sec, t]
        new["sec_v520"][k] = sec_v520[sec, t]
        new["sec_above_ma60"][k] = bool(sec_above60[sec, t])
        new["mkt_ret20_pct"][k] = mkt_ret20[t] * 100.0
        new["mkt_ret60_pct"][k] = mkt_ret60[t] * 100.0
        new["mkt_above_ma20"][k] = bool(np.isfinite(mkt_ma20[t]) and mkt_idx[t] > mkt_ma20[t])
        new["mkt_breadth_ma20"][k] = mkt_breadth_ma20[t]
        new["mkt_breadth_ret20"][k] = mkt_breadth_ret20[t]
        new["mkt_hot"][k] = hot[t]
        new["mkt_vol20"][k] = mkt_vol20[t]
        # 个股收益/相对
        r5 = stk_h[5][j, t]; r20 = stk_h[20][j, t]; r60 = stk_h[60][j, t]
        new["stk_ret5_pct"][k] = r5 * 100.0
        new["stk_ret20_pct"][k] = r20 * 100.0
        new["stk_ret60_pct"][k] = r60 * 100.0
        if np.isfinite(r20) and np.isfinite(sec_h[20][sec, t]):
            new["stk_rel_sec20_pct"][k] = (r20 - sec_h[20][sec, t]) * 100.0
        if np.isfinite(r5) and np.isfinite(sec_h[5][sec, t]):
            new["stk_rel_sec5_pct"][k] = (r5 - sec_h[5][sec, t]) * 100.0
        if np.isfinite(r20) and np.isfinite(mkt_ret20[t]):
            new["stk_rel_mkt20_pct"][k] = (r20 - mkt_ret20[t]) * 100.0
        # 行业内 ret20 分位
        members = sec_members[sec]
        vals = stk_h[20][members, t]
        okm = np.isfinite(vals)
        if okm.sum() > 2 and np.isfinite(r20):
            new["stk_rank_in_sec20"][k] = float((vals[okm] <= r20).mean())
        # 窗口：触发 T0 -> 信号 t
        seg_v520 = v520[j, T0:t + 1]
        if np.isfinite(seg_v520).any():
            p = int(np.nanargmin(seg_v520))
            new["vol_min_v520"][k] = seg_v520[p]
            new["vol_min_v520_days"][k] = float(t - (T0 + p))
        vseg = vol[j, T0 - 2:T0 + 1]
        peak_v = float(np.max(vseg)) if len(vseg) else np.nan
        new["trig_peak_vol"][k] = peak_v
        if np.isfinite(peak_v) and peak_v > 0 and t > T0:
            pv = vol[j, T0 + 1:t + 1]
            new["shrink_frac50"][k] = float(np.mean(pv < 0.50 * peak_v))
            new["shrink_frac70"][k] = float(np.mean(pv < 0.70 * peak_v))
        if t >= 1 and vma5[j, t - 1] > 0:
            new["vol_turn_up_pct"][k] = (vma5[j, t] / vma5[j, t - 1] - 1.0) * 100.0
        new["buy_a520"][k] = a520[j, t]
        new["amt_v1_20"][k] = float(amt[j, t] / a20[j, t]) if a20[j, t] > 0 else np.nan
        new["buy_v1_5"][k] = float(vol[j, t] / vma5[j, t]) if vma5[j, t] > 0 else np.nan
        seg_c = cff[j, T0:t + 1]
        if np.isfinite(seg_c).any() and np.isfinite(cff[j, t]):
            pmin = int(np.nanargmin(seg_c))
            low_c = float(seg_c[pmin])
            if low_c > 0:
                new["bottom_rebound_pct"][k] = (float(cff[j, t]) / low_c - 1.0) * 100.0
            new["days_since_bottom"][k] = float(t - (T0 + pmin))
        if t > T0:
            seg_ret = cff[j, T0 + 1:t + 1] / cff[j, T0:t] - 1.0
            okr = np.isfinite(seg_ret)
            if okr.any():
                new["down_frac"][k] = float(np.mean(seg_ret[okr] < 0))
        # 信号日 K 线
        o, h, l, c = open_[j, t], high[j, t], low[j, t], close[j, t]
        prev_c = cff[j, t - 1] if t >= 1 else np.nan
        if np.isfinite(prev_c) and prev_c > 0 and np.isfinite(c):
            new["sig_ret_pct"][k] = (c / prev_c - 1.0) * 100.0
            new["sig_gap_pct"][k] = (o / prev_c - 1.0) * 100.0 if np.isfinite(o) else np.nan
        if np.isfinite(h) and np.isfinite(l) and np.isfinite(c) and np.isfinite(o) and h > l:
            rng = h - l
            new["sig_lower_shadow"][k] = (min(o, c) - l) / rng
            new["sig_close_loc"][k] = (c - l) / rng
            new["sig_upper_shadow"][k] = (h - max(o, c)) / rng
            new["sig_amplitude_pct"][k] = rng / prev_c * 100.0 if np.isfinite(prev_c) and prev_c > 0 else np.nan
            new["sig_close_gt_open"][k] = bool(c > o)
        if t >= 1 and np.isfinite(high[j, t - 1]) and np.isfinite(c):
            new["close_above_prev_high"][k] = bool(c > high[j, t - 1])
        new["spread_now_pct"][k] = spread[j, t] * 100.0
        if t >= 5 and np.isfinite(ma20[j, t - 5]) and ma20[j, t - 5] > 0:
            new["ma20_slope5_pct"][k] = (ma20[j, t] / ma20[j, t - 5] - 1.0) * 100.0
        if t >= 20 and np.isfinite(ma60[j, t - 20]) and ma60[j, t - 20] > 0:
            new["ma60_slope20_pct"][k] = (ma60[j, t] / ma60[j, t - 20] - 1.0) * 100.0
        if k % 40000 == 0:
            print(f"[feat] {k}/{nrows} ({time.time()-t0:.1f}s)", flush=True)
    for k, v in new.items():
        df0[k] = v.astype(bool) if k in bool_cols else v
    # 匹配基准超额（净收益 - 基准毛收益）
    e_arr = ts + 1
    for H in (20, 40, 60):
        b = np.full(nrows, np.nan, dtype=np.float32)
        ok = (e_arr >= 0) & (e_arr < T)
        b[ok] = bench[H][e_arr[ok]]
        df0[f"bench_f{H}_pct"] = b * 100.0
        df0[f"ex_f{H}_pct"] = df0[f"net_f{H}"] - df0[f"bench_f{H}_pct"]
    df0.to_parquet(OUT / "candidates_v09.parquet", index=False)
    print(f"[save] parquet rows={len(df0)} ({time.time()-t0:.1f}s)", flush=True)

    # ---------------- 预注册筛选假设 ----------------
    def first_per_pool(mask):
        sub = df0[mask]
        if len(sub) == 0:
            return sub
        return sub.sort_values(["pool_id", "t_idx"]).drop_duplicates("pool_id", keep="first")

    base_first = first_per_pool(np.ones(len(df0), dtype=bool))
    conv = df0["pre_spread_min5_pct"] <= 6.0
    dd = (df0["dd_from_peak_pct"] >= -25.0) & (df0["dd_from_peak_pct"] <= -8.0)
    convdd = conv & dd
    convdd_first = first_per_pool(convdd)
    base_first_mask = base_first.index.to_series().reindex(df0.index).notna()  # not used

    # 用布尔 Series 表达（基于 df0 全量行）
    def mask_first(expr):
        return expr

    F = {}
    F["A_convdd"] = convdd
    F["B_conv"] = conv
    F["base_all"] = pd.Series(True, index=df0.index)
    # 基准筛选内单因子
    for name, expr in {
        "A+sec_rank20>=0.6": convdd & (df0["sec_rank20"] >= 0.6),
        "A+sec_rank20>=0.8": convdd & (df0["sec_rank20"] >= 0.8),
        "A+sec_rank60>=0.6": convdd & (df0["sec_rank60"] >= 0.6),
        "A+sec_above_ma20": convdd & (df0["sec_above_ma20"] == True),
        "A+sec_above_ma60": convdd & (df0["sec_above_ma60"] == True),
        "A+sec_breadth_ma20>=0.5": convdd & (df0["sec_breadth_ma20"] >= 0.5),
        "A+sec_rel_mkt20>0": convdd & (df0["sec_rel_mkt20_pct"] > 0),
        "A+sec_ret20>0": convdd & (df0["sec_ret20_pct"] > 0),
        "A+sec_ret5>0": convdd & (df0["sec_ret5_pct"] > 0),
        "A+stk_rel_sec20>0": convdd & (df0["stk_rel_sec20_pct"] > 0),
        "A+stk_rel_sec5>0": convdd & (df0["stk_rel_sec5_pct"] > 0),
        "A+stk_rank_in_sec20>=0.6": convdd & (df0["stk_rank_in_sec20"] >= 0.6),
        "A+stk_rank_in_sec20>=0.8": convdd & (df0["stk_rank_in_sec20"] >= 0.8),
        "A+vol_min_v520<=0.6": convdd & (df0["vol_min_v520"] <= 0.6),
        "A+vol_min_v520<=0.5": convdd & (df0["vol_min_v520"] <= 0.5),
        "A+vol_min_v520<=0.7": convdd & (df0["vol_min_v520"] <= 0.7),
        "A+shrink_frac50>=0.5": convdd & (df0["shrink_frac50"] >= 0.5),
        "A+shrink_frac70>=0.6": convdd & (df0["shrink_frac70"] >= 0.6),
        "A+buy_v520<=0.8": convdd & (df0["buy_v520"] <= 0.8),
        "A+buy_v1_20>=1.0": convdd & (df0["buy_v1_20"] >= 1.0),
        "A+buy_v1_20>=1.2": convdd & (df0["buy_v1_20"] >= 1.2),
        "A+vol_turn_up>0": convdd & (df0["vol_turn_up_pct"] > 0),
        "A+amt_v1_20>=1.0": convdd & (df0["amt_v1_20"] >= 1.0),
        "A+buy_a520<=1.0": convdd & (df0["buy_a520"] <= 1.0),
        "A+sig_lower_shadow>=0.2": convdd & (df0["sig_lower_shadow"] >= 0.2),
        "A+sig_close_loc>=0.6": convdd & (df0["sig_close_loc"] >= 0.6),
        "A+sig_close_gt_open": convdd & (df0["sig_close_gt_open"] == True),
        "A+close_above_prev_high": convdd & (df0["close_above_prev_high"] == True),
        "A+ma20_slope5>0": convdd & (df0["ma20_slope5_pct"] > 0),
        "A+ma60_slope20>0": convdd & (df0["ma60_slope20_pct"] > 0),
        "A+spread_now<=6": convdd & (df0["spread_now_pct"] <= 6.0),
        "A+days<=20": convdd & (df0["days_since_trig"] <= 20),
        "A+days<=30": convdd & (df0["days_since_trig"] <= 30),
        "A+days>=10": convdd & (df0["days_since_trig"] >= 10),
        "A+bottom_rebound 3..15": convdd & (df0["bottom_rebound_pct"] >= 3.0) & (df0["bottom_rebound_pct"] <= 15.0),
        # 板块+承接组合
        "A+sec_rank20>=0.6+volmin<=0.6": convdd & (df0["sec_rank20"] >= 0.6) & (df0["vol_min_v520"] <= 0.6),
        "A+sec_rank20>=0.6+vol_turn_up": convdd & (df0["sec_rank20"] >= 0.6) & (df0["vol_turn_up_pct"] > 0),
        "A+sec_rank20>=0.6+lower_shadow>=0.2": convdd & (df0["sec_rank20"] >= 0.6) & (df0["sig_lower_shadow"] >= 0.2),
        "A+sec_rank20>=0.6+close_loc>=0.6": convdd & (df0["sec_rank20"] >= 0.6) & (df0["sig_close_loc"] >= 0.6),
        "A+sec_rank20>=0.6+ma60_slope>0": convdd & (df0["sec_rank20"] >= 0.6) & (df0["ma60_slope20_pct"] > 0),
        "A+sec_rel_mkt20>0+volmin<=0.6": convdd & (df0["sec_rel_mkt20_pct"] > 0) & (df0["vol_min_v520"] <= 0.6),
        "A+stk_rel_sec20>0+volmin<=0.6": convdd & (df0["stk_rel_sec20_pct"] > 0) & (df0["vol_min_v520"] <= 0.6),
        "A+sec_rank20+stk_rel_sec20": convdd & (df0["sec_rank20"] >= 0.6) & (df0["stk_rel_sec20_pct"] > 0),
        "A+sec_rank20+volmin+volturn": convdd & (df0["sec_rank20"] >= 0.6) & (df0["vol_min_v520"] <= 0.6) & (df0["vol_turn_up_pct"] > 0),
        # BASE 单因子对照
        "BASE+sec_rank20>=0.6": (df0["sec_rank20"] >= 0.6),
        "BASE+vol_min_v520<=0.6": (df0["vol_min_v520"] <= 0.6),
        "BASE+sig_lower_shadow>=0.2": (df0["sig_lower_shadow"] >= 0.2),
        "BASE+ma60_slope20>0": (df0["ma60_slope20_pct"] > 0),
    }.items():
        F[name] = expr

    PREREG = {
        "date": "2026-12-28",
        "study": "主升浪 V0.9 选股/承接/板块时点相对强度强筛选",
        "split": "train=entry_year 2018-2022, test=entry_year 2023-2026",
        "outcomes": ["net_f20", "net_f40", "net_f60"],
        "benchmark": "同日期、同资格池（history>=120且amount20>=2000万）、次日开盘买、持有固定H日收盘卖的等权毛收益；excess = net - bench_gross",
        "bootstrap": "month-cluster bootstrap 1000 draws seed=20261228",
        "gate": "train excess mean CI95 low > 0 AND test excess mean CI95 low > 0 AND train_n>=200 AND test_n>=200（主要看 f40；f20/f60 作稳健参考）",
        "note": "comp 仅 2023-10 起有值，无法通过 2018-2022 训练闸门；只做 2023-10 后分层观察，不算正式闸门。板块映射为申万当前静态映射（历史成分不可得），存在前视/归属噪声。",
        "filters": list(F.keys()),
    }
    (OUT / "preregister.json").write_text(json.dumps(PREREG, ensure_ascii=False, indent=2), encoding="utf-8")

    def stats_first(mask, label, split_name):
        sub = first_per_pool(mask)
        if len(sub) == 0:
            return None
        row = {
            "filter": label, "split": split_name, "n": int(len(sub)),
            "n_pools": int(sub["pool_id"].nunique()),
            "win_f40_pct": float((sub["net_f40"] > 0).mean() * 100.0),
            "mean_f20_pct": float(sub["net_f20"].mean()), "median_f20_pct": float(sub["net_f20"].median()),
            "mean_f40_pct": float(sub["net_f40"].mean()), "median_f40_pct": float(sub["net_f40"].median()),
            "mean_f60_pct": float(sub["net_f60"].mean()), "median_f60_pct": float(sub["net_f60"].median()),
            "mean_ex20_pct": float(sub["ex_f20_pct"].mean()),
            "mean_ex40_pct": float(sub["ex_f40_pct"].mean()), "median_ex40_pct": float(sub["ex_f40_pct"].median()),
            "mean_ex60_pct": float(sub["ex_f60_pct"].mean()),
        }
        for H in (20, 40, 60):
            lo, hi, nm = month_ci(sub[f"ex_f{H}_pct"].to_numpy(), sub["entry_date"].str[:7].to_numpy())
            row[f"ex{H}_ci_lo"] = lo; row[f"ex{H}_ci_hi"] = hi; row[f"ex{H}_months"] = nm
        return row

    rows_eval = []
    for name, expr in F.items():
        sub_all = first_per_pool(expr)
        for split_name, cond in [
            ("full", np.ones(len(sub_all), dtype=bool)),
            ("train", sub_all["entry_year"].between(2018, 2022).to_numpy()),
            ("test", sub_all["entry_year"].between(2023, 2026).to_numpy()),
        ]:
            s = sub_all[cond]
            if len(s) == 0:
                continue
            row = {
                "filter": name, "split": split_name, "n": int(len(s)),
                "n_pools": int(s["pool_id"].nunique()),
                "win_f40_pct": float((s["net_f40"] > 0).mean() * 100.0),
                "mean_f20_pct": float(s["net_f20"].mean()), "median_f20_pct": float(s["net_f20"].median()),
                "mean_f40_pct": float(s["net_f40"].mean()), "median_f40_pct": float(s["net_f40"].median()),
                "mean_f60_pct": float(s["net_f60"].mean()), "median_f60_pct": float(s["net_f60"].median()),
                "mean_ex20_pct": float(s["ex_f20_pct"].mean()),
                "mean_ex40_pct": float(s["ex_f40_pct"].mean()), "median_ex40_pct": float(s["ex_f40_pct"].median()),
                "mean_ex60_pct": float(s["ex_f60_pct"].mean()),
            }
            for H in (20, 40, 60):
                lo, hi, nm = month_ci(s[f"ex_f{H}_pct"].to_numpy(), s["entry_date"].str[:7].to_numpy())
                row[f"ex{H}_ci_lo"] = lo; row[f"ex{H}_ci_hi"] = hi; row[f"ex{H}_months"] = nm
            rows_eval.append(row)
    ev = pd.DataFrame(rows_eval)
    ev.to_csv(OUT / "filter_eval.csv", index=False, encoding="utf-8-sig")
    # pivot gate
    piv = ev.pivot(index="filter", columns="split", values=["n", "mean_ex40_pct", "ex40_ci_lo", "ex40_ci_hi", "mean_ex20_pct", "ex20_ci_lo", "mean_ex60_pct", "ex60_ci_lo", "mean_f40_pct", "median_f40_pct", "win_f40_pct"])
    gate_rows = []
    for name in F:
        if name in piv.index:
            def g(col, split):
                try:
                    return float(piv.loc[name, (col, split)])
                except Exception:
                    return math.nan
            gpass = (g("ex40_ci_lo", "train") > 0 and g("ex40_ci_lo", "test") > 0
                     and g("n", "train") >= 200 and g("n", "test") >= 200)
            gate_rows.append({
                "filter": name, "gate_pass": bool(gpass),
                "n_train": g("n", "train"), "n_test": g("n", "test"),
                "train_mean_ex40": g("mean_ex40_pct", "train"), "train_ci_lo": g("ex40_ci_lo", "train"),
                "train_ci_hi": g("ex40_ci_hi", "train"),
                "test_mean_ex40": g("mean_ex40_pct", "test"), "test_ci_lo": g("ex40_ci_lo", "test"),
                "test_ci_hi": g("ex40_ci_hi", "test"),
                "full_mean_ex40": g("mean_ex40_pct", "full"), "full_ci_lo": g("ex40_ci_lo", "full"),
                "full_mean_f40": g("mean_f40_pct", "full"), "full_median_f40": g("median_f40_pct", "full"),
                "full_win_f40": g("win_f40_pct", "full"),
                "full_mean_ex20": g("mean_ex20_pct", "full"), "full_mean_ex60": g("mean_ex60_pct", "full"),
            })
    gate = pd.DataFrame(gate_rows).sort_values(["gate_pass", "full_ci_lo"], ascending=[False, False])
    gate.to_csv(OUT / "gate_summary.csv", index=False, encoding="utf-8-sig")
    print(gate.to_string(index=False), flush=True)

    # ---------------- 环境/comp 分层（只看 2023-10 后） ----------------
    def stratum(mask, label):
        sub = first_per_pool(mask)
        sub = sub[sub["entry_date"] >= "2023-10-11"].copy()
        if len(sub) == 0:
            return []
        out = []
        groups = {
            "comp>=45": sub["comp"] >= 45.0,
            "comp<45": sub["comp"] < 45.0,
            "comp>=50": sub["comp"] >= 50.0,
            "comp<50": sub["comp"] < 50.0,
            "mkt_above_ma20": sub["mkt_above_ma20"] == True,
            "mkt_above_ma20_false": sub["mkt_above_ma20"] == False,
            "mkt_breadth>=0.5": sub["mkt_breadth_ma20"] >= 0.5,
            "sec_rank20>=0.6": sub["sec_rank20"] >= 0.6,
            "sec_rank20<0.6": sub["sec_rank20"] < 0.6,
        }
        for gname, cond in groups.items():
            s = sub[cond.to_numpy() if hasattr(cond, "to_numpy") else cond]
            if len(s) == 0:
                continue
            lo, hi, nm = month_ci(s["ex_f40_pct"].to_numpy(), s["entry_date"].str[:7].to_numpy())
            out.append({
                "base_filter": label, "stratum": gname, "n": int(len(s)),
                "win_f40_pct": float((s["net_f40"] > 0).mean() * 100.0),
                "mean_f40_pct": float(s["net_f40"].mean()), "median_f40_pct": float(s["net_f40"].median()),
                "mean_ex40_pct": float(s["ex_f40_pct"].mean()), "ex40_ci_lo": lo, "ex40_ci_hi": hi,
                "mean_ex20_pct": float(s["ex_f20_pct"].mean()), "mean_f20_pct": float(s["net_f20"].mean()),
                "median_f20_pct": float(s["net_f20"].median()), "mean_ex60_pct": float(s["ex_f60_pct"].mean()),
            })
        return out
    st_rows = []
    for label, expr in [("base_all", F["base_all"]), ("A_convdd", F["A_convdd"]), ("B_conv", F["B_conv"])]:
        st_rows.extend(stratum(expr, label))
    st = pd.DataFrame(st_rows)
    st.to_csv(OUT / "stratum_eval.csv", index=False, encoding="utf-8-sig")
    print(st.to_string(index=False), flush=True)

    summary = {
        "rows_candidates": int(len(df0)),
        "pools": int(df0["pool_id"].nunique()),
        "date_range": [str(dates[0]), str(dates[-1])],
        "first_per_pool": int(len(base_first)),
        "bench_mean_pct": {str(H): float(np.nanmean(bench[H][200:]) * 100.0) for H in (20, 40, 60)},
        "gate_passed": gate[gate["gate_pass"]]["filter"].tolist(),
        "top_by_full_ci": gate.head(15)[["filter", "full_mean_ex40", "full_ci_lo", "full_median_f40", "train_mean_ex40", "test_mean_ex40"]].to_dict("records"),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[done] elapsed={time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
