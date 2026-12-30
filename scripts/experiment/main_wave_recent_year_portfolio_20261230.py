# -*- coding: utf-8 -*-
"""主升浪 v0.2 近一年组合级回测（2025-12-30 ~ 2026-12-30，只读离线）。

规则与生产一致：
  · 每日信号 = 当前 v0.2 扫描结果（COMP_GATE_ENABLED=False，情绪闸门关闭）
  · 5 槽，每槽 ≤ 总权益 20%；先卖后买；同代码已持有不重复买
  · 买入顺序：pending.buy 顺序 = days_since_trig 小 → code 小
  · T+1 开盘买入（限价=信号日收盘×1.02，按次日开盘成交，与历史 Backtrader 口径一致）
  · 持仓：收盘跌破 MA10 → 次日开盘卖
  · 成本：往返 0.26908%（FEE_SIDE=0.13454%/边）
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE))
from strategies import main_wave as mw  # noqa: E402

OUT = BASE / "t_io" / "validation" / "main_wave_recent_year_review_20261230"
SIG = OUT / "signals_recent_year.csv"
DAILY = BASE / "t_io" / "cache" / "daily_kline"
INIT_CASH = 1_000_000.0
MAX_SLOTS = 5
SLOT_PCT = 0.20
COST = 0.0000954 + 0.0005954 + 2 * 0.001
FEE_SIDE = COST / 2.0
FEE_BUY = 0.0000954
START = "2025-12-30"
END = "2026-12-30"


def load_bars(codes):
    out = {}
    for code in codes:
        fp = DAILY / f"{str(code).zfill(6)}.json"
        if not fp.exists():
            continue
        raw = json.loads(fp.read_text(encoding="utf-8"))
        forming = {str(x)[:10] for x in (raw.get("forming") or []) if x}
        rows = raw.get("rows") or []
        recs = []
        for r in rows:
            dt = str(r.get("date", ""))[:10]
            if not dt or dt > END or dt in forming:
                continue
            c = mw._num(r.get("close"))
            if c is None or c <= 0:
                continue
            o = mw._num(r.get("open"))
            recs.append((dt, o if o is not None else c, c))
        if not recs:
            continue
        dates = [x[0] for x in recs]
        opens = np.array([x[1] for x in recs], float)
        closes = np.array([x[2] for x in recs], float)
        ma10 = pd.Series(closes).rolling(10, min_periods=10).mean().to_numpy(float)
        out[str(code).zfill(6)] = {
            "dates": dates, "idx": {d: i for i, d in enumerate(dates)},
            "open": opens, "close": closes, "ma10": ma10,
        }
    return out


def main():
    sg = pd.read_csv(SIG, dtype={"code": str})
    sg["code"] = sg["code"].str.zfill(6)
    by_date = {}
    for d, g in sg.groupby("signal_date"):
        g = g.sort_values(["days_since_trig", "code"])
        by_date[str(d)] = g.to_dict("records")
    bars = load_bars(sorted(sg.code.unique()))
    # 交易日历：用上证指数
    idx_raw = json.loads((DAILY / "index_sh000001.json").read_text(encoding="utf-8"))
    cal = [str(r["date"])[:10] for r in idx_raw.get("rows", [])
           if START <= str(r["date"])[:10] <= END]
    cal = sorted(set(cal))
    # 基准：上证指数与沪深300
    benchmarks = {}
    for nm, code in [("sh000001", "index_sh000001"), ("sh000300", "index_sh000300")]:
        raw = json.loads((DAILY / f"{code}.json").read_text(encoding="utf-8"))
        cl = {str(r["date"])[:10]: mw._num(r.get("close")) for r in raw.get("rows", [])}
        if cal[0] in cl and cal[-1] in cl and cl[cal[0]] and cl[cal[-1]]:
            benchmarks[nm] = round((cl[cal[-1]] / cl[cal[0]] - 1.0) * 100.0, 2)

    cash = INIT_CASH
    positions = {}
    fills = []
    daily = []
    for di, d in enumerate(cal):
        prev = cal[di - 1] if di > 0 else None
        # 1) 卖出：上一交易日收盘 < MA10 → 今日开盘卖
        if prev:
            for code in list(positions.keys()):
                b = bars.get(code)
                if not b:
                    continue
                j = b["idx"].get(prev)
                if j is None or not np.isfinite(b["ma10"][j]) or not (b["close"][j] < b["ma10"][j]):
                    continue
                k = b["idx"].get(d)
                if k is None:
                    continue  # 停牌卖不出
                px = float(b["open"][k])
                pos = positions.pop(code)
                proceeds = pos["qty"] * px * (1.0 - FEE_SIDE)
                cash += proceeds
                pnl = proceeds - pos["cost"]
                fills.append({"date": d, "code": code, "name": pos["name"], "side": "SELL",
                              "qty": pos["qty"], "price": round(px, 4),
                              "signal_date": pos["signal_date"], "entry_date": pos["entry_date"],
                              "entry_px": pos["entry_px"], "pnl": round(pnl, 2),
                              "ret_pct": round((proceeds / pos["cost"] - 1.0) * 100.0, 2),
                              "hold_days": di - pos["entry_di"]})
        # 2) 今日开盘执行昨日信号
        buy_sigs = by_date.get(prev, []) if prev else []
        if buy_sigs:
            # 开盘权益
            eq_open = cash
            for code, pos in positions.items():
                b = bars.get(code)
                if b and d in b["idx"]:
                    eq_open += pos["qty"] * float(b["open"][b["idx"][d]])
                else:
                    eq_open += pos["qty"] * pos["last_close"]
            for s in buy_sigs:
                if len(positions) >= MAX_SLOTS:
                    break
                code = s["code"]
                if code in positions:
                    continue
                b = bars.get(code)
                if not b or d not in b["idx"]:
                    continue
                k = b["idx"][d]
                px = float(b["open"][k])
                if not (np.isfinite(px) and px > 0):
                    continue
                prev_close = float(s["close"])
                limit_px = prev_close * 1.02
                budget = min(eq_open * SLOT_PCT, cash)
                qty = int(math.floor(budget / (limit_px * (1.0 + FEE_BUY)) / 100.0)) * 100
                if qty <= 0:
                    continue
                cost = qty * px * (1.0 + FEE_SIDE)
                if cost > cash:
                    qty = int(math.floor(cash / (px * (1.0 + FEE_SIDE)) / 100.0)) * 100
                    if qty <= 0:
                        continue
                    cost = qty * px * (1.0 + FEE_SIDE)
                cash -= cost
                positions[code] = {
                    "qty": qty, "cost": cost, "entry_date": d, "entry_px": px, "entry_di": di,
                    "signal_date": prev, "name": s.get("name", ""), "last_close": px,
                }
                fills.append({"date": d, "code": code, "name": s.get("name", ""), "side": "BUY",
                              "qty": qty, "price": round(px, 4), "signal_date": prev,
                              "entry_date": d, "entry_px": round(px, 4), "pnl": None,
                              "ret_pct": None, "hold_days": None})
        # 3) 收盘估值
        mv = 0.0
        for code, pos in positions.items():
            b = bars.get(code)
            px = pos["last_close"]
            if b and d in b["idx"]:
                px = float(b["close"][b["idx"][d]])
                pos["last_close"] = px
            mv += pos["qty"] * px
        eq = cash + mv
        daily.append({"date": d, "equity": round(eq, 2), "cash": round(cash, 2),
                      "n_pos": len(positions), "mv": round(mv, 2)})
    eq = pd.DataFrame(daily)
    eq["peak"] = eq["equity"].cummax()
    eq["dd"] = eq["equity"] / eq["peak"] - 1.0
    rets = eq["equity"].pct_change().dropna()
    years = max((pd.Timestamp(END) - pd.Timestamp(START)).days / 365.25, 1e-9)
    final = float(eq["equity"].iloc[-1])
    closed = [f for f in fills if f["side"] == "SELL"]
    wins = [f for f in closed if f["pnl"] > 0]
    # 未平仓也要计市值
    metrics = {
        "start": START, "end": END, "initial_cash": INIT_CASH,
        "final_equity": round(final, 2),
        "total_return_pct": round((final / INIT_CASH - 1.0) * 100.0, 2),
        "cagr_pct": round(((final / INIT_CASH) ** (1.0 / years) - 1.0) * 100.0, 2) if final > 0 else None,
        "max_drawdown_pct": round(float(eq["dd"].min()) * 100.0, 2),
        "sharpe": round(float(rets.mean() / rets.std(ddof=1) * math.sqrt(252)), 3)
                  if len(rets) > 2 and rets.std(ddof=1) > 0 else None,
        "trades_closed": len(closed),
        "win_rate_pct": round(len(wins) / len(closed) * 100.0, 1) if closed else None,
        "mean_pnl": round(float(np.mean([f["pnl"] for f in closed])), 2) if closed else None,
        "mean_ret_pct": round(float(np.mean([f["ret_pct"] for f in closed])), 2) if closed else None,
        "median_ret_pct": round(float(np.median([f["ret_pct"] for f in closed])), 2) if closed else None,
        "mean_hold_days": round(float(np.mean([f["hold_days"] for f in closed])), 1) if closed else None,
        "open_positions_end": [{"code": c, "name": p["name"], "qty": p["qty"],
                                "entry_date": p["entry_date"], "last_close": p["last_close"]}
                               for c, p in positions.items()],
        "n_days": len(cal),
        "flat_days_pct": round(float((eq["n_pos"] == 0).mean() * 100.0), 1),
        "benchmarks_return_pct": benchmarks,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    eq.to_csv(OUT / "portfolio_daily_equity.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(fills).to_csv(OUT / "portfolio_fills.csv", index=False, encoding="utf-8-sig")
    (OUT / "portfolio_result.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    # 月度收益
    eq["m"] = eq["date"].str[:7]
    m = eq.groupby("m")["equity"].agg(["first", "last"])
    m["ret_pct"] = (m["last"] / m["first"] - 1.0) * 100.0
    print(m.round(2).to_string())


if __name__ == "__main__":
    main()
