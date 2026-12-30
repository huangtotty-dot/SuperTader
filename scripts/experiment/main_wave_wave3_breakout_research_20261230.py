# -*- coding: utf-8 -*-
"""主升浪 V16：一浪→二浪→三浪确认（大阳线突破平台/压力位）统计研究。

不针对单只股票调参：
  - 一浪：候选突破日 T 之前 35~3 日内有一个阶段高点 P（最高价），
          P 较 P 前 20 日最低价涨幅 >=30%（一浪已成立）；
  - 二浪：P 之后到 T 之前最低价回撤 3%~30%（回踩不深），且 T-P 在 3~30 交易日；
  - 三浪确认（T 日收盘）：涨幅>=5%，且收盘突破前 N 日最高价（平台/压力位，默认 N=10）；
  - 入场：
      fast = T 日盘中突破价成交：max(open[T], 前N日最高价)（一字涨停/open涨停则不可买）
      slow = T+1 开盘买（entry_ok 过滤一字涨停）
  - 退出：破 MA5 次日开盘卖 / 破 MA5 或天量长上影次日开盘卖；最大持有 120 日；
  - 超额：fast 用同 T 日开盘起、同退出日的全市场等权；slow 用同 T+1 开盘起、同退出日。
输出：t_io/validation/main_wave_wave3_breakout_v16_20261230/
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
OUT = ROOT / "t_io" / "validation" / "main_wave_wave3_breakout_v16_20261230"
COST = 0.0000954 + 0.0005954 + 2 * 0.001
SEED = 20261230
BOOT_N = 400
MAX_HOLD = 120
N_BREAK = 10
MIN_GAIN = 0.05
MIN_WAVE1 = 0.30
MIN_DD = -0.30
MAX_DD = -0.03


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
    v = np.asarray(v, float); ok = np.isfinite(v); vv = v[ok]; mm = np.asarray(months, object)[ok]
    if len(vv) == 0:
        return {"n": 0}
    lo, hi, M = month_ci(vv, mm)
    return {"n": int(len(vv)), "mean": round(float(vv.mean()), 2),
            "median": round(float(np.median(vv)), 2),
            "win_pct": round(float((vv > 0).mean() * 100), 1),
            "ci_lo": lo, "ci_hi": hi}


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    z = np.load(PANEL, allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]]); T = len(dates)
    codes = [str(x) for x in z["codes"]]; N = len(codes)
    d2i = {d: i for i, d in enumerate(dates)}; c2j = {c: j for j, c in enumerate(codes)}
    close = z["close"].astype(np.float32); open_ = z["open"].astype(np.float32)
    high = z["high"].astype(np.float32); low = z["low"].astype(np.float32)
    vol = np.where(np.isfinite(z["volume"].astype(np.float32)), z["volume"].astype(np.float32), 0).astype(np.float64)
    amt_raw = z["amount"].astype(np.float32); bar_ok = np.isfinite(close) & (close > 0)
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
    ma20 = pd.DataFrame(cff.T, copy=False).rolling(20, min_periods=20).mean().to_numpy(dtype=np.float32).T
    ma60 = pd.DataFrame(cff.T, copy=False).rolling(60, min_periods=60).mean().to_numpy(dtype=np.float32).T
    vma20 = pd.DataFrame(vol.astype(np.float32).T, copy=False).rolling(20, min_periods=20).mean().to_numpy(dtype=np.float32).T
    hmax10 = pd.DataFrame(highf.T, copy=False).rolling(N_BREAK, min_periods=N_BREAK).max().shift(1).to_numpy(dtype=np.float32).T
    hmax20 = pd.DataFrame(highf.T, copy=False).rolling(20, min_periods=20).max().shift(1).to_numpy(dtype=np.float32).T
    ret1 = cff / np.roll(cff, 1, axis=1) - 1; ret1[:, 0] = np.nan
    # exit arrays
    nb5 = np.zeros((N, T), int); nblow = np.zeros((N, T), int)
    for j in range(N):
        cond = np.isfinite(cff[j]) & np.isfinite(ma5[j]) & (cff[j] < ma5[j])
        idx = np.where(cond, np.arange(T), T); nb5[j] = np.minimum.accumulate(idx[::-1])[::-1]
        with np.errstate(invalid="ignore", divide="ignore"):
            vr = vol[j] / np.where(vma20[j] > 0, vma20[j], np.nan)
            upper = highf[j] - np.maximum(open_[j], cff[j]); body = np.abs(cff[j] - open_[j])
            up_pct = upper / np.where(cff[j] > 0, cff[j], np.nan) * 100.0
            blow = (vr >= 1.5) & (up_pct >= 2.0) & (upper >= body) & bar_ok[j]
        idx = np.where(blow, np.arange(T), T); nblow[j] = np.minimum.accumulate(idx[::-1])[::-1]
    entry_ok = np.zeros((N, T), bool); e_idx = np.arange(1, T)
    with np.errstate(invalid="ignore", divide="ignore"):
        gap = open_[:, e_idx] / cff[:, e_idx - 1] - 1
    entry_ok[:, e_idx] = (elig[:, e_idx - 1] & bar_ok[:, e_idx - 1]
                          & np.isfinite(open_[:, e_idx]) & (open_[:, e_idx] > 0)
                          & np.isfinite(gap) & (gap < (lim_rate[:, None] - 0.005)))
    # market vol/breadth
    rmat = np.full((N, T), np.nan, np.float32); rmat[:, 1:] = cff[:, 1:] / cff[:, :-1] - 1
    rmat = np.where(bar_ok & np.isfinite(rmat) & (np.abs(rmat) <= 0.30), rmat, np.nan)
    md = np.nan_to_num(np.nanmean(rmat, axis=0), nan=0.0)
    m_vol20 = pd.Series(md).rolling(20, min_periods=20).std().to_numpy() * math.sqrt(252.0) * 100.0
    m_breadth = np.nanmean((cff > ma20).astype(np.float32), axis=0)
    print(f"[load] {T}x{N} {time.time()-t0:.1f}s", flush=True)

    # candidate breakout days
    print("[scan] find candidate wave3 signals...", flush=True)
    rows = []
    for j, code in enumerate(codes):
        if hist[j, -1] < 120:
            continue
        c = cff[j]; o = open_[j]; hf = highf[j]; lf = lowf[j]
        gain = ret1[j]
        cand = (bar_ok[j] & (gain >= MIN_GAIN) & np.isfinite(hmax10[j]) & (c > hmax10[j]))
        ts = np.nonzero(cand)[0]
        last_sig = -10**9
        for t in ts:
            if t < 120 or t + 2 >= T:
                continue
            if t - last_sig < 20:      # 同股 20 交易日冷却
                continue
            # P: max high in [t-35, t-3]
            p0 = max(0, t - 35); p1 = t - 2  # slice excludes t-2 => t-3
            if p1 <= p0:
                continue
            seg_h = hf[p0:p1]
            if not np.isfinite(seg_h).any():
                continue
            P = p0 + int(np.nanargmax(seg_h))
            if not (3 <= t - P <= 30):
                continue
            w1_low0 = max(0, P - 20)
            w1_low = float(np.nanmin(lf[w1_low0:P + 1]))
            w1_gain = float(hf[P]) / w1_low - 1.0 if w1_low > 0 else -1.0
            if w1_gain < MIN_WAVE1:
                continue
            w2_low = float(np.nanmin(lf[P + 1:t]))
            dd = w2_low / float(hf[P]) - 1.0 if hf[P] > 0 else 0.0
            if not (MIN_DD <= dd <= MAX_DD):
                continue
            # base breakout level: prefer prior 10-day high; compare with prior 20-day high too
            lvl = float(hmax10[j, t])
            lvl20 = float(hmax20[j, t]) if np.isfinite(hmax20[j, t]) else np.nan
            # fast entry
            ox = float(o[t])
            fast_ok = bool(bar_ok[j, t] and np.isfinite(ox) and ox > 0 and highf[j, t] > lowf[j, t]
                           and (ox / cff[j, t - 1] - 1.0) < (lim_rate[j] - 0.005))
            fast_px = max(ox, lvl) if fast_ok else np.nan
            # slow entry T+1 open
            slow_ok = bool(t + 1 < T and entry_ok[j, t + 1])
            slow_px = float(o[t + 1]) if slow_ok else np.nan
            if not fast_ok and not slow_ok:
                continue
            vr20 = float(vol[j, t] / vma20[j, t]) if vma20[j, t] > 0 else np.nan
            row = {
                "code": code, "signal_date": str(dates[t]),
                "first_wave_peak_date": str(dates[P]),
                "first_wave_peak_gain_pct": round(w1_gain * 100, 2),
                "wave2_depth_pct": round(dd * 100, 2),
                "wave2_days": int(t - P),
                "day_gain_pct": round(float(gain[t]) * 100, 2),
                "breakout_level": round(lvl, 3),
                "breakout_level20": round(lvl20, 3) if np.isfinite(lvl20) else None,
                "volume_ratio20": round(vr20, 2) if np.isfinite(vr20) else None,
                "above_ma20": bool(c[t] >= ma20[j, t]),
                "above_ma60": bool(c[t] >= ma60[j, t]),
                "ma10_gt_ma20": bool(ma10[j, t] > ma20[j, t]),
                "mkt_vol20": round(float(m_vol20[t]), 1) if np.isfinite(m_vol20[t]) else None,
                "mkt_breadth": round(float(m_breadth[t]), 3) if np.isfinite(m_breadth[t]) else None,
                "fast_px": fast_px, "slow_px": slow_px,
            }
            # exits for each entry mode/rule
            for mode, e0, epx in (("fast", t, fast_px), ("slow", t + 1, slow_px)):
                if not (np.isfinite(epx) and epx > 0):
                    continue
                for rule in ("MA5", "MA5_or_blowoff"):
                    u = int(nb5[j, t]) if mode == "fast" else int(nb5[j, t + 1])
                    if rule == "MA5_or_blowoff":
                        ub = int(nblow[j, t]) if mode == "fast" else int(nblow[j, t + 1])
                        u = min(u, ub) if u >= 0 and ub >= 0 else max(u, ub)
                    if u < T - 1 and (u - e0) <= MAX_HOLD - 2:
                        x = u + 1; sell = float(o[x]); ptype = "open"
                    else:
                        x = min(e0 + MAX_HOLD - 1, T - 1); sell = float(c[x]); ptype = "close"
                    if not (np.isfinite(sell) and sell > 0):
                        continue
                    ret = (sell / epx - 1.0) * 100.0 - COST * 100.0
                    # benchmark: same start day open (fast uses T open approximate) to exit
                    bday = t if mode == "fast" else t + 1
                    m = entry_ok[:, bday] & np.isfinite(open_[:, bday]) & (open_[:, bday] > 0)
                    px_all = open_[:, x] if ptype == "open" else cff[:, x]
                    okm = m & np.isfinite(px_all) & (px_all > 0)
                    b = float(np.mean(px_all[okm] / open_[okm, bday] - 1.0) * 100.0) if okm.any() else np.nan
                    row[f"{mode}_{rule}_net"] = round(ret, 2)
                    row[f"{mode}_{rule}_ex"] = round(ret - b, 2) if np.isfinite(b) else np.nan
                    row[f"{mode}_{rule}_hold"] = int(x - e0 + 1)
                    row[f"{mode}_{rule}_exit_date"] = str(dates[x])
            rows.append(row)
            last_sig = t
        if (j + 1) % 1000 == 0:
            print(f"[scan] {j+1}/{N} rows={len(rows)} ({time.time()-t0:.0f}s)", flush=True)
    df = pd.DataFrame(rows)
    df["year"] = df.signal_date.astype(str).str[:4]
    df.to_parquet(OUT / "wave3_events_v16.parquet", index=False)
    print(f"[done] events={len(df)} ({time.time()-t0:.1f}s)", flush=True)

    summary = {"n_events": len(df), "params": {"N_BREAK": N_BREAK, "MIN_GAIN": MIN_GAIN,
               "MIN_WAVE1": MIN_WAVE1, "MIN_DD": MIN_DD, "MAX_DD": MAX_DD}, "rules": {}}
    for mode in ("fast", "slow"):
        for rule in ("MA5", "MA5_or_blowoff"):
            col = f"{mode}_{rule}_ex"
            if col not in df:
                continue
            tr = df[df.year.between("2019", "2022")]; te = df[df.year.between("2023", "2026")]
            summary["rules"][f"{mode}_{rule}"] = {
                "n": int(df[col].notna().sum()),
                "net": stat(df[f"{mode}_{rule}_net"], df.signal_date.astype(str).str[:7]),
                "excess": stat(df[col], df.signal_date.astype(str).str[:7]),
                "train_excess": stat(tr[col], tr.signal_date.astype(str).str[:7]),
                "test_excess": stat(te[col], te.signal_date.astype(str).str[:7]),
                "hold_median": round(float(df[f"{mode}_{rule}_hold"].median()), 1),
            }
    # bucket on fast_MA5_or_blowoff
    base_col = "fast_MA5_or_blowoff_ex"
    buckets = []
    def add_bucket(dim, s, col, labels):
        s = s.dropna(subset=[col]).copy()
        if len(s) == 0:
            return
        s["bucket"] = pd.cut(s[col], bins=[-np.inf] + labels[1:-1] + [np.inf], labels=labels[0:-1]) if False else None
    # explicit buckets
    def bucket_stats(name, sub):
        sub = sub[sub[base_col].notna()]
        if len(sub) == 0:
            return
        tr = sub[sub.year.between("2019", "2022")]; te = sub[sub.year.between("2023", "2026")]
        buckets.append({"dim": name[0], "bucket": name[1], "n": len(sub),
                        "net_MA5": stat(sub["fast_MA5_net"], sub.signal_date.astype(str).str[:7]),
                        "excess_MA5": stat(sub["fast_MA5_ex"], sub.signal_date.astype(str).str[:7]),
                        "excess_MA5_or_blow": stat(sub[base_col], sub.signal_date.astype(str).str[:7]),
                        "train_ex": stat(tr[base_col], tr.signal_date.astype(str).str[:7])["mean"] if len(tr) else None,
                        "test_ex": stat(te[base_col], te.signal_date.astype(str).str[:7])["mean"] if len(te) else None})
    def buck(dim, col, bins, labels):
        s0 = df.dropna(subset=[col]).copy()
        s0["_b"] = pd.cut(s0[col], bins=bins, labels=labels, include_lowest=True)
        for b in labels:
            bucket_stats((dim, str(b)), s0[s0["_b"] == b])
    buck("日涨幅", "day_gain_pct", [5, 7, 9.5, 100], ["5~7%", "7~9.5%", "≥9.5%"])
    buck("一浪涨幅", "first_wave_peak_gain_pct", [30, 50, 100, 9999], ["30~50%", "50~100%", "≥100%"])
    buck("二浪回撤深度", "wave2_depth_pct", [-30, -20, -15, -8, -3], ["20~30%", "15~20%", "8~15%", "3~8%"])
    buck("二浪天数", "wave2_days", [3, 7, 15, 30], ["3~7天", "7~15天", "15~30天"])
    buck("突破量比", "volume_ratio20", [0, 1, 2, 3, 100], ["<1", "1~2", "2~3", "≥3"])
    bucket_stats(("站上MA20", "True"), df[df.above_ma20 == True])
    bucket_stats(("站上MA20", "False"), df[df.above_ma20 == False])
    bucket_stats(("MA10>MA20", "True"), df[df.ma10_gt_ma20 == True])
    bucket_stats(("MA10>MA20", "False"), df[df.ma10_gt_ma20 == False])
    pd.DataFrame([{**{k: v for k, v in b.items() if k not in ("net_MA5", "excess_MA5", "excess_MA5_or_blow")},
                    "net_MA5_mean": b["net_MA5"].get("mean"), "ex_MA5_mean": b["excess_MA5"].get("mean"),
                    "ex_MA5_ci_lo": b["excess_MA5"].get("ci_lo"), "ex_MA5_ci_hi": b["excess_MA5"].get("ci_hi"),
                    "win_MA5": b["net_MA5"].get("win_pct"),
                    "ex_blow_mean": b["excess_MA5_or_blow"].get("mean"), "ex_blow_ci_lo": b["excess_MA5_or_blow"].get("ci_lo"),
                    "ex_blow_ci_hi": b["excess_MA5_or_blow"].get("ci_hi")} for b in buckets]).to_csv(OUT / "bucket_report.csv", index=False, encoding="utf-8-sig")
    summary["buckets"] = buckets
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    for k, v in summary["rules"].items():
        print(k, "n", v["n"], "net", v["net"]["mean"], "ex", v["excess"]["mean"],
              "ci", v["excess"]["ci_lo"], v["excess"]["ci_hi"], "tr", v["train_excess"]["mean"], "te", v["test_excess"]["mean"])
    for c in ("002439", "688489"):
        s = df[df.code == c]
        if len(s):
            print("case", c, s[["signal_date", "first_wave_peak_date", "first_wave_peak_gain_pct", "wave2_depth_pct", "wave2_days", "day_gain_pct", "fast_MA5_net", "fast_MA5_ex", "fast_MA5_or_blowoff_ex", "slow_MA5_ex"]].to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
