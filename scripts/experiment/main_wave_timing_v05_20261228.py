# -*- coding: utf-8 -*-
"""主升浪策略 V0.5：把 ret5_confirm 从「个股触发」提升为「市场状态/择时信号」。

背景：V0.4 全事件池显示三类个股触发相对同日期等权合格股票池无选股超额，但
ret5_confirm（自 20 日低点首次反弹 >=+5%）的绝对净收益（60 日 +4.00% vs 中性
基线 +1.98%）主要来自触发时点之后等权市场本身反弹更高（择时）。

V0.5 按预注册规格，只检验一个主问题：
  「弱市反弹时点」本身（买等权合格篮子）是否有可交易超额？

预注册口径（冻结于 preregister.json）：
  · 信号广度 b(t)：当日满足 V0.4 ret5_confirm 触发条件的合格股票数
    （资格：有效历史>=120、20 日均成交额>=2000 万；个股触发各自 20 日冷却）。
  · 主信号 S1：b(t) >= 过去 250 个交易日 b 的 80 分位阈值（不含当日，至少 120 个
    观测值；阈值>0）。
  · 次级信号 S2：S1 且 等权市场过去 60 日收益 mkt_ret60(t) < 0（V0.4 特征线索）。
  · 篮子：信号日 t 收盘后，次日 t+1 开盘等权买入所有 t 日合格且可交易
    （有开盘价、开盘跳空 < 涨跌停幅 - 0.5pp）的股票；持有 H 个交易日后于
    t+H 收盘卖出；个股收益 |r|>300% 视为数据异常剔除；篮子毛收益=等权均值；
    单次往返成本 0.26908%。
  · 主持有期 H=20 个交易日；次级 H=60 个交易日。
  · 对照：非信号日（同期其他合格交易日）、固定相位（每 H 个交易日等间隔非重叠
    入场，起始相位=首个交易日）、全部交易日。
  · 样本外：训练 2019-01-01~2022-12-31；检验 2023-01-01~2026-12-22。
  · 月份聚类 bootstrap（1000 次，seed 20261228）。
  · 晋级闸门（仅主臂 S1/H=20）：净收益均值>0，且相对非信号日均值差在训练期与
    检验期的 95% CI 下界均>0；否则不成立。S1/H=60、S2 为描述性次级臂。

离线只读研究：不读写任何生产状态、订单、账本、策略参数。
"""
from __future__ import annotations

import hashlib
import json
import math
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore", category=RuntimeWarning)

BASE = Path(__file__).resolve().parents[2]
SRC = BASE / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
OUT = BASE / "t_io" / "validation" / "main_wave_timing_v05_20261228"

START = "2019-01-01"
END = "2026-12-22"
TRAIN_END = "2022-12-31"
TEST_START = "2023-01-01"
MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
COOLDOWN = 20
REBOUND_MIN = 0.05
BREADTH_WINDOW = 250
BREADTH_MIN_PERIODS = 120
BREADTH_Q = 0.80
ROUND_TRIP_COST = 0.0000954 + 0.0005954 + 2 * 0.001
HORIZONS = (20, 60)
PRIMARY_H = 20
BOOTSTRAP_N = 1000
SEED = 20261228
RET_CLIP = 3.0

SPEC = {
    "schema": "main-wave-timing-preregister.v0.5",
    "date": "2026-12-28",
    "signal_period": [START, END],
    "train_period": [START, TRAIN_END],
    "test_period": [TEST_START, END],
    "source_panel": "t_io/validation/sector_rotation_ma5_ext_20261226/ext_panel.npz (GM ADJUST_PREV)",
    "breadth": {
        "definition": "count of eligible stocks with first ret5_confirm trigger today; per-stock cooldown 20 sessions",
        "ret5_confirm": "close >= 1.05 * min(close of prior 20 sessions); first trigger; 20-session cooldown",
        "eligibility": {"min_history_bars": MIN_HISTORY, "amount20_min_cny": MIN_AMOUNT20},
    },
    "signals": {
        "S1_breadth_top20": "b(t) >= quantile_0.80(b[t-250..t-1]) with >=120 obs; threshold > 0",
        "S2_breadth_top20_mkt_weak": "S1 and trailing 60-session equal-weight market return mkt_ret60(t) < 0",
    },
    "basket": {
        "universe": "eligible at signal day t, tradable at t+1 open (finite open, gap < limit_rate - 0.5pp)",
        "weight": "equal weight; stock H-day gross = close[t+H]/open[t+1] - 1; drop |r| > 300%",
        "entry": "t+1 open (signal at t close)",
        "exit": "t+H close",
        "cost_rate_round_trip": ROUND_TRIP_COST,
        "primary_horizon": PRIMARY_H,
        "secondary_horizon": 60,
    },
    "comparators": {
        "non_signal": "eligible trading days in same period where signal is False",
        "fixed_phase": "non-overlapping entries every H sessions starting at the first session >= START (phase 0)",
        "all_days": "all eligible trading days with complete forward window",
    },
    "evaluation": {
        "primary_arm": "S1_breadth_top20 x H=20",
        "secondary_arms": ["S1_breadth_top20 x H=60", "S2_breadth_top20_mkt_weak x H=20", "S2_breadth_top20_mkt_weak x H=60"],
        "bootstrap": "month-cluster bootstrap of mean returns and mean differences, 1000 draws, seed 20261228",
        "gate": "primary net mean > 0 AND difference vs non_signal mean CI95 low > 0 in BOTH train and test periods",
        "test": "no threshold/window search; other arms descriptive only",
    },
    "known_limitations": [
        "market-level event study plus non-overlapping trade simulation; no intraday execution",
        "equal-weight eligible basket is a research benchmark; daily rebalancing/turnover not modeled",
        "historical ST and exact limit prices unavailable; approximate limit-up exclusion",
        "signals cluster in time; month-cluster bootstrap used but overlapping windows remain",
        "cash earns 0% between trades; no financing/shorting",
        "cost is a linear round-trip estimate; sensitivity 0x/2x reported",
        "2019-2022 / 2023-2026 share the same market history; not a true independent out-of-sample",
    ],
}


def _shift(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full_like(np.asarray(x, dtype=float), np.nan)
    if n > 0:
        out[n:] = x[:-n]
    elif n < 0:
        out[:n] = x[-n:]
    else:
        out[:] = x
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


def first_starts(mask: np.ndarray, cooldown: int) -> np.ndarray:
    m = np.asarray(mask, dtype=bool)
    cs = np.concatenate([[0], np.cumsum(m.astype(np.int64))])
    idx = np.arange(len(m))
    lo = np.maximum(idx - cooldown, 0)
    prior = cs[idx] - cs[lo]
    return m & (prior == 0)


def _month_ci(values: np.ndarray, months: np.ndarray, seed: int = SEED) -> tuple[float, float, int]:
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
    idx = rng.integers(0, M, size=(BOOTSTRAP_N, M))
    sb = sums[idx].sum(axis=1); cb = cnts[idx].sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        boot = sb / cb
    boot = boot[np.isfinite(boot)]
    if len(boot) < 50:
        return math.nan, math.nan, int(M)
    return float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975)), int(M)


def cluster_diff_ci(v_hi: np.ndarray, m_hi: np.ndarray, v_lo: np.ndarray, m_lo: np.ndarray,
                    seed: int = SEED, n_boot: int = BOOTSTRAP_N) -> tuple[float, float]:
    v_hi, v_lo = np.asarray(v_hi, float), np.asarray(v_lo, float)
    okh, okl = np.isfinite(v_hi), np.isfinite(v_lo)
    if okh.sum() == 0 or okl.sum() == 0:
        return math.nan, math.nan
    months = sorted(set(np.asarray(m_hi, dtype=object)[okh]) | set(np.asarray(m_lo, dtype=object)[okl]))
    if len(months) < 3:
        return math.nan, math.nan
    midx = {m: i for i, m in enumerate(months)}
    M = len(months)
    mh = np.array([midx[x] for x in np.asarray(m_hi, dtype=object)[okh]])
    ml = np.array([midx[x] for x in np.asarray(m_lo, dtype=object)[okl]])
    sh = np.zeros(M); ch = np.zeros(M); sl = np.zeros(M); cl = np.zeros(M)
    np.add.at(sh, mh, v_hi[okh]); np.add.at(ch, mh, 1.0)
    np.add.at(sl, ml, v_lo[okl]); np.add.at(cl, ml, 1.0)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, M, size=(n_boot, M))
    shb = sh[idx].sum(1); chb = ch[idx].sum(1)
    slb = sl[idx].sum(1); clb = cl[idx].sum(1)
    with np.errstate(invalid="ignore", divide="ignore"):
        diff = shb / chb - slb / clb
    diff = diff[np.isfinite(diff)]
    if len(diff) < 50:
        return math.nan, math.nan
    return float(np.quantile(diff, 0.025)), float(np.quantile(diff, 0.975))


def _mean(v):
    v = np.asarray(v, float); v = v[np.isfinite(v)]
    return float(np.mean(v)) if len(v) else math.nan


def _median(v):
    v = np.asarray(v, float); v = v[np.isfinite(v)]
    return float(np.median(v)) if len(v) else math.nan


def _pct(v, thresh=0.0):
    v = np.asarray(v, float); v = v[np.isfinite(v)]
    return float(np.mean(v > thresh) * 100.0) if len(v) else math.nan


def main() -> None:
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "preregister.json").write_text(json.dumps(SPEC, ensure_ascii=False, indent=2), encoding="utf-8")
    meta = json.loads((SRC / "ext_meta.json").read_text(encoding="utf-8"))
    end_i = meta["dates"].index(END)
    dates = np.array(meta["dates"][: end_i + 1])
    T = len(dates)
    start_i = int(np.nonzero(dates >= START)[0][0])
    codes = [str(x) for x in meta["codes"]]
    N = len(codes)
    z = np.load(SRC / "ext_panel.npz", allow_pickle=True)
    close = z["close"][:, :T].astype(np.float32)
    open_ = z["open"][:, :T].astype(np.float32)
    volume = z["volume"][:, :T].astype(np.float32)
    amount_raw = z["amount"][:, :T].astype(np.float32)
    amount = np.where(np.isfinite(amount_raw) & (amount_raw > 0), amount_raw, close * volume).astype(np.float32)
    bar_ok = np.isfinite(close) & (close > 0)
    cff = pd.DataFrame(close.T).ffill().to_numpy().T.astype(np.float32)
    limit_by_i = np.array([0.20 if c.startswith(("30", "68")) else 0.10 for c in codes], dtype=np.float64)

    # 资格矩阵与 20 日均额（与 V0.4 一致）
    hist = np.cumsum(bar_ok, axis=1)
    amt0 = np.where(np.isfinite(amount) & (amount > 0), amount, 0.0).astype(np.float64)
    cs = np.concatenate([np.zeros((N, 1)), np.cumsum(amt0, axis=1)], axis=1)
    a20 = np.full((N, T), np.nan, dtype=np.float32)
    a20[:, 19:] = ((cs[:, 20:] - cs[:, :-20]) / 20.0).astype(np.float32)
    E = bar_ok & (hist >= MIN_HISTORY) & (a20 >= MIN_AMOUNT20)
    del amt0, cs, a20

    # ---------------- breadth: daily ret5_confirm triggers (all eligible, no tradability filter) ----------------
    print("[breadth] computing daily ret5_confirm breadth", flush=True)
    low20_prev = pd.DataFrame(cff.T).rolling(20, min_periods=20).min().shift(1).to_numpy().T.astype(np.float32)
    above5 = np.isfinite(low20_prev) & (low20_prev > 0) & (cff >= low20_prev * (1.0 + REBOUND_MIN))
    b = np.zeros(T, dtype=np.int32)
    n_trig_total = 0
    for j in range(N):
        if int(bar_ok[j].sum()) < MIN_HISTORY:
            continue
        m = first_starts(E[j] & above5[j], COOLDOWN)
        if m.any():
            b += m.astype(np.int32)
            n_trig_total += int(m.sum())
    elig_n = E.sum(axis=0).astype(np.float64)
    del low20_prev, above5
    print(f"[breadth] total triggers={n_trig_total} days_with_trigger={int((b>0).sum())} ({time.time()-t0:.1f}s)", flush=True)

    # ---------------- market trailing returns ----------------
    with np.errstate(invalid="ignore", divide="ignore"):
        rmat = close[:, 1:] / close[:, :-1] - 1.0
    rmat = np.where(np.isfinite(rmat) & (np.abs(rmat) <= 0.5), rmat, np.nan)
    with np.errstate(invalid="ignore"):
        mkt_day = np.nanmean(rmat, axis=0)
    del rmat
    mkt_day = np.nan_to_num(mkt_day, nan=0.0)
    mkt_ret1 = np.concatenate([[0.0], mkt_day])
    mkt_ret20 = np.full(T, np.nan); mkt_ret60 = np.full(T, np.nan)
    for i in range(19, T):
        mkt_ret20[i] = np.prod(1.0 + mkt_ret1[i - 19:i + 1]) - 1.0
    for i in range(59, T):
        mkt_ret60[i] = np.prod(1.0 + mkt_ret1[i - 59:i + 1]) - 1.0

    # ---------------- timing signals ----------------
    b_s = pd.Series(b.astype(float), index=dates)
    thr = b_s.shift(1).rolling(BREADTH_WINDOW, min_periods=BREADTH_MIN_PERIODS).quantile(BREADTH_Q).to_numpy()
    in_period = dates >= START
    S1 = (b >= thr) & np.isfinite(thr) & (thr > 0) & (b > 0) & in_period
    S2 = S1 & np.isfinite(mkt_ret60) & (mkt_ret60 < 0)
    breadth_frac = np.where(elig_n > 0, b / np.maximum(elig_n, 1.0), np.nan)
    print(f"[signal] S1 days={int(S1.sum())} S2 days={int(S2.sum())} thr_median={np.nanmedian(thr[in_period]):.1f}", flush=True)

    # ---------------- basket forward returns ----------------
    print("[basket] computing equal-weight eligible basket returns", flush=True)
    entry = open_[:, 1:].astype(np.float64)
    csig = cff[:, :T - 1].astype(np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        gap = entry / csig - 1.0
    ok_entry = (bar_ok[:, :T - 1] & E[:, :T - 1] & np.isfinite(entry) & (entry > 0)
                & np.isfinite(csig) & (csig > 0) & (gap < (limit_by_i[:, None] - 0.005)))
    basket = {}
    for H in HORIZONS:
        with np.errstate(invalid="ignore", divide="ignore"):
            rH = cff[:, H:].astype(np.float64) / open_[:, 1:T - H + 1].astype(np.float64) - 1.0
        mH = ok_entry[:, :T - H] & np.isfinite(rH) & (np.abs(rH) <= RET_CLIP)
        cnt = mH.sum(axis=0)
        gross = np.full(T, np.nan)
        gross[:T - H] = np.where(cnt > 0, np.nansum(np.where(mH, rH, 0.0), axis=0) / np.maximum(cnt, 1), np.nan)
        # 等权 + 中位数（中位数仅描述，不入主指标）
        med = np.full(T, np.nan)
        if T - H > 0:
            rmm = np.where(mH, rH, np.nan)
            med[:T - H] = np.nanmedian(rmm, axis=0)
        basket[H] = dict(gross=gross, net=gross - ROUND_TRIP_COST, cnt=np.concatenate([cnt, np.zeros(H, dtype=int)]),
                         med=med)
        print(f"  H={H}: mean basket count={cnt.mean():.0f} mean gross={np.nanmean(gross)*100:.2f}%", flush=True)
    del entry, csig, gap, ok_entry

    # ---------------- daily signal panel ----------------
    panel = pd.DataFrame({
        "date": dates,
        "eligible_n": elig_n.astype(int),
        "breadth_count": b.astype(int),
        "breadth_frac": np.round(breadth_frac, 5),
        "breadth_thr_q80_250d": np.round(thr, 2),
        "S1": S1.astype(int),
        "S2": S2.astype(int),
        "mkt_ret20": np.round(mkt_ret20, 5),
        "mkt_ret60": np.round(mkt_ret60, 5),
    })
    for H in HORIZONS:
        panel[f"basket_gross{H}_pct"] = np.round(basket[H]["gross"] * 100.0, 4)
        panel[f"basket_net{H}_pct"] = np.round(basket[H]["net"] * 100.0, 4)
        panel[f"basket_n{H}"] = basket[H]["cnt"]
    panel.to_csv(OUT / "daily_signal_panel.csv", index=False, encoding="utf-8-sig")

    # ---------------- event metrics: signal days vs non-signal / fixed-phase / all-days ----------------
    months = np.array([d[:7] for d in dates], dtype=object)
    years = np.array([d[:4] for d in dates], dtype=object)
    signals = {"S1_breadth_top20": S1, "S2_breadth_top20_mkt_weak": S2}
    fixed_phase = {}
    for H in HORIZONS:
        idx = np.arange(T)
        fixed_phase[H] = ((idx - start_i) % H == 0) & (idx >= start_i) & (idx < T - H)

    def period_mask(pname):
        if pname == "full":
            return in_period
        if pname == "train":
            return (dates >= START) & (dates <= TRAIN_END)
        return dates >= TEST_START

    rows = []
    for sname, sig in signals.items():
        for H in HORIZONS:
            net = basket[H]["net"]
            gross = basket[H]["gross"]
            valid = in_period & np.isfinite(net)
            for pname in ("full", "train", "test"):
                pm = period_mask(pname) & valid
                m_sig = pm & sig
                m_non = pm & ~sig
                m_all = pm
                m_fix = pm & fixed_phase[H]
                if m_sig.sum() == 0:
                    continue
                for label, m in (("signal", m_sig), ("non_signal", m_non), ("all_days", m_all), ("fixed_phase", m_fix)):
                    if m.sum() == 0:
                        continue
                    v = net[m]
                    ci_l, ci_h, n_mon = _month_ci(v, months[m])
                    rows.append({
                        "signal": sname, "horizon": H, "period": pname, "sample": label,
                        "n_days": int(m.sum()),
                        "mean_gross_pct": _mean(gross[m]) * 100,
                        "mean_net_pct": _mean(v) * 100,
                        "median_net_pct": _median(v) * 100,
                        "win_pct": _pct(v),
                        "ci95_low_pct": ci_l * 100 if np.isfinite(ci_l) else math.nan,
                        "ci95_high_pct": ci_h * 100 if np.isfinite(ci_h) else math.nan,
                        "signal_months": n_mon,
                    })
                # differences vs comparators
                for label, mc in (("non_signal", m_non), ("fixed_phase", m_fix), ("all_days", m_all)):
                    if mc.sum() == 0:
                        continue
                    dl, dh = cluster_diff_ci(net[m_sig], months[m_sig], net[mc], months[mc])
                    rows.append({
                        "signal": sname, "horizon": H, "period": pname, "sample": f"diff_signal_minus_{label}",
                        "n_days": int(m_sig.sum()),
                        "mean_gross_pct": math.nan,
                        "mean_net_pct": (_mean(net[m_sig]) - _mean(net[mc])) * 100,
                        "median_net_pct": math.nan,
                        "win_pct": math.nan,
                        "ci95_low_pct": dl * 100 if np.isfinite(dl) else math.nan,
                        "ci95_high_pct": dh * 100 if np.isfinite(dh) else math.nan,
                        "signal_months": int(mc.sum()),
                    })
    mdf = pd.DataFrame(rows)
    mdf.to_csv(OUT / "timing_event_metrics.csv", index=False, encoding="utf-8-sig")

    # ---------------- yearly ----------------
    yrows = []
    for sname, sig in signals.items():
        for H in HORIZONS:
            net = basket[H]["net"]
            valid = in_period & np.isfinite(net)
            for y in sorted(set(years[in_period])):
                m = valid & (years == y) & sig
                mb = valid & (years == y) & ~sig
                if m.sum() == 0:
                    continue
                yrows.append({
                    "signal": sname, "horizon": H, "year": y,
                    "n_signal_days": int(m.sum()), "n_nonsignal_days": int(mb.sum()),
                    "signal_mean_net_pct": _mean(net[m]) * 100,
                    "signal_median_net_pct": _median(net[m]) * 100,
                    "signal_win_pct": _pct(net[m]),
                    "nonsignal_mean_net_pct": _mean(net[mb]) * 100,
                    "diff_pp": (_mean(net[m]) - _mean(net[mb])) * 100,
                })
    pd.DataFrame(yrows).to_csv(OUT / "timing_by_year.csv", index=False, encoding="utf-8-sig")

    # ---------------- non-overlapping trade simulation ----------------
    def simulate(sig: np.ndarray, H: int) -> list[dict]:
        net = basket[H]["net"]
        gross = basket[H]["gross"]
        out = []
        next_allowed = start_i
        for t in range(start_i, T - H):
            if t < next_allowed:
                continue
            if sig[t] and np.isfinite(net[t]):
                out.append({
                    "signal_date": dates[t], "entry_date": dates[t + 1], "exit_date": dates[t + H],
                    "gross_pct": float(gross[t] * 100.0), "net_pct": float(net[t] * 100.0),
                })
                next_allowed = t + H
        return out

    def fixed_trades(H: int) -> list[dict]:
        net = basket[H]["net"]
        gross = basket[H]["gross"]
        out = []
        t = start_i
        while t < T - H:
            if np.isfinite(net[t]):
                out.append({
                    "signal_date": dates[t], "entry_date": dates[t + 1], "exit_date": dates[t + H],
                    "gross_pct": float(gross[t] * 100.0), "net_pct": float(net[t] * 100.0),
                })
            t += H
        return out

    def strat_stats(trades: list[dict], label: str) -> dict:
        if not trades:
            return {"strategy": label, "n_trades": 0}
        rets = np.array([x["net_pct"] / 100.0 for x in trades], dtype=float)
        eq = np.cumprod(1.0 + rets)
        peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
        mdd = float(np.min(eq / peak - 1.0) * 100.0)
        total = float(eq[-1] - 1.0) * 100.0
        n_sessions = T - 1 - start_i
        cagr = ((eq[-1]) ** (252.0 / n_sessions) - 1.0) * 100.0 if eq[-1] > 0 else math.nan
        months_ = np.array([x["entry_date"][:7] for x in trades], dtype=object)
        ci_l, ci_h, _ = _month_ci(rets, months_)
        return {
            "strategy": label, "n_trades": len(trades),
            "mean_net_pct": float(np.mean(rets) * 100.0),
            "median_net_pct": float(np.median(rets) * 100.0),
            "win_pct": float(np.mean(rets > 0) * 100.0),
            "mean_ci95_low_pct": ci_l * 100.0 if np.isfinite(ci_l) else math.nan,
            "mean_ci95_high_pct": ci_h * 100.0 if np.isfinite(ci_h) else math.nan,
            "total_return_pct": total,
            "cagr_pct": cagr,
            "max_dd_trade_level_pct": mdd,
            "first_signal_date": trades[0]["signal_date"], "last_exit_date": trades[-1]["exit_date"],
        }

    trade_rows = []
    strat_rows = []
    for sname, sig in signals.items():
        for H in HORIZONS:
            tr = simulate(sig, H)
            for x in tr:
                x.update({"strategy": f"{sname}_H{H}"})
            trade_rows += tr
            strat_rows.append(strat_stats(tr, f"{sname}_H{H}"))
    for H in HORIZONS:
        tr = fixed_trades(H)
        for x in tr:
            x.update({"strategy": f"fixed_phase_H{H}"})
        trade_rows += tr
        strat_rows.append(strat_stats(tr, f"fixed_phase_H{H}"))
    pd.DataFrame(trade_rows).to_csv(OUT / "timing_trades.csv", index=False, encoding="utf-8-sig")
    sdf = pd.DataFrame(strat_rows)
    sdf.to_csv(OUT / "timing_strategy_summary.csv", index=False, encoding="utf-8-sig")

    # cost sensitivity for primary arm (event study mean)
    cost_sens = []
    for H in HORIZONS:
        net0 = basket[H]["gross"].copy()
        valid = in_period & np.isfinite(net0)
        for sname, sig in signals.items():
            for pname in ("full", "train", "test"):
                pm = period_mask(pname) & valid
                m = pm & sig
                if m.sum() == 0:
                    continue
                cost_sens.append({
                    "signal": sname, "horizon": H, "period": pname, "n_days": int(m.sum()),
                    "zero_cost_mean_pct": _mean(net0[m]) * 100,
                    "base_cost_mean_pct": _mean(net0[m] - ROUND_TRIP_COST) * 100,
                    "double_cost_mean_pct": _mean(net0[m] - 2 * ROUND_TRIP_COST) * 100,
                })
    pd.DataFrame(cost_sens).to_csv(OUT / "timing_cost_sensitivity.csv", index=False, encoding="utf-8-sig")

    # ---------------- robustness: episode clustering, block/quarter bootstrap, ex-outlier years, EW index ----------------
    print("[robust] start", flush=True)
    robust_rows = []
    net20 = basket[PRIMARY_H]["net"]
    s_idx = np.nonzero(S1)[0]
    ep_of_day = np.full(T, -1, dtype=np.int32)
    ep = -1
    prev = -10**9
    for tt in s_idx:
        if tt - prev > COOLDOWN:
            ep += 1
        ep_of_day[tt] = ep
        prev = tt
    n_ep = ep + 1
    ep_sizes = np.array([(ep_of_day == k).sum() for k in range(n_ep)], dtype=float)
    ep_means = np.array([np.nanmean(net20[(ep_of_day == k) & np.isfinite(net20)]) for k in range(n_ep)])
    nonsig_mean20 = np.nanmean(net20[(~S1) & in_period & np.isfinite(net20)])
    robust_rows.append({
        "type": "episode_summary", "signal": "S1_breadth_top20", "horizon": PRIMARY_H, "period": "full",
        "cluster": "episode", "n_units": n_ep, "stat": float(np.median(ep_sizes)),
        "ci_low": float(np.min(ep_sizes)), "ci_high": float(np.max(ep_sizes)),
        "note": f"episode size median/min/max; episodes beating non-signal mean={int((ep_means > nonsig_mean20).sum())}/{n_ep}; episode mean avg={ep_means.mean()*100:.2f}% vs nonsignal {nonsig_mean20*100:.2f}%",
    })

    def block_diff_ci(sig_mask, valid_mask, values, blocks, seed=SEED, n_boot=BOOTSTRAP_N):
        ok = valid_mask & np.isfinite(values)
        sm = ok & sig_mask
        nm = ok & (~sig_mask)
        codes, uniq = pd.factorize(pd.Series(blocks))
        M = len(uniq)
        if M < 3 or sm.sum() == 0 or nm.sum() == 0:
            return math.nan, math.nan, M
        sh = np.bincount(codes, weights=np.where(sm, values, 0.0), minlength=M)
        ch = np.bincount(codes, weights=sm.astype(float), minlength=M)
        sn = np.bincount(codes, weights=np.where(nm, values, 0.0), minlength=M)
        cn = np.bincount(codes, weights=nm.astype(float), minlength=M)
        rng = np.random.default_rng(seed)
        idx = rng.integers(0, M, size=(n_boot, M))
        with np.errstate(invalid="ignore", divide="ignore"):
            diff = sh[idx].sum(1) / np.maximum(ch[idx].sum(1), 1e-9) - sn[idx].sum(1) / np.maximum(cn[idx].sum(1), 1e-9)
        diff = diff[np.isfinite(diff)]
        if len(diff) < 50:
            return math.nan, math.nan, M
        return float(np.quantile(diff, 0.025)) * 100.0, float(np.quantile(diff, 0.975)) * 100.0, M

    block60 = (np.arange(T) // 60).astype(int)
    quarter = pd.PeriodIndex(pd.to_datetime(dates), freq="Q").astype(str).to_numpy()
    for sname, sig in signals.items():
        for H in HORIZONS:
            netv = basket[H]["net"]
            valid = in_period & np.isfinite(netv)
            for pname in ("full", "train", "test"):
                pm = period_mask(pname) & valid
                for cname, blocks in (("block60", block60), ("quarter", quarter)):
                    dl, dh, M = block_diff_ci(sig, pm, netv, blocks)
                    robust_rows.append({
                        "type": "cluster_diff_signal_minus_nonsignal", "signal": sname, "horizon": H, "period": pname,
                        "cluster": cname, "n_units": M,
                        "stat": (_mean(netv[pm & sig]) - _mean(netv[pm & ~sig])) * 100.0,
                        "ci_low": dl, "ci_high": dh, "note": "",
                    })
    # ex-outlier-year differences for S1 (H=20)
    for H in HORIZONS:
        netv = basket[H]["net"]
        valid = in_period & np.isfinite(netv)
        for label, ymask in (("full", np.ones(T, bool)), ("ex2019", years != "2019"),
                             ("ex2019_2024", ~np.isin(years, ["2019", "2024"]))):
            pm = valid & ymask
            robust_rows.append({
                "type": "ex_year_diff", "signal": "S1_breadth_top20", "horizon": H, "period": label,
                "cluster": "none", "n_units": int((pm & S1).sum()),
                "stat": (_mean(netv[pm & S1]) - _mean(netv[pm & ~S1])) * 100.0,
                "ci_low": math.nan, "ci_high": math.nan,
                "note": f"signal mean={_mean(netv[pm & S1])*100:.2f}% nonsignal mean={_mean(netv[pm & ~S1])*100:.2f}%",
            })
    # episode-cluster bootstrap of non-overlapping S1 trade mean
    for H in HORIZONS:
        trs = simulate(S1, H)
        if trs:
            eps = np.array([ep_of_day[int(np.nonzero(dates == x["signal_date"])[0][0])] for x in trs])
            rr = np.array([x["net_pct"] / 100.0 for x in trs])
            codes, uniq = pd.factorize(eps)
            M = len(uniq)
            sm_ = np.bincount(codes, weights=rr, minlength=M)
            cn_ = np.bincount(codes, minlength=M).astype(float)
            rng = np.random.default_rng(SEED)
            idx = rng.integers(0, M, size=(BOOTSTRAP_N, M))
            boot = sm_[idx].sum(1) / cn_[idx].sum(1)
            robust_rows.append({
                "type": "trade_mean_episode_bootstrap", "signal": "S1_breadth_top20", "horizon": H, "period": "full",
                "cluster": "episode", "n_units": M, "stat": float(np.mean(rr) * 100.0),
                "ci_low": float(np.quantile(boot, 0.025) * 100.0),
                "ci_high": float(np.quantile(boot, 0.975) * 100.0), "note": f"n_trades={len(trs)}",
            })
    # equal-weight eligible daily-rebalanced index (no cost) for context
    ew_rets = []
    for t_ in range(start_i, T - 1):
        r_ = cff[:, t_ + 1].astype(float) / cff[:, t_].astype(float) - 1.0
        m_ = E[:, t_] & np.isfinite(r_) & (np.abs(r_) <= 0.3)
        ew_rets.append(float(r_[m_].mean()) if m_.any() else 0.0)
    ew_rets = np.array(ew_rets)
    ew_eq = np.cumprod(1.0 + ew_rets)
    ew_peak = np.maximum.accumulate(np.concatenate([[1.0], ew_eq]))[1:]
    ew_total = float(ew_eq[-1] - 1.0) * 100.0
    ew_cagr = float(ew_eq[-1] ** (252.0 / (T - 1 - start_i)) - 1.0) * 100.0
    ew_mdd = float(np.min(ew_eq / ew_peak - 1.0) * 100.0)
    robust_rows.append({
        "type": "ew_eligible_index_no_cost", "signal": "benchmark", "horizon": 1, "period": "full",
        "cluster": "none", "n_units": len(ew_rets), "stat": ew_total,
        "ci_low": math.nan, "ci_high": math.nan,
        "note": f"daily-rebalanced equal-weight eligible basket, no cost; CAGR={ew_cagr:.2f}% MDD={ew_mdd:.2f}%",
    })
    rdf = pd.DataFrame(robust_rows)
    rdf.to_csv(OUT / "timing_robustness.csv", index=False, encoding="utf-8-sig")
    print(f"[robust] done episodes={n_ep} ({time.time()-t0:.1f}s)", flush=True)

    def _rget(rtype, cluster, signal="S1_breadth_top20", H=20, period="full"):
        r = rdf[(rdf.type == rtype) & (rdf.cluster == cluster) & (rdf.signal == signal)
                & (rdf.horizon == H) & (rdf.period == period)]
        return r.iloc[0].to_dict() if len(r) else {}

    # ---------------- summary ----------------
    def get_row(signal, H, period, sample):
        r = mdf[(mdf.signal == signal) & (mdf.horizon == H) & (mdf.period == period) & (mdf["sample"] == sample)]
        return r.iloc[0].to_dict() if len(r) else {}

    primary = {
        "signal": "S1_breadth_top20", "horizon": PRIMARY_H,
        "full_signal": get_row("S1_breadth_top20", PRIMARY_H, "full", "signal"),
        "full_nonsignal": get_row("S1_breadth_top20", PRIMARY_H, "full", "non_signal"),
        "full_fixed_phase": get_row("S1_breadth_top20", PRIMARY_H, "full", "fixed_phase"),
        "train_diff": get_row("S1_breadth_top20", PRIMARY_H, "train", "diff_signal_minus_non_signal"),
        "test_diff": get_row("S1_breadth_top20", PRIMARY_H, "test", "diff_signal_minus_non_signal"),
        "train_diff_fixed": get_row("S1_breadth_top20", PRIMARY_H, "train", "diff_signal_minus_fixed_phase"),
        "test_diff_fixed": get_row("S1_breadth_top20", PRIMARY_H, "test", "diff_signal_minus_fixed_phase"),
    }
    gate_train = (primary["train_diff"].get("ci95_low_pct", math.nan) > 0)
    gate_test = (primary["test_diff"].get("ci95_low_pct", math.nan) > 0)
    gate_positive = (primary["full_signal"].get("mean_net_pct", math.nan) > 0)
    summary = {
        "schema": "main-wave-timing-v0.5",
        "date": "2026-12-28",
        "counts": {
            "total_ret5_triggers": int(n_trig_total),
            "days_with_trigger": int((b > 0).sum()),
            "signal_days_S1": int(S1.sum()),
            "signal_days_S2": int(S2.sum()),
        },
        "primary_arm": primary,
        "gate": {
            "definition": "primary net mean > 0 AND diff vs non_signal CI95 low > 0 in BOTH train and test",
            "train_pass": bool(gate_train), "test_pass": bool(gate_test),
            "positive_full_mean": bool(gate_positive),
            "passed": bool(gate_train and gate_test and gate_positive),
        },
        "strategy_summary": strat_rows,
        "robustness": {
            "n_episodes_S1": int(n_ep),
            "episode_size_median": float(np.median(ep_sizes)),
            "episode_size_max": float(np.max(ep_sizes)),
            "episodes_beating_nonsignal_mean": int((ep_means > nonsig_mean20).sum()),
            "block60_diff_full": _rget("cluster_diff_signal_minus_nonsignal", "block60"),
            "block60_diff_train": _rget("cluster_diff_signal_minus_nonsignal", "block60", period="train"),
            "block60_diff_test": _rget("cluster_diff_signal_minus_nonsignal", "block60", period="test"),
            "quarter_diff_full": _rget("cluster_diff_signal_minus_nonsignal", "quarter"),
            "quarter_diff_train": _rget("cluster_diff_signal_minus_nonsignal", "quarter", period="train"),
            "quarter_diff_test": _rget("cluster_diff_signal_minus_nonsignal", "quarter", period="test"),
            "ex2019_diff_pp": float(rdf[(rdf.type == "ex_year_diff") & (rdf.horizon == 20) & (rdf.period == "ex2019")]["stat"].iloc[0]),
            "ex2019_2024_diff_pp": float(rdf[(rdf.type == "ex_year_diff") & (rdf.horizon == 20) & (rdf.period == "ex2019_2024")]["stat"].iloc[0]),
            "trade_mean_episode_ci95": _rget("trade_mean_episode_bootstrap", "episode"),
            "ew_eligible_index_no_cost_total_pct": ew_total, "ew_eligible_index_no_cost_cagr_pct": ew_cagr,
            "ew_eligible_index_no_cost_mdd_pct": ew_mdd,
        },
        "production_change_authorized": False,
        "notes": [
            "market-level timing test on equal-weight eligible basket; not a stock-selection test",
            "V0.4 showed individual ret5_confirm events have no cross-sectional excess vs same-date basket",
            "this V0.5 asks whether the dates themselves carry market-timing value",
            "all parameters frozen in preregister.json; secondary arms descriptive only",
            "S1 signals cluster into a small number of episodes; month-cluster CI may overstate precision; block/quarter/episode robustness reported",
            "fixed-phase phase-0 sample is small (n~96 for H=20); its diff CI includes 0; all-day (phase-averaged) comparison is also reported",
        ],
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("[done] " + json.dumps(summary["gate"], ensure_ascii=False), flush=True)
    print(json.dumps(strat_rows, ensure_ascii=False, default=str), flush=True)
    print("out", OUT, f"{time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
