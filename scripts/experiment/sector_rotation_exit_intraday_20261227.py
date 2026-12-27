# -*- coding: utf-8 -*-
"""板块轮动主策略 · 盘中止损/盈利保护机制研究（按生产盘中阈值口径近似，2026-12-27）。

生产盘中离场：现价 < 前4日收盘均值（等价于收盘破MA5）→ 当日卖出。本脚本对比：
  · close_ma5：日线收盘破MA5→次日开盘卖（旧回测口径）
  · intraday_ma5：盘中价 ≤ 前4日均值→当日卖（开盘跳空低于阈值按开盘价）
  · 叠加：盘中止盈（固定+TP，全卖/卖一半）、最高价移动止盈、保本/锁利、
          入场价硬止损、入场日最低价止损。
  T+1 约束：入场日 e 买入后，只允许从 e+1 起卖出；费用双边 0.119%。
"""
from __future__ import annotations
import json, math
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
SCHED = ROOT / "t_io" / "validation" / "sector_rotation_gm_backtest_20261227" / "schedule.json"
FEE = 0.0005954 * 2

def main():
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]])
    codes = np.array([str(x) for x in z["codes"]])
    op = np.asarray(z["open"], dtype=float); hi = np.asarray(z["high"], dtype=float)
    lo = np.asarray(z["low"], dtype=float); cl = np.asarray(z["close"], dtype=float)
    valid = np.isfinite(cl).sum(axis=0) >= 10; last = np.nonzero(valid)[0][-1]
    dates = dates[:last+1]; op = op[:, :last+1]; hi = hi[:, :last+1]; lo = lo[:, :last+1]; cl = cl[:, :last+1]
    di = {d: i for i, d in enumerate(dates)}; ci = {str(c): i for i, c in enumerate(codes)}; T = len(dates)
    ma5 = np.full_like(cl, np.nan)
    for k in range(4, T):
        seg = cl[:, k-4:k+1]; ok = np.isfinite(seg).all(axis=1); ma5[ok, k] = seg[ok].mean(axis=1)
    # 盘中破MA5等价阈值 = 前4日收盘均值（不含当日收盘；与 live intraday_exit_level 一致）
    prev4 = np.full_like(cl, np.nan)
    for k in range(4, T):
        seg = cl[:, k-4:k]
        ok = np.isfinite(seg).all(axis=1)
        prev4[ok, k] = seg[ok].mean(axis=1)
    sched = json.loads(SCHED.read_text(encoding="utf-8"))
    signals = []
    for ed, arr in (sched.get("buy_by_date") or {}).items():
        e = di.get(str(ed)[:10])
        if e is None: continue
        for s in arr:
            c = str(s.get("code", "")).split("_")[0]
            if c not in ci or s.get("strategy") == "defense_weak": continue
            entry = op[ci[c], e]
            if not np.isfinite(entry) or entry <= 0: continue
            signals.append({"signal_date": dates[e-1], "e": e, "code": c, "entry": float(entry), "row": ci[c]})
    print("signals", len(signals))

    def sim(spec):
        rows = []
        for s in signals:
            j = s["row"]; e = s["e"]; entry = s["entry"]
            e_low = lo[j, e] if np.isfinite(lo[j, e]) else entry
            max_h = entry; max_c = entry; armed = False
            frac_sold = 0.0; ret_sum = 0.0; done = False; exit_day = None
            target = entry * (1 + spec["tp"]/100.0) if spec.get("tp") is not None else None
            # intraday checks only from e+1 (T+1)
            for u in range(e, T-1):
                c = cl[j, u]; h = hi[j, u]; l = lo[j, u]; o = op[j, u]
                if not np.isfinite(c): continue
                # --- 盈利条件下的盘中止损/跳空保护（T+1: u>e） ---
                if u > e and np.isfinite(o) and np.isfinite(prev4[j, u]):
                    # 开盘跳空跌破MA5阈值
                    if spec.get("gap_stop") and o < prev4[j, u]:
                        gp = spec.get("gap_min_profit")
                        if gp is None or (o/entry - 1.0)*100.0 >= gp:
                            ret_sum += (1-frac_sold) * (o/entry - 1.0)
                            frac_sold = 1.0; done = True; exit_day = u; break
                    # 只在“破位时仍盈利”才盘中止损（否则等收盘确认→次日开盘）
                    if spec.get("profit_intra") is not None:
                        floor = spec["profit_intra"]
                        if prev4[j, u] * (1.0 - spec.get("slip", 0.0)) > entry * (1.0 + floor/100.0) and np.isfinite(l) and l <= prev4[j, u]:
                            fill = o if (o <= prev4[j, u]) else prev4[j, u]
                            ret_sum += (1-frac_sold) * (fill/entry - 1.0)
                            frac_sold = 1.0; done = True; exit_day = u; break
                # close-based baseline exit (optional) checked at close for next open
                if spec.get("base_mode") == "close":
                    if np.isfinite(ma5[j, u]) and c < ma5[j, u]:
                        if u+1 < T and np.isfinite(op[j, u+1]):
                            ret_sum += (1-frac_sold) * (op[j, u+1]/entry - 1.0)
                            frac_sold = 1.0; done = True; exit_day = u+1; break
                if u > e and np.isfinite(h) and np.isfinite(l):
                    # target intraday first (limit order)
                    if target is not None and frac_sold < spec.get("tp_frac", 1.0):
                        if h >= target:
                            fill = o if (np.isfinite(o) and o >= target) else target
                            take = spec.get("tp_frac", 1.0) - frac_sold
                            ret_sum += take * (fill/entry - 1.0)
                            frac_sold += take
                            if frac_sold >= 1.0 - 1e-9:
                                done = True; exit_day = u; break
                    # stop prices: intraday MA5 threshold + profit/entry stops
                    stops = []
                    if spec.get("intraday_ma5", True) and np.isfinite(prev4[j, u]):
                        stops.append(("ma5", float(prev4[j, u])))
                    if spec.get("hard_stop") is not None:
                        stops.append(("hard", entry * (1 + spec["hard_stop"]/100.0)))
                    if spec.get("entry_low_stop") is not None:
                        stops.append(("elow", e_low * (1 + spec["entry_low_stop"]/100.0)))
                    if spec.get("be_intra") and armed:
                        stops.append(("be", entry * (1 + spec.get("floor", 0.0)/100.0)))
                    if spec.get("trail_high") is not None and armed:
                        stops.append(("trail", max_h * (1 - spec["trail_high"]/100.0)))
                    if stops and l <= max(sp for _, sp in stops):
                        # which stop actually triggered: highest stop <= low? if open below, fill open; else fill the highest stop price crossed
                        # take the stop with maximum price (first crossing)
                        sp = max(sp for _, sp in stops)
                        fill = o if (np.isfinite(o) and o <= sp) else sp
                        ret_sum += (1-frac_sold) * (fill/entry - 1.0)
                        frac_sold = 1.0; done = True; exit_day = u; break
                # update peaks
                if c > max_c: max_c = c
                if np.isfinite(h) and h > max_h: max_h = h
                g = max((max_c/entry - 1)*100, (max_h/entry - 1)*100)
                if g >= spec.get("activate", 0.0):
                    armed = True
            if not done:
                # mark end close
                px = None
                for u in range(T-1, e-1, -1):
                    if np.isfinite(cl[j, u]): px = float(cl[j, u]); break
                if px is not None:
                    ret_sum += (1-frac_sold)*(px/entry - 1.0)
                    frac_sold = 1.0; exit_day = T-1
            if frac_sold <= 0 or exit_day is None: continue
            gross = ret_sum * 100.0
            net = ((1 + gross/100.0)*(1-FEE) - 1)*100.0
            rows.append({"signal_date": s["signal_date"], "code": s["code"], "net": net,
                         "held": max(1, exit_day-e)})
        return pd.DataFrame(rows)

    specs = {}
    specs["close_ma5"] = dict(base_mode="close", intraday_ma5=False)
    specs["intraday_ma5"] = dict(base_mode="intraday", intraday_ma5=True)
    # TP on intraday base
    for tp in (8, 10, 12, 15, 20, 25):
        specs[f"intra+TP{tp}"] = dict(base_mode="intraday", tp=tp, tp_frac=1.0)
        specs[f"intra+TP{tp}_p50"] = dict(base_mode="intraday", tp=tp, tp_frac=0.5)
    # trailing high on intraday base
    for tr in (4, 5, 6, 8, 10):
        for act in (0, 5, 8, 10):
            specs[f"intra+trailH{tr}_act{act}"] = dict(base_mode="intraday", trail_high=tr, activate=act)
    # breakeven/lock floors
    for lf in (0, 2, 3):
        for act in (5, 8, 10, 15, 20):
            specs[f"intra+lock{lf}_act{act}"] = dict(base_mode="intraday", be_intra=True, floor=lf, activate=act)
    # hard stop from entry
    for sl in (-3, -5, -7, -8, -10):
        specs[f"intra+SL{abs(sl)}"] = dict(base_mode="intraday", hard_stop=sl)
    # entry-day low stop
    for buf in (0, -1, -2):
        specs[f"intra+entryLow{buf}"] = dict(base_mode="intraday", entry_low_stop=buf)
    # combos
    specs["intra+TP20+trailH8_act10"] = dict(base_mode="intraday", tp=20, trail_high=8, activate=10)
    specs["intra+TP15+trailH8_act10"] = dict(base_mode="intraday", tp=15, trail_high=8, activate=10)
    specs["intra+TP20_p50+BE_act10"] = dict(base_mode="intraday", tp=20, tp_frac=0.5, be_intra=True, floor=0, activate=10)
    specs["intra+TP15_p50+lock2_act8"] = dict(base_mode="intraday", tp=15, tp_frac=0.5, be_intra=True, floor=2, activate=8)
    # close-MA5 base + 跳空/盈利条件下盘中止损
    specs["close+gapStop"] = dict(base_mode="close", intraday_ma5=False, gap_stop=True)
    for gp in (0, 2, 5, 10):
        specs[f"close+gapStop_profit{gp}"] = dict(base_mode="close", intraday_ma5=False, gap_stop=True, gap_min_profit=gp)
    for fl in (0, 2, 5, 10):
        specs[f"close+profitIntra{fl}"] = dict(base_mode="close", intraday_ma5=False, profit_intra=fl)
        specs[f"close+profitIntra{fl}_slip03"] = dict(base_mode="close", intraday_ma5=False, profit_intra=fl, slip=0.003)

    base = sim(specs["close_ma5"])
    print("baseline close_ma5 n", len(base), "mean", round(base.net.mean(),2), "med", round(base.net.median(),2), "win", round((base.net>0).mean()*100,1))
    sims = {"close_ma5": base}
    rows = []
    for nm, sp in specs.items():
        df = sims.get(nm)
        if df is None: df = sim(sp); sims[nm] = df
        diff = df.net.values - base.net.values if len(df)==len(base) else np.array([])
        if len(diff):
            res = pd.Series(diff-diff.mean()); se = math.sqrt((res.groupby(base.signal_date.values).sum()**2).sum())/len(diff)
            t = diff.mean()/se if se>0 else np.nan
        else: t = np.nan
        yrs = {}
        for y in ("2018","2019","2020","2021","2022","2023","2024","2025","2026"):
            m = base.signal_date.str.startswith(y).values
            if m.sum()>0 and len(df)==len(base): yrs[y]=float((df.net.values[m]-base.net.values[m]).mean())
        rows.append({"rule":nm,"n":len(df),"mean":df.net.mean(),"median":df.net.median(),"win":(df.net>0).mean()*100,
                     "diff":diff.mean() if len(diff) else np.nan,"t":t,"held":df.held.mean(),"years_diff":yrs})
    odf = pd.DataFrame(rows).sort_values("diff", ascending=False)
    show = odf.copy(); show["years_pos"]=show.years_diff.apply(lambda d: sum(1 for v in d.values() if v>0.05)); show["years_neg"]=show.years_diff.apply(lambda d: sum(1 for v in d.values() if v<-0.05))
    pd.set_option("display.width",260); pd.set_option("display.max_columns",30)
    print(show[["rule","n","mean","median","win","diff","t","held","years_pos","years_neg"]].round(2).to_string(index=False))
    print("\nselected details:")
    for nm in ["intraday_ma5","intra+TP25","close+gapStop","close+gapStop_profit0","close+gapStop_profit2","close+gapStop_profit5","close+profitIntra0","close+profitIntra2","close+profitIntra5","close+profitIntra10","close+profitIntra2_slip03","intra+sl7" if False else "intra+SL7"]:
        if nm in odf.rule.values:
            r=odf[odf.rule==nm].iloc[0]; print(nm,"diff",round(r['diff'],2),"t",round(r['t'],2),"mean",round(r['mean'],2),"med",round(r['median'],2),"win",round(r['win'],1),"years",{k:round(v,2) for k,v in r['years_diff'].items()})
    outdir = ROOT/"reports"/"sector_rotation_exit_research_20261227"; outdir.mkdir(parents=True,exist_ok=True)
    odf.to_csv(outdir/"intraday_rules_summary.csv",index=False,encoding="utf-8-sig")
    for nm in ("close_ma5","intraday_ma5","intra+TP20","intra+TP20_p50","intra+trailH8_act10","intra+entryLow0","intra+SL7"):
        if nm in sims: sims[nm].to_csv(outdir/f"intra_{nm.replace('+','_').replace('%','')}.csv",index=False,encoding="utf-8-sig")
    print("out", outdir)
if __name__ == "__main__":
    main()
