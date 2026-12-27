# -*- coding: utf-8 -*-
"""OSC（超跌跳空确认）Backtrader 回测 —— 2026-04-13~2026-10-09 全市场 30min 数据。

口径（与生产 v1.12 同期对齐）：
  · 10:00 棒（09:30~10:00）low>=prev_close, close>prev_close, close>VWAP；prev_close<MA20；
    前一日涨幅≥9.5%家数 top-5 热板块内；gap 降序 top-4；gap_cap=0.08；
  · 10:00 收盘买入；每票≤10万、每日≤40万、现金 headroom 0.95；lot=100；
  · T+1 早盘 10:00: 早盘最高 >= entry*(1-0.5%) → 10:00 收盘卖；
  · 14:50/收盘: 弱(temp<=40): 3日到期 / -3% 普适止损；中/强: 5日 / 深超跌(dev20<-7%) -5%止损；
  · 费用：买 9.54bp / 卖 59.54bp。
输入：.agent_tmp/osc_bt_20260413_20261009/{schedule.json,osc_feed.parquet}
"""
from __future__ import annotations
import csv, json, math, sys
from pathlib import Path
import pandas as pd
import backtrader as bt

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
INDIR = ROOT / ".agent_tmp" / "osc_bt_20260413_20261009"
OUTDIR = ROOT / "reports" / "osc_backtrader_20260413_20261009"
INIT_CASH = 500000.0
SINGLE_BUDGET = 100000.0
DAILY_BUDGET = 400000.0
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
POP_TARGET = -0.005
HOLD_DAYS = 5
STOP_PCT = 0.05
DEEP_DEV20 = -0.07


class AsiaFeeComm(bt.CommInfoBase):
    params = (("commission", FEE_SELL), ("margin", None), ("mult", 1.0),
              ("commtype", bt.CommInfoBase.COMM_PERC), ("stocklike", True),
              ("percabs", True))
    def _getcommission(self, size, price, pseudoexec):
        rate = FEE_BUY if size > 0 else FEE_SELL
        return abs(float(size)) * float(price) * rate


def _tcombo_params(temp):
    if temp is not None and float(temp) <= 40.0:
        return 3, 0.03, True
    return HOLD_DAYS, STOP_PCT, False


class OscStrategy(bt.Strategy):
    params = dict(picks_by_date=None)
    def __init__(self):
        self.sched = self.p.picks_by_date or {}
        self.code_to_data = {str(d._name): d for d in self.datas}
        self.pos_info = {}      # code -> dict(qty, entry_date, entry_price, dev20, temp, days_held, board, gap)
        self.order_meta = {}
        self.pending_sell = set()
        self.pending_buy = set()
        self.order_log = []
        self.fills = []
        self.daily = []
        self.day_bought = {}

    def _today(self):
        return self.datas[0].datetime.date(0).isoformat()

    def _is_10(self):
        return self.datas[0].datetime.datetime(0).hour == 10

    def next(self):
        dt = self.datas[0].datetime.datetime(0)
        today = dt.date().isoformat()
        if dt.hour == 10:
            # 1) D+1 早盘 pop：早盘最高 >= entry*(1+target) → 10:00 收盘卖
            sold_proceeds = 0.0
            for code in list(self.pos_info.keys()):
                rec = self.pos_info[code]
                if code in self.pending_sell:
                    continue
                if rec["entry_date"] == today or int(rec.get("days_held", 0)) != 0:
                    continue
                data = self.code_to_data.get(code)
                if data is None:
                    continue
                hi = float(data.high[0])  # 10:00 bar high = morning high 09:30~10:00
                px = float(data.close[0])
                if hi >= rec["entry_price"] * (1.0 + POP_TARGET):
                    qty = int(rec["qty"])
                    self.sell(data=data, size=qty)
                    self.pending_sell.add(code)
                    self.order_log.append({"date": today, "time": "10:00", "code": code,
                                           "side": "SELL", "qty": qty, "price": px,
                                           "reason": "pop_sell"})
                    sold_proceeds += qty * px * (1.0 - FEE_SELL)
            # 2) 10:00 收买入 picks
            picks = self.sched.get(today) or []
            cash_avail = self.broker.getcash() + sold_proceeds
            day_used = 0.0
            for p in picks:
                code = str(p.get("code", "")).zfill(6)
                if code in self.pos_info or code in self.pending_buy:
                    continue
                data = self.code_to_data.get(code)
                if data is None:
                    continue
                px = float(data.close[0])
                if not (px > 0):
                    continue
                cap_total = min(DAILY_BUDGET - day_used, cash_avail)
                if cap_total <= 0:
                    break
                cap = min(SINGLE_BUDGET, cap_total, cash_avail * 0.95)
                qty = int(cap // (px * 100.0)) * 100
                if qty < 100:
                    continue
                amount = qty * px
                # 每日名义额度不超过 40 万；现金留 5% headroom
                if day_used + amount > DAILY_BUDGET + 1e-6:
                    qty = int((DAILY_BUDGET - day_used) // (px * 100.0)) * 100
                    if qty < 100:
                        continue
                    amount = qty * px
                order = self.buy(data=data, size=qty)
                self.order_meta[int(order.ref)] = {
                    "kind": "BUY", "code": code, "entry_date": today, "entry_price": px,
                    "dev20": p.get("dev20"), "temp": p.get("temp"), "board": p.get("board"),
                    "gap": p.get("gap"), "qty": qty, "days_held": 0}
                self.pending_buy.add(code)
                self.order_log.append({"date": today, "time": "10:00", "code": code,
                                       "side": "BUY", "qty": qty, "price": px,
                                       "reason": "osc_entry", "gap": p.get("gap")})
                cash_avail -= amount
                day_used += amount
        elif dt.hour == 15:
            # 3) 14:50 收盘检查：推进 days_held（entry 当日不推进），到期/止损
            for code in list(self.pos_info.keys()):
                rec = self.pos_info[code]
                if code in self.pending_sell:
                    continue
                if rec["entry_date"] == today:
                    continue  # t1 same day
                rec["days_held"] = int(rec.get("days_held", 0)) + 1
                data = self.code_to_data.get(code)
                if data is None:
                    continue
                px = float(data.close[0])
                hd, sp, uni = _tcombo_params(rec.get("temp"))
                deep = rec.get("dev20") is not None and float(rec["dev20"]) < DEEP_DEV20
                deep_eff = bool(uni or deep)
                reason = None
                if int(rec["days_held"]) >= hd:
                    reason = "horizon_expired"
                elif deep_eff and px < rec["entry_price"] * (1.0 - sp):
                    reason = "sl5_deep"
                if reason:
                    qty = int(rec["qty"])
                    self.sell(data=data, size=qty)
                    self.pending_sell.add(code)
                    self.order_log.append({"date": today, "time": "15:00", "code": code,
                                           "side": "SELL", "qty": qty, "price": px,
                                           "reason": reason})
            self.daily.append({"date": today, "equity": round(self.broker.getvalue(), 4),
                               "cash": round(self.broker.getcash(), 4),
                               "n_pos": len(self.pos_info)})

    def notify_order(self, order):
        code = str(order.data._name)
        if order.status == order.Completed:
            dt = bt.num2date(order.executed.dt).date().isoformat()
            size = int(abs(order.executed.size))
            px = float(order.executed.price)
            comm = float(order.executed.comm)
            meta = self.order_meta.pop(int(order.ref), {}) or {}
            if order.isbuy():
                self.pending_buy.discard(code)
                if code in self.pos_info:
                    self.pos_info[code]["qty"] += size
                else:
                    self.pos_info[code] = dict(meta)
                    self.pos_info[code]["qty"] = size
                self.fills.append({"date": dt, "code": code, "side": "BUY", "qty": size,
                                   "price": round(px, 4), "commission": round(comm, 2)})
            else:
                self.pending_sell.discard(code)
                rec = self.pos_info.get(code)
                if rec:
                    rec["qty"] -= size
                    if rec["qty"] <= 0:
                        self.pos_info.pop(code, None)
                self.fills.append({"date": dt, "code": code, "side": "SELL", "qty": size,
                                   "price": round(px, 4), "commission": round(comm, 2)})
        elif order.status in (order.Canceled, order.Margin, order.Rejected, order.Expired):
            self.order_meta.pop(int(order.ref), None)
            self.pending_buy.discard(code)
            self.pending_sell.discard(code)


def build_feeds(union_codes, feed_df, dates):
    idx = []
    for d in dates:
        idx.append(pd.Timestamp(f"{d} 10:00:00"))
        idx.append(pd.Timestamp(f"{d} 15:00:00"))
    idx = pd.DatetimeIndex(idx)
    frames = {}
    feed_df = feed_df[feed_df["symbol"].isin(union_codes)]
    by_code = {c: g.set_index("date") for c, g in feed_df.groupby("symbol")}
    for code in union_codes:
        g = by_code.get(code)
        if g is None or g.empty:
            continue
        rows = []
        last_close = float(g["day_close"].dropna().iloc[0]) if g["day_close"].notna().any() else 1.0
        for d in dates:
            if d in g.index:
                r = g.loc[d]
                if isinstance(r, pd.DataFrame):
                    r = r.iloc[-1]
                c10 = float(r["close"]); mh = float(r["morning_high"]); lo10 = float(r["low"])
                dc = r["day_close"]
                dc = float(dc) if pd.notna(dc) and float(dc) > 0 else c10
                vol = float(r.get("volume") or 0.0)
                rows.append((c10, max(mh, c10), min(lo10, c10), c10, vol))
                rows.append((dc, dc, dc, dc, 0.0))
                last_close = dc
            else:
                rows.append((last_close, last_close, last_close, last_close, 0.0))
                rows.append((last_close, last_close, last_close, last_close, 0.0))
        df = pd.DataFrame(rows, index=idx, columns=["open", "high", "low", "close", "volume"])
        df["openinterest"] = 0.0
        frames[code] = df
    return frames


def main():
    OUTDIR.mkdir(parents=True, exist_ok=True)
    sched = json.loads((INDIR / "schedule.json").read_text(encoding="utf-8"))
    dates = list(sched["dates"])
    picks = sched["picks_by_date"]
    union = sorted({p["code"] for ps in picks.values() for p in ps})
    feed_df = pd.read_parquet(INDIR / "osc_feed.parquet")
    feed_df["symbol"] = feed_df["symbol"].astype(str).str.zfill(6)
    frames = build_feeds(union, feed_df, dates)
    print("feeds", len(frames), "dates", len(dates), flush=True)
    cerebro = bt.Cerebro()
    cerebro.broker.setcash(INIT_CASH)
    cerebro.broker.set_coc(True)
    cerebro.broker.addcommissioninfo(AsiaFeeComm())
    for code in sorted(frames):
        cerebro.adddata(bt.feeds.PandasData(dataname=frames[code]), name=code)
    cerebro.addstrategy(OscStrategy, picks_by_date=picks)
    res = cerebro.run()
    strat = res[0]
    # write outputs (note minor fill ordering; final equity from broker)
    with open(OUTDIR / "fills.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "code", "side", "qty", "price", "commission"])
        w.writeheader(); w.writerows(strat.fills)
    with open(OUTDIR / "orders.csv", "w", encoding="utf-8-sig", newline="") as f:
        keys = ["date", "time", "code", "side", "qty", "price", "reason", "gap"]
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader(); w.writerows(strat.order_log)
    with open(OUTDIR / "daily_equity.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "equity", "cash", "n_pos"])
        w.writeheader(); w.writerows(strat.daily)
    # summary metrics from daily equity + fills
    eq = [float(r["equity"]) for r in strat.daily]
    peak = eq[0] if eq else INIT_CASH; mdd = 0.0
    for v in eq:
        peak = max(peak, v); mdd = min(mdd, (v / peak - 1) * 100)
    final_eq = float(cerebro.broker.getvalue())
    rets = []
    prev = INIT_CASH
    for v in eq:
        rets.append(v / prev - 1.0); prev = v
    import math
    mean = sum(rets) / len(rets) if rets else 0.0
    sd = (sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)) ** 0.5 if len(rets) > 1 else 0.0
    sharpe = mean / sd * math.sqrt(252) if sd > 0 else 0.0
    sum_pnl = sum(float(x.get("qty")) * 0 for x in [])
    result = {
        "start_date": dates[0], "end_date": dates[-1], "initial_cash": INIT_CASH,
        "final_equity": final_eq, "total_return_pct": (final_eq / INIT_CASH - 1) * 100,
        "max_drawdown_pct": mdd, "sharpe": sharpe, "trading_days": len(dates),
        "fills": len(strat.fills), "buys": sum(1 for x in strat.fills if x["side"] == "BUY"),
        "sells": sum(1 for x in strat.fills if x["side"] == "SELL"),
        "picks_total": sum(len(v) for v in picks.values()),
        "feed_codes": len(frames),
    }
    (OUTDIR / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1), flush=True)
    print("out", OUTDIR, flush=True)


if __name__ == "__main__":
    main()
