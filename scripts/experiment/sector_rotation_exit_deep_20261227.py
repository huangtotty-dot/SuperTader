# -*- coding: utf-8 -*-
"""板块轮动主策略 · 离场机制深度探索（连续/分批止盈、均线窗口、回撤保护等，2026-12-27）。"""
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
    ma = {}
    for w in (3, 4, 5, 6, 8, 10, 20):
        m = np.full_like(cl, np.nan)
        for k in range(w-1, T):
            seg = cl[:, k-w+1:k+1]; ok = np.isfinite(seg).all(axis=1); m[ok, k] = seg[ok].mean(axis=1)
        ma[w] = m
    sched = json.loads(SCHED.read_text(encoding="utf-8"))
    signals = []
    for ed, arr in (sched.get("buy_by_date") or {}).items():
        e = di.get(str(ed)[:10])
        if e is None: continue
        for s in arr:
            c = str(s.get("code", "")).split("_")[0]
            if c not in ci or s.get("strategy") == "defense_weak": continue
            t = e - 1; entry = op[ci[c], e]
            if not np.isfinite(entry) or entry <= 0: continue
            signals.append({"signal_date": dates[t], "e": e, "code": c, "entry": float(entry), "row": ci[c], "t": t})
    print("signals", len(signals))

    def sim(spec):
        out = []
        maw = spec.get("ma", 5); ma_arr = ma.get(maw, ma[5])
        for s in signals:
            j = s["row"]; e = s["e"]; entry = s["entry"]
            max_high = entry; max_close = entry; armed = False
            below_cnt = 0
            target = entry * (1.0 + spec["tp"] / 100.0) if spec.get("tp") is not None else None
            frac_sold = 0.0; ret_sum = 0.0
            exited = False; exit_day = None
            # iterate days from entry day e (close checks), intraday checks from e+1
            for u in range(e, T - 1):
                c = cl[j, u]; h = hi[j, u]; l = lo[j, u]
                if not np.isfinite(c): continue
                # intraday (from day after entry) target / stops
                if u > e and np.isfinite(h) and np.isfinite(l):
                    # target limit/intraday
                    if target is not None and frac_sold < spec.get("tp_frac", 1.0):
                        if h >= target and np.isfinite(op[j, u]):
                            fill = op[j, u] if op[j, u] >= target else target
                            take = spec.get("tp_frac", 1.0) - frac_sold
                            ret_sum += take * (fill / entry - 1.0)
                            frac_sold += take
                            if frac_sold >= spec.get("tp_frac", 1.0) - 1e-9 and spec.get("tp_frac", 1.0) >= 1.0 - 1e-9:
                                exited = True; exit_day = u; break
                    # stops: hard stop, trail high, floor lock / breakeven
                    stop_px = None
                    if spec.get("hard_stop") is not None:
                        stop_px = entry * (1.0 + spec["hard_stop"] / 100.0)
                    if spec.get("trail_high") is not None and armed:
                        sp = max_high * (1.0 - spec["trail_high"] / 100.0)
                        stop_px = sp if stop_px is None else max(stop_px, sp)
                    if spec.get("be_intra") and armed:
                        sp = entry * (1.0 + spec.get("be_floor", 0.0) / 100.0)
                        stop_px = sp if stop_px is None else max(stop_px, sp)
                    if stop_px is not None and l <= stop_px:
                        px = op[j, u] if (np.isfinite(op[j, u]) and op[j, u] <= stop_px) else stop_px
                        rem = 1.0 - frac_sold
                        ret_sum += rem * (px / entry - 1.0)
                        frac_sold = 1.0; exited = True; exit_day = u; break
                # update peaks at close/high
                if c > max_close: max_close = c
                if np.isfinite(h) and h > max_high: max_high = h
                gain_c = (max_close / entry - 1.0) * 100.0
                gain_h = (max_high / entry - 1.0) * 100.0
                act = spec.get("activate", 0.0)
                if gain_c >= act or gain_h >= act:
                    armed = True
                # close-based exits
                exit_close = False
                if np.isfinite(ma_arr[j, u]):
                    if spec.get("confirm", 1) <= 1:
                        if c < ma_arr[j, u] * (1.0 - spec.get("ma_buf", 0.0) / 100.0):
                            exit_close = True; below_cnt = 1
                    else:
                        if c < ma_arr[j, u]:
                            below_cnt += 1
                            if below_cnt >= spec["confirm"]: exit_close = True
                        else:
                            below_cnt = 0
                if spec.get("close_tp") is not None and (c / entry - 1.0) * 100.0 >= spec["close_tp"]:
                    exit_close = True
                if spec.get("trail_close") is not None and armed and c <= max_close * (1.0 - spec["trail_close"] / 100.0):
                    exit_close = True
                if spec.get("be_close") and armed and c <= entry * (1.0 + spec.get("be_floor", 0.0) / 100.0):
                    exit_close = True
                if spec.get("giveback") is not None and armed:
                    cur_gain = (c / entry - 1.0) * 100.0
                    if gain_c > 0 and cur_gain <= gain_c * (1.0 - spec["giveback"]):
                        exit_close = True
                if exit_close:
                    if u + 1 < T and np.isfinite(op[j, u + 1]):
                        px = float(op[j, u + 1])
                        rem = 1.0 - frac_sold
                        ret_sum += rem * (px / entry - 1.0)
                        frac_sold = 1.0; exited = True; exit_day = u + 1; break
            if not exited:
                # mark last close
                px = None
                for u in range(T - 1, e - 1, -1):
                    if np.isfinite(cl[j, u]): px = float(cl[j, u]); break
                if px is not None:
                    ret_sum += (1.0 - frac_sold) * (px / entry - 1.0)
                    frac_sold = 1.0; exit_day = T - 1
            if frac_sold <= 0 or exit_day is None: continue
            gross = ret_sum * 100.0
            net = ((1 + gross / 100.0) * (1 - FEE) - 1) * 100.0
            out.append({"signal_date": s["signal_date"], "code": s["code"], "net": net, "gross": gross,
                        "held": max(1, exit_day - e)})
        return pd.DataFrame(out)

    specs = {"baseline_ma5": dict(ma=5)}
    for w in (3, 4, 6, 8, 10, 20):
        specs[f"ma{w}"] = dict(ma=w)
    specs["ma5_confirm2"] = dict(ma=5, confirm=2)
    for buf in (1, 2, 3):
        specs[f"ma5_buf{buf}"] = dict(ma=5, ma_buf=buf)
    # intraday limit TP (full) + MA5 / TP partial
    for tp in (8, 10, 12, 15, 20, 25):
        specs[f"ma5+TPint{tp}"] = dict(ma=5, tp=tp, tp_frac=1.0)
        for fr in (0.5, 0.33):
            specs[f"ma5+TPint{tp}_p{int(fr*100)}"] = dict(ma=5, tp=tp, tp_frac=fr)
    # close-triggered partial TP
    for tp in (10, 15, 20, 25):
        for fr in (0.5, 0.33):
            specs[f"ma5+TPclose{tp}_p{int(fr*100)}"] = dict(ma=5, close_tp=tp, tp_frac=fr)
    # giveback fraction from peak close gain (armed)
    for act in (5, 8, 10, 15):
        for gb in (0.4, 0.5, 0.6, 0.7):
            specs[f"ma5+giveback{int(gb*100)}_act{act}"] = dict(ma=5, giveback=gb, activate=act)
    # BE higher activation
    for act in (20, 25, 30):
        specs[f"ma5+BEint_act{act}"] = dict(ma=5, be_intra=True, be_floor=0.0, activate=act)
        specs[f"ma5+BEclose_act{act}"] = dict(ma=5, be_close=True, be_floor=0.0, activate=act)
    # intraday trailing high with margin/act + partial? (full)
    for tr in (6, 8, 10):
        for act in (10, 15, 20):
            specs[f"ma5+trailH{tr}_act{act}"] = dict(ma=5, trail_high=tr, activate=act)
    sims = {"baseline_ma5": sim(specs["baseline_ma5"])}
    base = sims["baseline_ma5"]
    rows = []
    for nm, sp in specs.items():
        df = sims.get(nm)
        if df is None: df = sim(sp); sims[nm] = df
        if len(df) != len(base): pass
        diff = df.net.values - base.net.values if len(df) == len(base) else np.array([])
        if len(diff):
            res = pd.Series(diff - diff.mean()); se = math.sqrt((res.groupby(base.signal_date.values).sum() ** 2).sum()) / len(diff)
            t = diff.mean() / se if se > 0 else np.nan
        else: t = np.nan
        yrs = {}
        for y in ("2018","2019","2020","2021","2022","2023","2024","2025","2026"):
            m = base.signal_date.str.startswith(y).values
            if m.sum() > 0 and len(df) == len(base): yrs[y] = float((df.net.values[m] - base.net.values[m]).mean())
        rows.append({"rule": nm, "n": len(df), "mean": df.net.mean(), "median": df.net.median(),
                     "win": (df.net > 0).mean() * 100, "diff": diff.mean() if len(diff) else np.nan,
                     "t": t, "held": df.held.mean(), "years_diff": yrs})
    odf = pd.DataFrame(rows).sort_values("diff", ascending=False)
    pd.set_option("display.width", 260); pd.set_option("display.max_columns", 30)
    show = odf.copy(); show["years_neg"] = show["years_diff"].apply(lambda d: sum(1 for v in d.values() if v < -0.05))
    show["years_pos"] = show["years_diff"].apply(lambda d: sum(1 for v in d.values() if v > 0.05))
    print(show[["rule","n","mean","median","win","diff","t","held","years_pos","years_neg"]].round(2).to_string(index=False))
    print("\n=== detail selected ===")
    for nm in ["ma5+TPint15_p50","ma5+TPint20_p50","ma5+TPclose20_p50","ma5+TPint20","ma5+TPclose20","ma5+giveback50_act10","ma5+giveback60_act10","ma5_confirm2","ma3","ma10"]:
        if nm in odf.rule.values:
            r=odf[odf.rule==nm].iloc[0]; print(nm,"diff",round(r['diff'],2),"t",round(r['t'],2),"years",{k:round(v,2) for k,v in r['years_diff'].items()})
    outdir = ROOT / "reports" / "sector_rotation_exit_research_20261227"; outdir.mkdir(parents=True, exist_ok=True)
    odf.to_csv(outdir / "exit_deep_rules_summary.csv", index=False, encoding="utf-8-sig")
    for nm in ("baseline_ma5","ma5+TPint20","ma5+TPint20_p50","ma5+TPint15_p50","ma5+TPclose20_p50","ma5+giveback50_act10","ma5+giveback60_act10"):
        if nm in sims: sims[nm].to_csv(outdir / f"deep_{nm.replace('+','_').replace('%','')}.csv", index=False, encoding="utf-8-sig")
    print("out", outdir)

if __name__ == "__main__":
    main()
