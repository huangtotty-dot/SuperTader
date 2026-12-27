# -*- coding: utf-8 -*-
"""板块轮动主策略 · 离场/盈利保护机制研究（2026-12-27）。

背景（owner）：破5日线离场太机械——站上5日线几天已有涨幅，等破5日再走可能已亏钱（如 300548 长芯博创 2026-11）。
研究在「收盘破MA5→次日开盘卖」基础上，加入盈利保护/止损机制：
  · 硬止损（入场后亏损到 -x%）
  · 保本/盈利锁定（最高浮盈达到激活阈值后，跌回成本/盈利下限卖）
  · 移动止盈（从入场后最高收盘/最高价回撤 trail% 卖；支持盘中止盈按日线 low 触发近似）
  · 固定止盈（浮盈达到 +x% 次日开盘卖）
  · 与 MA5 破线取“先触发者”（组合规则）
评估口径（事件级）：
  · 信号 = 现有主策略 schedule（v1.9/v1.11主策略非弱勢区相同）全部买入信号；
  · 入场 = T+1 开盘价；离场规则均按 PIT 逐日模拟；收盘触发器 → 次日开盘卖；盘中止损/移动止盈：
    从 T+2 起（A股T+1限制）若 low<=stop 且 open>stop 按 stop 价成交，若 open<=stop 按 open 价成交（保守）；
  · 费用：双边 0.119% 近似（与 backtrader 佣金口径同量级）；
  · 报告事件均值/中位/胜率/聚类t/持有天数，并与 baseline 做同信号配对。
"""
from __future__ import annotations
import json, math
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
SCHED = ROOT / "t_io" / "validation" / "sector_rotation_gm_backtest_20261227" / "schedule.json"
FEE = 0.0005954 * 2  # round trip approx


def main():
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]])
    codes = np.array([str(x) for x in z["codes"]])
    op = np.asarray(z["open"], dtype=float); hi = np.asarray(z["high"], dtype=float)
    lo = np.asarray(z["low"], dtype=float); cl = np.asarray(z["close"], dtype=float)
    valid = np.isfinite(cl).sum(axis=0) >= 10
    last = np.nonzero(valid)[0][-1]
    dates = dates[:last + 1]; op = op[:, :last + 1]; hi = hi[:, :last + 1]; lo = lo[:, :last + 1]; cl = cl[:, :last + 1]
    di = {d: i for i, d in enumerate(dates)}; ci = {str(c): i for i, c in enumerate(codes)}
    T = len(dates)
    # MA5
    ma5 = np.full_like(cl, np.nan)
    for k in range(4, T):
        seg = cl[:, k - 4:k + 1]; ok = np.isfinite(seg).all(axis=1); ma5[ok, k] = seg[ok].mean(axis=1)
    sched = json.loads(SCHED.read_text(encoding="utf-8"))
    signals = []
    for ed, arr in (sched.get("buy_by_date") or {}).items():
        e = di.get(str(ed)[:10])
        if e is None:
            continue
        for s in arr:
            c = str(s.get("code", "")).split("_")[0]
            if c not in ci: continue
            t = e - 1
            # skip defense tags if any (base schedule has none)
            if s.get("strategy") == "defense_weak": continue
            entry = op[ci[c], e]
            if not np.isfinite(entry) or entry <= 0: continue
            signals.append({"signal_date": dates[t], "exec_date": dates[e], "t": t, "e": e,
                            "code": c, "entry": float(entry), "row": ci[c]})
    print("signals", len(signals), "dates", signals[0]["signal_date"], signals[-1]["signal_date"])

    def sim(rule_fn):
        rows = []
        for s in signals:
            j = s["row"]; e = s["e"]; entry = s["entry"]
            # baseline MA5 exit first (for comparison) handled by rule_fn returning exit day/price
            res = rule_fn(j, e, entry)
            if res is None:
                # MTM at end
                px = None
                for u in range(T - 1, e - 1, -1):
                    if np.isfinite(cl[j, u]): px = cl[j, u]; break
                if px is None: continue
                gross = (px / entry - 1.0) * 100
                exit_day = T - 1; held = exit_day - e + 1
            else:
                exit_day, px = res
                gross = (px / entry - 1.0) * 100
                held = max(1, exit_day - e)
            net = ((1 + gross / 100.0) * (1 - FEE) - 1) * 100
            rows.append({"signal_date": s["signal_date"], "date": s["signal_date"], "code": s["code"],
                         "net": net, "gross": gross, "held": held, "exit_day": exit_day})
        return pd.DataFrame(rows)

    def ma5_exit(j, e, entry):
        for u in range(e, T - 1):
            if np.isfinite(cl[j, u]) and np.isfinite(ma5[j, u]) and cl[j, u] < ma5[j, u]:
                px = op[j, u + 1]
                if np.isfinite(px): return u + 1, float(px)
        return None

    def make_rule(**kw):
        # kw: trail_close_pct, trail_high_pct, take_profit_pct, activate_pct, be_stop(bool),
        #     lock_floor_pct, hard_stop_pct, use_ma5(bool)
        def f(j, e, entry):
            max_close = entry; max_high = entry
            armed = False
            stop_px = None
            for u in range(e, T - 1):
                # update peaks today at close/high (for next decisions); 
                c = cl[j, u]; h = hi[j, u]; l = lo[j, u]
                if not np.isfinite(c): continue
                # intraday checks from T+2 (u > e): stop based on peak through yesterday
                if u > e and l is not None and np.isfinite(l):
                    # hard stop
                    if kw.get("hard_stop") is not None:
                        sp = entry * (1.0 + kw["hard_stop"] / 100.0)
                        if l <= sp:
                            px = op[j, u] if (np.isfinite(op[j, u]) and op[j, u] <= sp) else sp
                            return u, float(px)
                    # trailing high / breakeven intraday stops armed through yesterday
                    if kw.get("trail_high") is not None and armed:
                        sp = max_high * (1.0 - kw["trail_high"] / 100.0)
                        if l <= sp:
                            px = op[j, u] if (np.isfinite(op[j, u]) and op[j, u] <= sp) else sp
                            return u, float(px)
                    if kw.get("be_stop") and armed:
                        sp = entry * (1.0 + kw.get("lock_floor", 0.0) / 100.0)
                        if l <= sp:
                            px = op[j, u] if (np.isfinite(op[j, u]) and op[j, u] <= sp) else sp
                            return u, float(px)
                # update peaks with today's close/high
                if c > max_close: max_close = c
                if h is not None and np.isfinite(h) and h > max_high: max_high = h
                gain_c = (max_close / entry - 1.0) * 100.0
                gain_h = (max_high / entry - 1.0) * 100.0
                act = kw.get("activate", 5.0)
                if gain_c >= act or gain_h >= act:
                    armed = True
                # close-based exits -> next open
                exit_now = False
                if kw.get("use_ma5", True) and np.isfinite(ma5[j, u]) and c < ma5[j, u]:
                    exit_now = True
                if kw.get("take_profit") is not None and (c / entry - 1.0) * 100.0 >= kw["take_profit"]:
                    exit_now = True
                if kw.get("trail_close") is not None and armed:
                    if c <= max_close * (1.0 - kw["trail_close"] / 100.0):
                        exit_now = True
                if kw.get("be_close") and armed:
                    if c <= entry * (1.0 + kw.get("lock_floor", 0.0) / 100.0):
                        exit_now = True
                if exit_now:
                    if u + 1 < T and np.isfinite(op[j, u + 1]):
                        return u + 1, float(op[j, u + 1])
                    return None
            return None
        return f

    rules = {"baseline_ma5": make_rule(use_ma5=True)}
    for tp in (8, 10, 12, 15, 20, 25):
        rules[f"ma5+TP{tp}"] = make_rule(use_ma5=True, take_profit=tp)
    for tr in (3, 5, 8, 10, 12):
        rules[f"trail_close{tr}"] = make_rule(use_ma5=False, trail_close=tr, activate=0)
        rules[f"ma5+trailC{tr}"] = make_rule(use_ma5=True, trail_close=tr, activate=0)
    for tr in (4, 6, 8, 10):
        for act in (0, 5, 8, 10):
            rules[f"ma5+trailH{tr}_act{act}"] = make_rule(use_ma5=True, trail_high=tr, activate=act)
    for act in (3, 5, 8, 10, 15):
        rules[f"ma5+BEintra_act{act}"] = make_rule(use_ma5=True, be_stop=True, lock_floor=0.0, activate=act)
        rules[f"ma5+BEclose_act{act}"] = make_rule(use_ma5=True, be_close=True, lock_floor=0.0, activate=act)
    for sl in (-3, -5, -7, -8, -10):
        rules[f"ma5+SL{abs(sl)}"] = make_rule(use_ma5=True, hard_stop=sl)
    # add combined: ma5 + hard stop -7 + trailing high 8% act5?
    rules["ma5+SL7+TP15"] = make_rule(use_ma5=True, hard_stop=-7, take_profit=15)
    rules["ma5+SL7+trailH8_act5"] = make_rule(use_ma5=True, hard_stop=-7, trail_high=8, activate=5)
    rules["ma5+SL7+TP15+trailH8_act10"] = make_rule(use_ma5=True, hard_stop=-7, take_profit=15, trail_high=8, activate=10)
    rules["ma5+TP20+trailH8_act10"] = make_rule(use_ma5=True, take_profit=20, trail_high=8, activate=10)
    rules["ma5+TP15+trailH8_act10"] = make_rule(use_ma5=True, take_profit=15, trail_high=8, activate=10)
    for lf in (2, 3, 5):
        for act in (5, 8, 10, 15):
            rules[f"ma5+lockH{lf}_act{act}"] = make_rule(use_ma5=True, be_stop=True, lock_floor=lf, activate=act)

    # evaluate
    sims = {}
    base = sim(rules["baseline_ma5"])
    sims["baseline_ma5"] = base
    print("baseline n", len(base), "mean_net", round(base.net.mean(), 2), "med", round(base.net.median(),2),
          "win", round((base.net>0).mean()*100,1), "held", round(base.held.mean(),2))
    out = []
    for name, fn in rules.items():
        df = sims.get(name)
        if df is None:
            df = sim(fn); sims[name] = df
        # cluster t by signal_date
        y = df.net.values; n = len(y)
        g = df.groupby("signal_date").net.sum() - df.groupby("signal_date").net.mean() * df.groupby("signal_date").net.size()
        # simpler: cluster residual sum of (y_i - mean) per date
        res = df.net - df.net.mean()
        se = math.sqrt((res.groupby(df.signal_date).sum() ** 2).sum()) / n * math.sqrt(n) if False else None
        # proper clustered SE for mean: sum_d (sum_i res_i)^2 / n^2
        se = math.sqrt((res.groupby(df.signal_date).sum() ** 2).sum()) / n
        tstat = df.net.mean() / se if se > 0 else np.nan
        out.append({"rule": name, "n": n, "mean": df.net.mean(), "median": df.net.median(),
                    "win": (df.net > 0).mean() * 100, "t": tstat, "held": df.held.mean(),
                    "p10": df.net.quantile(.1), "p90": df.net.quantile(.9)})
    odf = pd.DataFrame(out).sort_values("mean", ascending=False)
    pd.set_option("display.width", 200)
    print(odf.round(2).to_string(index=False))
    # diagnostics: paired diff vs baseline + yearly stability + giveback structure
    print("\n=== paired diff vs baseline (same signals) ===")
    top = ["ma5+TP20", "ma5+TP25", "ma5+TP15", "ma5+TP12", "ma5+TP10", "trail_close12", "ma5+trailH8_act10",
           "ma5+trailH6_act10", "ma5+lockH2_act10", "ma5+lockH3_act10", "ma5+TP20+trailH8_act10",
           "ma5+TP15+trailH8_act10", "ma5+SL7"]
    for nm in top:
        if nm not in sims: continue
        df = sims[nm]
        if len(df) != len(base): continue
        diff = df.net.values - base.net.values
        res = pd.Series(diff - diff.mean())
        se = math.sqrt((res.groupby(base.signal_date.values).sum() ** 2).sum()) / len(diff) if len(diff) else np.nan
        t = diff.mean() / se if se and se > 0 else np.nan
        by_year = []
        for y in ("2018","2019","2020","2021","2022","2023","2024","2025","2026"):
            m = base.signal_date.str.startswith(y).values
            if m.sum() > 0:
                by_year.append(f"{y}:{df.net.values[m].mean():+.2f}/{diff[m].mean():+.2f}")
        print(f"{nm:28s} mean={df.net.mean():+5.2f} med={df.net.median():+5.2f} win={(df.net>0).mean()*100:5.1f} "
              f"diff={diff.mean():+5.2f} t={t:+4.2f} | " + " ".join(by_year))
    # giveback structure on baseline
    peaks = []
    for s0 in signals:
        j = s0["row"]; e = s0["e"]; entry = s0["entry"]
        # find baseline exit day
        ex_day = None; ex_px = None
        for u in range(e, T - 1):
            if np.isfinite(cl[j, u]) and np.isfinite(ma5[j, u]) and cl[j, u] < ma5[j, u]:
                if np.isfinite(op[j, u + 1]): ex_day = u + 1; ex_px = float(op[j, u + 1]); break
        if ex_day is None:
            for u in range(T - 1, e - 1, -1):
                if np.isfinite(cl[j, u]): ex_day = u; ex_px = float(cl[j, u]); break
        if ex_day is None: continue
        # peaks through ex_day (close/high)
        seg_c = cl[j, e:ex_day + 1]; seg_h = hi[j, e:ex_day + 1]
        pk_c = float(np.nanmax(seg_c)) if np.isfinite(seg_c).any() else entry
        pk_h = float(np.nanmax(seg_h)) if np.isfinite(seg_h).any() else entry
        base_ret = (ex_px / entry - 1) * 100
        peaks.append({"code": s0["code"], "signal_date": s0["signal_date"], "entry": entry,
                      "exit": ex_px, "base_ret": base_ret,
                      "peak_close_gain": (pk_c / entry - 1) * 100,
                      "peak_high_gain": (pk_h / entry - 1) * 100})
    pk = pd.DataFrame(peaks)
    print("\n=== baseline giveback diagnostics ===")
    for th in (10, 15, 20, 30):
        m = pk.peak_close_gain >= th
        sub = pk[m]
        print(f"peak_close>={th}%: n={len(sub)} ({len(sub)/len(pk)*100:.1f}%) "
              f"base_end_mean={sub.base_ret.mean():+.2f}% base_end_neg%={(sub.base_ret<0).mean()*100:.1f} "
              f"giveback_mean={(sub.peak_close_gain-sub.base_ret).mean():.2f}pp")
    ex = pk[pk.code == "300548"]
    print("example 300548 baseline:", ex.to_dict("records"))
    # save events for best and baseline
    for nm in ("baseline_ma5", "ma5+TP20", "ma5+trailH8_act10", "ma5+lockH2_act10"):
        if nm in sims:
            sims[nm].to_csv(ROOT / "reports" / "sector_rotation_exit_research_20261227" / f"events_{nm.replace('+','_').replace('%','')}.csv", index=False, encoding="utf-8-sig")
    outdir = ROOT / "reports" / "sector_rotation_exit_research_20261227"; outdir.mkdir(parents=True, exist_ok=True)
    odf.to_csv(outdir / "exit_rules_summary.csv", index=False, encoding="utf-8-sig")
    print("out", outdir)

if __name__ == "__main__":
    main()
