# -*- coding: utf-8 -*-
"""主升浪策略 V0.4：三类可观测触发信号的全事件池 + 失败对照 + 触发日特征分层。

背景：V0.3 已建立事后主升浪样本库（ZigZag 20%、波段涨幅>=30% 且>=5 日），并给出
首个可观测确认点（break20 / ma20_reclaim / ret5_confirm）在成功样本中的滞后与剩余空间。
V0.3 的锚点统计条件在“事后成功”的波段上，没有计入同类突破的失败率。

本脚本在同一全事件池上比较三类可观测触发信号（全部事件、含失败）：
  · break20        收盘首次 > 此前 20 日最高价（不含当日）
  · ma20_reclaim   收盘首次上穿 MA20（前一日收盘 <= MA20）
  · ret5_confirm   收盘较此前 20 日最低收盘首次反弹 >= +5%（V0.3 自摆动低点 +5% 锚点的因果代理）
每个信号各自独立使用 20 个交易日冷却；共同资格：有效历史>=120 日、20 日均成交额>=2000 万。

评价（全部为事后标签，不进入信号）：
  · L1  mfe60_ge30 : T+1 开盘入场后 T+1..T+60 最高价相对入场 >= +30%
  · L2  trend60    : L1 且 T+60 收盘相对 T+1 开盘 >= +20%
  · L3  in_main_wave : 信号日落在 V0.3 成熟+流动主升浪的 [trough+1, peak] 内（事后主升浪命中）
  · 20/60 日净收益（扣单次往返成本 0.26908%）、MAE60
  · 中性基线 Z：同资格股票按固定相位每 20 个交易日抽样

特征分层：触发日收盘可得的 25 个特征（与 V0.3 同定义），分位阈值仅在训练期
2019-2022 冻结并原样应用到 2023-2026 检验期；报告分位组命中率/收益与 Q5-Q1 差，
并对全期 Q5-Q1 做月份聚类 bootstrap 置信区间。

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
CATALOG = BASE / "t_io" / "validation" / "main_wave_history_20261228" / "main_waves_catalog.csv"
OUT = BASE / "t_io" / "validation" / "main_wave_event_study_v04_20261228"

START = "2019-01-01"
END = "2026-12-22"
TRAIN_START = "2019-01-01"
TRAIN_END = "2022-12-31"
TEST_START = "2023-01-01"
MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
COOLDOWN = 20
REBOUND_MIN = 0.05
MFE_HIT = 0.30
TREND_RET = 0.20
ROUND_TRIP_COST = 0.0000954 + 0.0005954 + 2 * 0.001
BOOTSTRAP_N = 1000
SEED = 20261228

TRIGGERS = ("break20", "ma20_reclaim", "ret5_confirm", "Z_neutral_periodic")
SIGNAL_TRIGGERS = ("break20", "ma20_reclaim", "ret5_confirm")
FEATURES = [
    "ret1", "ret5", "ret20", "ret60", "ret120",
    "dist_ma5", "dist_ma20", "dist_ma60", "ma_spread", "ma_above_count",
    "dd_high60", "dd_high120", "dd_high250", "vol20", "vol60",
    "amount20_log10", "amount_ratio_5_20", "amount_ratio_20_60",
    "rsi14", "range20", "price_position_60", "limit_up_20",
    "mkt_ret20", "mkt_ret60", "mkt_vol20",
]

SPEC = {
    "schema": "main-wave-event-study-preregister.v0.4",
    "date": "2026-12-28",
    "signal_period": [START, END],
    "train_period": [TRAIN_START, TRAIN_END],
    "test_period": [TEST_START, END],
    "source_panel": "t_io/validation/sector_rotation_ma5_ext_20261226/ext_panel.npz (GM ADJUST_PREV)",
    "wave_label_source": "t_io/validation/main_wave_history_20261228/main_waves_catalog.csv (mature+liquid main waves)",
    "eligibility": {
        "min_history_bars": MIN_HISTORY,
        "amount20_min_cny": MIN_AMOUNT20,
        "bar_ok_at_signal": True,
    },
    "triggers": {
        "break20": "close > max(high of prior 20 sessions excluding signal day); first trigger; cooldown 20 sessions",
        "ma20_reclaim": "close > MA20 and prior close <= MA20; first trigger; cooldown 20 sessions",
        "ret5_confirm": "close >= 1.05 * min(close of prior 20 sessions); first trigger; cooldown 20 sessions (causal proxy for V0.3 +5% rebound-from-trough anchor)",
        "Z_neutral_periodic": "eligible stocks sampled every 20 sessions with fixed per-stock phase (t % 20 == j % 20)",
    },
    "cooldown_sessions": COOLDOWN,
    "execution": "signal close -> next session open; missing/zero open and approximate opening limit-up locked excluded (gap >= limit_rate - 0.5pp)",
    "limit_rate": {"30/68": 0.20, "others": 0.10},
    "cost_rate_round_trip": ROUND_TRIP_COST,
    "forward_windows": [20, 60],
    "labels": {
        "mfe60_ge30": "max(high[T+1..T+60]) / entry_open(T+1) - 1 >= 30% (requires full 60-session window)",
        "trend60": "mfe60 >= 30% and close[T+60] / entry_open(T+1) - 1 >= 20%",
        "in_main_wave": "signal day t within (trough_idx, peak_idx] of a V0.3 mature+liquid main wave of same code",
        "net20/net60": "gross return at close T+20 / T+60 minus round-trip cost",
    },
    "quintiles": "cut points at train-period 20/40/60/80 percentiles using unique values, frozen and applied unchanged to full/train/test; ties may yield <5 bins",
    "benchmark": {
        "definition": "same-date equal-weight average gross20/gross60 over all eligible stocks under identical eligibility and next-open entry/tradable rules (costless; |return|<=300% finite)",
        "net_excess": "event gross - benchmark gross - round_trip_cost (benchmark costless; conservative for event)",
    },
    "bootstrap": "month-cluster bootstrap of mean/net60 difference and hit-rate difference, 1000 draws, seed 20261228",
    "known_limitations": [
        "event study only: no portfolio, cash, position sizing, overlapping-holding policy or exit rule",
        "daily bars cannot verify intraday triggers or queue fillability",
        "historical ST status and exact daily limit rules unavailable",
        "ex-post labels (MFE60/trend60/in_main_wave) are evaluation labels, not signals",
        "in_main_wave wave definition uses ZigZag(20%) confirmed pivots; unfinished last leg excluded",
        "quintile cut points frozen on train period; test-period bin sizes may drift",
    ],
}


# ---------------- numeric helpers ----------------
def _shift(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full_like(np.asarray(x, dtype=float), np.nan)
    if n > 0:
        out[n:] = x[:-n]
    elif n < 0:
        out[:n] = x[-n:]
    else:
        out[:] = x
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
    cs = np.cumsum(xf)
    cs2 = np.cumsum(xf * xf)
    s1 = cs[w - 1:].copy()
    s1[1:] -= cs[:-w]
    s2 = cs2[w - 1:].copy()
    s2[1:] -= cs2[:-w]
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
    s = cs[w - 1:].copy()
    s[1:] -= cs[:-w]
    out[w - 1:] = s
    return out


def first_starts(mask: np.ndarray, cooldown: int) -> np.ndarray:
    """mask 首次成立（同信号冷却 cooldown 个交易日）。"""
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
    sb = sums[idx].sum(axis=1)
    cb = cnts[idx].sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        boot = sb / cb
    boot = boot[np.isfinite(boot)]
    if len(boot) < 50:
        return math.nan, math.nan, int(M)
    return float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975)), int(M)


def cluster_diff_ci(v_hi: np.ndarray, m_hi: np.ndarray, v_lo: np.ndarray, m_lo: np.ndarray,
                    seed: int = SEED, n_boot: int = BOOTSTRAP_N) -> tuple[float, float]:
    """月份聚类 bootstrap：mean(v_hi) - mean(v_lo)，NaN 忽略。"""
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


def _pct(v: np.ndarray) -> float:
    v = np.asarray(v, float)
    v = v[np.isfinite(v)]
    return float(np.mean(v) * 100.0) if len(v) else math.nan


def _median(v: np.ndarray) -> float:
    v = np.asarray(v, float)
    v = v[np.isfinite(v)]
    return float(np.median(v)) if len(v) else math.nan


def _mean(v: np.ndarray) -> float:
    v = np.asarray(v, float)
    v = v[np.isfinite(v)]
    return float(np.mean(v)) if len(v) else math.nan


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
    code_str = np.array(codes)
    z = np.load(SRC / "ext_panel.npz", allow_pickle=True)
    close = z["close"][:, :T].astype(np.float32)
    open_ = z["open"][:, :T].astype(np.float32)
    high = z["high"][:, :T].astype(np.float32)
    low = z["low"][:, :T].astype(np.float32)
    volume = z["volume"][:, :T].astype(np.float32)
    amount_raw = z["amount"][:, :T].astype(np.float32)
    amount = np.where(np.isfinite(amount_raw) & (amount_raw > 0), amount_raw, close * volume).astype(np.float32)

    # ffilled matrices（与 V0.3 相同：连续价格前值填充）
    cff_all = pd.DataFrame(close.T).ffill().to_numpy().T.astype(np.float32)
    hff_all = pd.DataFrame(high.T).ffill().to_numpy().T.astype(np.float32)
    lff_all = pd.DataFrame(low.T).ffill().to_numpy().T.astype(np.float32)
    bar_ok_all = np.isfinite(close) & (close > 0)

    # 等权全市场基准（剔除 |r|>50%）
    with np.errstate(invalid="ignore", divide="ignore"):
        rmat = close[:, 1:] / close[:, :-1] - 1.0
    rmat = np.where(np.isfinite(rmat) & (np.abs(rmat) <= 0.5), rmat, np.nan)
    with np.errstate(invalid="ignore"):
        mkt_day = np.nanmean(rmat, axis=0)
    del rmat
    mkt_day = np.nan_to_num(mkt_day, nan=0.0)
    mkt_ret1 = np.concatenate([[0.0], mkt_day])
    Tlen = len(mkt_ret1)

    def _cum_prod_ret(x, w):
        out = np.full(len(x), np.nan)
        for i in range(w - 1, len(x)):
            out[i] = np.prod(1.0 + x[i - w + 1:i + 1]) - 1.0
        return out

    mkt_ret20 = _cum_prod_ret(mkt_ret1, 20)
    mkt_ret60 = _cum_prod_ret(mkt_ret1, 60)
    mkt_vol20 = roll_std(mkt_ret1, 20) * math.sqrt(252.0) * 100.0
    assert Tlen == T, (Tlen, T)

    # 匹配池基准：同资格股票、同入口规则、同窗口的等权平均收益（不含成本）
    limit_by_i = np.array([0.20 if c.startswith(("30", "68")) else 0.10 for c in codes], dtype=np.float64)
    _hist = np.cumsum(bar_ok_all, axis=1)
    _amt0 = np.where(np.isfinite(amount) & (amount > 0), amount, 0.0).astype(np.float64)
    _cs = np.concatenate([np.zeros((N, 1)), np.cumsum(_amt0, axis=1)], axis=1)
    _a20 = np.full((N, T), np.nan, dtype=np.float32)
    _a20[:, 19:] = ((_cs[:, 20:] - _cs[:, :-20]) / 20.0).astype(np.float32)
    _elig = bar_ok_all & (_hist >= MIN_HISTORY) & (_a20 >= MIN_AMOUNT20)
    _entry = open_[:, 1:].astype(np.float64)
    _csig = cff_all[:, :T - 1].astype(np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        _gap = _entry / _csig - 1.0
    _ok_entry = (bar_ok_all[:, :T - 1] & _elig[:, :T - 1] & np.isfinite(_entry) & (_entry > 0)
                 & np.isfinite(_csig) & (_csig > 0) & (_gap < (limit_by_i[:, None] - 0.005)))
    bench20 = np.full(T, np.nan, dtype=np.float64)
    bench60 = np.full(T, np.nan, dtype=np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        _r20 = cff_all[:, 20:].astype(np.float64) / open_[:, 1:T - 19].astype(np.float64) - 1.0
        _r60 = cff_all[:, 60:].astype(np.float64) / open_[:, 1:T - 59].astype(np.float64) - 1.0
    _m20 = _ok_entry[:, :T - 20] & np.isfinite(_r20) & (np.abs(_r20) <= 3.0)
    bench20[:T - 20] = np.nansum(np.where(_m20, _r20, 0.0), axis=0) / np.maximum(_m20.sum(axis=0), 1)
    _m60 = _ok_entry[:, :T - 60] & np.isfinite(_r60) & (np.abs(_r60) <= 3.0)
    bench60[:T - 60] = np.nansum(np.where(_m60, _r60, 0.0), axis=0) / np.maximum(_m60.sum(axis=0), 1)
    del _entry, _csig, _gap, _ok_entry, _r20, _r60, _m20, _m60, _amt0, _cs, _hist, _elig, _a20
    print(f"[bench] matched equal-weight 60d mean(2019+)={float(np.nanmean(bench60[start_i:])):.4f} ({time.time()-t0:.1f}s)", flush=True)

    # 主升浪标签区间（V0.3 成熟+流动主升浪）
    cat = pd.read_csv(CATALOG, dtype={"code": str})
    cat["code"] = cat["code"].str.zfill(6)
    cat = cat[(cat["history_bars"] >= 120) & (cat["liquid20"].astype(str).str.lower() == "true")].copy()
    waves_by_code: dict[str, list[tuple[int, int, float, float, int]]] = {}
    tier_map = {"30-50": 0, "50-100": 1, "100+": 2}
    for r in cat.itertuples():
        waves_by_code.setdefault(r.code, []).append(
            (int(r.trough_idx), int(r.peak_idx), float(r.trough_price), float(r.peak_price), tier_map[r.tier]))
    print(f"[load] {N} codes x {T} dates {dates[0]}~{dates[-1]}; label waves={len(cat)} ({time.time()-t0:.1f}s)", flush=True)

    FEAT = len(FEATURES)
    # 每类触发收集：code 索引、时间索引、特征矩阵、主升浪标签
    ev: dict[str, dict[str, list]] = {
        tr: {"i": [], "t": [], "X": [], "inwave": [], "pos": [], "remain": [], "tier": []}
        for tr in TRIGGERS
    }

    for j in range(N):
        raw_c = close[j].astype(float)
        valid = bar_ok_all[j]
        if int(valid.sum()) < MIN_HISTORY:
            continue
        c = cff_all[j].astype(float)
        hf = hff_all[j].astype(float)
        lf = lff_all[j].astype(float)
        amt = amount[j].astype(float)
        amt = np.where(np.isfinite(amt) & (amt > 0), amt, 0.0)
        hist_n = np.cumsum(valid)
        with np.errstate(invalid="ignore", divide="ignore"):
            ret1 = c / _shift(c, 1) - 1.0
        ret1f = np.where(np.isfinite(ret1), ret1, 0.0)
        ma5, ma10, ma20, ma60 = [roll_mean(c, w) for w in (5, 10, 20, 60)]
        vol20 = roll_std(ret1f, 20) * math.sqrt(252.0) * 100.0
        vol60 = roll_std(ret1f, 60) * math.sqrt(252.0) * 100.0
        amount5 = roll_mean(amt, 5)
        amount20 = roll_mean(amt, 20)
        amount60 = roll_mean(amt, 60)
        high20 = roll_max(hf, 20)
        high60 = roll_max(hf, 60)
        high120 = roll_max(hf, 120)
        high250 = roll_max(hf, 250)
        high20_prev = _shift(high20, 1)
        low20 = roll_min(lf, 20)
        lows60 = roll_min(lf, 60)
        highs60 = roll_max(hf, 60)
        gains = np.where(ret1f > 0, ret1f, 0.0)
        losses = np.where(ret1f < 0, -ret1f, 0.0)
        ag = roll_mean(gains, 14)
        al = roll_mean(losses, 14)
        with np.errstate(invalid="ignore", divide="ignore"):
            rsi14 = np.where(al > 0, 100.0 - 100.0 / (1.0 + ag / al), 100.0)
        lim = 0.195 if codes[j].startswith(("30", "68")) else 0.095
        limit_up_20 = roll_sum_bool(ret1f >= lim, 20)
        with np.errstate(invalid="ignore", divide="ignore"):
            spread_raw = (np.maximum(np.maximum(ma5, ma10), np.maximum(ma20, ma60))
                          - np.minimum(np.minimum(ma5, ma10), np.minimum(ma20, ma60))) / c
        ma_spread = np.where(ma60 > 0, spread_raw, np.nan)
        ma_above = ((c > ma5).astype(float) + (c > ma10).astype(float)
                    + (c > ma20).astype(float) + (c > ma60).astype(float))
        # 特征矩阵（与 V0.3 FEATURES 顺序一致）
        F = np.empty((T, FEAT), dtype=np.float32)
        F[:, 0] = ret1
        F[:, 1] = c / _shift(c, 5) - 1.0
        F[:, 2] = c / _shift(c, 20) - 1.0
        F[:, 3] = c / _shift(c, 60) - 1.0
        F[:, 4] = c / _shift(c, 120) - 1.0
        with np.errstate(invalid="ignore", divide="ignore"):
            F[:, 5] = c / ma5 - 1.0
            F[:, 6] = c / ma20 - 1.0
            F[:, 7] = c / ma60 - 1.0
        F[:, 8] = ma_spread
        F[:, 9] = ma_above
        with np.errstate(invalid="ignore", divide="ignore"):
            F[:, 10] = c / high60 - 1.0
            F[:, 11] = c / high120 - 1.0
            F[:, 12] = c / high250 - 1.0
        F[:, 13] = vol20
        F[:, 14] = vol60
        F[:, 15] = np.log10(np.maximum(amount20, 1.0))
        with np.errstate(invalid="ignore", divide="ignore"):
            F[:, 16] = amount5 / np.where(amount20 > 0, amount20, np.nan)
            F[:, 17] = amount20 / np.where(amount60 > 0, amount60, np.nan)
            F[:, 19] = (high20 - low20) / c
            F[:, 20] = (c - lows60) / np.where(highs60 > lows60, highs60 - lows60, np.nan)
        F[:, 18] = rsi14
        F[:, 21] = limit_up_20
        F[:, 22] = mkt_ret20
        F[:, 23] = mkt_ret60
        F[:, 24] = mkt_vol20

        elig = (valid & (hist_n >= MIN_HISTORY) & np.isfinite(amount20)
                & (amount20 >= MIN_AMOUNT20) & np.isfinite(ma60) & np.isfinite(high20_prev))
        # 触发信号（互不依赖）
        m_break = first_starts(elig & (c > high20_prev), COOLDOWN)
        prev_above = np.concatenate([[False], c[:-1] > ma20[:-1]]) if T > 1 else np.zeros(T, bool)
        m_ma20 = first_starts(elig & (c > ma20) & (~prev_above), COOLDOWN)
        low20c_prev = _shift(roll_min(c, 20), 1)
        with np.errstate(invalid="ignore"):
            above5 = np.isfinite(low20c_prev) & (low20c_prev > 0) & (c >= low20c_prev * (1.0 + REBOUND_MIN))
        m_ret5 = first_starts(elig & above5, COOLDOWN)
        m_neutral = elig & ((np.arange(T) % 20) == (j % 20))

        # 主升浪标签区间数组（该股票）
        wave_tier_arr = np.full(T, -1, dtype=np.int8)
        wave_pos_arr = np.full(T, np.nan, dtype=np.float32)
        wave_rem_arr = np.full(T, np.nan, dtype=np.float32)
        for (lo, hi, tp, pp, tier_c) in waves_by_code.get(codes[j], []):
            lo = max(int(lo), 0); hi = min(int(hi), T - 1)
            if hi <= lo:
                continue
            sl = slice(lo + 1, hi + 1)
            wave_tier_arr[sl] = tier_c
            seg = c[sl]
            with np.errstate(invalid="ignore", divide="ignore"):
                wave_pos_arr[sl] = (np.arange(lo + 1, hi + 1) - lo) / float(hi - lo)
                wave_rem_arr[sl] = (pp / seg - 1.0).astype(np.float32)

        for tr, mask in (("break20", m_break), ("ma20_reclaim", m_ma20),
                         ("ret5_confirm", m_ret5), ("Z_neutral_periodic", m_neutral)):
            ts = np.nonzero(mask)[0]
            ts = ts[ts >= start_i]
            if len(ts) == 0:
                continue
            nn = len(ts)
            ev[tr]["i"].append(np.full(nn, j, dtype=np.int32))
            ev[tr]["t"].append(ts.astype(np.int32))
            ev[tr]["X"].append(F[ts])
            ev[tr]["inwave"].append(wave_tier_arr[ts] >= 0)
            ev[tr]["tier"].append(wave_tier_arr[ts])
            ev[tr]["pos"].append(wave_pos_arr[ts])
            ev[tr]["remain"].append(wave_rem_arr[ts])
        if (j + 1) % 1000 == 0:
            print(f"[scan] {j+1}/{N} events=" + ",".join(
                f"{tr}={sum(len(a) for a in ev[tr]['t'])}" for tr in TRIGGERS) + f" ({time.time()-t0:.0f}s)", flush=True)

    for tr in TRIGGERS:
        ev[tr]["i"] = np.concatenate(ev[tr]["i"]) if ev[tr]["i"] else np.array([], dtype=np.int32)
        ev[tr]["t"] = np.concatenate(ev[tr]["t"]) if ev[tr]["t"] else np.array([], dtype=np.int32)
        ev[tr]["X"] = np.vstack(ev[tr]["X"]) if ev[tr]["X"] else np.empty((0, FEAT), dtype=np.float32)
        for k in ("inwave", "tier", "pos", "remain"):
            ev[tr][k] = np.concatenate(ev[tr][k]) if ev[tr][k] else np.array([], dtype=float)
    print("[scan done] raw events: " + ", ".join(
        f"{tr}={len(ev[tr]['i'])}" for tr in TRIGGERS) + f" ({time.time()-t0:.1f}s)", flush=True)

    # ---------------- outcomes ----------------
    data: dict[str, dict] = {}
    store_rows: list[pd.DataFrame] = []
    for tr in TRIGGERS:
        I = ev[tr]["i"].astype(np.int64)
        TT = ev[tr]["t"].astype(np.int64)
        raw_n = len(I)
        X = ev[tr]["X"]
        inwave = ev[tr]["inwave"].astype(bool)
        tier = ev[tr]["tier"].astype(np.int16)
        pos = ev[tr]["pos"].astype(float)
        remain = ev[tr]["remain"].astype(float)
        if raw_n == 0:
            continue
        ok_t1 = TT + 1 < T
        entry = np.full(raw_n, np.nan, dtype=float)
        entry[ok_t1] = open_[I[ok_t1], TT[ok_t1] + 1].astype(float)
        sig_c = cff_all[I, TT].astype(float)
        with np.errstate(invalid="ignore", divide="ignore"):
            gap = entry / sig_c - 1.0
        tradable = (ok_t1 & np.isfinite(entry) & (entry > 0) & np.isfinite(sig_c) & (sig_c > 0)
                    & (gap < (limit_by_i[I] - 0.005)))
        n_tr = int(tradable.sum())
        I = I[tradable]; TT = TT[tradable]; X = X[tradable]
        inwave = inwave[tradable]; tier = tier[tradable]
        pos = pos[tradable]; remain = remain[tradable]
        entry = entry[tradable]
        n = len(I)
        ok20 = (TT + 20) < T
        c20 = np.full(n, np.nan)
        tmp = cff_all[I[ok20], (TT[ok20] + 20)].astype(float)
        c20[ok20] = tmp
        with np.errstate(invalid="ignore", divide="ignore"):
            gross20 = c20 / entry - 1.0
        ok60 = (TT + 60) < T
        c60 = np.full(n, np.nan)
        tmp = cff_all[I[ok60], (TT[ok60] + 60)].astype(float)
        c60[ok60] = tmp
        with np.errstate(invalid="ignore", divide="ignore"):
            gross60 = c60 / entry - 1.0
        mfe = np.full(n, np.nan); mae = np.full(n, np.nan)
        idx_full = np.nonzero(ok60 & np.isfinite(entry))[0]
        CH = 40000
        for a in range(0, len(idx_full), CH):
            sel = idx_full[a:a + CH]
            rows = I[sel][:, None]
            cols = TT[sel][:, None] + np.arange(1, 61)[None, :]
            hs = high[rows, cols].astype(float)
            ls = low[rows, cols].astype(float)
            hs = np.where(np.isfinite(hs), hs, -np.inf)
            ls = np.where(np.isfinite(ls), ls, np.inf)
            mfe[sel] = hs.max(axis=1) / entry[sel] - 1.0
            mae[sel] = ls.min(axis=1) / entry[sel] - 1.0
        net20 = gross20 - ROUND_TRIP_COST
        net60 = gross60 - ROUND_TRIP_COST
        b20 = bench20[TT]
        b60 = bench60[TT]
        # 基准为无成本等权组合收益；事件端扣成本，比较偏保守
        net_ex20 = gross20 - b20 - ROUND_TRIP_COST
        net_ex60 = gross60 - b60 - ROUND_TRIP_COST
        hit = (mfe >= MFE_HIT).astype(float)
        hit[~np.isfinite(mfe)] = np.nan
        trend = ((mfe >= MFE_HIT) & (gross60 >= TREND_RET)).astype(float)
        trend[~np.isfinite(mfe)] = np.nan
        sig_dates = dates[TT]
        years = np.array([d[:4] for d in sig_dates], dtype=object)
        months = np.array([d[:7] for d in sig_dates], dtype=object)
        data[tr] = dict(
            raw_n=raw_n, tradable_n=n_tr, excluded=raw_n - n_tr,
            I=I, TT=TT, X=X, entry=entry, inwave=inwave, tier=tier, pos=pos, remain=remain,
            gross20=gross20, gross60=gross60, net20=net20, net60=net60, mfe=mfe, mae=mae,
            hit=hit, trend=trend, bench20=b20, bench60=b60, ex20=net_ex20, ex60=net_ex60,
            sig_dates=sig_dates, years=years, months=months,
        )
        if tr in SIGNAL_TRIGGERS:
            df = pd.DataFrame({
                "trigger": tr, "code": code_str[I], "signal_date": sig_dates, "entry_date": dates[TT + 1],
                "entry_open": np.round(entry, 4),
                "gross20": np.round(gross20, 6), "gross60": np.round(gross60, 6),
                "net20": np.round(net20, 6), "net60": np.round(net60, 6),
                "mfe60": np.round(mfe, 6), "mae60": np.round(mae, 6),
                "bench60": np.round(b60, 6), "net_excess60": np.round(net_ex60, 6),
                "mfe60_ge30": hit, "trend60": trend,
                "in_main_wave": inwave.astype(int), "wave_tier": tier,
                "wave_pos_pct": np.round(pos * 100.0, 2), "wave_remain_pct": np.round(remain * 100.0, 2),
            })
            for fi, f in enumerate(FEATURES):
                df[f] = np.round(X[:, fi].astype(float), 5)
            store_rows.append(df)
        print(f"[outcomes] {tr}: raw={raw_n} tradable={n_tr} excl={raw_n-n_tr} n60={int(np.isfinite(gross60).sum())} ({time.time()-t0:.1f}s)", flush=True)

    # ---------------- summary metrics ----------------
    def _period_masks(d):
        yr = d["years"]
        tr_m = (yr >= TRAIN_START[:4]) & (yr <= TRAIN_END[:4])
        te_m = yr >= TEST_START[:4]
        return {"full": np.ones(len(yr), dtype=bool), "train": tr_m, "test": te_m}

    metric_rows = []
    for tr in TRIGGERS:
        if tr not in data:
            continue
        d = data[tr]
        pm = _period_masks(d)
        for pname in ("full", "train", "test"):
            m = pm[pname]
            n = int(m.sum())
            if n == 0:
                continue
            ok60 = m & np.isfinite(d["mfe"])
            hitv = d["hit"][ok60]; trendv = d["trend"][ok60]
            net20v = d["net20"][m & np.isfinite(d["net20"])]
            net60v = d["net60"][ok60]
            mae_v = d["mae"][ok60]
            mfe_v = d["mfe"][ok60]
            months60 = d["months"][ok60]
            ci_l, ci_h, n_mon = _month_ci(net60v, months60)
            hci_l, hci_h, _ = _month_ci(hitv, months60)
            ex60v = d["ex60"][ok60]
            eci_l, eci_h, _ = _month_ci(ex60v, months60)
            inw = d["inwave"][m]
            pos_v = d["pos"][m & d["inwave"]]
            rem_v = d["remain"][m & d["inwave"]]
            metric_rows.append({
                "trigger": tr, "period": pname,
                "raw_events": d["raw_n"] if pname == "full" else math.nan,
                "tradable_events": n,
                "excluded_missing_or_limit_entry": d["excluded"] if pname == "full" else math.nan,
                "n20": int(np.isfinite(net20v).sum()),
                "net20_mean_pct": _mean(net20v) * 100, "net20_median_pct": _median(net20v) * 100,
                "net20_win_pct": _pct(net20v > 0),
                "n60": int(ok60.sum()),
                "net60_mean_pct": _mean(net60v) * 100, "net60_median_pct": _median(net60v) * 100,
                "net60_win_pct": _pct(net60v > 0),
                "net60_month_ci95_low_pct": ci_l * 100 if np.isfinite(ci_l) else math.nan,
                "net60_month_ci95_high_pct": ci_h * 100 if np.isfinite(ci_h) else math.nan,
                "gross60_zero_cost_mean_pct": _mean(d["gross60"][ok60]) * 100,
                "net60_double_cost_mean_pct": _mean(d["gross60"][ok60] - 2 * ROUND_TRIP_COST) * 100,
                "bench60_mean_pct": _mean(d["bench60"][ok60]) * 100,
                "net_excess20_mean_pct": _mean(d["ex20"][m & np.isfinite(d["ex20"])]) * 100,
                "net_excess60_mean_pct": _mean(ex60v) * 100,
                "net_excess60_median_pct": _median(ex60v) * 100,
                "net_excess60_win_pct": _pct(ex60v > 0),
                "net_excess60_month_ci95_low_pct": eci_l * 100 if np.isfinite(eci_l) else math.nan,
                "net_excess60_month_ci95_high_pct": eci_h * 100 if np.isfinite(eci_h) else math.nan,
                "mae60_mean_pct": _mean(mae_v) * 100, "mae60_median_pct": _median(mae_v) * 100,
                "mfe60_mean_pct": _mean(mfe_v) * 100, "mfe60_median_pct": _median(mfe_v) * 100,
                "mfe60_ge30_pct": _pct(hitv),
                "mfe60_ge30_month_ci95_low_pct": hci_l * 100 if np.isfinite(hci_l) else math.nan,
                "mfe60_ge30_month_ci95_high_pct": hci_h * 100 if np.isfinite(hci_h) else math.nan,
                "trend60_label_pct": _pct(trendv),
                "in_main_wave_pct": _pct(inw.astype(float)),
                "in_wave_median_pos_pct": _median(pos_v) * 100 if len(pos_v) else math.nan,
                "in_wave_median_remain_pct": _median(rem_v) * 100 if len(rem_v) else math.nan,
                "signal_months": n_mon,
            })
    metrics = pd.DataFrame(metric_rows)
    metrics.to_csv(OUT / "event_metrics.csv", index=False, encoding="utf-8-sig")

    year_rows = []
    for tr in TRIGGERS:
        if tr not in data:
            continue
        d = data[tr]
        for y in sorted(set(d["years"])):
            m = d["years"] == y
            ok60 = m & np.isfinite(d["mfe"])
            if m.sum() == 0:
                continue
            year_rows.append({
                "trigger": tr, "year": y, "tradable_events": int(m.sum()),
                "n60": int(ok60.sum()),
                "net60_mean_pct": _mean(d["net60"][ok60]) * 100,
                "net60_median_pct": _median(d["net60"][ok60]) * 100,
                "net60_win_pct": _pct(d["net60"][ok60] > 0),
                "mae60_median_pct": _median(d["mae"][ok60]) * 100,
                "mfe60_ge30_pct": _pct(d["hit"][ok60]),
                "trend60_label_pct": _pct(d["trend"][ok60]),
                "in_main_wave_pct": _pct(d["inwave"][m].astype(float)),
                "bench60_mean_pct": _mean(d["bench60"][ok60]) * 100,
                "net_excess60_mean_pct": _mean(d["ex60"][ok60]) * 100,
                "net_excess60_median_pct": _median(d["ex60"][ok60]) * 100,
            })
    pd.DataFrame(year_rows).to_csv(OUT / "event_metrics_by_year.csv", index=False, encoding="utf-8-sig")

    # ---------------- feature quintiles & lift ----------------
    print("[quintiles] start", flush=True)
    q_rows = []
    lift_rows = []
    for tr in SIGNAL_TRIGGERS:
        if tr not in data:
            continue
        d = data[tr]
        n = len(d["I"])
        if n == 0:
            continue
        yr = d["years"]
        train_m = (yr >= TRAIN_START[:4]) & (yr <= TRAIN_END[:4])
        test_m = yr >= TEST_START[:4]
        full_m = np.ones(n, dtype=bool)
        pm = {"full": full_m, "train": train_m, "test": test_m}
        ok60_full = np.isfinite(d["mfe"])
        inwave_v = d["inwave"].astype(float)
        for fi, f in enumerate(FEATURES):
            vals = d["X"][:, fi].astype(float)
            fin = np.isfinite(vals)
            tr_vals = vals[train_m & fin]
            if len(tr_vals) < 200:
                continue
            cuts = np.unique(np.nanquantile(tr_vals, [0.2, 0.4, 0.6, 0.8]))
            if len(cuts) == 0:
                continue
            nb = len(cuts) + 1
            bins = np.full(n, -1, dtype=np.int16)
            bins[fin] = np.searchsorted(cuts, vals[fin], side="right")
            for pname in ("full", "train", "test"):
                m = pm[pname]
                for b in range(nb):
                    sel = m & (bins == b)
                    nsel = int(sel.sum())
                    if nsel == 0:
                        continue
                    sel60 = sel & ok60_full
                    q_rows.append({
                        "trigger": tr, "feature": f, "period": pname, "bin": b,
                        "n": nsel, "n60": int(sel60.sum()),
                        "feature_median": _median(vals[sel]),
                        "mfe60_ge30_pct": _pct(d["hit"][sel60]),
                        "trend60_label_pct": _pct(d["trend"][sel60]),
                        "net20_median_pct": _median(d["net20"][sel & np.isfinite(d["net20"])]) * 100,
                        "net60_mean_pct": _mean(d["net60"][sel60]) * 100,
                        "net60_median_pct": _median(d["net60"][sel60]) * 100,
                        "mae60_median_pct": _median(d["mae"][sel60]) * 100,
                        "net_excess60_mean_pct": _mean(d["ex60"][sel60]) * 100,
                        "in_main_wave_pct": _pct(inwave_v[sel]),
                    })
            obs_bins = [b for b in range(nb) if ((bins == b) & train_m).any()]
            if len(obs_bins) < 2:
                continue
            lo_bin = (bins == obs_bins[0])
            hi_bin = (bins == obs_bins[-1])

            # hit: rate difference in percentage points
            hit_lift = {}
            for pname in ("full", "train", "test"):
                selh = hi_bin & pm[pname] & ok60_full
                sell = lo_bin & pm[pname] & ok60_full
                a = d["hit"][selh]; b = d["hit"][sell]
                a = a[np.isfinite(a)]; b = b[np.isfinite(b)]
                hit_lift[pname] = (float(np.mean(a) - np.mean(b)) * 100.0) if len(a) and len(b) else math.nan
            net_lift = {}
            for pname in ("full", "train", "test"):
                selh = hi_bin & pm[pname] & ok60_full
                sell = lo_bin & pm[pname] & ok60_full
                a = d["net60"][selh]; b = d["net60"][sell]
                a = a[np.isfinite(a)]; b = b[np.isfinite(b)]
                net_lift[pname] = (float(np.mean(a) - np.mean(b)) * 100.0) if len(a) and len(b) else math.nan
            ex_lift = {}
            for pname in ("full", "train", "test"):
                selh = hi_bin & pm[pname] & ok60_full
                sell = lo_bin & pm[pname] & ok60_full
                a = d["ex60"][selh]; b = d["ex60"][sell]
                a = a[np.isfinite(a)]; b = b[np.isfinite(b)]
                ex_lift[pname] = (float(np.mean(a) - np.mean(b)) * 100.0) if len(a) and len(b) else math.nan
            iw_lift = {}
            for pname in ("full", "train", "test"):
                a = inwave_v[hi_bin & pm[pname]]; b = inwave_v[lo_bin & pm[pname]]
                iw_lift[pname] = (float(np.mean(a) - np.mean(b)) * 100.0) if len(a) and len(b) else math.nan
            # full-period month-cluster CI
            selh = hi_bin & full_m & ok60_full
            sell = lo_bin & full_m & ok60_full
            hit_ci_lo, hit_ci_hi = cluster_diff_ci(d["hit"][selh], d["months"][selh], d["hit"][sell], d["months"][sell])
            net_ci_lo, net_ci_hi = cluster_diff_ci(d["net60"][selh], d["months"][selh], d["net60"][sell], d["months"][sell])
            ex_ci_lo, ex_ci_hi = cluster_diff_ci(d["ex60"][selh], d["months"][selh], d["ex60"][sell], d["months"][sell])
            lift_rows.append({
                "trigger": tr, "feature": f, "n_bins": nb,
                "n_full": int((full_m & fin).sum()), "n_train": int((train_m & fin).sum()), "n_test": int((test_m & fin).sum()),
                "q1_median_value": _median(vals[lo_bin]), "q5_median_value": _median(vals[hi_bin]),
                "mfe60_ge30_lift_pp_full": hit_lift["full"], "mfe60_ge30_lift_pp_train": hit_lift["train"],
                "mfe60_ge30_lift_pp_test": hit_lift["test"],
                "mfe60_ge30_lift_ci95_low_full": hit_ci_lo * 100 if np.isfinite(hit_ci_lo) else math.nan,
                "mfe60_ge30_lift_ci95_high_full": hit_ci_hi * 100 if np.isfinite(hit_ci_hi) else math.nan,
                "net60_lift_pp_full": net_lift["full"], "net60_lift_pp_train": net_lift["train"],
                "net60_lift_pp_test": net_lift["test"],
                "net60_lift_ci95_low_full": net_ci_lo * 100 if np.isfinite(net_ci_lo) else math.nan,
                "net60_lift_ci95_high_full": net_ci_hi * 100 if np.isfinite(net_ci_hi) else math.nan,
                "net_excess60_lift_pp_full": ex_lift["full"], "net_excess60_lift_pp_train": ex_lift["train"],
                "net_excess60_lift_pp_test": ex_lift["test"],
                "net_excess60_lift_ci95_low_full": ex_ci_lo * 100 if np.isfinite(ex_ci_lo) else math.nan,
                "net_excess60_lift_ci95_high_full": ex_ci_hi * 100 if np.isfinite(ex_ci_hi) else math.nan,
                "in_main_wave_lift_pp_full": iw_lift["full"], "in_main_wave_lift_pp_train": iw_lift["train"],
                "in_main_wave_lift_pp_test": iw_lift["test"],
                "hit_train_test_same_sign": bool(np.sign(hit_lift["train"]) == np.sign(hit_lift["test"])),
                "net60_train_test_same_sign": bool(np.sign(net_lift["train"]) == np.sign(net_lift["test"])),
            })
        print(f"[quintiles] {tr} done ({time.time()-t0:.1f}s)", flush=True)
    qdf = pd.DataFrame(q_rows)
    ldf = pd.DataFrame(lift_rows)
    qdf.to_csv(OUT / "feature_quintiles.csv", index=False, encoding="utf-8-sig")
    ldf.to_csv(OUT / "feature_lift.csv", index=False, encoding="utf-8-sig")

    # ---------------- events parquet & summary ----------------
    if store_rows:
        evdf = pd.concat(store_rows, ignore_index=True)
        evdf.to_parquet(OUT / "events_signals.parquet", index=False, compression="snappy")
        n_ev = len(evdf)
    else:
        n_ev = 0
    prim = metrics[(metrics["period"] == "full")].copy()

    def _row(tr):
        r = prim[prim["trigger"] == tr]
        return r.iloc[0].to_dict() if len(r) else {}

    top_hit = []
    if len(ldf):
        for tr in SIGNAL_TRIGGERS:
            sub = ldf[ldf["trigger"] == tr].copy()
            sub["abs_hit"] = sub["mfe60_ge30_lift_pp_full"].abs()
            for r in sub.sort_values("abs_hit", ascending=False).head(8).itertuples():
                top_hit.append({"trigger": tr, "feature": r.feature,
                                "hit_lift_pp_full": round(float(r.mfe60_ge30_lift_pp_full), 2),
                                "hit_lift_pp_train": round(float(r.mfe60_ge30_lift_pp_train), 2),
                                "hit_lift_pp_test": round(float(r.mfe60_ge30_lift_pp_test), 2),
                                "net60_lift_pp_full": round(float(r.net60_lift_pp_full), 2),
                                "net60_lift_pp_train": round(float(r.net60_lift_pp_train), 2),
                                "net60_lift_pp_test": round(float(r.net60_lift_pp_test), 2),
                                "ci95_low": round(float(r.mfe60_ge30_lift_ci95_low_full), 2),
                                "ci95_high": round(float(r.mfe60_ge30_lift_ci95_high_full), 2)})
    summary = {
        "schema": "main-wave-event-study-v0.4",
        "date": "2026-12-28",
        "counts": {tr: {"raw_events": data[tr]["raw_n"], "tradable_events": data[tr]["tradable_n"],
                        "excluded_missing_or_limit_entry": data[tr]["excluded"]}
                   for tr in TRIGGERS if tr in data},
        "events_parquet_rows": n_ev,
        "full_period_metrics": {tr: _row(tr) for tr in TRIGGERS if tr in data},
        "top_feature_lifts_by_trigger": top_hit,
        "production_change_authorized": False,
        "notes": [
            "ex-post labels only for evaluation; no trigger is a validated strategy",
            "all trigger definitions and quintile rules frozen in preregister.json",
            "quintile cut points frozen on train period 2019-2022; test-period bin sizes may drift",
            "in_main_wave uses V0.3 mature+liquid ZigZag(20%) confirmed waves; unfinished last leg excluded",
            "event study only; no portfolio/exit/cash/slot model",
        ],
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("[done] " + json.dumps(summary["counts"], ensure_ascii=False), flush=True)
    print("out", OUT, f"{time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
