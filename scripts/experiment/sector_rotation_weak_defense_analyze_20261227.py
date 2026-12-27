# -*- coding: utf-8 -*-
"""对比 Backtrader 弱勢区防御组合 vs 基线，并拆解防御子策略交易（2026-12-27）。"""
from __future__ import annotations
import argparse, json
from collections import defaultdict, deque
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]


def load_run(d: Path):
    res = json.loads((d / "result.json").read_text(encoding="utf-8"))
    fills = pd.read_csv(d / "fills.csv", dtype={"code": str})
    daily = pd.read_csv(d / "daily_equity.csv", dtype={"date": str})
    return res["metrics"], fills, daily


def yearly(daily: pd.DataFrame, init=500000.0):
    out = []
    prev = init
    for y, g in daily.groupby(daily["date"].str[:4]):
        end = float(g["equity"].iloc[-1])
        out.append((y, round((end / prev - 1) * 100, 2)))
        prev = end
    return out


def fifo_trades(fills: pd.DataFrame):
    lots = defaultdict(deque)
    out = []
    for r in fills.itertuples(index=False):
        code = str(r.code); qty = int(r.qty); px = float(r.price); fee = float(r.commission)
        if r.side == "BUY":
            lots[code].append({"qty": qty, "px": px, "fee": fee, "date": str(r.date)})
        else:
            rem = qty
            while rem > 0 and lots[code]:
                lot = lots[code][0]; take = min(rem, lot["qty"])
                cost = lot["px"] * take + lot["fee"] * take / lot["qty"]
                proc = px * take - fee * take / qty
                out.append({"code": code, "buy_date": lot["date"], "sell_date": str(r.date),
                            "qty": take, "ret_pct": round((proc / cost - 1) * 100, 2),
                            "pnl": round(proc - cost, 2)})
                rem -= take; lot["qty"] -= take
                if lot["qty"] <= 0: lots[code].popleft()
                else: lot["fee"] = lot["fee"] * lot["qty"] / (lot["qty"] + take)
    return out, {c: sum(x["qty"] for x in q) for c, q in lots.items() if q}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=r".agent_tmp/bt_weak_baseline")
    ap.add_argument("--combo", dest="combo", default=r".agent_tmp/bt_weak_def8")
    ap.add_argument("--sched", default=r".agent_tmp/schedule_weak_def8.json")
    a = ap.parse_args()
    base_d = ROOT / a.base; def_d = ROOT / a.combo
    bm, bf, bd = load_run(base_d)
    dm, df, dd = load_run(def_d)
    print("=== 总览 ===")
    for label, m, daily in [("基线 v1.9(弱势暂停)", bm, bd), ("组合 弱势防御", dm, dd)]:
        print(label, {k: m.get(k) for k in ("final_equity", "total_return_pct", "max_drawdown_pct",
              "sharpe", "flat_days", "flat_pct", "avg_positions", "closed_trades", "win_rate_pct",
              "fills", "rejects")})
        print("  yearly:", yearly(daily))
    sched = json.loads(Path(a.sched).read_text(encoding="utf-8"))
    # 防御买单集合
    def_buys = set()
    for ed, arr in (sched.get("buy_by_date") or {}).items():
        for s in arr:
            if s.get("strategy") == "defense_weak" and s.get("exec_date"):
                def_buys.add((str(ed), str(s["code"])))
    # 由下单日匹配防御买入（fills.date 为成交日 = exec_date）
    def_fill_keys = {(str(r.date), str(r.code)) for r in df.itertuples(index=False) if r.side == "BUY"}
    def_buy_fills = df[df.apply(lambda r: r["side"] == "BUY" and (str(r["date"]), str(r["code"])) in def_buys, axis=1)]
    print("\n=== 组合防御信号/成交 ===")
    print("schedule defense buy signals(exe-date pairs):", len(def_buys),
          "unique day/code; fills BUY defensive:", len(def_buy_fills),
          "defensive buy days:", def_buy_fills["date"].nunique())
    trades, open_lots = fifo_trades(df)
    # 标记含防御买入的往返（买入日与 defensive exec 匹配）
    def_trades = [t for t in trades if (t["buy_date"], t["code"]) in def_buys]
    if def_trades:
        pnls = np.array([t["pnl"] for t in def_trades]); rets = np.array([t["ret_pct"] for t in def_trades])
        print("defensive closed trades:", len(def_trades), "win%", round((pnls > 0).mean() * 100, 1),
              "mean ret%", round(rets.mean(), 2), "median%", round(float(np.median(rets)), 2),
              "sum pnl", round(float(pnls.sum()), 2))
        print("top win:", sorted(def_trades, key=lambda t: t["pnl"])[-5:])
        print("top loss:", sorted(def_trades, key=lambda t: t["pnl"])[:5])
    print("open lots:", open_lots)
    # 防御买入未平仓/是否参与了弱势日
    print("\n=== 组合与基线日收益差异 ===")
    b_ret = bd.set_index("date")["equity"].pct_change()
    d_ret = dd.set_index("date")["equity"].pct_change()
    diff = (d_ret - b_ret).dropna()
    print("diff days:", len(diff), "sum diff%:", round(diff.sum() * 100, 2),
          "best:", diff.idxmax(), round(diff.max() * 100, 2), "worst:", diff.idxmin(), round(diff.min() * 100, 2))


if __name__ == "__main__":
    main()
