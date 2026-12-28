# -*- coding: utf-8 -*-
"""主升浪 V0.10：综合情绪温度 comp 的历史重建（2018–2026）+ S1/comp 两段样本检验。

背景与问题（2026-12-28）：
  V0.7 发现 comp（0.37×涨跌停温度 + 0.33×涨跌家数温度 + 0.30×量能温度）
  叠加 S1（ret5_confirm 广度 80 分位）在 2023-10~2026-12 上显著改善收益/回撤，
  但 comp 正式序列只有 3.2 年，阈值 45 属于样本内选择。
  V0.10 先证明 comp 的三个分项都可以用 V0.5 的日线全A面板严格因果重建，
  再在 2019-2026 长历史上检验：
    · 2019–2022 是阈值 45 从未参与选择的**新样本外**；
    · 2023–2026 是 V0.7 的原始选择窗口；
  comp 重建为全 A 日线口径（60 日滚动分位含当日、3 日均值、量能 5/20 日相对），
  与正式 comp 重叠 781 日做相关性/阈值一致性核验。2023-10 后的模拟同时用正式 comp
  与重建 comp 对齐 V0.7 报告值。

预注册（冻结于 preregister.json）：
  主臂：S1 信号日 t 且 comp[t] ≥ 45 入场；持仓期收盘 comp[t] < 45 → 次日开盘卖
        （日度 close-to-close 近似：当日收盘退出）；固定上限 H=20 交易日。
  基线：S1 仅 H20，无 comp。
  辅助臂：comp40/50/55/60；无固定上限（仅 comp<45 退）；仅退出（entry 无门槛，
           exit comp<45/50）；退出延迟 1 日（近似）。
  评价：2019-01-02~2026-12-25 日度等权合格篮子 close-to-close，单边 0.13454%，
        按仓位切换扣；总收益、年化、最大回撤、Sharpe、在场%、分年收益；
  闸门（主臂 comp45 vs 基线 S1）：
       训练 2019–2022 与检验 2023–2026 两段：
       (a) 总收益高于基线；(b) 最大回撤不差于基线；(c) 日收益差均值月份聚类
       bootstrap 95% CI 下限 > 0（1000 次，seed=20261228）。
       三段同时满足才通过；不通过不晋级、不改生产。

数据：t_io/validation/main_wave_timing_v06_20261228/ext_panel_ext_20261225.npz
      t_io/validation/main_wave_timing_v05_20261228/daily_signal_panel.csv
      t_io/index_regime/composite_temp.json（仅核验 2023-10~2026-12）
输出：t_io/validation/main_wave_v10_comp_history_20261228/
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
SIGNAL = ROOT / "t_io" / "validation" / "main_wave_timing_v05_20261228" / "daily_signal_panel.csv"
COMP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
OUT = ROOT / "t_io" / "validation" / "main_wave_v10_comp_history_20261228"

MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
COST = 0.0000954 + 0.0005954 + 2 * 0.001  # 0.26908% round trip; daily switch uses one-side
SIDE = 0.0013454
SEED = 20261228
BOOT_N = 1000


def roll_pct(vals: np.ndarray, w: int = 60, min_n: int = 20) -> np.ndarray:
    out = np.full(len(vals), np.nan)
    for j in range(len(vals)):
        if not np.isfinite(vals[j]):
            continue
        seg = vals[max(0, j - w + 1):j + 1]
        seg = seg[np.isfinite(seg)]
        if len(seg) >= min_n:
            out[j] = float(np.mean(seg <= vals[j]))
    return out


def ma3(vals: np.ndarray, min_n: int = 2) -> np.ndarray:
    out = np.full(len(vals), np.nan)
    for j in range(len(vals)):
        if not np.isfinite(vals[j]):
            continue
        seg = vals[max(0, j - 2):j + 1]
        seg = seg[np.isfinite(seg)]
        if len(seg) >= min_n:
            out[j] = float(seg.mean())
    return out


def month_ci(values: np.ndarray, months: np.ndarray, seed: int = SEED, n_boot: int = BOOT_N):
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
    idx = rng.integers(0, M, size=(n_boot, M))
    sb = sums[idx].sum(axis=1)
    cb = cnts[idx].sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        boot = sb / cb
    boot = boot[np.isfinite(boot)]
    if len(boot) < 50:
        return math.nan, math.nan, int(M)
    return float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975)), int(M)


def build_synth_comp(z, dates: np.ndarray, codes: list[str]):
    close = z["close"].astype(np.float32)
    high = z["high"].astype(np.float32)
    amt = z["amount"].astype(np.float32)
    N, T = close.shape
    ok = np.isfinite(close) & (close > 0)
    ret = np.full((N, T), np.nan, dtype=np.float32)
    with np.errstate(invalid="ignore", divide="ignore"):
        ret[:, 1:] = close[:, 1:] / close[:, :-1] - 1.0
    ret = np.where(ok[:, 1:] & ok[:, :-1] & np.isfinite(ret[:, 1:]) & (np.abs(ret[:, 1:]) <= 0.35),
                   ret[:, 1:], np.nan)
    ret_full = np.full((N, T), np.nan, dtype=np.float32)
    ret_full[:, 1:] = ret
    lim = np.array([0.30 if c.startswith(("8", "4")) else (0.20 if c.startswith(("30", "68")) else 0.10)
                    for c in codes], dtype=np.float32)[:, None]
    zt = (ret_full >= (lim - 0.006)) & np.isfinite(ret_full)
    dt = (ret_full <= -(lim - 0.006)) & np.isfinite(ret_full)
    hi_ret = np.full((N, T), np.nan, dtype=np.float32)
    with np.errstate(invalid="ignore", divide="ignore"):
        hi_ret[:, 1:] = np.where(ok[:, 1:] & ok[:, :-1], high[:, 1:] / close[:, :-1] - 1.0, np.nan)
    touch = (hi_ret >= (lim - 0.006)) & np.isfinite(hi_ret) & (hi_ret <= 0.35)
    zt_d = zt.sum(axis=0).astype(float)
    dt_d = dt.sum(axis=0).astype(float)
    touch_d = touch.sum(axis=0).astype(float)
    zb = np.where(touch_d > 0, (touch_d - zt_d) / np.maximum(touch_d, 1.0), 0.0)
    up = np.nansum(ret_full > 0, axis=0)
    dn = np.nansum(ret_full < 0, axis=0)
    ratio = np.where(up + dn > 0, 100.0 * up / np.maximum(up + dn, 1.0), np.nan)
    amt_sum = np.nansum(np.where(np.isfinite(amt) & (amt > 0), amt, 0.0), axis=0).astype(float)
    pt = ma3(roll_pct(touch_d))
    pz = ma3(roll_pct(zb))
    pd_ = ma3(roll_pct(dt_d))
    sent_ma = 100.0 * (0.5 * pt + 0.3 * (1.0 - pz) + 0.2 * (1.0 - pd_))
    bre = ma3(ratio, min_n=2)
    rel = np.full(T, np.nan)
    for i in range(20, T):
        prev20 = amt_sum[i - 20:i].mean()
        if prev20 > 0:
            rel[i] = amt_sum[i - 4:i + 1].mean() / prev20 - 1.0
    vol_temp = 50.0 + 50.0 * np.tanh(rel / 0.12)
    comp = 0.37 * sent_ma + 0.33 * bre + 0.30 * vol_temp
    out = pd.DataFrame({
        "date": dates, "sent_ma_syn": sent_ma, "breadth_syn": bre, "vol_syn": vol_temp,
        "comp_syn": comp, "zt_syn": zt_d, "dt_syn": dt_d, "touch_syn": touch_d,
        "zb_syn": zb, "up_ratio_syn": ratio,
    })
    return out


def sim_arm(dates, r_daily, S1, comp_map, *, start_date, end_date, H=20,
            entry_X=None, exit_X=None, delay_exit=False):
    """日度 close-to-close 仓位状态机。

    eq[0] = 1 at close of start_date 前一日；每日按前收盘决定的仓位赚取 r_daily[t-1]。
    信号/退出均在收盘确认；退出延迟 delay_exit=True 时信号后多持有 1 日近似次日开盘卖。
    """
    idxs = np.nonzero((dates >= start_date) & (dates <= end_date))[0]
    si, ei = int(idxs[0]), int(idxs[-1])
    n = ei - si + 1
    eq = np.ones(n + 1)
    act = np.zeros(n)
    pos = False
    hold = 0
    pending_exit = False
    trades = []
    entry_t = None
    entry_eq = None
    for k, t in enumerate(range(si, ei + 1)):
        if pos:
            r = float(r_daily[t - 1]) if t - 1 >= 0 and np.isfinite(r_daily[t - 1]) else 0.0
            eq[k + 1] = eq[k] * (1.0 + r)
            act[k] = 1.0
            hold += 1
        else:
            eq[k + 1] = eq[k]
        c = comp_map.get(dates[t])
        # pending delayed exit executes at close t
        if pos and pending_exit:
            eq[k + 1] *= (1.0 - SIDE)
            trades.append({
                "entry_date": dates[entry_t], "exit_date": dates[t], "hold_days": t - entry_t,
                "net_return_pct": (eq[k + 1] / entry_eq - 1.0) * 100.0,
            })
            pos = False; hold = 0; pending_exit = False; entry_t = None; entry_eq = None
            continue
        # exit check at close t
        if pos:
            exit_now = False
            if exit_X is not None and (c is None or c < exit_X):
                exit_now = True
            if hold >= H:
                exit_now = True
            if exit_now and delay_exit and exit_X is not None and (c is None or c < exit_X) and hold < H:
                pending_exit = True
                continue
            if exit_now:
                eq[k + 1] *= (1.0 - SIDE)
                trades.append({
                    "entry_date": dates[entry_t], "exit_date": dates[t], "hold_days": t - entry_t,
                    "net_return_pct": (eq[k + 1] / entry_eq - 1.0) * 100.0,
                })
                pos = False; hold = 0; entry_t = None; entry_eq = None
                continue
        else:
            if S1[t] and (entry_X is None or (c is not None and c >= entry_X)):
                eq[k + 1] *= (1.0 - SIDE)
                pos = True; hold = 0; entry_t = t; entry_eq = eq[k + 1]
    return {"eq": eq, "act": act, "trades": trades, "si": si, "ei": ei}


def eq_metrics(eq: np.ndarray, act: np.ndarray, n_days: int):
    total = (eq[-1] / eq[0] - 1.0) * 100.0
    peak = np.maximum.accumulate(eq)
    mdd = float(np.min(eq / peak - 1.0) * 100.0)
    rr = eq[1:] / eq[:-1] - 1.0
    sharpe = float(rr.mean() / rr.std() * math.sqrt(252.0)) if rr.std() > 0 else 0.0
    cagr = ((eq[-1] / eq[0]) ** (252.0 / max(n_days, 1)) - 1.0) * 100.0 if eq[-1] > 0 else math.nan
    return {"total_pct": total, "cagr_pct": cagr, "mdd_pct": mdd, "sharpe": sharpe,
            "in_mkt_pct": float(act.mean() * 100.0) if len(act) else math.nan}


def main() -> None:
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    z = np.load(PANEL, allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]])
    codes = [str(x) for x in z["codes"]]
    T = len(dates)
    N = len(codes)
    print(f"[load] panel {N}x{T} {dates[0]}~{dates[-1]} ({time.time()-t0:.1f}s)", flush=True)

    # ---------- 1) 重建 comp 并核验 ----------
    syn = build_synth_comp(z, dates, codes)
    syn.to_csv(OUT / "comp_synth_2018_2026.csv", index=False, encoding="utf-8-sig")
    act_raw = json.loads(COMP.read_text(encoding="utf-8"))
    act = pd.DataFrame([{"date": k, **{kk: v.get(kk) for kk in ["sent_ma", "t2_ma", "up_ratio", "vol_temp", "comp"]}}
                        for k, v in act_raw.items() if isinstance(v, dict)])
    for c in ["sent_ma", "t2_ma", "up_ratio", "vol_temp", "comp"]:
        act[c] = pd.to_numeric(act[c], errors="coerce")
    m = syn.merge(act, on="date", how="inner")
    ov = m[(m.date >= "2023-10-11") & (m.date <= "2026-12-25")].dropna(subset=["comp_syn", "comp"])
    corr = float(ov["comp_syn"].corr(ov["comp"]))
    spear = float(ov["comp_syn"].corr(ov["comp"], method="spearman"))
    mae = float((ov["comp_syn"] - ov["comp"]).abs().mean())
    agree = {}
    for th in (40, 45, 50, 55, 60):
        a = ov["comp"] >= th; s = ov["comp_syn"] >= th
        agree[str(th)] = {
            "agree_pct": float((a == s).mean() * 100.0),
            "act_only": int((a & ~s).sum()), "syn_only": int((~a & s).sum()),
        }
    comp_metrics = {
        "overlap_days": int(len(ov)), "pearson": corr, "spearman": spear, "mae": mae,
        "bias": float((ov["comp_syn"] - ov["comp"]).mean()),
        "valid_first": str(syn.dropna(subset=["comp_syn"])["date"].iloc[0]),
        "valid_last": str(syn.dropna(subset=["comp_syn"])["date"].iloc[-1]),
        "valid_days": int(syn["comp_syn"].notna().sum()),
        "threshold_agreement": agree,
        "components": {
            "sent_ma_r": float(ov["sent_ma_syn"].corr(ov["sent_ma"])),
            "breadth_r": float(ov["breadth_syn"].corr(ov["t2_ma"])),
            "vol_r": float(ov["vol_syn"].corr(ov["vol_temp"])),
            "up_ratio_r": float(ov["up_ratio_syn"].corr(ov["up_ratio"])),
        },
    }
    print("[comp validation]", json.dumps(comp_metrics, ensure_ascii=False), flush=True)

    # ---------- 2) 日度等权合格篮子收益 & S1 ----------
    close = z["close"].astype(np.float32)
    vol = np.where(np.isfinite(z["volume"].astype(np.float32)), z["volume"].astype(np.float32), 0.0)
    amt_raw = z["amount"].astype(np.float32)
    bar_ok = np.isfinite(close) & (close > 0)
    hist = np.cumsum(bar_ok, axis=1)
    amt = np.where(np.isfinite(amt_raw) & (amt_raw > 0), amt_raw, close * vol)
    amt = np.where(np.isfinite(amt) & (amt > 0), amt, 0.0).astype(np.float64)
    cs = np.concatenate([np.zeros((N, 1)), np.cumsum(amt, axis=1)], axis=1)
    a20 = np.full((N, T), np.nan, dtype=np.float32)
    a20[:, 19:] = ((cs[:, 20:] - cs[:, :-20]) / 20.0).astype(np.float32)
    E = bar_ok & (hist >= MIN_HISTORY) & (a20 >= MIN_AMOUNT20)
    del amt_raw, amt, cs, a20
    cff = pd.DataFrame(close.T, copy=False).ffill().to_numpy(dtype=np.float32).T
    r_daily = np.zeros(T - 1, dtype=np.float64)
    for t in range(T - 1):
        with np.errstate(invalid="ignore", divide="ignore"):
            r = cff[:, t + 1].astype(np.float64) / cff[:, t].astype(np.float64) - 1.0
        mm = E[:, t] & np.isfinite(r) & (np.abs(r) <= 0.3)
        r_daily[t] = float(r[mm].mean()) if mm.any() else 0.0
    r_daily_full = np.concatenate([r_daily, [0.0]])  # index t = return close[t-1]->close[t]
    p = pd.read_csv(SIGNAL)
    s1_map = dict(zip(p["date"].astype(str), p["S1"].astype(int).astype(bool)))
    S1 = np.array([s1_map.get(d, False) for d in dates], dtype=bool)
    comp_syn_map = dict(zip(syn["date"], syn["comp_syn"]))
    comp_act_map = dict(zip(act["date"], act["comp"]))
    # save daily table
    dd = pd.DataFrame({"date": dates, "r_daily_pct": np.concatenate([[np.nan], r_daily]) * 100.0,
                       "S1": S1.astype(int), "comp_syn": [comp_syn_map.get(d, np.nan) for d in dates]})
    dd["comp_actual"] = [comp_act_map.get(d, np.nan) for d in dates]
    dd.to_csv(OUT / "ew_daily_returns.csv", index=False, encoding="utf-8-sig")
    print(f"[daily] ew returns/S1 done ({time.time()-t0:.1f}s) S1_days={int(S1.sum())}", flush=True)

    # 预注册
    prereg = {
        "schema": "main-wave-v10-comp-history-preregister",
        "date": "2026-12-28",
        "question": "comp 重建后，S1+comp45 在 2019-2022 新样本外是否仍优于 S1 基线",
        "primary_arm": {"entry": "S1[t] and comp_syn[t] >= 45", "exit": "holding close comp_syn < 45 -> next open (daily approx same close); max H=20", "cost_per_side": SIDE},
        "baseline": {"entry": "S1[t]", "exit": "max H=20", "cost_per_side": SIDE},
        "train": ["2019-01-02", "2022-12-31"],
        "test": ["2023-01-02", "2026-12-25"],
        "gate": "both train and test: total return > baseline, MDD not worse than baseline, and month-cluster bootstrap CI95 low of daily return difference vs baseline > 0 (1000 draws seed 20261228)",
        "other_arms": "thresholds 40/50/55/60; no-cap; exit-only comp<45/50; delayed exit 1 day; all descriptive, no tuning",
        "synthetic_comp_validation": comp_metrics,
    }
    (OUT / "preregister.json").write_text(json.dumps(prereg, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 3) 模拟 ----------
    START = "2019-01-02"; END = "2026-12-25"
    arms = {}
    arms["base_S1"] = dict(entry_X=None, exit_X=None, H=20)
    for th in (40, 45, 50, 55, 60):
        arms[f"comp{th}_H20"] = dict(entry_X=float(th), exit_X=float(th), H=20)
    arms["comp45_nocap"] = dict(entry_X=45.0, exit_X=45.0, H=10**9)
    arms["exit_only_comp45"] = dict(entry_X=None, exit_X=45.0, H=20)
    arms["exit_only_comp50"] = dict(entry_X=None, exit_X=50.0, H=20)
    arms["comp45_H20_delay1"] = dict(entry_X=45.0, exit_X=45.0, H=20, delay_exit=True)
    arms["comp40_nocap"] = dict(entry_X=40.0, exit_X=40.0, H=10**9)
    arms["comp50_nocap"] = dict(entry_X=50.0, exit_X=50.0, H=10**9)

    res = {}
    for name, kw in arms.items():
        res[name] = sim_arm(dates, r_daily_full, S1, comp_syn_map, start_date=START, end_date=END, **kw)
    # 基准指数（等权合格，买入持有，无成本）
    idxs = np.nonzero((dates >= START) & (dates <= END))[0]
    si, ei = int(idxs[0]), int(idxs[-1])
    eq_bh = np.cumprod(1.0 + np.array([r_daily_full[t - 1] for t in range(si, ei + 1)]))
    res["EW_eligible_buyhold"] = {"eq": np.concatenate([[1.0], eq_bh]), "act": np.ones(ei - si + 1),
                                   "trades": [], "si": si, "ei": ei}

    rows = []
    yearly_rows = []
    for name, r in res.items():
        n_days = r["ei"] - r["si"] + 1
        met = eq_metrics(r["eq"], r["act"], n_days)
        tr = r["trades"]
        wins = [x["net_return_pct"] for x in tr if x["net_return_pct"] > 0]
        rows.append({
            "arm": name, "n_days": n_days, "trades": len(tr),
            "trade_win_pct": (len(wins) / len(tr) * 100.0) if tr else math.nan,
            "trade_mean_net_pct": float(np.mean([x["net_return_pct"] for x in tr])) if tr else math.nan,
            "trade_median_net_pct": float(np.median([x["net_return_pct"] for x in tr])) if tr else math.nan,
            "trade_avg_hold": float(np.mean([x["hold_days"] for x in tr])) if tr else math.nan,
            **met,
        })
        # 分年（按日历年）
        for y in range(2019, 2027):
            ks = [k for k, t in enumerate(range(r["si"], r["ei"] + 1)) if dates[t].startswith(str(y))]
            if not ks:
                continue
            e = r["eq"][ks[0]:ks[-1] + 2]
            a = r["act"][ks[0]:ks[-1] + 1]
            peak = np.maximum.accumulate(e)
            yearly_rows.append({
                "arm": name, "year": y,
                "return_pct": float((e[-1] / e[0] - 1.0) * 100.0),
                "mdd_pct": float(np.min(e / peak - 1.0) * 100.0),
                "in_mkt_pct": float(a.mean() * 100.0),
                "trades": int(sum(1 for x in tr if x["exit_date"].startswith(str(y)))),
            })
    resdf = pd.DataFrame(rows)
    resdf.to_csv(OUT / "daily_sim_results.csv", index=False, encoding="utf-8-sig")
    ydf = pd.DataFrame(yearly_rows)
    ydf.to_csv(OUT / "yearly_returns.csv", index=False, encoding="utf-8-sig")

    # ---------- 4) 基线 vs 主臂 分年代（paired daily diff） ----------
    def daily_diff_stats(arm, base, d0, d1, pname):
        ra, rb = res[arm], res[base]
        # 对齐同一 si/ei（都是同一 START/END）
        assert ra["si"] == rb["si"] and ra["ei"] == rb["ei"]
        dts = dates[ra["si"]:ra["ei"] + 1]
        mask = (dts >= d0) & (dts <= d1)
        da = ra["eq"][1:] / ra["eq"][:-1] - 1.0
        db = rb["eq"][1:] / rb["eq"][:-1] - 1.0
        diff = (da - db)[mask]
        months = np.array([str(x)[:7] for x in dts[mask]], dtype=object)
        lo, hi, nm = month_ci(diff, months)
        # 分年/段 总收益与 MDD
        def sub_metrics(r, m):
            e = r["eq"]
            # eq index k corresponds after day k-1; m masks days -> need contiguous slice
            idx = np.nonzero(m)[0]
            if len(idx) == 0:
                return {}
            k0, k1 = int(idx[0]), int(idx[-1])
            ee = e[k0:k1 + 2]
            peak = np.maximum.accumulate(ee)
            return {"total_pct": float((ee[-1] / ee[0] - 1.0) * 100.0),
                    "mdd_pct": float(np.min(ee / peak - 1.0) * 100.0),
                    "in_mkt_pct": float(r["act"][k0:k1 + 1].mean() * 100.0)}
        ma, mb = sub_metrics(ra, mask), sub_metrics(rb, mask)
        return {
            "arm": arm, "base": base, "period": f"{d0}~{d1}", "period_name": pname, "n_days": int(mask.sum()),
            "arm_total_pct": ma.get("total_pct"), "base_total_pct": mb.get("total_pct"),
            "arm_mdd_pct": ma.get("mdd_pct"), "base_mdd_pct": mb.get("mdd_pct"),
            "arm_in_mkt_pct": ma.get("in_mkt_pct"), "base_in_mkt_pct": mb.get("in_mkt_pct"),
            "mean_daily_diff_pct": float(diff.mean() * 100.0),
            "diff_ci_lo_pct": lo * 100.0 if np.isfinite(lo) else math.nan,
            "diff_ci_hi_pct": hi * 100.0 if np.isfinite(hi) else math.nan,
            "diff_months": nm,
        }

    cmp_rows = []
    for arm in ["comp45_H20", "comp50_H20", "comp40_H20", "comp45_nocap", "exit_only_comp45", "base_S1"]:
        for pname, d0, d1 in [("full", START, END), ("train", "2019-01-02", "2022-12-31"),
                              ("test", "2023-01-02", "2026-12-25"),
                              ("v07_window", "2023-10-11", "2026-12-25")]:
            cmp_rows.append(daily_diff_stats(arm, "base_S1", d0, d1, pname))
    cmp = pd.DataFrame(cmp_rows)
    cmp.to_csv(OUT / "arm_compare_vs_baseline.csv", index=False, encoding="utf-8-sig")
    print("\n[sim results]\n", resdf.round(2).to_string(index=False), flush=True)
    print("\n[yearly]\n", ydf.pivot(index="year", columns="arm", values="return_pct").round(2).to_string(), flush=True)
    print("\n[comparison]\n", cmp.round(2).to_string(index=False), flush=True)

    # 正式 comp 复验（2023-10~2026-12）
    res_act45 = sim_arm(dates, r_daily_full, S1, comp_act_map, start_date="2023-10-11", end_date="2026-12-25",
                        entry_X=45.0, exit_X=45.0, H=20)
    res_actbase = sim_arm(dates, r_daily_full, S1, comp_act_map, start_date="2023-10-11", end_date="2026-12-25",
                          entry_X=None, exit_X=None, H=20)
    v07_check = {
        "target_comp45": {"total_pct": 100.2, "mdd_pct": -12.4, "sharpe": 1.41, "in_mkt_pct": 35.7},
        "actual_comp45": eq_metrics(res_act45["eq"], res_act45["act"], res_act45["ei"] - res_act45["si"] + 1),
        "target_base": {"total_pct": 17.2, "mdd_pct": -37.0, "sharpe": 0.34, "in_mkt_pct": 57.5},
        "actual_base": eq_metrics(res_actbase["eq"], res_actbase["act"], res_actbase["ei"] - res_actbase["si"] + 1),
    }
    print("[v07 check]", json.dumps(v07_check, ensure_ascii=False), flush=True)

    # 闸门
    gate_results = {}
    for period in ("train", "test"):
        q = cmp[(cmp["arm"] == "comp45_H20") & (cmp["period_name"] == period)].iloc[0]
        gate_results[period] = {
            "arm_total_pct": q["arm_total_pct"], "base_total_pct": q["base_total_pct"],
            "arm_mdd_pct": q["arm_mdd_pct"], "base_mdd_pct": q["base_mdd_pct"],
            "total_pass": bool(q["arm_total_pct"] > q["base_total_pct"]),
            "mdd_pass": bool(q["arm_mdd_pct"] >= q["base_mdd_pct"]),
            "ci_pass": bool(np.isfinite(q["diff_ci_lo_pct"]) and q["diff_ci_lo_pct"] > 0),
        }
    gate_pass = all(all([v["total_pass"], v["mdd_pass"], v["ci_pass"]]) for v in gate_results.values())
    summary = {
        "comp_validation": comp_metrics,
        "v07_check": v07_check,
        "gate_results": gate_results,
        "gate_pass": bool(gate_pass),
        "top_arms": resdf.sort_values("total_pct", ascending=False).head(15).to_dict("records"),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[gate] pass={gate_pass} {json.dumps(gate_results, ensure_ascii=False)}", flush=True)
    print(f"[done] elapsed={time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
