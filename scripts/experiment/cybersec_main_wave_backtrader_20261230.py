# -*- coding: utf-8 -*-
"""网络安全板块 × 主升浪策略（当前生产口径）历史信号复盘 + Backtrader 组合复验。

- 股票池：按用户截图「网络安全」板块可识别的 194 只（196 行截图跨页缺第162-163行）；
- 策略口径：strategies/main_wave.py 当前生产规则（COMP_GATE_ENABLED=False，
  触发入池 90 日、MA粘合<=6%、回撤 -8%~-25%、站上MA5/10/60+MA5抬升+v5/20<=1.0、
  持续放量 act_ratio>=3、触发以来最低 v5/20<=0.6）；
- 信号日 T 为收盘确认日，T+1 开盘买；
- Backtrader 组合：仅交易这些网络安全信号，5 槽×20%，初始资金 500,000，
  收盘破 MA10 → 次日开盘卖，往返成本 0.26908%（与生产同口径）。
用法：python scripts/experiment/cybersec_main_wave_backtrader_20261230.py
"""
from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import backtrader as bt

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from strategies import main_wave as mw  # noqa: E402

OUT_VAL = ROOT / "t_io" / "validation" / "cybersec_main_wave_backtrader_20261230"
OUT_REP = ROOT / "reports" / "cybersec_main_wave_backtrader_20261230"
DAILY = ROOT / "t_io" / "cache" / "daily_kline"
WATCHLIST = ROOT / "stock_hunter" / "watchlist_concept.json"
COMPOSITE_TEMP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
INIT_CASH = 500_000.0
MAX_SLOTS = 5
SLOT_PCT = 0.20
COST_ROUND_TRIP = 0.0000954 + 0.0005954 + 2 * 0.001   # 0.26908%
FEE_BUY = 0.0000954
FEE_SIDE = COST_ROUND_TRIP / 2.0
BT_START = "2024-04-24"
BT_END = "2026-12-30"

# 用户截图「网络安全」板块 194 只（截图缺第162-163行）
CYBERSEC_CODES = set("""000839 002972 002439 002912 003029 600850 002474 600654 301165 688292
688489 300370 300678 688030 002396 688201 688561 002368 002232 000938
688225 002235 600734 000682 688618 300770 301508 300579 688168 688702
688060 920976 301191 002212 600588 000948 300061 300768 300017 600959
300012 688777 600536 603019 603927 300188 300419 300002 002777 000156
002236 300170 600100 601228 603496 300523 300454 600718 688695 601360
001339 300588 002819 002279 002017 300730 603000 300996 000063 300893
603888 002152 600498 301638 600776 603118 301208 002268 600602 001287
600487 002649 002065 301179 688387 002967 300205 002238 300603 300525
300560 300738 688327 688152 300416 300168 002339 300597 000034 688562
603025 300634 002544 000547 301178 002491 300659 300541 600651 301117
300250 300449 002835 300311 000409 301172 300369 688651 000066 688175
300333 300846 300339 301380 301449 300353 300352 002316 300077 300520
300231 301218 002076 301428 688619 300052 002195 002990 603636 301248
688316 688609 002253 300479 300712 301536 300605 603232 300047 300045
300542 300287 688023 300079 600105 002298 920924 600289 603716 300195
300248 688262 600198 688004 300229 601929 300921 000555 300895 300290
600271 300663 920207 300386 300366 688171 603803 300324 300466 300546
600410 300173 000158 300608 600797 688132 002197 002104 920171 003004
002642 002122 688244 300212""".split())


def _load_names():
    try:
        wl = json.loads(WATCHLIST.read_text(encoding="utf-8"))
    except Exception:
        wl = {}
    return {str(k).zfill(6): str((v or {}).get("name") or "")
            for k, v in wl.items() if isinstance(v, dict)}


def load_stocks():
    """读缓存 → {code: (dates, o,h,l,c,v_shares, amounts)}；保持与 main_wave 同口径。"""
    stocks = {}
    for code in sorted(CYBERSEC_CODES):
        fp = DAILY / f"{code}.json"
        if not fp.exists():
            continue
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        rows = raw.get("rows") or []
        forming = {str(x)[:10] for x in (raw.get("forming") or []) if x}
        dates, o, h, l, c, v, a = [], [], [], [], [], [], []
        for r in rows:
            dt = str(r.get("date") or "")[:10]
            if not dt or dt in forming:
                continue
            cl = mw._num(r.get("close"))
            if cl is None or cl <= 0:
                continue
            op = mw._num(r.get("open")) or cl
            hi = mw._num(r.get("high")) or cl
            lo = mw._num(r.get("low")) or cl
            vol = mw._num(r.get("volume")) or 0.0
            amt = mw._amount_of_row(r, code, cl) or 0.0
            dates.append(dt); o.append(op); h.append(hi); l.append(lo); c.append(cl)
            v.append(float(vol) * 100.0)  # 缓存手→股，与 build_followup 一致
            a.append(float(amt))
        if len(dates) >= mw.MIN_HISTORY:
            stocks[code] = (dates, np.array(o, float), np.array(h, float),
                            np.array(l, float), np.array(c, float),
                            np.array(v, float), np.array(a, float))
    return stocks


def compute_signals(stocks):
    """按当前生产口径逐日复算买点信号；返回 (details list, by_date dict)."""
    rows = []
    for code, (dates, o, h, l, c, v, a) in stocks.items():
        kept, arr = mw._triggers_for_stock(c, v, a, dates)
        if not kept:
            continue
        n = len(c)
        ma5, ma10, ma20, ma60 = arr["ma5"], arr["ma10"], arr["ma20"], arr["ma60"]
        vma5, vma20 = arr["vma5"], arr["vma20"]
        for T in range(n):
            active = [t0 for t0 in kept if 0 <= T - t0 <= mw.POOL_LEN]
            if not active:
                continue
            T0 = active[-1]
            if not (np.isfinite(ma5[T]) and np.isfinite(ma10[T])
                    and np.isfinite(ma20[T]) and np.isfinite(ma60[T])):
                continue
            cl = float(c[T])
            peak = float(np.max(c[T0:T0 + 3])) if T0 + 3 <= n else float(np.max(c[T0:min(T0 + 3, n)]))
            dd = (cl / peak - 1.0) * 100.0 if peak > 0 else None
            sp = []
            for ii in range(max(0, T0 - 5), T0):
                s = mw._spread_at(c, ma5, ma10, ma20, ma60, ii)
                if s is not None:
                    sp.append(s)
            pre_spread = min(sp) if sp else None
            v520 = float(vma5[T] / vma20[T]) if np.isfinite(vma5[T]) and vma20[T] > 0 else None
            ma5_prev = float(ma5[T - 1]) if T >= 1 and np.isfinite(ma5[T - 1]) else None
            ma5_rising = bool(ma5_prev is not None and ma5[T] >= ma5_prev)
            root = bool(cl > ma5[T] and cl > ma10[T] and cl > ma60[T]
                        and ma5_rising and v520 is not None and v520 <= 1.0)
            qual = bool(pre_spread is not None and pre_spread <= mw.PRE_SPREAD_MAX_PCT
                        and dd is not None and mw.DD_MIN_PCT <= dd <= mw.DD_MAX_PCT)
            act_ratio = None
            try:
                if T0 >= 20:
                    base_amt = float(np.mean(a[T0 - 20:T0]))
                    act_end = min(T, T0 + 9)
                    act_amt = float(np.mean(a[T0:act_end + 1]))
                    if base_amt > 0 and np.isfinite(act_amt):
                        act_ratio = act_amt / base_amt
            except Exception:
                pass
            vol_min = None
            try:
                with np.errstate(invalid="ignore", divide="ignore"):
                    seg = np.zeros(T - T0 + 1, float)
                    ok = ((vma20[T0:T + 1] > 0) & np.isfinite(vma5[T0:T + 1])
                          & np.isfinite(vma20[T0:T + 1]))
                    seg[ok] = vma5[T0:T + 1][ok] / vma20[T0:T + 1][ok]
                    if ok.any():
                        vol_min = float(np.min(seg[ok]))
            except Exception:
                pass
            vol_ok = bool(act_ratio is not None and act_ratio >= mw.VOL_ACT_MIN_RATIO
                          and vol_min is not None and vol_min <= mw.VOL_MIN_V520_MAX)
            buy = bool(root and qual and vol_ok)
            if not buy:
                continue
            rows.append({
                "signal_date": dates[T], "code": code,
                "trigger_date": dates[T0], "days_since_trig": int(T - T0),
                "close": round(cl, 3), "dd_from_peak_pct": round(dd, 2) if dd is not None else None,
                "pre_spread_min5_pct": round(pre_spread, 2) if pre_spread is not None else None,
                "buy_v520": round(v520, 3) if v520 is not None else None,
                "act_ratio": round(act_ratio, 3) if act_ratio is not None else None,
                "vol_min_v520": round(vol_min, 3) if vol_min is not None else None,
            })
    rows.sort(key=lambda x: (x["signal_date"], x["days_since_trig"], x["code"]))
    by_date = {}
    for r in rows:
        by_date.setdefault(r["signal_date"], []).append(r)
    return rows, by_date


class CybersecMainWaveBT(bt.Strategy):
    params = dict(signals_by_date=None, max_slots=MAX_SLOTS, slot_pct=SLOT_PCT,
                  start_date=BT_START, end_date=BT_END)

    def __init__(self):
        self.cal = self.datas[0]
        self.code_to_data = {str(d._name): d for d in self.datas if str(d._name) != "__cal__"}
        self.held = set()
        self.pending_buy = set()
        self.pending_sell = set()
        self.buy_meta = {}
        self.order_meta = {}
        self.daily = []
        self.fills = []
        self.closed = []

    def next(self):
        d = self.cal.datetime.date(0).isoformat()
        self.daily.append({"date": d, "equity": round(float(self.broker.getvalue()), 2),
                           "cash": round(float(self.broker.getcash()), 2),
                           "n_pos": len(self.held)})
        if d < self.p.start_date or d > self.p.end_date:
            return
        # 1) 收盘破 MA10 → 次日开盘卖
        for code in list(self.held):
            if code in self.pending_sell:
                continue
            data = self.code_to_data.get(code)
            if data is None or len(data) < 10:
                continue
            pos = self.getposition(data).size
            if pos <= 0:
                continue
            ma10 = float(sum(data.close.get(size=10))) / 10.0
            if float(data.close[0]) < ma10:
                self.sell(data=data, size=pos)
                self.pending_sell.add(code)
        # 2) 信号日 T 收盘 → T+1 开盘买
        sigs = (self.p.signals_by_date or {}).get(d) or []
        if not sigs:
            return
        held_after_sell = [c for c in self.held if c not in self.pending_sell]
        free = int(self.p.max_slots) - len(held_after_sell) - len(self.pending_buy)
        if free <= 0:
            return
        equity = float(self.broker.getvalue())
        cash = float(self.broker.getcash())
        for sig in sigs:
            if free <= 0:
                break
            code = str(sig.get("code") or "")
            if not code or code in self.held or code in self.pending_buy or code in self.pending_sell:
                continue
            data = self.code_to_data.get(code)
            if data is None or len(data) < 1:
                continue
            px = float(data.close[0])
            if not (math.isfinite(px) and px > 0):
                continue
            budget = min(equity * float(self.p.slot_pct), cash)
            limit_px = px * 1.02
            qty = int(math.floor(budget / (limit_px * (1.0 + FEE_BUY)) / 100.0)) * 100
            if qty <= 0:
                continue
            ordr = self.buy(data=data, size=qty)
            self.order_meta[int(ordr.ref)] = {"code": code, "signal_date": d, "qty": qty,
                                              "signal_close": px}
            self.pending_buy.add(code)
            free -= 1

    def notify_order(self, order):
        code = str(order.data._name)
        if order.status == order.Completed:
            dt = bt.num2date(order.executed.dt).date().isoformat()
            size = int(abs(order.executed.size))
            price = float(order.executed.price)
            comm = float(order.executed.comm)
            meta = self.order_meta.pop(int(order.ref), {})
            if order.isbuy():
                self.held.add(code)
                self.pending_buy.discard(code)
                self.buy_meta[code] = {"entry_date": dt, "entry_px": price, "qty": size,
                                       "signal_date": meta.get("signal_date") or dt}
                self.fills.append({"date": dt, "code": code, "side": "BUY", "qty": size,
                                   "price": round(price, 4), "commission": round(comm, 2),
                                   "signal_date": meta.get("signal_date") or dt})
            else:
                self.pending_sell.discard(code)
                if self.getposition(order.data).size <= 0:
                    self.held.discard(code)
                self.fills.append({"date": dt, "code": code, "side": "SELL", "qty": size,
                                   "price": round(price, 4), "commission": round(comm, 2),
                                   "signal_date": ""})
        elif order.status in (order.Canceled, order.Margin, order.Rejected, order.Expired):
            if order.isbuy():
                self.pending_buy.discard(code)
            else:
                self.pending_sell.discard(code)
            self.order_meta.pop(int(order.ref), {})

    def notify_trade(self, trade):
        if trade.isclosed:
            self.closed.append({"code": str(trade.data._name),
                                "pnl": round(float(trade.pnl), 2),
                                "pnlcomm": round(float(trade.pnlcomm), 2),
                                "bars": int(trade.barlen)})


def _metrics(daily, closed, initial_cash, start, end):
    if not daily:
        return {}
    eq = np.array([d["equity"] for d in daily], dtype=float)
    peak = np.maximum.accumulate(eq)
    dd = eq / peak - 1.0
    rets = np.diff(eq) / np.where(eq[:-1] > 0, eq[:-1], np.nan)
    rets = rets[np.isfinite(rets)]
    years = max((pd.Timestamp(end) - pd.Timestamp(start)).days / 365.25, 1e-6)
    final = float(eq[-1])
    win = [t for t in closed if t["pnlcomm"] > 0]
    return {
        "start": daily[0]["date"], "end": daily[-1]["date"], "initial_cash": initial_cash,
        "final_equity": round(final, 2),
        "total_return_pct": round((final / initial_cash - 1.0) * 100.0, 2),
        "cagr_pct": round(((final / initial_cash) ** (1.0 / years) - 1.0) * 100.0, 2) if final > 0 else None,
        "max_drawdown_pct": round(float(dd.min()) * 100.0, 2),
        "sharpe": round(float(np.mean(rets) / np.std(rets, ddof=1) * math.sqrt(252)), 3)
                  if len(rets) > 2 and np.std(rets, ddof=1) > 0 else None,
        "closed_trades": len(closed),
        "win_rate_pct": round(len(win) / len(closed) * 100.0, 1) if closed else None,
        "mean_pnlcomm": round(float(np.mean([t["pnlcomm"] for t in closed])), 2) if closed else None,
        "flat_days_pct": round(sum(1 for d in daily if d["n_pos"] == 0) / len(daily) * 100.0, 1),
    }


def run_bt(stocks, by_date, names):
    OUT_VAL.mkdir(parents=True, exist_ok=True)
    OUT_REP.mkdir(parents=True, exist_ok=True)
    codes = sorted({s["code"] for v in by_date.values() for s in v})
    bars = {}
    for code in codes:
        dates, o, h, l, c, v, a = stocks[code]
        dfb = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": v},
                           index=pd.to_datetime(dates))
        bars[code] = dfb
    # 日历 feed（用上证指数缓存；兜底用并集交易日）
    idx_fp = DAILY / "index_sh000001.json"
    if idx_fp.exists():
        irows = json.loads(idx_fp.read_text(encoding="utf-8")).get("rows") or []
        cal = [str(r.get("date"))[:10] for r in irows
               if "2023-09-01" <= str(r.get("date"))[:10] <= BT_END]
    else:
        cal = sorted({d for dates, *_ in stocks.values() for d in dates
                      if "2023-09-01" <= d <= BT_END})
    cal = sorted(set(cal))
    cal_df = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                           "volume": 1.0}, index=pd.to_datetime(cal))
    cerebro = bt.Cerebro(stdstats=False)
    cerebro.broker.setcash(INIT_CASH)
    cerebro.broker.setcommission(commission=FEE_SIDE)
    cerebro.adddata(bt.feeds.PandasData(dataname=cal_df, name="__cal__"))
    for code in codes:
        cerebro.adddata(bt.feeds.PandasData(dataname=bars[code], name=code))
    cerebro.addstrategy(CybersecMainWaveBT, signals_by_date=by_date,
                        max_slots=MAX_SLOTS, slot_pct=SLOT_PCT,
                        start_date=BT_START, end_date=BT_END)
    res = cerebro.run()
    strat = res[0]
    trade_daily = [x for x in strat.daily if x["date"] >= BT_START]
    metrics = _metrics(trade_daily, strat.closed, INIT_CASH, BT_START, BT_END)
    metrics.update({"signals_total": sum(len(v) for v in by_date.values()),
                    "signal_days": len(by_date), "feeds": len(bars)})
    return strat, metrics


def main():
    t0 = time.time()
    OUT_VAL.mkdir(parents=True, exist_ok=True)
    OUT_REP.mkdir(parents=True, exist_ok=True)
    names = _load_names()
    stocks = load_stocks()
    rows, by_date = compute_signals(stocks)
    print(f"[signals] codes={len(stocks)} signal_days={len(by_date)} signals={len(rows)} "
          f"range={min(by_date) if by_date else None}~{max(by_date) if by_date else None}", flush=True)
    details = []
    for r in rows:
        x = dict(r); x["name"] = names.get(r["code"], "")
        details.append(x)
    pd.DataFrame(details).to_csv(OUT_VAL / "signals.csv", index=False, encoding="utf-8-sig")
    day_rows = []
    for d in sorted(by_date):
        arr = by_date[d]
        day_rows.append({"date": d, "n": len(arr),
                         "stocks": "; ".join(
                             f"{s['code']} {names.get(s['code'], '')}(触发{s['trigger_date']}/池内{s['days_since_trig']}天)"
                             for s in arr)})
    pd.DataFrame(day_rows).to_csv(OUT_VAL / "signal_days.csv", index=False, encoding="utf-8-sig")
    strat, metrics = run_bt(stocks, by_date, names)
    pd.DataFrame(strat.fills).to_csv(OUT_VAL / "bt_fills.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(strat.closed).to_csv(OUT_VAL / "bt_closed_trades.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(strat.daily).to_csv(OUT_VAL / "bt_daily_equity.csv", index=False, encoding="utf-8-sig")
    (OUT_VAL / "bt_summary.json").write_text(
        json.dumps({"metrics": metrics, "closed_trades": strat.closed},
                   ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[bt] {metrics}", flush=True)
    print(f"[done] {time.time()-t0:.1f}s -> {OUT_VAL}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
