# -*- coding: utf-8 -*-
"""分析板块轮动 GM 长周期回测结果（读取 run_dir/out + schedule + ext_panel 基准）。"""
from __future__ import annotations
import json, sys
from pathlib import Path
import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
RUN = Path(sys.argv[1]) if len(sys.argv) > 1 else (BASE / "t_io" / "validation" / "sector_rotation_gm_backtest_20261227" / "runs" / "long_20181001_20261223_v4")
OUT = RUN / "out"
EXT = BASE / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"

def _metrics(eq: pd.Series, label=""):
    eq = eq.dropna()
    if len(eq) < 2:
        return {}
    rets = eq.pct_change().dropna()
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    total = eq.iloc[-1] / eq.iloc[0] - 1
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 else np.nan
    dd = (eq / eq.cummax() - 1).min()
    vol = rets.std() * np.sqrt(242)
    sharpe = rets.mean() / rets.std() * np.sqrt(242) if rets.std() > 0 else np.nan
    return {
        "label": label, "start": str(eq.index[0])[:10], "end": str(eq.index[-1])[:10],
        "days": len(eq), "total_pct": round(total * 100, 2), "cagr_pct": round(cagr * 100, 2),
        "vol_pct": round(vol * 100, 2), "sharpe": round(sharpe, 2),
        "maxdd_pct": round(dd * 100, 2),
        "calmar": round(cagr / abs(dd), 2) if dd < 0 else None,
        "yearly_pct": {str(y): round((g.iloc[-1] / g.iloc[0] - 1) * 100, 2)
                       for y, g in eq.groupby(eq.index.year)},
    }

def main():
    eqdf = pd.read_csv(OUT / "daily_equity.csv", encoding="utf-8-sig")
    eqdf["dt"] = pd.to_datetime(eqdf["date"])
    eq = eqdf.set_index("dt")["equity"].astype(float)
    res = {"run_dir": str(RUN), "gm_equity": _metrics(eq, "GM回测权益")}
    # benchmark equal-weight all A from ext panel
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    meta = json.loads((EXT / "ext_meta.json").read_text(encoding="utf-8"))
    dates = meta["dates"]; late = np.array(dates)
    close = z["close"].astype(np.float32)
    prev = np.roll(close, 1, axis=1); prev[:, 0] = np.nan
    r = close / prev - 1.0
    # 剔除明显异常（|r|>0.5 视为数据问题）后等权日均
    r = np.where(np.abs(r) > 0.5, np.nan, r)
    mkt = np.nanmean(r, axis=0)
    b = pd.Series((1 + np.nan_to_num(mkt, nan=0.0)).cumprod(), index=pd.to_datetime(late))
    b = b[(b.index >= eq.index[0]) & (b.index <= eq.index[-1])]
    b = b / b.iloc[0] * float(eq.iloc[0])
    res["benchmark_ew"] = _metrics(b, "等权全A基准")
    # exposure
    res["avg_positions"] = round(float(eqdf["positions_n"].mean()), 2)
    res["max_positions"] = int(eqdf["positions_n"].max())
    res["days_flat_pct"] = round(float((eqdf["positions_n"] == 0).mean() * 100), 1)

    # fills / ledger
    fills = [json.loads(l) for l in open(OUT / "fills.jsonl", encoding="utf-8")]
    rejects = [json.loads(l) for l in open(OUT / "rejects.jsonl", encoding="utf-8")]
    sched = json.loads((RUN / "schedule.json").read_text(encoding="utf-8"))
    dates = sched["dates"]; nxt = {dates[i]: dates[i + 1] for i in range(len(dates) - 1)}
    for f in fills:
        od = f["sim_time"][:10]
        f["exec_date"] = nxt.get(od, od)
    ledger = json.loads((OUT / "slot_ledger.json").read_text(encoding="utf-8"))["entries"]
    # actual slot compliance join ledger with buy fills
    buy_fills = [f for f in fills if f["side"] == "BUY"]
    by_key = {}
    for f in buy_fills:
        by_key.setdefault((f["exec_date"], f["code"], f["filled_volume"]), []).append(f)
    slot_actual = []
    for e in ledger:
        fs = by_key.get((e["date"], e["code"], int(e["qty"])) ) or []
        if fs:
            f = fs[0]
            cost = f["filled_volume"] * f["filled_vwap"] + f["filled_commission"]
            slot_actual.append(cost / e["total_capital"] * 100.0)
    res["slot_actual"] = {
        "n_matched": len(slot_actual),
        "max_pct_of_total": round(max(slot_actual), 2) if slot_actual else None,
        "mean_pct_of_total": round(float(np.mean(slot_actual)), 2) if slot_actual else None,
        "planned_max_pct": round(max(e["pct_of_total"] for e in ledger), 2) if ledger else None,
        "planned_le_20": all(e["pct_of_total"] <= 20.0 + 1e-6 for e in ledger),
    }
    # completed trades FIFO
    evs = sorted(fills, key=lambda x: (x["exec_date"], 0 if x["side"] == "BUY" else 1))
    open_pos = {}
    trades = []
    for f in evs:
        code = f["code"]; qty = int(f["filled_volume"]); px = float(f["filled_vwap"]); fee = float(f["filled_commission"] or 0)
        if f["side"] == "BUY":
            open_pos.setdefault(code, []).append({"qty": qty, "px": px, "fee": fee, "date": f["exec_date"]})
        else:
            sell_qty = qty
            while sell_qty > 0 and open_pos.get(code):
                lot = open_pos[code][0]
                q = min(sell_qty, lot["qty"])
                buy_cost = q * lot["px"] + lot["fee"] * q / lot["qty"]
                sell_net = q * px - fee * q / qty
                pnl = sell_net - buy_cost
                trades.append({"code": code, "entry": lot["date"], "exit": f["exec_date"],
                               "qty": q, "entry_px": round(lot["px"], 3), "exit_px": round(px, 3),
                               "pnl": round(pnl, 2), "ret_pct": round(pnl / buy_cost * 100, 2)})
                lot["qty"] -= q; lot["fee"] -= lot["fee"] * q / (q + 1e-12); sell_qty -= q
                if lot["qty"] <= 0:
                    open_pos[code].pop(0)
    tr = pd.DataFrame(trades)
    if len(tr):
        res["trades"] = {
            "n": len(tr), "win_pct": round((tr.ret_pct > 0).mean() * 100, 1),
            "mean_ret_pct": round(tr.ret_pct.mean(), 2), "median_ret_pct": round(tr.ret_pct.median(), 2),
            "mean_pnl": round(tr.pnl.mean(), 2), "sum_pnl": round(tr.pnl.sum(), 2),
            "max_win_pct": round(tr.ret_pct.max(), 1), "max_loss_pct": round(tr.ret_pct.min(), 1),
            "mean_days": round((pd.to_datetime(tr.exit) - pd.to_datetime(tr.entry)).dt.days.mean(), 1),
            "top5_pnl": round(tr.pnl.nlargest(5).sum(), 2),
            "ex_top5_mean_ret": round(tr.sort_values("ret_pct", ascending=False).iloc[5:].ret_pct.mean(), 2),
            "by_year": {str(y): {"n": int(len(g)), "mean_ret_pct": round(g.ret_pct.mean(), 2),
                                 "win_pct": round((g.ret_pct > 0).mean() * 100, 1)}
                        for y, g in tr.groupby(tr.entry.str[:4])},
        }
    # rejects analysis
    rej_buy = [r for r in rejects if r["side"] == "BUY"]
    rej_sell = [r for r in rejects if r["side"] == "SELL"]
    res["rejects"] = {
        "n_total": len(rejects), "n_buy": len(rej_buy), "n_sell": len(rej_sell),
        "buy_limit_up": sum(1 for r in rej_buy if "涨停" in r["reject"]),
        "by_reason": {},
    }
    from collections import Counter
    res["rejects"]["by_reason"] = dict(Counter(
        "limit_up" if "涨停" in r["reject"] else "limit_down" if "跌停" in r["reject"]
        else "cash" if "资金不足" in r["reject"] else "other" for r in rejects))
    # hypothetical returns of rejected BUY signals (if bought at exec open, exit next exit date)
    exit_by_date = sched.get("exit_by_date", {}); exit_open = sched.get("exit_open_by_date", {})
    hyps = []
    for r in rej_buy:
        od = r["sim_time"][:10]; ed = nxt.get(od)
        if not ed: continue
        sig = next((s for s in sched["buy_by_date"].get(ed, []) if s["code"] == r["code"]), None)
        if not sig: continue
        ep = float(sig["exec_open"])
        # find first exit date >= ed where code in exit_by_date (allow same-day? T+1; exit date >= next day after entry)
        ex = None
        for d in dates:
            if d <= ed: continue
            if sig["code"] in (exit_by_date.get(d) or []):
                ex = d; break
        if ex and sig["code"] in (exit_open.get(ex) or {}):
            xp = float(exit_open[ex][sig["code"]])
            ret = (xp * (1 - 0.0005954) / (ep * (1 + 0.0005954)) - 1) * 100
            hyps.append({"code": r["code"], "entry": ed, "exit": ex, "ret_pct": round(ret, 2)})
    if hyps:
        h = pd.DataFrame(hyps)
        res["rejected_buy_hypothetical"] = {
            "n": len(h), "mean_ret_pct": round(h.ret_pct.mean(), 2),
            "median_ret_pct": round(h.ret_pct.median(), 2),
            "win_pct": round((h.ret_pct > 0).mean() * 100, 1),
            "sum_ret_pct": round(h.ret_pct.sum(), 1),
            "top5": h.nlargest(5, "ret_pct").to_dict("records"),
            "by_year_n": h.entry.str[:4].value_counts().sort_index().to_dict(),
        }
    (RUN / "analysis.json").write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    # print summary
    print(json.dumps({k: v for k, v in res.items() if k in ("gm_equity", "benchmark_ew", "avg_positions",
        "max_positions", "days_flat_pct", "slot_actual", "trades", "rejects", "rejected_buy_hypothetical")},
        ensure_ascii=False, indent=1))

if __name__ == "__main__":
    main()
