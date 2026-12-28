# -*- coding: utf-8 -*-
"""主升浪 V0.8 探索：放量突破→缩量回踩→站上MA5/MA10 两段式模式的全样本消融研究。

研究问题（用户 2026-12-28）：
  · 候选池：连续 3 日大涨 + 放量（相对前 20 日），进入池（有效期 90 交易日）；
  · 买点：缩量回踩后站上 MA5/MA10；要求 / 消融：
      - 收复后连续 2 日不破 MA10；
      - 量能回到 20 日均量 >= 1.0x；
      - 回踩低点不破 MA60；
      - 收盘站上短期平台（5/10/20日高）；
      - 触发时均线相对粘合（pre-trigger MA spread 小）；
      - 之后逐渐多头排列（MA5>MA10>MA20>MA60）；
  · 持有/退出：首次收盘破 MA10 次日开盘卖；2 日确认破 MA10；固定 20/40/60 日；
  · 环境/选股：申万行业时点相对强度、comp（2023-10 起可用）。
全部为离线事件研究，不涉及生产状态。

输入：t_io/validation/main_wave_timing_v06_20261228/ext_panel_ext_20261225.npz
      t_io/index_regime/composite_temp.json
      t_io/validation/sector_rotation_ma5_ext_20261226/ext_meta.json（sw 行业静态映射）
输出：t_io/validation/main_wave_v08_pattern_20261228/
      candidates.csv、ablation_results.csv、summary.json
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
PANEL = ROOT / "t_io" / "validation" / "main_wave_timing_v06_20261228" / "ext_panel_ext_20261225.npz"
COMP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
OUT = ROOT / "t_io" / "validation" / "main_wave_v08_pattern_20261228"

MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
COST = 0.0000954 + 0.0005954 + 2 * 0.001   # 0.26908% round trip (V0.5)
POOL_LEN = 90                                # 备选池有效期（交易日）
TRIG_LOOKBACK = 20                           # 触发去重冷却
POOL_START_LAG = 3                           # 触发后至少 3 日再找买点
MAX_HOLD = 120


def roll_mean_mat(a: np.ndarray, w: int) -> np.ndarray:
    return pd.DataFrame(a.T).rolling(w, min_periods=w).mean().to_numpy().T


def next_event_index(cond: np.ndarray) -> np.ndarray:
    """对每个下标 e，返回 >=e 的第一个 cond=True 的下标；无则 T。"""
    T = len(cond)
    idx = np.where(cond, np.arange(T), T)
    return np.minimum.accumulate(idx[::-1])[::-1]


def main() -> None:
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
    cs = np.concatenate([np.zeros((N, 1)), np.cumsum(amt, axis=1)], axis=1)
    a20 = np.full((N, T), np.nan, dtype=np.float32)
    a20[:, 19:] = ((cs[:, 20:] - cs[:, :-20]) / 20.0).astype(np.float32)
    cff = pd.DataFrame(close.T).ffill().to_numpy().T.astype(np.float32)
    highf = pd.DataFrame(high.T).ffill().to_numpy().T.astype(np.float32)
    lowf = pd.DataFrame(low.T).ffill().to_numpy().T.astype(np.float32)
    elig = bar_ok & (hist >= MIN_HISTORY) & (a20 >= MIN_AMOUNT20)

    ma5 = roll_mean_mat(cff, 5)
    ma10 = roll_mean_mat(cff, 10)
    ma20 = roll_mean_mat(cff, 20)
    ma60 = roll_mean_mat(cff, 60)
    vma3 = roll_mean_mat(vol, 3)
    vma5 = roll_mean_mat(vol, 5)
    vma20 = roll_mean_mat(vol, 20)
    vprior20 = np.full((N, T), np.nan, dtype=np.float32)
    vprior20[:, 3:] = vma20[:, :-3]
    with np.errstate(invalid="ignore", divide="ignore"):
        ret1 = cff / np.roll(cff, 1, axis=1) - 1.0
        ret3 = cff / np.roll(cff, 3, axis=1) - 1.0
        v520 = vma5 / vma20
        vr3 = vma3 / np.where(vprior20 > 0, vprior20, np.nan)
    ret1[:, 0] = np.nan
    ret3[:, :3] = np.nan
    maxret3 = np.maximum(np.maximum(ret1, np.roll(ret1, 1, axis=1)), np.roll(ret1, 2, axis=1))
    maxret3[:, :2] = np.nan
    spread = (np.maximum(np.maximum(ma5, ma10), np.maximum(ma20, ma60))
              - np.minimum(np.minimum(ma5, ma10), np.minimum(ma20, ma60))) / np.where(cff > 0, cff, np.nan)
    # 短期平台：close > 前 N 日最高（不含当日）
    hmax5 = pd.DataFrame(highf.T).rolling(5, min_periods=5).max().to_numpy().T
    hmax10 = pd.DataFrame(highf.T).rolling(10, min_periods=10).max().to_numpy().T
    hmax20 = pd.DataFrame(highf.T).rolling(20, min_periods=20).max().to_numpy().T
    hmax5_prev = np.roll(hmax5, 1, axis=1); hmax5_prev[:, 0] = np.nan
    hmax10_prev = np.roll(hmax10, 1, axis=1); hmax10_prev[:, 0] = np.nan
    hmax20_prev = np.roll(hmax20, 1, axis=1); hmax20_prev[:, 0] = np.nan
    hmax20 = pd.DataFrame(highf.T).rolling(20, min_periods=20).max().to_numpy().T
    lmin20 = pd.DataFrame(lowf.T).rolling(20, min_periods=20).min().to_numpy().T
    lim_rate = np.array([0.20 if c.startswith(("30", "68")) else 0.10 for c in codes], dtype=np.float64)

    # triggers: 3日涨幅>=20%, 3日均量>=2x前20日均量, 3日内至少一日>=9.5%, close>MA60
    trig_mask = (elig & (ret3 >= 0.20) & (vr3 >= 2.0) & (maxret3 >= 0.095) & (cff > ma60))
    root_mask = (elig & (cff > ma5) & (cff > ma10) & (cff > ma60)
                 & (ma5 >= np.roll(ma5, 1, axis=1)) & (v520 <= 1.0))
    hold2_mask = (cff > ma10) & (np.roll(cff, 1, axis=1) > np.roll(ma10, 1, axis=1))
    bull_mask = (ma5 > ma10) & (ma10 > ma20) & (ma20 > ma60)
    print(f"[load] {N}x{T} triggers_raw={int(trig_mask.sum())} root={int(root_mask.sum())} ({time.time()-t0:.1f}s)", flush=True)
    del vma3

    # sector map (SW static current) & daily sector rank
    meta = json.loads((SRC / "ext_meta.json").read_text(encoding="utf-8"))
    sw = meta["board_systems"]["sw"]
    sw_names = list(sw["names"])
    sw_c2i = sw.get("code_to_idx") or {}
    sw_idx = np.array([int(sw_c2i.get(c, -1)) for c in codes], dtype=np.int32)
    # sector equal-weight daily return & 20d return
    rmat = np.full((N, T), np.nan, dtype=np.float32)
    rmat[:, 1:] = (cff[:, 1:] / cff[:, :-1] - 1.0).astype(np.float32)
    rmat = np.where(bar_ok & np.isfinite(rmat) & (np.abs(rmat) <= 0.30), rmat, np.nan)
    nsec = len(sw_names)
    sec_ret = np.full((nsec, T), np.nan, dtype=np.float32)
    for s in range(nsec):
        m = sw_idx == s
        if not m.any():
            continue
        with np.errstate(invalid="ignore"):
            sec_ret[s] = np.nanmean(rmat[m], axis=0)
    sec_idx = np.ones((nsec, T), dtype=np.float64) * 100.0
    for t in range(1, T):
        r = np.nan_to_num(sec_ret[:, t], nan=0.0)
        sec_idx[:, t] = sec_idx[:, t - 1] * (1.0 + r)
    sec20 = np.full((nsec, T), np.nan, dtype=np.float32)
    sec20[:, 20:] = (sec_idx[:, 20:] / sec_idx[:, :-20] - 1.0).astype(np.float32)
    sec_ma20 = pd.DataFrame(sec_idx.T).rolling(20, min_periods=20).mean().to_numpy().T
    sec_above = (sec_idx > sec_ma20)
    sec_rank = np.full((nsec, T), np.nan, dtype=np.float32)
    for t in range(T):
        v = sec20[:, t]
        ok = np.isfinite(v)
        if ok.sum() > 0:
            r = pd.Series(v).rank(pct=True).to_numpy()
            sec_rank[ok, t] = r[ok].astype(np.float32)
    print(f"[sector] nsec={nsec} elapsed={time.time()-t0:.1f}s", flush=True)

    comp_raw = json.loads(COMP.read_text(encoding="utf-8"))
    comp_map = {str(k)[:10]: float(v["comp"]) for k, v in comp_raw.items() if isinstance(v, dict) and v.get("comp") is not None}

    rows = []
    pool_id = 0
    trig_kept = 0
    for j in range(N):
        if hist[j, -1] < MIN_HISTORY:
            continue
        if not trig_mask[j].any():
            continue
        c = cff[j]
        o = open_[j]
        # ---- precompute outcomes by entry day e (buy at open[e]) ----
        cond1 = (c < ma10[j]) & np.isfinite(c) & np.isfinite(ma10[j])
        nb1 = next_event_index(cond1)
        cond2 = cond1 & np.roll(cond1, 1)
        cond2[0] = False
        nb2 = next_event_index(cond2)
        idx_arr = np.arange(T)
        def outcome(nb, e):
            if e >= T:
                return (np.nan, np.nan)
            u = nb[e]
            if u < T and u + 1 < T and (u - e) <= MAX_HOLD - 1:
                ex = u + 1
                px = float(o[ex])
                src_open = True
            else:
                ex = min(e + MAX_HOLD - 1, T - 1)
                px = float(c[ex])
                src_open = False
            entry = float(o[e])
            if not (np.isfinite(entry) and entry > 0 and np.isfinite(px) and px > 0):
                return (np.nan, np.nan)
            return ((px / entry - 1.0) * 100.0 - COST * 100.0, ex - e + 1)
        # entry ok by signal day t => entry day e=t+1
        entry_ok = np.zeros(T, dtype=bool)
        e_arr = idx_arr[1:]
        with np.errstate(invalid="ignore", divide="ignore"):
            gap_e = o[e_arr] / c[e_arr - 1] - 1.0
        entry_ok[e_arr] = (np.isfinite(o[e_arr]) & (o[e_arr] > 0) & np.isfinite(c[e_arr - 1])
                           & (c[e_arr - 1] > 0) & (gap_e < (lim_rate[j] - 0.005)))
        # fixed H return arrays for entry day e
        def fixed_ret(e, H):
            ex = e + H - 1
            if e >= T or ex >= T:
                return np.nan
            entry = float(o[e]); px = float(c[ex])
            if not (np.isfinite(entry) and entry > 0 and np.isfinite(px) and px > 0):
                return np.nan
            return (px / entry - 1.0) * 100.0 - COST * 100.0
        ts = np.nonzero(trig_mask[j])[0]
        keep = []
        last = -10**9
        for tt in ts:
            if tt - last >= TRIG_LOOKBACK:
                keep.append(tt); last = tt
        for T0 in keep:
            trig_kept += 1
            pool_id += 1
            p0 = T0 + POOL_START_LAG
            p1 = min(T0 + POOL_LEN, T - 2)
            if p1 <= p0:
                continue
            peak_close = float(np.nanmax(c[T0:T0 + 3]))
            pre_spread_prev = float(spread[j, T0 - 1]) if T0 >= 1 else np.nan
            pre_spread_min5 = float(np.nanmin(spread[j, max(0, T0 - 5):T0])) if T0 >= 1 else np.nan
            pre20_range = (float(np.nanmax(highf[j, max(0, T0 - 20):T0])) - float(np.nanmin(lowf[j, max(0, T0 - 20):T0]))) / float(c[T0 - 1]) if T0 >= 20 and np.isfinite(c[T0 - 1]) and c[T0 - 1] > 0 else np.nan
            pre20_ret = float(c[T0 - 1] / c[T0 - 21] - 1.0) if T0 >= 21 and np.isfinite(c[T0 - 21]) and c[T0 - 21] > 0 else np.nan
            pool_idx = idx_arr[p0:p1 + 1]
            root_pool = root_mask[j, pool_idx]
            if not root_pool.any():
                continue
            # pool-level low >= ma60 throughout
            low_seg = low[j, T0 + 1:p1 + 1]
            ma60_seg = ma60[j, T0 + 1:p1 + 1]
            ok_low = np.isfinite(low_seg) & np.isfinite(ma60_seg) & (low_seg >= ma60_seg)
            cum_low_above = np.cumprod(ok_low.astype(np.int8)).astype(bool)
            low_above_ma60_pool = np.ones(p1 - p0 + 1, dtype=bool)
            # align: index t corresponds to T0+1..p1; we need flag over T0+1..t => position t-(T0+1)
            for pos, t in enumerate(pool_idx):
                k = t - (T0 + 1)
                low_above_ma60_pool[pos] = bool(cum_low_above[k]) if 0 <= k < len(cum_low_above) else False
            for pos, t in enumerate(pool_idx):
                if not root_pool[pos]:
                    continue
                e = t + 1
                if not entry_ok[e]:
                    continue
                n1, d1 = outcome(nb1, e)
                n2, d2 = outcome(nb2, e)
                if not np.isfinite(n1):
                    continue
                rows.append({
                    "pool_id": pool_id, "code": codes[j], "trigger_date": str(dates[T0]),
                    "signal_date": str(dates[t]), "entry_date": str(dates[e]),
                    "trigger_year": str(dates[T0])[:4], "entry_year": str(dates[e])[:4],
                    "trig_ret3_pct": float(ret3[j, T0]) * 100.0,
                    "trig_vr3": float(vr3[j, T0]), "trig_maxret_pct": float(maxret3[j, T0]) * 100.0,
                    "pre_spread_prev_pct": pre_spread_prev * 100.0 if np.isfinite(pre_spread_prev) else np.nan,
                    "pre_spread_min5_pct": pre_spread_min5 * 100.0 if np.isfinite(pre_spread_min5) else np.nan,
                    "pre20_range_pct": pre20_range * 100.0 if np.isfinite(pre20_range) else np.nan,
                    "pre20_ret_pct": pre20_ret * 100.0 if np.isfinite(pre20_ret) else np.nan,
                    "days_since_trig": int(t - T0),
                    "dd_from_peak_pct": (float(c[t] / peak_close - 1.0) * 100.0) if peak_close > 0 else np.nan,
                    "buy_v520": float(v520[j, t]) if np.isfinite(v520[j, t]) else np.nan,
                    "buy_v1_20": float(vol[j, t] / vma20[j, t]) if vma20[j, t] > 0 else np.nan,
                    "buy_v1_prev": float(vol[j, t] / vol[j, t - 1]) if t >= 1 and vol[j, t - 1] > 0 else np.nan,
                    "hold2_ma10": bool(hold2_mask[j, t]),
                    "low_above_ma60": bool(low_above_ma60_pool[pos]),
                    "plat5": bool(np.isfinite(hmax5_prev[j, t]) and c[t] > hmax5_prev[j, t]),
                    "plat10": bool(np.isfinite(hmax10_prev[j, t]) and c[t] > hmax10_prev[j, t]),
                    "plat20": bool(np.isfinite(hmax20_prev[j, t]) and c[t] > hmax20_prev[j, t]),
                    "bull_align": bool(bull_mask[j, t]),
                    "ma10_gt_ma20": bool(np.isfinite(ma20[j, t]) and ma10[j, t] > ma20[j, t]),
                    "above_ma20": bool(np.isfinite(ma20[j, t]) and c[t] > ma20[j, t]),
                    "d_ma5_pct": (float(c[t] / ma5[j, t] - 1.0) * 100.0) if ma5[j, t] > 0 else np.nan,
                    "d_ma10_pct": (float(c[t] / ma10[j, t] - 1.0) * 100.0) if ma10[j, t] > 0 else np.nan,
                    "d_ma60_pct": (float(c[t] / ma60[j, t] - 1.0) * 100.0) if ma60[j, t] > 0 else np.nan,
                    "net_ma10": n1, "days_ma10": d1,
                    "net_ma10_2d": n2, "days_ma10_2d": d2,
                    "net_f20": fixed_ret(e, 20), "net_f40": fixed_ret(e, 40), "net_f60": fixed_ret(e, 60),
                    "sector_idx": int(sw_idx[j]), "t_idx": int(t),
                })
        if (j + 1) % 1000 == 0:
            print(f"[scan] {j+1}/{N} pools={pool_id} rows={len(rows)} ({time.time()-t0:.0f}s)", flush=True)
    print(f"[scan done] triggers_kept={trig_kept} pools={pool_id} candidate_rows={len(rows)} ({time.time()-t0:.1f}s)", flush=True)
    df = pd.DataFrame(rows)
    if df.empty:
        raise SystemExit("no candidates")
    # attach comp, sector rank/above by (date, sector_idx)
    t_idx = df["t_idx"].to_numpy()
    sec_i = df["sector_idx"].to_numpy()
    ok_sec = (sec_i >= 0) & (sec_i < nsec)
    df["sec_rank20"] = np.nan
    df["sec_above_ma20"] = False
    if ok_sec.any():
        df.loc[ok_sec, "sec_rank20"] = sec_rank[sec_i[ok_sec], t_idx[ok_sec]]
        df.loc[ok_sec, "sec_above_ma20"] = sec_above[sec_i[ok_sec], t_idx[ok_sec]]
    df["comp"] = [comp_map.get(d, np.nan) for d in df["signal_date"]]
    df.to_csv(OUT / "candidates.csv", index=False, encoding="utf-8-sig")

    # ---------------- ablation: first candidate per pool satisfying filter ----
    def first_per_pool(mask):
        sub = df[mask]
        if ssub_empty(sub):
            return sub
        return sub.sort_values(["pool_id", "t_idx"]).drop_duplicates("pool_id", keep="first")

    def ssub_empty(x):
        return len(x) == 0

    def stats_for(sub, out_col="net_ma10"):
        if len(sub) == 0:
            return dict(n=0)
        v = sub[out_col].dropna()
        if len(v) == 0:
            return dict(n=0)
        return dict(n=int(len(v)), win_pct=round(float((v > 0).mean() * 100), 2),
                    mean_pct=round(float(v.mean()), 3), median_pct=round(float(v.median()), 3),
                    p90=round(float(v.quantile(0.9)), 2), p99=round(float(v.quantile(0.99)), 2),
                    share50_pct=round(float((v >= 50).mean() * 100), 2),
                    share100_pct=round(float((v >= 100).mean() * 100), 2),
                    days_med=round(float(sub["days_ma10"].median()), 1) if "days_ma10" in sub else None)

    base = pd.Series(True, index=df.index)
    filters = {
        "BASE_root": base,
        "hold2_ma10": df["hold2_ma10"],
        "vol_ge_vma20": df["buy_v1_20"] >= 1.0,
        "vol_ge_1.1_prev": df["buy_v1_prev"] >= 1.1,
        "vol_ge_vma20_1.2": df["buy_v1_20"] >= 1.2,
        "low_above_ma60": df["low_above_ma60"],
        "plat5": df["plat5"],
        "plat10": df["plat10"],
        "plat20": df["plat20"],
        "pre_spread_min5<=5": df["pre_spread_min5_pct"] <= 5.0,
        "pre_spread_min5<=6": df["pre_spread_min5_pct"] <= 6.0,
        "pre_spread_min5<=8": df["pre_spread_min5_pct"] <= 8.0,
        "pre_spread_min5<=10": df["pre_spread_min5_pct"] <= 10.0,
        "dd -8..-25": (df["dd_from_peak_pct"] >= -25.0) & (df["dd_from_peak_pct"] <= -8.0),
        "bull_align": df["bull_align"],
        "ma10>ma20": df["ma10_gt_ma20"],
        "sec_rank>=0.6": df["sec_rank20"] >= 0.6,
        "sec_rank>=0.8": df["sec_rank20"] >= 0.8,
        "sec_above_ma20": df["sec_above_ma20"],
        "comp>=45": df["comp"] >= 45.0,
        "comp>=50": df["comp"] >= 50.0,
    }
    # cumulative combinations
    filters["COMB hold2+vol+low60+plat5"] = (df["hold2_ma10"] & (df["buy_v1_20"] >= 1.0)
                                            & df["low_above_ma60"] & df["plat5"])
    filters["COMB hold2+vol+low60+dd"] = (df["hold2_ma10"] & (df["buy_v1_20"] >= 1.0)
                                          & df["low_above_ma60"] & (df["dd_from_peak_pct"] >= -25.0)
                                          & (df["dd_from_peak_pct"] <= -8.0))
    filters["COMB +spread<=8"] = filters["COMB hold2+vol+low60+dd"] & (df["pre_spread_min5_pct"] <= 8.0)
    filters["COMB +spread<=6"] = filters["COMB hold2+vol+low60+dd"] & (df["pre_spread_min5_pct"] <= 6.0)
    filters["COMB +comp>=45"] = filters["COMB hold2+vol+low60+dd"] & (df["comp"] >= 45.0)
    filters["COMB +sec_rank>=0.6"] = filters["COMB hold2+vol+low60+dd"] & (df["sec_rank20"] >= 0.6)

    res = []
    for name, mask in filters.items():
        sub = first_per_pool(mask)
        row = {"filter": name}
        row.update(stats_for(sub, "net_ma10"))
        for col in ("net_ma10_2d", "net_f20", "net_f40", "net_f60"):
            st = stats_for(sub, col)
            row[f"{col}_mean"] = st.get("mean_pct"); row[f"{col}_median"] = st.get("median_pct")
        res.append(row)
    rdf = pd.DataFrame(res)
    rdf.to_csv(OUT / "ablation_results.csv", index=False, encoding="utf-8-sig")
    print(rdf.round(2).to_string(index=False), flush=True)

    # pre-spread buckets (all first BASE candidates) & bull alignment evolution
    sub = first_per_pool(base)
    sub = sub.copy()
    sub["spread_bucket"] = pd.cut(sub["pre_spread_min5_pct"], bins=[-1, 4, 6, 8, 10, 15, 1000],
                                 labels=["<=4", "4-6", "6-8", "8-10", "10-15", ">15"])
    print("\nBASE by pre_spread_min5 bucket:", flush=True)
    print(sub.groupby("spread_bucket", observed=True)["net_ma10"].agg(["count", "mean", "median", lambda x: (x > 0).mean() * 100, lambda x: (x >= 50).mean() * 100]).round(2).to_string(), flush=True)
    print("\nBASE by bull_align:", flush=True)
    print(sub.groupby("bull_align")["net_ma10"].agg(["count", "mean", "median"]).round(2).to_string(), flush=True)
    summary = {
        "schema": "main-wave-v08-pattern-v1", "date": "2026-12-28",
        "counts": {"triggers_kept": trig_kept, "pools": pool_id, "candidate_rows": int(len(df))},
        "base_first_per_pool": stats_for(first_per_pool(base), "net_ma10"),
        "base_first_f20": stats_for(first_per_pool(base), "net_f20"),
        "base_first_f40": stats_for(first_per_pool(base), "net_f40"),
        "base_first_f60": stats_for(first_per_pool(base), "net_f60"),
        "filters": {r["filter"]: {k: (None if (isinstance(v, float) and not np.isfinite(v)) else v)
                                  for k, v in r.items() if k != "filter"} for r in res},
        "production_change_authorized": False,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nout={OUT} elapsed={time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
