# -*- coding: utf-8 -*-
"""主升浪策略研发（三）：历史主升浪样本库与启动画像（V0.3 第一阶段，2026-12-28）。

目标：先把「历史上真实走出来的主升浪」尽可能多地整理成样本，再逐步量化指标。
  · 主升浪 ex-post 定义：前复权收盘价 ZigZag(20%) 的上升波段，波段涨幅 >= 30%、
    持续 >= 5 个交易日；按幅度分 30~50 / 50~100 / >=100 三档。
  · 样本：全 A 日线面板 2018-06-01~2026-12-22（含退市历史），尽量保留全部波段；
    并记录流动性标记（起点前 20 日均成交额 >= 2000 万）。
  · 指标：起点（trough）收盘时可得的价格趋势、均线、回撤、波动、量能、RSI、
    市场环境；另统计波段路径（涨幅/天数/最大回撤/涨停数）与首次可观测确认点
    （站上MA20 / 突破20日高 / 均线多头 / +5%）在波段中的位置与剩余涨幅。
  · 对照：合格股票日按固定相位每 20 个交易日抽样（中性周期基线），做描述性画像；
    ex-post 标签绝不作为预测信号，所有“起点”指标仅用于理解主升浪前状态。
  · 只读离线研究，不碰任何生产状态/订单/账本/策略参数。
"""
from __future__ import annotations
import json, math, sys, time
from collections import defaultdict
from pathlib import Path
import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
SRC = BASE / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
OUT = BASE / "t_io" / "validation" / "main_wave_history_20261228"
WL = BASE / "stock_hunter" / "watchlist_concept.json"
START = "2018-06-01"
END = "2026-12-22"
MIN_HISTORY = 120
MIN_LIQUIDITY_AMOUNT20 = 20_000_000.0
ZIGZAG_THR = 0.20
WAVE_MIN_GAIN = 0.30
WAVE_MIN_DAYS = 5
BASELINE_STEP = 20
FEATURES = [
    "ret1", "ret5", "ret20", "ret60", "ret120",
    "dist_ma5", "dist_ma20", "dist_ma60", "ma_spread", "ma_above_count",
    "dd_high60", "dd_high120", "dd_high250", "vol20", "vol60",
    "amount20_log10", "amount_ratio_5_20", "amount_ratio_20_60",
    "rsi14", "range20", "price_position_60", "limit_up_20",
    "mkt_ret20", "mkt_ret60", "mkt_vol20",
]


def ffill(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = x.copy()
    mask = ~np.isfinite(out)
    if mask.any():
        idx = np.where(~mask, np.arange(len(out)), 0)
        np.maximum.accumulate(idx, out=idx)
        out = out[idx]
        out[: int(np.argmax(~mask))] = np.nan if (~mask).any() else np.nan
        # 上面的简单处理可能把前导保留为 nan：重新精确处理
        out = x.copy()
        last = np.nan
        for i in range(len(out)):
            if np.isfinite(out[i]):
                last = out[i]
            elif np.isfinite(last):
                out[i] = last
    return out


def roll_mean(x: np.ndarray, w: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) < w:
        return out
    cs = np.cumsum(np.where(np.isfinite(x), x, 0.0))
    total = cs[w - 1:].copy()
    total[1:] -= cs[:-w]
    out[w - 1:] = total / w
    return out


def roll_std(x: np.ndarray, w: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) < w:
        return out
    xf = np.where(np.isfinite(x), x, 0.0)
    cs = np.cumsum(xf); cs2 = np.cumsum(xf * xf)
    s1 = cs[w - 1:].copy(); s1[1:] -= cs[:-w]
    s2 = cs2[w - 1:].copy(); s2[1:] -= cs2[:-w]
    var = np.maximum((s2 - s1 * s1 / w) / max(w - 1, 1), 0.0)
    out[w - 1:] = np.sqrt(var)
    return out


def roll_max(x: np.ndarray, w: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) < w:
        return out
    sw = np.lib.stride_tricks.sliding_window_view(x, w)
    out[w - 1:] = np.nanmax(sw, axis=1)
    return out


def roll_min(x: np.ndarray, w: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) < w:
        return out
    sw = np.lib.stride_tricks.sliding_window_view(x, w)
    out[w - 1:] = np.nanmin(sw, axis=1)
    return out


def roll_sum_bool(mask: np.ndarray, w: int) -> np.ndarray:
    x = np.asarray(mask, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) < w:
        return out
    cs = np.cumsum(x)
    s = cs[w - 1:].copy(); s[1:] -= cs[:-w]
    out[w - 1:] = s
    return out


def shift(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full_like(np.asarray(x, dtype=float), np.nan)
    if n > 0:
        out[n:] = x[:-n]
    elif n < 0:
        out[:n] = x[-n:]
    else:
        out[:] = x
    return out


def pivots(xs: np.ndarray, valid_idx: np.ndarray, thr: float):
    """ZigZag 摆动点：输入原始收盘价+有效索引；返回 [(idxA, idxB, valA, valB)]。"""
    vals = [(int(i), float(xs[i])) for i in valid_idx if np.isfinite(xs[i]) and xs[i] > 0]
    if len(vals) < 2:
        return []
    idx, last = vals[0]
    direction = 0
    hi_i, hi = idx, last; lo_i, lo = idx, last
    out = []
    for i, x in vals[1:]:
        if direction == 0:
            if x >= lo * (1 + thr):
                # 上升段：低点保留为已跟踪的真实最低点（不是确认日）
                direction = 1; hi_i, hi = i, x
            elif x <= hi * (1 - thr):
                # 下降段：高点保留为已跟踪的真实最高点
                direction = -1; lo_i, lo = i, x
            else:
                if x > hi: hi_i, hi = i, x
                if x < lo: lo_i, lo = i, x
        elif direction == 1:
            if x > hi:
                hi_i, hi = i, x
            elif x <= hi * (1 - thr):
                out.append((lo_i, hi_i, lo, hi))
                direction = -1
                # 已完成上升段的最高点=下一段下降段起点；当前点只是候选低点
                lo_i, lo = i, x
        else:
            if x < lo:
                lo_i, lo = i, x
            elif x >= lo * (1 + thr):
                out.append((hi_i, lo_i, hi, lo))
                direction = 1
                # 已完成下降段的最低点=下一段上升段起点；当前点只是候选高点
                hi_i, hi = i, x
    return out


def _quantiles(a):
    a = np.asarray(a, dtype=float); a = a[np.isfinite(a)]
    if len(a) == 0:
        return dict(n=0, mean=None, median=None, p25=None, p75=None, p10=None, p90=None, std=None)
    return dict(n=int(len(a)), mean=float(np.mean(a)), median=float(np.median(a)),
                p25=float(np.percentile(a, 25)), p75=float(np.percentile(a, 75)),
                p10=float(np.percentile(a, 10)), p90=float(np.percentile(a, 90)),
                std=float(np.std(a, ddof=1)) if len(a) > 1 else None)


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    meta = json.loads((SRC / "ext_meta.json").read_text(encoding="utf-8"))
    z = np.load(SRC / "ext_panel.npz", allow_pickle=True)
    all_dates = np.array([str(x) for x in z["dates"]])
    cl_all = np.asarray(z["close"], dtype=np.float32)
    cnt = np.isfinite(cl_all).sum(axis=0)
    last = int(np.nonzero(cnt >= 10)[0][-1])
    dates = all_dates[: last + 1]
    T = len(dates)
    codes = [str(x) for x in z["codes"]]
    close = np.asarray(z["close"], dtype=np.float32)[:, :T].astype(np.float32)
    high = np.asarray(z["high"], dtype=np.float32)[:, :T].astype(np.float32)
    low = np.asarray(z["low"], dtype=np.float32)[:, :T].astype(np.float32)
    volume = np.asarray(z["volume"], dtype=np.float32)[:, :T].astype(np.float32)
    amount_raw = np.asarray(z["amount"], dtype=np.float32)[:, :T].astype(np.float32)
    amount = np.where(np.isfinite(amount_raw) & (amount_raw > 0), amount_raw, close * volume).astype(np.float32)
    wl = json.loads(WL.read_text(encoding="utf-8-sig")) if WL.exists() else {}
    names = {str(k).zfill(6): str(v.get("name") or "") for k, v in wl.items() if isinstance(v, dict)}
    print(f"[load] {len(codes)} codes × {T} dates {dates[0]}~{dates[-1]} ({time.time()-t0:.1f}s)", flush=True)

    # 等权全市场基准：每日有效收益（|r|<=50%），rolling
    with np.errstate(invalid="ignore", divide="ignore"):
        rmat = close[:, 1:] / close[:, :-1] - 1.0
    rmat = np.where(np.isfinite(rmat) & (np.abs(rmat) <= 0.5), rmat, np.nan)
    with np.errstate(invalid="ignore"):
        mkt_day = np.nanmean(rmat, axis=0)
    del rmat
    mkt_day = np.nan_to_num(mkt_day, nan=0.0)
    mkt_ret1 = np.concatenate([[0.0], mkt_day])
    def _cum_prod_ret(x, w):
        out = np.full(len(x), np.nan)
        for i in range(w - 1, len(x)):
            out[i] = np.prod(1.0 + x[i - w + 1:i + 1]) - 1.0
        return out
    mkt_ret20 = _cum_prod_ret(mkt_ret1, 20)
    mkt_ret60 = _cum_prod_ret(mkt_ret1, 60)
    mkt_vol20 = roll_std(mkt_ret1, 20) * math.sqrt(252.0) * 100.0

    wave_rows = []
    base_chunks = []
    n_waves_all = 0
    for j, code in enumerate(codes):
        raw_c = close[j].astype(float)
        valid_idx = np.where(np.isfinite(raw_c) & (raw_c > 0))[0]
        if len(valid_idx) < MIN_HISTORY:
            continue
        c = ffill(raw_c)
        high_f = ffill(high[j].astype(float))
        low_f = ffill(low[j].astype(float))
        amt = np.where(np.isfinite(amount[j]), amount[j].astype(float), np.nan)
        amt = np.where(np.isfinite(amt) & (amt > 0), amt, 0.0)
        valid_hist = np.cumsum(np.isfinite(raw_c) & (raw_c > 0))
        with np.errstate(invalid="ignore", divide="ignore"):
            ret1 = c / shift(c, 1) - 1.0
        ret1f = np.where(np.isfinite(ret1), ret1, 0.0)
        ma5, ma10, ma20, ma60 = [roll_mean(c, w) for w in (5, 10, 20, 60)]
        vol20 = roll_std(ret1f, 20) * math.sqrt(252.0) * 100.0
        vol60 = roll_std(ret1f, 60) * math.sqrt(252.0) * 100.0
        amount5 = roll_mean(amt, 5)
        amount20 = roll_mean(amt, 20)
        amount60 = roll_mean(amt, 60)
        high20 = roll_max(high_f, 20)
        high60 = roll_max(high_f, 60)
        high120 = roll_max(high_f, 120)
        high250 = roll_max(high_f, 250)
        high20_prev = shift(high20, 1)
        low20 = roll_min(low_f, 20)
        lows60 = roll_min(low_f, 60)
        highs60 = roll_max(high_f, 60)
        # RSI14
        gains = np.where(ret1f > 0, ret1f, 0.0)
        losses = np.where(ret1f < 0, -ret1f, 0.0)
        ag = roll_mean(gains, 14); al = roll_mean(losses, 14)
        with np.errstate(invalid="ignore", divide="ignore"):
            rs = ag / al
            rsi14 = np.where(al > 0, 100.0 - 100.0 / (1.0 + rs), 100.0)
        lim = 0.195 if code.startswith(("30", "68")) else 0.095
        limit_up_20 = roll_sum_bool(ret1f >= lim, 20)
        with np.errstate(invalid="ignore", divide="ignore"):
            spread_raw = (np.maximum(np.maximum(ma5, ma10), np.maximum(ma20, ma60))
                          - np.minimum(np.minimum(ma5, ma10), np.minimum(ma20, ma60))) / c
            ma_spread = np.where(ma60 > 0, spread_raw, np.nan)
        ma_above = ((c > ma5).astype(float) + (c > ma10).astype(float)
                    + (c > ma20).astype(float) + (c > ma60).astype(float))
        # 特征提取函数
        def feature_matrix(idx):
            idx = np.asarray(idx, dtype=int)
            if len(idx) == 0:
                return np.empty((0, len(FEATURES)), dtype=float)
            def safe(x):
                a = np.asarray(x, dtype=float)[idx]
                return a
            cols = []
            rets = {}
            for k in ("ret1", "ret5", "ret20", "ret60", "ret120"):
                if k == "ret1": v = ret1[idx]
                else:
                    w = int(k[3:]); v = np.full(len(idx), np.nan)
                    for q, ii in enumerate(idx):
                        if ii >= w and c[ii] > 0 and c[ii - w] > 0:
                            v[q] = c[ii] / c[ii - w] - 1.0
                cols.append(v)
            cols += [c[idx] / ma5[idx] - 1.0, c[idx] / ma20[idx] - 1.0, c[idx] / ma60[idx] - 1.0,
                     ma_spread[idx], ma_above[idx],
                     c[idx] / high60[idx] - 1.0, c[idx] / high120[idx] - 1.0, c[idx] / high250[idx] - 1.0,
                     vol20[idx], vol60[idx],
                     np.log10(np.maximum(amount20[idx], 1.0)),
                     amount5[idx] / np.where(amount20[idx] > 0, amount20[idx], np.nan),
                     amount20[idx] / np.where(amount60[idx] > 0, amount60[idx], np.nan),
                     rsi14[idx],
                     (high20[idx] - low20[idx]) / c[idx],
                     (c[idx] - lows60[idx]) / np.where(highs60[idx] > lows60[idx], highs60[idx] - lows60[idx], np.nan),
                     limit_up_20[idx],
                     mkt_ret20[idx], mkt_ret60[idx], mkt_vol20[idx]]
            return np.column_stack(cols)
        # 基线抽样
        b_idx = np.arange(MIN_HISTORY + (j % BASELINE_STEP), T, BASELINE_STEP)
        b_idx = b_idx[(valid_hist[b_idx] >= MIN_HISTORY) & np.isfinite(amount20[b_idx])]
        if len(b_idx):
            base_chunks.append(feature_matrix(b_idx))
        # ZigZag 上升波段
        pv = pivots(raw_c, valid_idx, ZIGZAG_THR)
        up_waves = [(a, b, va, vb) for (a, b, va, vb) in pv if vb > va]
        n_waves_all += len(up_waves)
        for lo_i, hi_i, lo, hi in up_waves:
            gain = hi / lo - 1.0
            days = hi_i - lo_i
            if gain < WAVE_MIN_GAIN or days < WAVE_MIN_DAYS:
                continue
            # 路径指标
            seg = c[lo_i:hi_i + 1]
            runmax = np.maximum.accumulate(seg)
            maxdd = float(np.min(seg / runmax - 1.0)) * 100.0 if len(seg) else None
            seg_ret = np.diff(seg) / seg[:-1]
            up_ratio = float(np.mean(seg_ret > 0)) if len(seg_ret) else None
            max_1d = float(np.max(seg_ret)) * 100.0 if len(seg_ret) else None
            lim_n = int(np.sum(seg_ret >= lim)) if len(seg_ret) else 0
            a20 = amount20[lo_i]
            wave_amt_ratio = float(np.mean(amt[lo_i + 1:hi_i + 1]) / a20) if (a20 and a20 > 0) else None
            # 可观测确认锚点
            def first_anchor(cond):
                for u in range(lo_i + 1, hi_i + 1):
                    if cond(u):
                        return u
                return None
            a_break = first_anchor(lambda u: np.isfinite(high20_prev[u]) and c[u] > high20_prev[u])
            a_ma20 = first_anchor(lambda u: np.isfinite(ma20[u]) and c[u] > ma20[u])
            a_bull = first_anchor(lambda u: np.isfinite(ma60[u]) and ma5[u] > ma10[u] > ma20[u] > ma60[u])
            a_ret5 = first_anchor(lambda u: c[u] / c[lo_i] - 1.0 >= 0.05)
            def anchor_fields(a):
                if a is None:
                    return {"rel": None, "gain_at": None, "remain_to_peak": None, "to_peak_days": None}
                return {"rel": int(a - lo_i), "gain_at": float(c[a] / c[lo_i] - 1.0) * 100.0,
                        "remain_to_peak": float(hi / c[a] - 1.0) * 100.0 if c[a] > 0 else None,
                        "to_peak_days": int(hi_i - a)}
            # 起点特征
            fm = feature_matrix([lo_i])
            feat = {k: (float(v) if np.isfinite(v) else None) for k, v in zip(FEATURES, fm[0])}
            # 首个可观测确认点（突破20日高）当日画像：ex-ante 中真正“能看到”的截面
            if a_break is not None:
                fm_b = feature_matrix([a_break])
                b20_feat = {f"b20_{k}": (float(v) if np.isfinite(v) else None)
                            for k, v in zip(FEATURES, fm_b[0])}
            else:
                b20_feat = {f"b20_{k}": None for k in FEATURES}
            # 波段相对等权全市场的超额涨幅
            seg_mkt = mkt_ret1[lo_i + 1:hi_i + 1]
            mkt_wave = float(np.prod(1.0 + seg_mkt) - 1.0) if len(seg_mkt) else 0.0
            excess = float(gain - mkt_wave) * 100.0
            tier = "30-50" if gain < 0.50 else ("50-100" if gain < 1.0 else "100+")
            ab = anchor_fields(a_break); am = anchor_fields(a_ma20)
            au = anchor_fields(a_bull); ar = anchor_fields(a_ret5)
            row = {
                "code": code, "name": names.get(code, ""),
                "trough_date": str(dates[lo_i]), "peak_date": str(dates[hi_i]),
                "trough_idx": int(lo_i), "peak_idx": int(hi_i),
                "trough_price": float(lo), "peak_price": float(hi),
                "gain_pct": float(gain * 100.0), "excess_vs_mkt_pct": excess,
                "duration_days": int(days), "tier": tier,
                "history_bars": int(valid_hist[lo_i]),
                "liquid20": bool(np.isfinite(a20) and a20 >= MIN_LIQUIDITY_AMOUNT20),
                "max_dd_in_wave_pct": maxdd, "up_days_ratio": up_ratio,
                "max_1d_gain_pct": max_1d, "limit_up_days": lim_n,
                "amount_ratio_wave_vs_pre20": wave_amt_ratio,
                "break20_rel_days": ab["rel"], "break20_gain_at_pct": ab["gain_at"],
                "break20_remain_to_peak_pct": ab["remain_to_peak"],
                "break20_to_peak_days": ab["to_peak_days"],
                "ma20_reclaim_rel_days": am["rel"], "ma20_reclaim_gain_at_pct": am["gain_at"],
                "ma20_reclaim_remain_to_peak_pct": am["remain_to_peak"],
                "ma20_reclaim_to_peak_days": am["to_peak_days"],
                "ma_bull_rel_days": au["rel"], "ma_bull_gain_at_pct": au["gain_at"],
                "ma_bull_remain_to_peak_pct": au["remain_to_peak"],
                "ma_bull_to_peak_days": au["to_peak_days"],
                "ret5_confirm_rel_days": ar["rel"], "ret5_confirm_gain_at_pct": ar["gain_at"],
                "ret5_confirm_remain_to_peak_pct": ar["remain_to_peak"],
                "ret5_confirm_to_peak_days": ar["to_peak_days"],
            }
            row.update(feat)
            row.update(b20_feat)
            wave_rows.append(row)
        if (j + 1) % 1000 == 0:
            print(f"[scan] {j+1}/{len(codes)} waves={len(wave_rows)} base_chunks={len(base_chunks)} ({time.time()-t0:.0f}s)", flush=True)

    print(f"[scan done] all zigzag upwaves={n_waves_all}, main_waves(gain>=30%,days>=5)={len(wave_rows)} ({time.time()-t0:.1f}s)", flush=True)
    wdf = pd.DataFrame(wave_rows)
    base = np.vstack(base_chunks) if base_chunks else np.empty((0, len(FEATURES)))
    bdf = pd.DataFrame(base, columns=FEATURES)
    wdf.to_csv(OUT / "main_waves_catalog.csv", index=False, encoding="utf-8-sig")
    # 基线不落全部行，只落指标摘要；抽样足够大
    # 画像统计
    groups = {"baseline": bdf}
    groups["main_all"] = wdf[FEATURES]
    groups["main_liquid"] = wdf.loc[wdf["liquid20"], FEATURES]
    groups["main_mature"] = wdf.loc[wdf["history_bars"] >= MIN_HISTORY, FEATURES]
    groups["main_mature_liquid"] = wdf.loc[(wdf["history_bars"] >= MIN_HISTORY) & wdf["liquid20"], FEATURES]
    for tier in ("30-50", "50-100", "100+"):
        groups[f"tier_{tier}"] = wdf.loc[wdf["tier"] == tier, FEATURES]
    # 首个可观测确认点（突破20日高当日）画像；baseline 列为全样本日分布，仅作量级参照
    b20 = wdf[[f"b20_{f}" for f in FEATURES]].copy()
    b20.columns = FEATURES
    groups["anchor_break20"] = b20
    prof = []
    base_stats = {}
    for f in FEATURES:
        vals = bdf[f].to_numpy(dtype=float); vals = vals[np.isfinite(vals)]
        base_stats[f] = (float(np.mean(vals)) if len(vals) else np.nan,
                         float(np.median(vals)) if len(vals) else np.nan,
                         float(np.std(vals, ddof=1)) if len(vals) > 1 else np.nan,
                         vals)
    for gname, g in groups.items():
        for f in FEATURES:
            vals = g[f].to_numpy(dtype=float); vals = vals[np.isfinite(vals)]
            if len(vals) == 0:
                continue
            bmean, bmed, bstd, bvals = base_stats[f]
            med = float(np.median(vals)); mean = float(np.mean(vals))
            diff_std = (mean - bmean) / bstd if bstd and np.isfinite(bstd) and bstd > 0 else None
            biqr = float(np.percentile(bvals, 75) - np.percentile(bvals, 25)) if len(bvals) else np.nan
            robust_z = (med - bmed) / (0.7413 * biqr) if (np.isfinite(biqr) and biqr > 0) else None
            med_pct = float(np.mean(bvals <= med)) if len(bvals) else None
            prof.append({"group": gname, "feature": f, "n": int(len(vals)),
                         "mean": round(mean, 6), "median": round(med, 6),
                         "p25": round(float(np.percentile(vals, 25)), 6),
                         "p75": round(float(np.percentile(vals, 75)), 6),
                         "baseline_mean": round(bmean, 6) if np.isfinite(bmean) else None,
                         "baseline_median": round(bmed, 6) if np.isfinite(bmed) else None,
                         "mean_diff_vs_base_std": round(diff_std, 4) if diff_std is not None else None,
                         "robust_z_vs_base_median": round(robust_z, 4) if robust_z is not None else None,
                         "median_percentile_in_baseline": round(med_pct, 4) if med_pct is not None else None})
    pd.DataFrame(prof).to_csv(OUT / "feature_profile.csv", index=False, encoding="utf-8-sig")

    # 年度/路径摘要
    wdf["trough_year"] = wdf["trough_date"].str[:4]
    yearly = []
    for y, g in wdf.groupby("trough_year"):
        yearly.append({"year": y, "n": len(g), "liquid_n": int(g["liquid20"].sum()),
                       "gain_median_pct": round(float(g["gain_pct"].median()), 2),
                       "gain_mean_pct": round(float(g["gain_pct"].mean()), 2),
                       "duration_median": float(g["duration_days"].median()),
                       "maxdd_median_pct": round(float(g["max_dd_in_wave_pct"].median()), 2)})
    pd.DataFrame(yearly).to_csv(OUT / "yearly_summary.csv", index=False, encoding="utf-8-sig")

    # 锚点摘要
    anchors = {}
    for key in ("break20", "ma20_reclaim", "ma_bull", "ret5_confirm"):
        col = f"{key}_rel_days"
        vals = wdf[col].dropna()
        anchors[key] = {
            "present_n": int(len(vals)), "present_pct": round(len(vals) / len(wdf) * 100.0, 2),
            "rel_days_median": float(vals.median()) if len(vals) else None,
            "rel_days_p25": float(vals.quantile(0.25)) if len(vals) else None,
            "rel_days_p75": float(vals.quantile(0.75)) if len(vals) else None,
            "gain_at_anchor_median_pct": round(float(wdf[f"{key}_gain_at_pct"].dropna().median()), 2) if len(vals) else None,
            "remain_to_peak_median_pct": round(float(wdf[f"{key}_remain_to_peak_pct"].dropna().median()), 2) if len(vals) else None,
            "to_peak_days_median": float(wdf[f"{key}_to_peak_days"].dropna().median()) if len(vals) else None,
        }
    summary = {
        "schema": "main-wave-history-v0.3", "date": "2026-12-28",
        "period": [str(dates[0]), str(dates[-1])], "codes": len(codes),
        "zigzag_threshold_pct": ZIGZAG_THR * 100,
        "wave_definition": {"min_gain_pct": WAVE_MIN_GAIN * 100, "min_days": WAVE_MIN_DAYS,
                            "thresholds": {"30-50": "30<=gain<50", "50-100": "50<=gain<100", "100+": "gain>=100"}},
        "counts": {"all_zigzag_upwaves": int(n_waves_all), "main_waves": int(len(wdf)),
                   "liquid_main_waves": int(wdf["liquid20"].sum()),
                   "mature_main_waves": int((wdf["history_bars"] >= MIN_HISTORY).sum()),
                   "mature_liquid_main_waves": int(((wdf["history_bars"] >= MIN_HISTORY) & wdf["liquid20"]).sum()),
                   "ipo_or_short_history_waves": int((wdf["history_bars"] < MIN_HISTORY).sum()),
                   "unique_codes": int(wdf["code"].nunique()),
                   "baseline_sample_rows": int(len(bdf))},
        "gain_pct": _quantiles(wdf["gain_pct"]),
        "excess_vs_mkt_pct": _quantiles(wdf["excess_vs_mkt_pct"]),
        "duration_days": _quantiles(wdf["duration_days"]),
        "max_dd_in_wave_pct": _quantiles(wdf["max_dd_in_wave_pct"]),
        "path_metrics": {
            "up_days_ratio": _quantiles(wdf["up_days_ratio"]),
            "max_1d_gain_pct": _quantiles(wdf["max_1d_gain_pct"]),
            "limit_up_days": _quantiles(wdf["limit_up_days"]),
            "amount_ratio_wave_vs_pre20": _quantiles(wdf["amount_ratio_wave_vs_pre20"]),
        },
        "anchor_break20_present": int(wdf["break20_rel_days"].notna().sum()),
        "tiers": {t: int((wdf["tier"] == t).sum()) for t in ("30-50", "50-100", "100+")},
        "anchors": anchors,
        "baseline": {"sampling": "every 20 trading days fixed phase; history>=120; baseline feature distributions only"},
        "production_change_authorized": False,
        "notes": ["ex-post waves; trough features are descriptive, not a tradeable signal",
                  "ZigZag confirmed pivot uses 20% reversal; confirmed pivots exclude the unfinished last leg",
                  "anchor_break20 group = features on the first break-20d-high day; its baseline column is the all-day distribution (not trigger-matched), use raw quantiles only",
                  "no intraday/ST/limit exact rules"],
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"counts": summary["counts"], "gain_pct": summary["gain_pct"],
                      "duration_days": summary["duration_days"], "tiers": summary["tiers"],
                      "anchors": anchors}, ensure_ascii=False, indent=1), flush=True)
    print("out", OUT, f"{time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
