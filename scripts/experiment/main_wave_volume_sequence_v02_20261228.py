# -*- coding: utf-8 -*-
"""主升浪 V0.2：异常放量激活 → 缩量整理/均线粘合 → 二次放量。

主研究组不要求箱体突破；箱体标签仅保留在历史消融对照中。
离线事件序列探索，不是完整组合回测；不读写任何生产状态。
所有信号仅使用当时及过去数据，研究入口为信号后一交易日开盘。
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
OUT = BASE / "t_io" / "validation" / "main_wave_volume_sequence_v02_20261228"
START = "2019-01-01"
END = "2026-12-22"
MIN_HISTORY = 120
MIN_PRE_ACTIVATION_AMOUNT20 = 20_000_000.0
ACTIVATION_AVG_RATIO = 1.80
ACTIVATION_DAY_RATIO = 1.50
ACTIVATION_MIN_ABNORMAL_DAYS = 2
ACTIVATION_MIN_CLUSTER_RETURN = 0.03
ACTIVATION_COOLDOWN = 60
CONTRACTION_START = 3
CONTRACTION_END = 15
SECOND_MAX_LAG = 25
CONTRACTION_AMOUNT_RATIO = 0.50
CONTRACTION_CLOSE_HOLD = 0.90
CONTRACTION_LOW_HOLD = 0.85
CONTRACTION_BOX_RANGE_MAX = 0.20
CONVERGENCE_MAX = 0.05
SECOND_VOLUME_RATIO = 1.50
SECOND_MIN_RET1 = 0.02
ROUND_TRIP_COST = 0.0000954 + 0.0005954 + 2 * 0.001
BOOTSTRAP_N = 1000
SEED = 20261228
PRIMARY_GROUP = "F_full_base_second_volume_no_box_requirement"

SPEC = {
    "schema": "main-wave-volume-sequence-preregister.v0.2",
    "primary_group": PRIMARY_GROUP,
    "primary_sequence": "activation -> contraction + convergence -> second expansion; no box-breakout requirement",
    "date": "2026-12-28",
    "start": START,
    "end": END,
    "source": "local GM ADJUST_PREV daily panel, including available delisted histories",
    "interpretation_boundary": "abnormal volume indicates activity/attention, not verified institutional identity or accumulation",
    "activation": {
        "window_sessions": 3,
        "average_amount_vs_prior20": ACTIVATION_AVG_RATIO,
        "individual_day_ratio": ACTIVATION_DAY_RATIO,
        "individual_day_baseline": "each day's own trailing 20-session average amount ending at t-3",
        "min_abnormal_days": ACTIVATION_MIN_ABNORMAL_DAYS,
        "cluster_close_return": ACTIVATION_MIN_CLUSTER_RETURN,
        "cooldown_sessions": ACTIVATION_COOLDOWN,
        "baseline_amount20_min_cny": MIN_PRE_ACTIVATION_AMOUNT20,
    },
    "contraction": {
        "candidate_lag_sessions": [CONTRACTION_START, CONTRACTION_END],
        "recent3_average_amount_vs_activation_average_max": CONTRACTION_AMOUNT_RATIO,
        "close_vs_activation_close_min": CONTRACTION_CLOSE_HOLD,
        "post_activation_low_vs_activation_close_min": CONTRACTION_LOW_HOLD,
        "post_activation_box_range_vs_activation_close_max": CONTRACTION_BOX_RANGE_MAX,
    },
    "ma_convergence": "at contraction candidate close: (max(MA5,10,20,60)-min(MA5,10,20,60))/close <= 5%",
    "second_expansion": {
        "latest_lag_from_activation": SECOND_MAX_LAG,
        "max_lag_from_contraction_candidate": 10,
        "amount_vs_prior5_mean_min": SECOND_VOLUME_RATIO,
        "ret1_min": SECOND_MIN_RET1,
        "close_above_ma5_10_20_60": True,
        "box_breakout": "diagnostic/historical ablation only: close above all post-activation highs before signal day; not required by primary group",
    },
    "execution": "signal close -> next session open; missing open and approximate opening limit-up locked excluded",
    "cost_rate": ROUND_TRIP_COST,
    "forward_windows": [20, 60],
    "groups": {
        "A_activation_only": "entry after 3-day activation",
        "B_second_box_no_base_stages": "activation -> second expansion + box; no contraction/convergence requirement",
        "C_contraction_no_convergence": "activation -> contraction -> second expansion + box; convergence not required",
        "D_convergence_no_contraction": "activation -> convergence -> second expansion + box; contraction not required",
        "E_full_sequence": "activation -> contraction + convergence -> second expansion + box",
        "F_full_base_second_volume_no_box_requirement": "PRIMARY: activation -> contraction + convergence -> second expansion; box not required",
        "Z_neutral_periodic": "eligible stocks sampled every 20 sessions with fixed per-stock phase",
    },
    "ablation_note": "groups select earliest qualifying path per activation under their own rules; samples and signal dates differ, so comparisons are exploratory not causal",
    "ex_post_labels": {
        "mfe60_ge30": "future 60-session max high / next open - 1 >= 30%",
        "trend60": "mfe60 >= 30% and close at T+60 / next open - 1 >= 20%",
    },
    "robustness_slices": ["calendar year", "trailing-60-session equal-weight market regime", "zero/base/double cost diagnostics"],
    "known_limitations": [
        "event study only: no portfolio cash, position sizing, overlapping-holdings policy, exit rule, CAGR or max drawdown",
        "daily bars cannot verify intraday volume sequence or queue fillability",
        "historical ST status and exact daily limit rules unavailable",
        "adjusted prices are not executable quotes",
        "activation identity cannot be inferred from amount and price alone",
        "forward windows overlap and ex-post MFE is not realizable by a defined exit",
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


def _shift(a: np.ndarray, n: int) -> np.ndarray:
    out = np.full_like(a, np.nan)
    if n > 0:
        out[:, n:] = a[:, :-n]
    elif n < 0:
        out[:, :n] = a[:, -n:]
    else:
        out[:] = a
    return out


def _starts(mask: np.ndarray, cooldown: int) -> np.ndarray:
    recent = pd.DataFrame(mask.astype(np.float32).T).rolling(cooldown, min_periods=1).sum().to_numpy().T
    prior = _shift(recent, 1)
    prior[:, 0] = 0.0
    return mask & (prior <= 0)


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

    print("[features] activation and MA state", flush=True)
    amount20 = _roll_mean(amount, 20)
    amount20_prev = _shift(amount20, 1)
    pre_activation_amount20 = _shift(amount20, 3)
    activation_amount3 = _roll_mean(amount, 3)
    with np.errstate(invalid="ignore", divide="ignore"):
        activation_avg_ratio = activation_amount3 / pre_activation_amount20
        activation_day_ratio = amount / pre_activation_amount20
    abnormal_day = activation_day_ratio >= ACTIVATION_DAY_RATIO
    abnormal_days3 = pd.DataFrame(abnormal_day.astype(np.float32).T).rolling(3, min_periods=3).sum().to_numpy().T
    cluster_ret = cff / _shift(cff, 3) - 1.0
    bars3 = bar_ok & _shift(bar_ok.astype(np.float32), 1).astype(bool) & _shift(bar_ok.astype(np.float32), 2).astype(bool)
    activation_raw = (bars3 & (hist_n >= MIN_HISTORY)
                      & (pre_activation_amount20 >= MIN_PRE_ACTIVATION_AMOUNT20)
                      & (activation_avg_ratio >= ACTIVATION_AVG_RATIO)
                      & (abnormal_days3 >= ACTIVATION_MIN_ABNORMAL_DAYS)
                      & (cluster_ret >= ACTIVATION_MIN_CLUSTER_RETURN))
    activation = _starts(activation_raw, ACTIVATION_COOLDOWN)
    activation[:, :start_i] = False

    ma5, ma10, ma20, ma60 = [_roll_mean(cff, w) for w in (5, 10, 20, 60)]
    ma_max = np.maximum(np.maximum(ma5, ma10), np.maximum(ma20, ma60))
    ma_min = np.minimum(np.minimum(ma5, ma10), np.minimum(ma20, ma60))
    with np.errstate(invalid="ignore", divide="ignore"):
        ma_spread = (ma_max - ma_min) / cff
        ret1 = cff / _shift(cff, 1) - 1.0
        second_volume_ratio = amount / _shift(_roll_mean(amount, 5), 1)
    convergence = ma_spread <= CONVERGENCE_MAX
    amount3 = _roll_mean(amount, 3)

    # 市场状态仅用于分层，不进入信号。
    with np.errstate(invalid="ignore", divide="ignore"):
        market_ret = cff / _shift(cff, 1) - 1.0
    market_ret = np.where(bar_ok & np.isfinite(market_ret) & (np.abs(market_ret) <= 0.50), market_ret, np.nan)
    with np.errstate(invalid="ignore"):
        mkt_day = np.nanmean(market_ret, axis=0)
    mkt_s = pd.Series(mkt_day, index=dt_index).fillna(0.0)
    mkt60 = (1.0 + mkt_s).rolling(60, min_periods=60).apply(np.prod, raw=True) - 1.0
    regime = np.where(mkt60.to_numpy() >= 0, "up_or_flat_60", "down_60")

    ai, at = np.nonzero(activation)
    activation_pairs = sorted(zip(ai.tolist(), at.tolist()), key=lambda x: (x[1], x[0]))
    print(f"[sequence] activations={len(activation_pairs)}", flush=True)
    group_names = [
        "A_activation_only",
        "B_second_box_no_base_stages",
        "C_contraction_no_convergence",
        "D_convergence_no_contraction",
        "E_full_sequence",
        "F_full_base_second_volume_no_box_requirement",
    ]
    events: dict[str, list[dict]] = {name: [] for name in group_names}
    requirements = {
        "B_second_box_no_base_stages": (False, False, True),
        "C_contraction_no_convergence": (True, False, True),
        "D_convergence_no_contraction": (False, True, True),
        "E_full_sequence": (True, True, True),
        "F_full_base_second_volume_no_box_requirement": (True, True, False),
    }

    for n, (i, a) in enumerate(activation_pairs, 1):
        events["A_activation_only"].append({"i": i, "a": a, "c": -1, "s": a})
        act_avg = float(activation_amount3[i, a])
        states: list[dict] = []
        for c in range(a + CONTRACTION_START, min(a + CONTRACTION_END, T - 2) + 1):
            if not bar_ok[i, c]:
                continue
            post_low = float(np.nanmin(low[i, a + 1:c + 1])) if c > a else math.nan
            post_high = float(np.nanmax(high[i, a + 1:c + 1])) if c > a else math.nan
            act_close = float(cff[i, a])
            contract = bool(
                np.isfinite(amount3[i, c])
                and amount3[i, c] <= CONTRACTION_AMOUNT_RATIO * act_avg
                and cff[i, c] >= CONTRACTION_CLOSE_HOLD * act_close
                and post_low >= CONTRACTION_LOW_HOLD * act_close
                and (post_high - post_low) <= CONTRACTION_BOX_RANGE_MAX * act_close
            )
            seconds = []
            for s in range(c + 1, min(c + 10, a + SECOND_MAX_LAG, T - 2) + 1):
                if not bar_ok[i, s]:
                    continue
                second = bool(
                    second_volume_ratio[i, s] >= SECOND_VOLUME_RATIO
                    and ret1[i, s] >= SECOND_MIN_RET1
                    and cff[i, s] > ma_max[i, s]
                )
                if not second:
                    continue
                prior_post_high = float(np.nanmax(high[i, a + 1:s])) if s > a + 1 else -np.inf
                box = bool(cff[i, s] > prior_post_high)
                seconds.append({"s": s, "box": box})
            if seconds:
                states.append({"c": c, "contract": contract, "conv": bool(convergence[i, c]), "seconds": seconds})
        for name, (need_contract, need_conv, need_box) in requirements.items():
            found = None
            for state in states:
                if need_contract and not state["contract"]:
                    continue
                if need_conv and not state["conv"]:
                    continue
                for sec in state["seconds"]:
                    if need_box and not sec["box"]:
                        continue
                    found = {"i": i, "a": a, "c": state["c"], "s": sec["s"]}
                    break
                if found is not None:
                    break
            if found is not None:
                events[name].append(found)
        if n % 10000 == 0:
            print(f"  processed {n}/{len(activation_pairs)}", flush=True)

    # 中性基线使用共同历史/流动性资格，不包含激活或序列条件。
    common_eligible = (bar_ok & (hist_n >= MIN_HISTORY) & (amount20_prev >= MIN_PRE_ACTIVATION_AMOUNT20)
                       & np.isfinite(ma_spread))
    periodic = ((np.arange(N, dtype=np.int32)[:, None] + np.arange(T, dtype=np.int32)[None, :]) % 20) == 0
    zi, zt = np.nonzero(common_eligible & periodic)
    events["Z_neutral_periodic"] = [{"i": int(i), "a": int(t), "c": -1, "s": int(t)}
                                    for i, t in zip(zi, zt) if t >= start_i and t < T - 1]

    print("[outcomes] tradable event returns", flush=True)
    metric_rows: list[dict] = []
    yearly_rows: list[dict] = []
    regime_rows: list[dict] = []
    full_rows: list[dict] = []
    all_event_counts = {name: len(events[name]) for name in events}
    for name, rows in events.items():
        out_rows = []
        raw_n = len(rows)
        for e in rows:
            i, a, c, s = e["i"], e["a"], e["c"], e["s"]
            if s + 1 >= T:
                continue
            entry = float(open_[i, s + 1])
            if not np.isfinite(entry) or entry <= 0 or not np.isfinite(cff[i, s]) or cff[i, s] <= 0:
                continue
            gap = entry / float(cff[i, s]) - 1.0
            if gap >= _limit_rate(codes[i]) - 0.005:
                continue
            rec = dict(e)
            rec.update({"code": codes[i], "activation_date": dates[a], "signal_date": dates[s],
                        "entry_date": dates[s + 1], "entry_open": entry,
                        "delay_sessions": s - a, "contraction_date": dates[c] if c >= 0 else "",
                        "activation_avg_ratio": float(activation_avg_ratio[i, a]) if np.isfinite(activation_avg_ratio[i, a]) else math.nan,
                        "ma_spread_at_c_pct": float(ma_spread[i, c] * 100) if c >= 0 and np.isfinite(ma_spread[i, c]) else math.nan,
                        "second_volume_ratio": float(second_volume_ratio[i, s]) if np.isfinite(second_volume_ratio[i, s]) else math.nan,
                        "regime": regime[s]})
            if s + 20 < T and np.isfinite(cff[i, s + 20]):
                rec["gross20"] = float(cff[i, s + 20]) / entry - 1.0
            else:
                rec["gross20"] = math.nan
            if s + 60 < T and np.isfinite(cff[i, s + 60]):
                rec["gross60"] = float(cff[i, s + 60]) / entry - 1.0
                hs = high[i, s + 1:s + 61]
                ls = low[i, s + 1:s + 61]
                rec["mfe60"] = float(np.nanmax(hs)) / entry - 1.0 if np.isfinite(hs).any() else math.nan
                rec["mae60"] = float(np.nanmin(ls)) / entry - 1.0 if np.isfinite(ls).any() else math.nan
            else:
                rec["gross60"] = rec["mfe60"] = rec["mae60"] = math.nan
            out_rows.append(rec)
        gross20 = np.array([r["gross20"] for r in out_rows], dtype=float)
        gross60 = np.array([r["gross60"] for r in out_rows], dtype=float)
        mfe = np.array([r["mfe60"] for r in out_rows], dtype=float)
        mae = np.array([r["mae60"] for r in out_rows], dtype=float)
        months = np.array([r["signal_date"][:7] for r in out_rows], dtype=object)
        ok20, ok60 = np.isfinite(gross20), np.isfinite(gross60)
        net20, net60 = gross20 - ROUND_TRIP_COST, gross60 - ROUND_TRIP_COST
        ci_low, ci_high, month_n = _month_ci(net60, months)
        delays = np.array([r["delay_sessions"] for r in out_rows], dtype=float)
        metric_rows.append({
            "group": name, "raw_events": raw_n, "tradable_events": len(out_rows),
            "excluded_missing_or_limit_entry": raw_n - len(out_rows),
            "mean_delay_from_activation_sessions": float(np.mean(delays)) if len(delays) else math.nan,
            "n20": int(ok20.sum()),
            "net20_mean_pct": float(np.mean(net20[ok20]) * 100) if ok20.any() else math.nan,
            "net20_median_pct": float(np.median(net20[ok20]) * 100) if ok20.any() else math.nan,
            "net20_win_pct": float(np.mean(net20[ok20] > 0) * 100) if ok20.any() else math.nan,
            "n60": int(ok60.sum()),
            "net60_mean_pct": float(np.mean(net60[ok60]) * 100) if ok60.any() else math.nan,
            "net60_median_pct": float(np.median(net60[ok60]) * 100) if ok60.any() else math.nan,
            "net60_win_pct": float(np.mean(net60[ok60] > 0) * 100) if ok60.any() else math.nan,
            "gross60_zero_cost_mean_pct": float(np.mean(gross60[ok60]) * 100) if ok60.any() else math.nan,
            "net60_double_cost_mean_pct": float(np.mean((gross60[ok60] - 2 * ROUND_TRIP_COST) * 100)) if ok60.any() else math.nan,
            "net60_month_cluster_ci95_low_pct": ci_low * 100 if np.isfinite(ci_low) else math.nan,
            "net60_month_cluster_ci95_high_pct": ci_high * 100 if np.isfinite(ci_high) else math.nan,
            "signal_months": month_n,
            "mfe60_mean_pct": float(np.mean(mfe[ok60]) * 100) if ok60.any() else math.nan,
            "mae60_mean_pct": float(np.mean(mae[ok60]) * 100) if ok60.any() else math.nan,
            "mfe60_ge30_pct": float(np.mean(mfe[ok60] >= 0.30) * 100) if ok60.any() else math.nan,
            "trend60_label_pct": float(np.mean((mfe[ok60] >= 0.30) & (gross60[ok60] >= 0.20)) * 100) if ok60.any() else math.nan,
        })
        for year in sorted(set(years[start_i:])):
            sel = ok60 & np.array([r["signal_date"][:4] == year for r in out_rows])
            if sel.any():
                yearly_rows.append({"group": name, "year": year, "n60": int(sel.sum()),
                                    "net60_mean_pct": float(np.mean(net60[sel]) * 100),
                                    "net60_median_pct": float(np.median(net60[sel]) * 100),
                                    "trend60_label_pct": float(np.mean((mfe[sel] >= 0.30) & (gross60[sel] >= 0.20)) * 100)})
        for reg in ("up_or_flat_60", "down_60"):
            sel = ok60 & np.array([r["regime"] == reg for r in out_rows])
            if sel.any():
                regime_rows.append({"group": name, "regime": reg, "n60": int(sel.sum()),
                                    "net60_mean_pct": float(np.mean(net60[sel]) * 100),
                                    "net60_median_pct": float(np.median(net60[sel]) * 100),
                                    "net60_win_pct": float(np.mean(net60[sel] > 0) * 100)})
        if name == PRIMARY_GROUP:
            full_rows = out_rows

    metrics = pd.DataFrame(metric_rows)
    yearly = pd.DataFrame(yearly_rows)
    regime_df = pd.DataFrame(regime_rows)
    full = pd.DataFrame(full_rows)
    metrics.to_csv(OUT / "sequence_metrics.csv", index=False, encoding="utf-8-sig")
    yearly.to_csv(OUT / "yearly_metrics.csv", index=False, encoding="utf-8-sig")
    regime_df.to_csv(OUT / "regime_metrics.csv", index=False, encoding="utf-8-sig")
    full.to_csv(OUT / "F_primary_events.csv", index=False, encoding="utf-8-sig")
    if not full.empty:
        cases = pd.concat([
            full.dropna(subset=["gross60"]).nlargest(15, "gross60").assign(case_type="top15_gross60"),
            full.dropna(subset=["gross60"]).nsmallest(15, "gross60").assign(case_type="bottom15_gross60"),
        ], ignore_index=True)
        cases.to_csv(OUT / "F_primary_cases.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame([{"metric": "activation_events", "value": len(activation_pairs)},
                  {"metric": "activation_raw_conditions", "value": int(activation_raw[:, start_i:].sum())},
                  *[{"metric": f"events_{k}", "value": v} for k, v in all_event_counts.items()]]).to_csv(
        OUT / "sequence_coverage.csv", index=False, encoding="utf-8-sig")
    payload = {
        "spec": SPEC,
        "source": {"panel_sha256": _sha256(SRC / "ext_panel.npz"), "meta_sha256": _sha256(SRC / "ext_meta.json"),
                   "script_sha256": _sha256(Path(__file__)), "codes": N, "dates": T,
                   "panel_start": dates[0], "panel_end": dates[-1]},
        "activation_events": len(activation_pairs),
        "metrics": metric_rows,
        "readiness": "exploratory_sequence_event_review_primary_F_no_box_not_portfolio_backtest",
    }
    (OUT / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=True), encoding="utf-8")
    print(metrics.to_string(index=False), flush=True)
    print(f"[done] {OUT}", flush=True)


if __name__ == "__main__":
    main()
