# -*- coding: utf-8 -*-
"""主升浪 V14b：第二买点/第一买点的趋势退出规则复验（2026-12-30 owner）。

用户指出固定 40 天持有不适用于第二买点；本脚本改用趋势退出：
  · MA10：收盘破 MA10 → 次日开盘卖（当前生产第一买点退出）
  · MA5：收盘破 MA5 → 次日开盘卖
  · MA5_after20_else_MA10：浮盈达到 +20% 前用破 MA10，达到后改用破 MA5
  · MA5_or_blowoff：破 MA5 或「天量+长上影」→ 次日开盘卖
  · MA5_after20_else_MA10_or_blowoff：上两者组合
  · 天量+长上影：volume/vma20 >= 2.0 且 上影线/收盘 >= 2.5% 且 上影 >= 1.5×实体
最大持有 120 交易日，未触发退出则最后一日收盘卖；入场统一为信号日次日开盘。
超额基准：同入场日、同退出日的全市场等权（entry_ok 池）收益，按退出价类型（开盘/收盘）匹配。
训练 2019-2022 / 检验 2023-2026；月聚类 bootstrap。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
PANEL = ROOT / "t_io" / "validation" / "main_wave_timing_v06_20261228" / "ext_panel_ext_20261225.npz"
V14 = ROOT / "t_io" / "validation" / "main_wave_second_entry_v14_20261230" / "second_entry_events_v14.parquet"
CAND = ROOT / "t_io" / "validation" / "main_wave_volume_refine_v12_20261229" / "candidates_volume_features.parquet"
OUT = ROOT / "t_io" / "validation" / "main_wave_second_entry_exits_v14b_20261230"
COST = 0.0000954 + 0.0005954 + 2 * 0.001
SEED = 20261230
BOOT_N = 400
MAX_HOLD = 120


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


def stat(v, months):
    v = np.asarray(v, float); ok = np.isfinite(v)
    vv = v[ok]; mm = np.asarray(months, object)[ok]
    if len(vv) == 0:
        return {"n": 0}
    lo, hi, M = month_ci(vv, mm)
    return {"n": int(len(vv)), "mean": round(float(vv.mean()), 2),
            "median": round(float(np.median(vv)), 2),
            "win_pct": round(float((vv > 0).mean() * 100), 1),
            "ci_lo": lo, "ci_hi": hi}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    z = np.load(PANEL, allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]]); T = len(dates)
    codes = [str(x) for x in z["codes"]]; N = len(codes)
    d2i = {d: i for i, d in enumerate(dates)}; c2j = {c: j for j, c in enumerate(codes)}
    close = z["close"].astype(np.float32); open_ = z["open"].astype(np.float32)
    high = z["high"].astype(np.float32); low = z["low"].astype(np.float32)
    vol = np.where(np.isfinite(z["volume"].astype(np.float32)), z["volume"].astype(np.float32), 0).astype(np.float64)
    amt_raw = z["amount"].astype(np.float32)
    bar_ok = np.isfinite(close) & (close > 0)
    hist = np.cumsum(bar_ok, axis=1)
    amt = np.where(np.isfinite(amt_raw) & (amt_raw > 0), amt_raw, close * vol)
    amt = np.where(np.isfinite(amt) & (amt > 0), amt, 0).astype(np.float64)
    cff = pd.DataFrame(close.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    highf = pd.DataFrame(high.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    lowf = pd.DataFrame(low.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    cs = np.concatenate([np.zeros((N, 1)), np.cumsum(amt, axis=1)], axis=1)
    a20 = np.full((N, T), np.nan, np.float32); a20[:, 19:] = ((cs[:, 20:] - cs[:, :-20]) / 20).astype(np.float32)
    elig = bar_ok & (hist >= 120) & (a20 >= 20_000_000.0)
    lim_rate = np.array([0.20 if c.startswith(("30", "68")) else 0.10 for c in codes])
    ma5 = pd.DataFrame(cff.T, copy=False).rolling(5, min_periods=5).mean().to_numpy(dtype=np.float32).T
    ma10 = pd.DataFrame(cff.T, copy=False).rolling(10, min_periods=10).mean().to_numpy(dtype=np.float32).T
    vma20 = pd.DataFrame(vol.astype(np.float32).T, copy=False).rolling(20, min_periods=20).mean().to_numpy(dtype=np.float32).T
    entry_ok = np.zeros((N, T), bool); e_idx = np.arange(1, T)
    with np.errstate(invalid="ignore", divide="ignore"):
        gap = open_[:, e_idx] / close[:, e_idx - 1] - 1
    entry_ok[:, e_idx] = (elig[:, e_idx - 1] & bar_ok[:, e_idx - 1]
                          & np.isfinite(open_[:, e_idx]) & (open_[:, e_idx] > 0)
                          & np.isfinite(gap) & (gap < (lim_rate[:, None] - 0.005)))
    # exit signal arrays
    nb5 = np.zeros((N, T), int); nb10 = np.zeros((N, T), int); nblow = np.zeros((N, T), int)
    for j in range(N):
        cond5 = np.isfinite(cff[j]) & np.isfinite(ma5[j]) & (cff[j] < ma5[j])
        idx = np.where(cond5, np.arange(T), T); nb5[j] = np.minimum.accumulate(idx[::-1])[::-1]
        cond10 = np.isfinite(cff[j]) & np.isfinite(ma10[j]) & (cff[j] < ma10[j])
        idx = np.where(cond10, np.arange(T), T); nb10[j] = np.minimum.accumulate(idx[::-1])[::-1]
        with np.errstate(invalid="ignore", divide="ignore"):
            vr = vol[j] / np.where(vma20[j] > 0, vma20[j], np.nan)
            upper = highf[j] - np.maximum(open_[j], cff[j])
            body = np.abs(cff[j] - open_[j])
            up_pct = upper / np.where(cff[j] > 0, cff[j], np.nan) * 100.0
            blow = (vr >= 2.0) & (up_pct >= 2.5) & (upper >= 1.5 * body) & bar_ok[j]
        idx = np.where(blow, np.arange(T), T); nblow[j] = np.minimum.accumulate(idx[::-1])[::-1]
    print(f"[load] {T} dates {N} codes", flush=True)
    # 额外天量长上影变体（用户口径：放出天量 + 长上影）
    nblow_loose = np.zeros((N, T), int); nblow_volmax = np.zeros((N, T), int)
    for j in range(N):
        with np.errstate(invalid="ignore", divide="ignore"):
            vr = vol[j] / np.where(vma20[j] > 0, vma20[j], np.nan)
            upper = highf[j] - np.maximum(open_[j], cff[j])
            body = np.abs(cff[j] - open_[j])
            up_pct = upper / np.where(cff[j] > 0, cff[j], np.nan) * 100.0
            blow_loose = (vr >= 1.5) & (up_pct >= 2.0) & (upper >= body) & bar_ok[j]
            vmax20 = pd.Series(vol[j]).rolling(20, min_periods=20).max().to_numpy()
            blow_vmax = (vol[j] >= vmax20 * 0.98) & (up_pct >= 2.0) & (upper >= body) & bar_ok[j]
        idx = np.where(blow_loose, np.arange(T), T); nblow_loose[j] = np.minimum.accumulate(idx[::-1])[::-1]
        idx = np.where(blow_vmax, np.arange(T), T); nblow_volmax[j] = np.minimum.accumulate(idx[::-1])[::-1]

    # load event rows
    v14 = pd.read_parquet(V14)
    cand = pd.read_parquet(CAND)
    mask = ((cand.pre_spread_min5_pct <= 6) & (cand.dd_from_peak_pct >= -25) & (cand.dd_from_peak_pct <= -8)
            & (cand.buy_v520 <= 1.0) & (cand.act_ratio >= 3) & (cand.vol_min_v520 <= 0.6))
    first = cand[mask].sort_values(["pool_id", "t_idx"]).drop_duplicates("pool_id", keep="first")
    first = first.assign(family="first_v02").reset_index(drop=True)
    events = pd.concat([
        v14[["family", "code", "trigger_date", "signal_date", "entry_date"]].copy(),
        first[["family", "code", "trigger_date", "signal_date", "entry_date"]].copy(),
    ], ignore_index=True)
    events = events[events["code"].isin(c2j)].reset_index(drop=True)
    events["j"] = events["code"].map(c2j).astype(int)
    events["e"] = events["entry_date"].astype(str).str[:10].map(d2i)
    events = events[events["e"].notna()].copy()
    events["e"] = events["e"].astype(int)
    events["s"] = events["signal_date"].astype(str).str[:10].map(d2i)
    events = events[events["s"].notna()].copy()
    events["s"] = events["s"].astype(int)
    print(f"[events] {len(events)} families={events.family.nunique()}", flush=True)

    # benchmark cache: (e, x, price_type) -> mean
    bench_cache = {}

    def bench_ret(e, x, ptype):
        key = (int(e), int(x), ptype)
        if key in bench_cache:
            return bench_cache[key]
        m = entry_ok[:, e] & np.isfinite(open_[:, e]) & (open_[:, e] > 0)
        if ptype == "open":
            px = open_[:, x]
        else:
            px = cff[:, x]
        ok = m & np.isfinite(px) & (px > 0)
        out = float(np.mean(px[ok] / open_[ok, e] - 1.0) * 100.0) if ok.any() else np.nan
        bench_cache[key] = out
        return out

    rows = []
    for i, r in events.iterrows():
        j = int(r.j); e = int(r.e)
        op = float(open_[j, e])
        if not (np.isfinite(op) and op > 0):
            continue
        for rule in ("MA10", "MA5", "MA5_after20_else_MA10", "MA5_or_blowoff", "MA5_after20_else_MA10_or_blowoff",
                     "MA5_or_blowoff_loose", "MA5_or_blowoff_volmax"):
            # determine exit signal day t_sig and execution (next open or final close)
            t_sig = None
            if rule == "MA10":
                u = int(nb10[j, e])
                if u < T - 1 and u - e <= MAX_HOLD - 2:
                    t_sig = u
            elif rule == "MA5":
                u = int(nb5[j, e])
                if u < T - 1 and u - e <= MAX_HOLD - 2:
                    t_sig = u
            elif rule == "MA5_or_blowoff":
                u = min(int(nb5[j, e]), int(nblow[j, e]))
                if u < T - 1 and u - e <= MAX_HOLD - 2:
                    t_sig = u
            elif rule == "MA5_or_blowoff_loose":
                u = min(int(nb5[j, e]), int(nblow_loose[j, e]))
                if u < T - 1 and u - e <= MAX_HOLD - 2:
                    t_sig = u
            elif rule == "MA5_or_blowoff_volmax":
                u = min(int(nb5[j, e]), int(nblow_volmax[j, e]))
                if u < T - 1 and u - e <= MAX_HOLD - 2:
                    t_sig = u
            else:
                # profit switch: scan until exit; max hold
                end = min(e + MAX_HOLD - 1, T - 1)
                peak = op
                t_sig = None
                for t in range(e, end):
                    hi_t = float(highf[j, t])
                    if hi_t > peak: peak = hi_t
                    profit_ok = peak >= op * 1.20
                    exit_sig = (cff[j, t] < ma5[j, t]) if profit_ok else (cff[j, t] < ma10[j, t])
                    if rule.endswith("_or_blowoff") and t >= e and nblow[j, t] == t:
                        exit_sig = True
                    if exit_sig:
                        t_sig = t
                        break
            if t_sig is not None:
                x = t_sig + 1
                sell = float(open_[j, x]); ptype = "open"
            else:
                x = min(e + MAX_HOLD - 1, T - 1)
                sell = float(cff[j, x]); ptype = "close"
            if not (np.isfinite(sell) and sell > 0):
                continue
            ret = (sell / op - 1.0) * 100.0 - COST * 100.0
            b = bench_ret(e, x, ptype)
            rows.append({"family": r.family, "code": r.code, "signal_date": r.signal_date,
                         "entry_date": r.entry_date, "trigger_date": r.trigger_date,
                         "rule": rule, "exit_date": str(dates[x]), "hold_days": int(x - e + 1),
                         "net_ret": round(ret, 2), "bench_ret": round(b, 2) if np.isfinite(b) else np.nan,
                         "excess": round(ret - b, 2) if np.isfinite(b) else np.nan})
    res = pd.DataFrame(rows)
    res["year"] = res["entry_date"].astype(str).str[:4]
    res.to_parquet(OUT / "exits_events_v14b.parquet", index=False)
    summary = {"families": {}}
    for (fam, rule), g in res.groupby(["family", "rule"]):
        tr = g[g.year.between("2019", "2022")]; te = g[g.year.between("2023", "2026")]
        summary["families"].setdefault(fam, {})[rule] = {
            "n": int(len(g)), "net": stat(g.net_ret, g.entry_date.astype(str).str[:7]),
            "excess": stat(g.excess, g.entry_date.astype(str).str[:7]),
            "hold_days_median": round(float(g.hold_days.median()), 1),
            "train_excess": stat(tr.excess, tr.entry_date.astype(str).str[:7]),
            "test_excess": stat(te.excess, te.entry_date.astype(str).str[:7]),
        }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] rows={len(res)}", flush=True)
    for fam in ["first_v02", "B1_pullback_ma10", "B3_pullback_ma10_loose", "A4_plat_break_loose", "C1_platform_hold5"]:
        if fam not in summary["families"]:
            continue
        print("====", fam)
        for rule, d in summary["families"][fam].items():
            print(" ", rule, "n", d["n"], "net", d["net"]["mean"], "ex", d["excess"]["mean"],
                  "hold", d["hold_days_median"], "tr", d["train_excess"]["mean"], "te", d["test_excess"]["mean"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
