# -*- coding: utf-8 -*-
"""主升浪 V15：一浪 → 二浪（回踩/良性整理）统计研究（2026-12-30 owner 意见）。

不做单只股票模板阈值；在全 A 2018-06~2026-12 历史上：
  1. 一浪：当前主升浪触发（3日+20%+3日均量2倍+单日9.5%+收盘>MA60，20日冷却）
     之后，收盘首次达到触发日收盘 +30% 以上（一浪成立）；
  2. 二浪：一浪成立后 20 个交易日内，从一浪运行峰值回撤 3%~30% 的日子；
     （回踩不深=二浪特征，按深度/缩量/趋势位置分桶统计，不用单点阈值）
  3. 入场：二浪日 T 收盘确认，T+1 开盘低吸；退出按 MA5/MA10 破位次日开盘卖或天量长上影；
     同时记录固定 20/40 日收益；超额=同入场日同退出日全市场等权收益。
训练 2019-2022 / 检验 2023-2026；月聚类 bootstrap 95% CI。
输出：t_io/validation/main_wave_wave2_pullback_v15_20261230/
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
OUT = ROOT / "t_io" / "validation" / "main_wave_wave2_pullback_v15_20261230"
COST = 0.0000954 + 0.0005954 + 2 * 0.001
SEED = 20261230
BOOT_N = 400
MAX_HOLD = 120
ONE_WAVE_GAIN = 0.30
WAVE2_MAX_DAYS = 20
WAVE2_MIN_DD = -0.30
WAVE2_START_DD = -0.03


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


def stat(sub, col):
    v = pd.to_numeric(sub[col], errors="coerce").dropna()
    if len(v) == 0:
        return {"n": 0}
    lo, hi, M = month_ci(v.values, sub.loc[v.index, "signal_date"].astype(str).str[:7].values)
    return {"n": int(len(v)), "mean": round(float(v.mean()), 2),
            "median": round(float(v.median()), 2),
            "win_pct": round(float((v > 0).mean() * 100), 1),
            "ci_lo": lo, "ci_hi": hi}


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    z = np.load(PANEL, allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]]); T = len(dates)
    codes = [str(x) for x in z["codes"]]; N = len(codes)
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
    rm = lambda w: pd.DataFrame(cff.T, copy=False).rolling(w, min_periods=w).mean().to_numpy(dtype=np.float32).T
    ma5 = rm(5); ma10 = rm(10); ma20 = rm(20); ma60 = rm(60)
    vma3 = pd.DataFrame(vol.T, copy=False).rolling(3, min_periods=3).mean().to_numpy(dtype=np.float32).T
    vma5 = pd.DataFrame(vol.T, copy=False).rolling(5, min_periods=5).mean().to_numpy(dtype=np.float32).T
    vma20 = pd.DataFrame(vol.T, copy=False).rolling(20, min_periods=20).mean().to_numpy(dtype=np.float32).T
    vprior20 = np.full((N, T), np.nan, np.float32); vprior20[:, 3:] = vma20[:, :-3]
    with np.errstate(invalid="ignore", divide="ignore"):
        ret1 = cff / np.roll(cff, 1, axis=1) - 1
        ret3 = cff / np.roll(cff, 3, axis=1) - 1
        v520 = vma5 / vma20
        vr3 = vma3 / vprior20
    ret1[:, 0] = np.nan; ret3[:, :3] = np.nan
    maxret3 = np.maximum.reduce([ret1, np.roll(ret1, 1), np.roll(ret1, 2)])
    maxret3[:, :2] = np.nan
    trig_mask = elig & (ret3 >= 0.20) & (vr3 >= 2.0) & (maxret3 >= 0.095) & (cff > ma60)
    # market vol/breadth for context
    rmat = np.full((N, T), np.nan, np.float32); rmat[:, 1:] = cff[:, 1:] / cff[:, :-1] - 1
    rmat = np.where(bar_ok & np.isfinite(rmat) & (np.abs(rmat) <= 0.30), rmat, np.nan)
    md = np.nan_to_num(np.nanmean(rmat, axis=0), nan=0.0)
    m_idx = np.cumprod(1 + md)
    m_ret20 = np.full(T, np.nan); m_ret20[20:] = m_idx[20:] / m_idx[:-20] - 1
    m_vol20 = pd.Series(md).rolling(20, min_periods=20).std().to_numpy() * math.sqrt(252.0) * 100.0
    m_breadth = np.nanmean((cff > ma20).astype(np.float32), axis=0)
    # entry & benches
    entry_ok = np.zeros((N, T), bool); e_idx = np.arange(1, T)
    with np.errstate(invalid="ignore", divide="ignore"):
        gap = open_[:, e_idx] / close[:, e_idx - 1] - 1
    entry_ok[:, e_idx] = (elig[:, e_idx - 1] & bar_ok[:, e_idx - 1]
                          & np.isfinite(open_[:, e_idx]) & (open_[:, e_idx] > 0)
                          & np.isfinite(gap) & (gap < (lim_rate[:, None] - 0.005)))
    # exit signal arrays
    nb5 = np.zeros((N, T), int); nb10 = np.zeros((N, T), int); nblow = np.zeros((N, T), int)
    for j in range(N):
        for arr, cond in ((nb5, np.isfinite(cff[j]) & np.isfinite(ma5[j]) & (cff[j] < ma5[j])),
                          (nb10, np.isfinite(cff[j]) & np.isfinite(ma10[j]) & (cff[j] < ma10[j]))):
            idx = np.where(cond, np.arange(T), T); arr[j] = np.minimum.accumulate(idx[::-1])[::-1]
        with np.errstate(invalid="ignore", divide="ignore"):
            vr = vol[j] / np.where(vma20[j] > 0, vma20[j], np.nan)
            upper = highf[j] - np.maximum(open_[j], cff[j])
            body = np.abs(cff[j] - open_[j])
            up_pct = upper / np.where(cff[j] > 0, cff[j], np.nan) * 100.0
            blow = (vr >= 1.5) & (up_pct >= 2.0) & (upper >= body) & bar_ok[j]
        idx = np.where(blow, np.arange(T), T); nblow[j] = np.minimum.accumulate(idx[::-1])[::-1]
    print(f"[load] {T}x{N} {time.time()-t0:.1f}s", flush=True)

    bench_cache = {}
    def bench_ret(e, x, ptype):
        key = (int(e), int(x), ptype)
        if key in bench_cache:
            return bench_cache[key]
        m = entry_ok[:, e] & np.isfinite(open_[:, e]) & (open_[:, e] > 0)
        px = open_[:, x] if ptype == "open" else cff[:, x]
        ok = m & np.isfinite(px) & (px > 0)
        out = float(np.mean(px[ok] / open_[ok, e] - 1.0) * 100.0) if ok.any() else np.nan
        bench_cache[key] = out
        return out

    rows = []
    trig_count = 0; ep_count = 0
    for j, code in enumerate(codes):
        if hist[j, -1] < 120 or not trig_mask[j].any():
            continue
        c = cff[j]; o = open_[j]; hf = highf[j]; lf = lowf[j]
        ts = np.nonzero(trig_mask[j])[0]
        kept = []; last = -10**9
        for tt in ts:
            if tt - last >= 20:
                kept.append(int(tt)); last = int(tt)
        for T0 in kept:
            trig_count += 1
            base = float(c[T0])
            if not (np.isfinite(base) and base > 0):
                continue
            # find W1: first close >= base*(1+30%) within 60d
            w1 = None
            for t in range(T0 + 1, min(T0 + 60, T)):
                if c[t] >= base * (1.0 + ONE_WAVE_GAIN):
                    w1 = t; break
            if w1 is None:
                continue
            ep_count += 1
            peak = float(np.max(c[T0:w1 + 1]))
            vma5_peak = float(np.nanmax(vma5[j, T0:w1 + 1]))
            first_wave_gain = (peak / base - 1.0) * 100.0
            # walk after W1: 先允许一浪继续创新高（更新 peak），首次回撤>=3%后进入二浪；
            # 二浪中若再创新高则窗口结束。
            first_in_ep = True
            wave2_started = False
            for t in range(w1 + 1, min(w1 + WAVE2_MAX_DAYS, T - 2) + 1):
                if not wave2_started:
                    if c[t] > peak:
                        peak = float(c[t])
                        vma5_peak = max(vma5_peak, float(vma5[j, t]))
                        first_wave_gain = (peak / base - 1.0) * 100.0
                        continue
                    dd = c[t] / peak - 1.0
                    vma5_peak = max(vma5_peak, float(vma5[j, t]))
                    if dd > WAVE2_START_DD:
                        continue
                    if dd < WAVE2_MIN_DD:
                        break
                    wave2_started = True
                else:
                    if c[t] > peak:
                        break   # 二浪后创新高，二浪窗口结束
                    dd = c[t] / peak - 1.0
                    vma5_peak = max(vma5_peak, float(vma5[j, t]))
                    if dd > WAVE2_START_DD:
                        continue
                    if dd < WAVE2_MIN_DD:
                        break
                if True:
                    e = t + 1
                if e >= T - 1 or not entry_ok[j, e]:
                    continue
                op = float(o[e])
                if not (np.isfinite(op) and op > 0):
                    continue
                ex60 = min(e + 59, T - 1); ex20 = min(e + 19, T - 1)
                mfe60 = (float(np.nanmax(hf[e:ex60 + 1])) / op - 1.0) * 100.0
                mae20 = (float(np.nanmin(lf[e:ex20 + 1])) / op - 1.0) * 100.0
                row = {
                    "code": code, "trigger_date": str(dates[T0]), "wave1_date": str(dates[w1]),
                    "signal_date": str(dates[t]), "entry_date": str(dates[e]),
                    "days_since_trig": int(t - T0), "days_since_w1": int(t - w1),
                    "first_wave_gain_pct": round(first_wave_gain, 2),
                    "pullback_depth_pct": round(dd * 100.0, 2),
                    "v520": round(float(v520[j, t]), 3) if np.isfinite(v520[j, t]) else None,
                    "vol_contraction": round(float(vma5[j, t] / vma5_peak), 3) if vma5_peak > 0 else None,
                    "above_ma10": bool(c[t] >= ma10[j, t]),
                    "above_ma20": bool(c[t] >= ma20[j, t] and ma20[j, t] > 0),
                    "above_ma60": bool(c[t] >= ma60[j, t] and ma60[j, t] > 0),
                    "ma20_rising": bool(t >= 5 and ma20[j, t] > ma20[j, t - 5]),
                    "mkt_ret20_pct": round(float(m_ret20[t]) * 100.0, 2) if np.isfinite(m_ret20[t]) else None,
                    "mkt_vol20": round(float(m_vol20[t]), 1) if np.isfinite(m_vol20[t]) else None,
                    "mkt_breadth": round(float(m_breadth[t]), 3) if np.isfinite(m_breadth[t]) else None,
                    "is_first_in_ep": bool(first_in_ep),
                    "mfe60_pct": round(mfe60, 2), "mae20_pct": round(mae20, 2),
                    "hit30_60": bool(mfe60 >= 30.0),
                }
                first_in_ep = False
                # 两种趋势退出
                for rule, nb in (("MA5", nb5[j]), ("MA10", nb10[j])):
                    u = int(nb[e])
                    if u < T - 1 and (u - e) <= MAX_HOLD - 2:
                        x = u + 1; sell = float(o[x]); ptype = "open"
                    else:
                        x = min(e + MAX_HOLD - 1, T - 1); sell = float(c[x]); ptype = "close"
                    if not (np.isfinite(sell) and sell > 0):
                        continue
                    ret = (sell / op - 1.0) * 100.0 - COST * 100.0
                    b = bench_ret(e, x, ptype)
                    row[f"net_{rule}"] = round(ret, 2)
                    row[f"ex_{rule}"] = round(ret - b, 2) if np.isfinite(b) else np.nan
                    row[f"hold_{rule}"] = int(x - e + 1)
                rows.append(row)
        if (j + 1) % 1500 == 0:
            print(f"[scan] {j+1}/{N} trig={trig_count} ep={ep_count} rows={len(rows)} ({time.time()-t0:.0f}s)", flush=True)
    df = pd.DataFrame(rows)
    df["year"] = df.signal_date.astype(str).str[:4]
    df.to_parquet(OUT / "wave2_events_v15.parquet", index=False)
    print(f"[done] rows={len(df)} triggers={trig_count} episodes={ep_count} ({time.time()-t0:.1f}s)", flush=True)

    first = df[df.is_first_in_ep == True].copy()
    def bucket_report(sub, col, bins, labels, name):
        out=[]
        s=sub.dropna(subset=[col]).copy()
        if len(s)==0: return out
        s["bucket"]=pd.cut(s[col],bins=bins,labels=labels,include_lowest=True)
        for b in labels:
            g=s[s.bucket==b]
            if len(g)==0: continue
            tr=g[g.year.between('2019','2022')]; te=g[g.year.between('2023','2026')]
            out.append({"dim":name,"bucket":str(b),"n":len(g),
                        "ex_ma5":stat(g,'ex_MA5'),"ex_ma10":stat(g,'ex_MA10'),
                        "net_ma5":stat(g,'net_MA5'),
                        "train_ex_ma5":stat(tr,'ex_MA5')['mean'] if len(tr) else None,
                        "test_ex_ma5":stat(te,'ex_MA5')['mean'] if len(te) else None,
                        "hit30":round(float(g['hit30_60'].dropna().mean()*100),1) if 'hit30_60' in g else None})
        return out
    reports=[]
    reports += bucket_report(first,'pullback_depth_pct',[-30,-20,-15,-10,-5,-3],['20~30%','15~20%','10~15%','5~10%','3~5%'],'回踩深度')
    reports += bucket_report(first,'first_wave_gain_pct',[30,50,100,999],['30~50%','50~100%','≥100%'],'一浪涨幅')
    reports += bucket_report(first,'vol_contraction',[0,0.5,0.7,0.85,99],['<0.5','0.5~0.7','0.7~0.85','≥0.85'],'缩量(vma5/峰值vma5)')
    # boolean splits
    for col in ['above_ma10','above_ma20','ma20_rising']:
        for val in [True,False]:
            g=first[first[col]==val]
            if len(g)==0: continue
            tr=g[g.year.between('2019','2022')]; te=g[g.year.between('2023','2026')]
            reports.append({"dim":col,"bucket":str(val),"n":len(g),"ex_ma5":stat(g,'ex_MA5'),"ex_ma10":stat(g,'ex_MA10'),"net_ma5":stat(g,'net_MA5'),"train_ex_ma5":stat(tr,'ex_MA5')['mean'] if len(tr) else None,"test_ex_ma5":stat(te,'ex_MA5')['mean'] if len(te) else None,"hit30":round(float(g['hit30_60'].dropna().mean()*100),1)})
    pd.DataFrame([{**{k:v for k,v in r.items() if k not in ('ex_ma5','ex_ma10','net_ma5')},
                    'ex_ma5_mean':r['ex_ma5'].get('mean'),'ex_ma5_ci_lo':r['ex_ma5'].get('ci_lo'),'ex_ma5_ci_hi':r['ex_ma5'].get('ci_hi'),
                    'ex_ma10_mean':r['ex_ma10'].get('mean'),'net_ma5_mean':r['net_ma5'].get('mean'),
                    'net_ma5_win':r['net_ma5'].get('win_pct')} for r in reports]).to_csv(OUT/'bucket_report.csv',index=False,encoding='utf-8-sig')
    summary={"triggers":trig_count,"episodes":ep_count,"wave2_days":len(df),"first_in_ep":len(first),
             "first_in_ep_overall":{"ex_MA5":stat(first,'ex_MA5'),"ex_MA10":stat(first,'ex_MA10'),"net_MA5":stat(first,'net_MA5')},
             "wave2_days_overall":{"ex_MA5":stat(df,'ex_MA5'),"ex_MA10":stat(df,'ex_MA10'),"net_MA5":stat(df,'net_MA5')},
             "buckets":[{k:v for k,v in r.items() if k not in ('ex_ma5','ex_ma10','net_ma5')} | {
                 'ex_ma5_mean':r['ex_ma5'].get('mean'),'ex_ma5_ci_lo':r['ex_ma5'].get('ci_lo'),'ex_ma5_ci_hi':r['ex_ma5'].get('ci_hi'),
                 'net_ma5_mean':r['net_ma5'].get('mean'),'net_ma5_win':r['net_ma5'].get('win_pct')} for r in reports]}
    (OUT/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(f"[summary] first_in_ep={len(first)} wave2_days={len(df)}")
    print('overall first EX5',stat(first,'ex_MA5'),'NET5',stat(first,'net_MA5'))
    # print case
    case=df[df.code=='688489']
    if len(case): print(case[['signal_date','entry_date','days_since_w1','first_wave_gain_pct','pullback_depth_pct','vol_contraction','above_ma20','net_MA5','ex_MA5','net_MA10','ex_MA10','hold_MA5']].to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
