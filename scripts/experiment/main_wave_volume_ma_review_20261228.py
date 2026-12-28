# -*- coding: utf-8 -*-
"""主升浪策略前置研究：量价关系 × 均线粘合（V0.1，离线、确定性）。

只读本地 GM ADJUST_PREV 全 A 日线面板，不触碰生产代码、参数、账户或状态。
T 日收盘计算特征，T+1 开盘为研究入口；历史主升浪仅为事后标签。
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
SRC = BASE / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
OUT = BASE / "t_io" / "validation" / "main_wave_volume_ma_20261228"
START = "2019-01-01"
END = "2026-12-22"  # 12-23 面板不完整，沿用已核实的数据质量边界
MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
CONVERGENCE_MAX = 0.05
CONVERGENCE_LOOKBACK = 5
CONTRACTION_MAX = 0.80
BASE_RANGE_MAX = 0.25
BREAKOUT_MIN_RET1 = 0.03
VOLUME_EXPANSION_MIN = 1.50
COOLDOWN = 20
ROUND_TRIP_COST = 0.0000954 + 0.0005954 + 2 * 0.001
BOOTSTRAP_N = 1000
SEED = 20261228

SPEC = {
    "schema": "main-wave-volume-ma-preregister.v0.1",
    "date": "2026-12-28",
    "start": START,
    "end": END,
    "universe": "local GM ADJUST_PREV A-share panel: 00/30/60/68; includes delisted price histories; no PIT ST flag",
    "min_history_sessions": MIN_HISTORY,
    "min_amount20_cny": MIN_AMOUNT20,
    "signal_time": "T close; features at T use only data through T; base/convergence uses data through T-1",
    "execution_proxy": "T+1 open; missing open and approximate opening limit-up locked are excluded from tradable outcomes",
    "forward_windows": [20, 60],
    "round_trip_cost_rate": ROUND_TRIP_COST,
    "cost_note": "actual fee schedule plus 10 bp per side, subtracted linearly for exploratory net returns; not a portfolio backtest",
    "ma_windows": [5, 10, 20, 60],
    "convergence": "min((max(MA5,10,20,60)-min(MA5,10,20,60))/close) over prior 5 sessions <= 5%",
    "contraction": "prior mean(amount,5)/prior mean(amount,20) <= 0.80 and prior 20-session high-low range / prior close <= 25%",
    "breakout": "close > prior 20-session high; ret1 >= 3%; close above MA5/10/20/60",
    "volume_expansion": "T amount / prior mean(amount,20) >= 1.50",
    "event_cooldown_sessions": COOLDOWN,
    "ex_post_labels": {
        "mfe60_30pct": "max high over T+1..T+60 / T+1 open - 1 >= 30%",
        "trend60_20pct": "close T+60 / T+1 open - 1 >= 20% AND mfe60 >= 30%",
    },
    "groups": {
        "A_convergence": "convergence only",
        "B_convergence_contraction": "convergence + contraction + base range",
        "C_base_breakout_low_volume": "B + breakout + volume ratio < 1.5",
        "D_base_breakout_volume": "B + breakout + volume ratio >= 1.5",
        "E_volume_breakout_without_full_base": "breakout + volume ratio >= 1.5 + NOT full B base",
        "Z_all_eligible_periodic": "neutral all-eligible baseline; each stock deterministically sampled once every 20 calendar sessions",
    },
    "hypotheses": {
        "H1": "convergence alone has no reliable directional edge",
        "H2": "contraction adds information only when followed by a price breakout",
        "H3": "volume expansion improves outcomes versus low-volume breakouts from the same base",
        "H4": "the full base improves outcomes versus volume breakouts without the full base",
    },
    "bias_controls": [
        "no future data in setup or breakout features",
        "entry strictly after signal close",
        "delisted price histories retained where present in source",
        "opening limit-up proxy excluded",
        "all groups and negative results disclosed",
        "year and trailing-60-session equal-weight market regime splits",
        "monthly-cluster bootstrap for event mean; overlapping horizons remain a limitation",
    ],
    "known_limitations": [
        "daily bars cannot establish intraday fillability or queue position",
        "ST historical status and exact historical limit rules unavailable",
        "current source panel has no point-in-time concept membership; this round is stock-level only",
        "adjusted prices are research inputs, not executable quotes",
        "forward MFE is an ex-post diagnostic, not a realizable exit return",
    ],
}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _roll_mean(a: np.ndarray, w: int) -> np.ndarray:
    return pd.DataFrame(a.T).rolling(w, min_periods=w).mean().to_numpy().T


def _roll_max(a: np.ndarray, w: int) -> np.ndarray:
    return pd.DataFrame(a.T).rolling(w, min_periods=w).max().to_numpy().T


def _roll_min(a: np.ndarray, w: int) -> np.ndarray:
    return pd.DataFrame(a.T).rolling(w, min_periods=w).min().to_numpy().T


def _shift(a: np.ndarray, n: int) -> np.ndarray:
    out = np.full_like(a, np.nan)
    if n > 0:
        out[:, n:] = a[:, :-n]
    elif n < 0:
        out[:, :n] = a[:, -n:]
    else:
        out[:] = a
    return out


def _starts(mask: np.ndarray, cooldown: int = COOLDOWN) -> np.ndarray:
    recent = pd.DataFrame(mask.astype(np.float32).T).rolling(cooldown, min_periods=1).sum().to_numpy().T
    prior = _shift(recent, 1)
    prior[:, 0] = 0.0
    return mask & (prior <= 0)


def _hac_mean_t(values: list[float] | np.ndarray, lag: int = 5) -> tuple[float, float, int]:
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 3:
        return (float(np.mean(x)) if n else math.nan, math.nan, n)
    mean = float(np.mean(x))
    e = x - mean
    lrv = float(np.mean(e * e))
    for k in range(1, min(lag, n - 1) + 1):
        gamma = float(np.mean(e[k:] * e[:-k]))
        lrv += 2.0 * (1.0 - k / (lag + 1.0)) * gamma
    se = math.sqrt(max(lrv, 0.0) / n)
    return mean, (mean / se if se > 0 else math.nan), n


def _month_ci(values: np.ndarray, months: np.ndarray) -> tuple[float, float, int]:
    ok = np.isfinite(values)
    values, months = values[ok], months[ok]
    unique = np.unique(months)
    if len(unique) < 3 or len(values) == 0:
        return math.nan, math.nan, int(len(unique))
    groups = [values[months == m] for m in unique]
    rng = np.random.default_rng(SEED)
    boot = np.empty(BOOTSTRAP_N, dtype=float)
    for b in range(BOOTSTRAP_N):
        chosen = rng.integers(0, len(groups), size=len(groups))
        boot[b] = np.mean(np.concatenate([groups[i] for i in chosen]))
    return float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975)), int(len(unique))


def _limit_rate(code: str) -> float:
    return 0.20 if code.startswith(("30", "68")) else 0.10


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "preregister.json").write_text(json.dumps(SPEC, ensure_ascii=False, indent=2), encoding="utf-8")
    meta = json.loads((SRC / "ext_meta.json").read_text(encoding="utf-8"))
    z = np.load(SRC / "ext_panel.npz", allow_pickle=True)
    end_i = list(meta["dates"]).index(END)
    dates = list(meta["dates"])[: end_i + 1]
    codes = list(meta["codes"])
    T, N = len(dates), len(codes)
    start_i = next(i for i, d in enumerate(dates) if d >= START)
    dt_index = pd.to_datetime(dates)
    years = np.array([d[:4] for d in dates], dtype=object)

    close = z["close"][:, :T].astype(np.float32)
    open_ = z["open"][:, :T].astype(np.float32)
    high = z["high"][:, :T].astype(np.float32)
    low = z["low"][:, :T].astype(np.float32)
    volume = z["volume"][:, :T].astype(np.float32)
    amount_raw = z["amount"][:, :T].astype(np.float32)
    amount = np.where(np.isfinite(amount_raw) & (amount_raw > 0), amount_raw, close * volume).astype(np.float32)
    bar_ok = np.isfinite(close) & (close > 0)
    hist_n = np.cumsum(bar_ok, axis=1)
    cff = pd.DataFrame(close.T).ffill().to_numpy().T.astype(np.float32)
    hff = pd.DataFrame(high.T).ffill().to_numpy().T.astype(np.float32)
    lff = pd.DataFrame(low.T).ffill().to_numpy().T.astype(np.float32)

    print("[features] moving averages", flush=True)
    ma5, ma10, ma20, ma60 = [_roll_mean(cff, w) for w in (5, 10, 20, 60)]
    ma_max = np.maximum(np.maximum(ma5, ma10), np.maximum(ma20, ma60))
    ma_min = np.minimum(np.minimum(ma5, ma10), np.minimum(ma20, ma60))
    with np.errstate(invalid="ignore", divide="ignore"):
        spread = (ma_max - ma_min) / cff
    recent_spread = _shift(_roll_min(spread, CONVERGENCE_LOOKBACK), 1)
    amt5_prev = _shift(_roll_mean(amount, 5), 1)
    amt20_prev = _shift(_roll_mean(amount, 20), 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        amount_contract = amt5_prev / amt20_prev
        amount_ratio = amount / amt20_prev
    prev_close = _shift(cff, 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        ret1 = cff / prev_close - 1.0
    prev20_high = _shift(_roll_max(hff, 20), 1)
    prev20_low = _shift(_roll_min(lff, 20), 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        base_range = (prev20_high - prev20_low) / prev_close

    eligible = (bar_ok & (hist_n >= MIN_HISTORY) & (amt20_prev >= MIN_AMOUNT20)
                & np.isfinite(recent_spread) & np.isfinite(base_range) & np.isfinite(amount_ratio))
    convergence = eligible & (recent_spread <= CONVERGENCE_MAX)
    base = convergence & (amount_contract <= CONTRACTION_MAX) & (base_range <= BASE_RANGE_MAX)
    above_ma = (cff > ma5) & (cff > ma10) & (cff > ma20) & (cff > ma60)
    breakout = eligible & (cff > prev20_high) & (ret1 >= BREAKOUT_MIN_RET1) & above_ma
    raw_groups = {
        "A_convergence": convergence,
        "B_convergence_contraction": base,
        "C_base_breakout_low_volume": base & breakout & (amount_ratio < VOLUME_EXPANSION_MIN),
        "D_base_breakout_volume": base & breakout & (amount_ratio >= VOLUME_EXPANSION_MIN),
        "E_volume_breakout_without_full_base": eligible & breakout & (amount_ratio >= VOLUME_EXPANSION_MIN) & (~base),
    }
    groups = {name: _starts(mask) for name, mask in raw_groups.items()}
    for name in groups:
        groups[name][:,:start_i] = False
    # 中性基线不参与条件寻优：每只股票按固定相位每 20 个交易日起样一次。
    baseline_name = "Z_all_eligible_periodic"
    raw_groups[baseline_name] = eligible
    periodic = ((np.arange(N, dtype=np.int32)[:, None] + np.arange(T, dtype=np.int32)[None, :]) % COOLDOWN) == 0
    groups[baseline_name] = eligible & periodic
    groups[baseline_name][:, :start_i] = False

    print("[outcomes] forward returns and ex-post labels", flush=True)
    entry = _shift(open_, -1)
    close20, close60 = _shift(cff, -20), _shift(cff, -60)
    with np.errstate(invalid="ignore", divide="ignore"):
        fwd20 = close20 / entry - 1.0
        fwd60 = close60 / entry - 1.0
    future_high = np.full((N, T), -np.inf, dtype=np.float32)
    future_low = np.full((N, T), np.inf, dtype=np.float32)
    for k in range(1, 61):
        hk = _shift(high, -k)
        lk = _shift(low, -k)
        future_high = np.maximum(future_high, np.where(np.isfinite(hk), hk, -np.inf))
        future_low = np.minimum(future_low, np.where(np.isfinite(lk), lk, np.inf))
    with np.errstate(invalid="ignore", divide="ignore"):
        mfe60 = future_high / entry - 1.0
        mae60 = future_low / entry - 1.0
    time_ok20 = np.arange(T) < T - 20
    time_ok60 = np.arange(T) < T - 60
    fwd20[:, ~time_ok20] = np.nan
    fwd60[:, ~time_ok60] = np.nan
    mfe60[:, ~time_ok60] = np.nan
    mae60[:, ~time_ok60] = np.nan

    entry_ok = np.isfinite(entry) & (entry > 0)
    locked_up = np.zeros((N, T), dtype=bool)
    for i, code in enumerate(codes):
        threshold = _limit_rate(code) - 0.005
        with np.errstate(invalid="ignore", divide="ignore"):
            gap = entry[i] / cff[i] - 1.0
        locked_up[i] = np.isfinite(gap) & (gap >= threshold)
    tradable = entry_ok & (~locked_up)

    # 全 A 等权过去 60 日状态，只使用截至 T 的收益。
    with np.errstate(invalid="ignore", divide="ignore"):
        market_ret = cff / prev_close - 1.0
    market_ret = np.where(bar_ok & np.isfinite(market_ret) & (np.abs(market_ret) <= 0.50), market_ret, np.nan)
    with np.errstate(invalid="ignore"):
        mkt_day = np.nanmean(market_ret, axis=0)
    mkt_s = pd.Series(mkt_day, index=dt_index).fillna(0.0)
    mkt60 = (1.0 + mkt_s).rolling(60, min_periods=60).apply(np.prod, raw=True) - 1.0
    regime = np.where(mkt60.to_numpy() >= 0, "up_or_flat_60", "down_60")

    print("[events] group outcome tables", flush=True)
    summary_rows: list[dict] = []
    yearly_rows: list[dict] = []
    regime_rows: list[dict] = []
    d_event_rows: list[dict] = []
    turnover_rows: list[dict] = []
    for name, mask in groups.items():
        raw = mask & tradable
        ii, tt = np.nonzero(raw)
        r20, r60 = fwd20[ii, tt] - ROUND_TRIP_COST, fwd60[ii, tt] - ROUND_TRIP_COST
        mfe, mae = mfe60[ii, tt], mae60[ii, tt]
        event_months = np.array([dates[t][:7] for t in tt], dtype=object)
        ci_low, ci_high, month_n = _month_ci(r60, event_months)
        ok20, ok60 = np.isfinite(r20), np.isfinite(r60)
        summary_rows.append({
            "group": name,
            "raw_event_starts": int(mask.sum()),
            "tradable_event_starts": int(raw.sum()),
            "opening_limit_up_or_missing_excluded": int(mask.sum() - raw.sum()),
            "n20": int(ok20.sum()),
            "net20_mean_pct": float(np.nanmean(r20) * 100) if ok20.any() else math.nan,
            "net20_median_pct": float(np.nanmedian(r20) * 100) if ok20.any() else math.nan,
            "net20_win_pct": float(np.mean(r20[ok20] > 0) * 100) if ok20.any() else math.nan,
            "n60": int(ok60.sum()),
            "net60_mean_pct": float(np.nanmean(r60) * 100) if ok60.any() else math.nan,
            "net60_median_pct": float(np.nanmedian(r60) * 100) if ok60.any() else math.nan,
            "net60_win_pct": float(np.mean(r60[ok60] > 0) * 100) if ok60.any() else math.nan,
            "net60_month_cluster_ci95_low_pct": ci_low * 100 if np.isfinite(ci_low) else math.nan,
            "net60_month_cluster_ci95_high_pct": ci_high * 100 if np.isfinite(ci_high) else math.nan,
            "signal_months": month_n,
            "mfe60_mean_pct": float(np.nanmean(mfe) * 100) if ok60.any() else math.nan,
            "mae60_mean_pct": float(np.nanmean(mae) * 100) if ok60.any() else math.nan,
            "mfe60_ge30_probability_pct": float(np.mean(mfe[ok60] >= 0.30) * 100) if ok60.any() else math.nan,
            "trend60_label_probability_pct": float(np.mean((mfe[ok60] >= 0.30) & (fwd60[ii, tt][ok60] >= 0.20)) * 100) if ok60.any() else math.nan,
        })
        for year in sorted(set(years[start_i:])):
            sel = ok60 & (years[tt] == year)
            if sel.any():
                yearly_rows.append({"group": name, "year": year, "n60": int(sel.sum()),
                                    "net60_mean_pct": float(np.mean(r60[sel]) * 100),
                                    "net60_median_pct": float(np.median(r60[sel]) * 100),
                                    "mfe60_ge30_pct": float(np.mean(mfe[sel] >= 0.30) * 100)})
        for reg in ("up_or_flat_60", "down_60"):
            sel = ok60 & (regime[tt] == reg)
            if sel.any():
                regime_rows.append({"group": name, "regime": reg, "n60": int(sel.sum()),
                                    "net60_mean_pct": float(np.mean(r60[sel]) * 100),
                                    "net60_median_pct": float(np.median(r60[sel]) * 100),
                                    "net60_win_pct": float(np.mean(r60[sel] > 0) * 100)})
        prev = _shift(raw_groups[name].astype(np.float32), 1)
        valid_pair = eligible & (prev >= 0) & np.isfinite(prev)
        x = raw_groups[name].astype(np.float32)
        new_frac_den = x[:, start_i:].sum()
        new_frac = float((x[:, start_i:] * (1.0 - prev[:, start_i:])).sum() / new_frac_den) if new_frac_den > 0 else math.nan
        a = x[:, 1:][valid_pair[:, 1:]]
        b = prev[:, 1:][valid_pair[:, 1:]]
        ac = float(np.corrcoef(a, b)[0, 1]) if len(a) > 2 and np.std(a) > 0 and np.std(b) > 0 else math.nan
        turnover_rows.append({"group": name, "state_autocorrelation_1d": ac,
                              "implied_new_state_fraction_per_day": new_frac,
                              "note": "state diagnostic, not a portfolio turnover estimate"})
        if name == "D_base_breakout_volume":
            for i, t, a20, a60, up, down in zip(ii, tt, r20, r60, mfe, mae):
                d_event_rows.append({
                    "code": codes[i], "signal_date": dates[t], "entry_date": dates[t + 1],
                    "entry_open": float(entry[i, t]), "ma_spread_recent_pct": float(recent_spread[i, t] * 100),
                    "amount_contract": float(amount_contract[i, t]), "amount_ratio": float(amount_ratio[i, t]),
                    "base_range_pct": float(base_range[i, t] * 100), "ret1_pct": float(ret1[i, t] * 100),
                    "net20_pct": float(a20 * 100) if np.isfinite(a20) else math.nan,
                    "net60_pct": float(a60 * 100) if np.isfinite(a60) else math.nan,
                    "mfe60_pct": float(up * 100) if np.isfinite(up) else math.nan,
                    "mae60_pct": float(down * 100) if np.isfinite(down) else math.nan,
                    "regime": regime[t],
                })

    print("[factor IC] daily cross-sectional rank IC and quintiles", flush=True)
    factors = {"convergence_score": -spread, "contraction_score": -amount_contract}
    ic_rows: list[dict] = []
    bucket_rows: list[dict] = []
    coverage_rows: list[dict] = []
    for t in range(start_i, T - 60):
        common = eligible[:, t] & tradable[:, t]
        coverage_rows.append({"date": dates[t], "year": years[t], "eligible_all": int(eligible[:, t].sum()),
                              "eligible_tradable": int(common.sum())})
        for fname, factor in factors.items():
            for horizon, fwd in ((20, fwd20), (60, fwd60)):
                valid = common & np.isfinite(factor[:, t]) & np.isfinite(fwd[:, t])
                n = int(valid.sum())
                if n < 30:
                    continue
                x = factor[valid, t].astype(float)
                y = (fwd[valid, t] - ROUND_TRIP_COST).astype(float)
                rx = pd.Series(x).rank(method="average").to_numpy()
                ry = pd.Series(y).rank(method="average").to_numpy()
                ic = float(np.corrcoef(rx, ry)[0, 1]) if np.std(rx) > 0 and np.std(ry) > 0 else math.nan
                q = np.minimum(5, np.maximum(1, np.ceil(rx / n * 5).astype(int)))
                rec = {"date": dates[t], "year": years[t], "factor": fname, "horizon": horizon,
                       "n": n, "rank_ic": ic}
                means = []
                for b in range(1, 6):
                    mean_b = float(np.mean(y[q == b])) if np.any(q == b) else math.nan
                    rec[f"q{b}_mean_net_return"] = mean_b
                    means.append(mean_b)
                rec["q5_minus_q1"] = means[4] - means[0]
                ic_rows.append(rec)
    ic_detail = pd.DataFrame(ic_rows)
    ic_detail.to_csv(OUT / "factor_ic_daily.csv", index=False, encoding="utf-8-sig")
    for (fname, horizon), g in ic_detail.groupby(["factor", "horizon"]):
        mean_ic, t_ic, n_days = _hac_mean_t(g["rank_ic"].to_numpy(), lag=horizon)
        mean_spread, t_spread, _ = _hac_mean_t(g["q5_minus_q1"].to_numpy(), lag=horizon)
        for b in range(1, 6):
            vals = g[f"q{b}_mean_net_return"].to_numpy() * 100
            bucket_rows.append({"factor": fname, "horizon": horizon, "bucket": f"Q{b}",
                                "stock_day_mean_net_return_pct": float(np.mean(vals)),
                                "note": "equal weight across daily cross-sectional bucket means; overlapping forward windows"})
        bucket_rows.append({"factor": fname, "horizon": horizon, "bucket": "Q5-Q1",
                            "stock_day_mean_net_return_pct": mean_spread * 100,
                            "hac_t": t_spread, "hac_lag": horizon, "rank_ic_mean": mean_ic, "rank_ic_hac_t": t_ic,
                            "ic_dates": n_days, "note": "high factor score means tighter convergence or stronger contraction"})

    coverage = pd.DataFrame(coverage_rows)
    coverage.to_csv(OUT / "coverage_daily.csv", index=False, encoding="utf-8-sig")
    coverage_summary = coverage.groupby("year")["eligible_tradable"].agg(["mean", "min", "max"]).reset_index()
    summary = pd.DataFrame(summary_rows)
    yearly = pd.DataFrame(yearly_rows)
    regime_df = pd.DataFrame(regime_rows)
    events_d = pd.DataFrame(d_event_rows)
    summary.to_csv(OUT / "setup_metrics.csv", index=False, encoding="utf-8-sig")
    yearly.to_csv(OUT / "yearly_metrics.csv", index=False, encoding="utf-8-sig")
    regime_df.to_csv(OUT / "regime_metrics.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(turnover_rows).to_csv(OUT / "turnover_diagnostics.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(bucket_rows).to_csv(OUT / "factor_buckets_ic.csv", index=False, encoding="utf-8-sig")
    coverage_summary.to_csv(OUT / "coverage_by_year.csv", index=False, encoding="utf-8-sig")
    events_d.to_csv(OUT / "D_event_outcomes.csv", index=False, encoding="utf-8-sig")
    if not events_d.empty:
        cases = pd.concat([
            events_d.dropna(subset=["net60_pct"]).nlargest(15, "net60_pct").assign(case_type="top15_net60"),
            events_d.dropna(subset=["net60_pct"]).nsmallest(15, "net60_pct").assign(case_type="bottom15_net60"),
        ], ignore_index=True)
        cases.to_csv(OUT / "D_systematic_cases.csv", index=False, encoding="utf-8-sig")

    payload = {
        "spec": SPEC,
        "source": {
            "panel": str(SRC / "ext_panel.npz"),
            "panel_sha256": _sha256(SRC / "ext_panel.npz"),
            "meta_sha256": _sha256(SRC / "ext_meta.json"),
            "script_sha256": _sha256(Path(__file__)),
            "codes": N, "dates": T, "panel_start": dates[0], "panel_end": dates[-1],
        },
        "setup_metrics": summary_rows,
        "factor_summary": [r for r in bucket_rows if r["bucket"] == "Q5-Q1"],
        "turnover": turnover_rows,
        "coverage_by_year": coverage_summary.to_dict("records"),
        "readiness": "exploratory_factor_review_only_not_strategy_validated",
    }
    (OUT / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=True), encoding="utf-8")
    print(summary.to_string(index=False), flush=True)
    print(pd.DataFrame(payload["factor_summary"]).to_string(index=False), flush=True)
    print(f"[done] {OUT}", flush=True)


if __name__ == "__main__":
    main()
