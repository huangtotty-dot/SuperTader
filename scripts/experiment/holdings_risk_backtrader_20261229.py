# -*- coding: utf-8 -*-
"""持仓股 5日乖离率 × ATR波动率 组合风险 — Backtrader 阈值测试（2026-12-29）。

问题（owner）：持仓股的「5日乖离率」和「ATR波动率」组合起来，达到多少是减仓风险？
方法：
  · 宇宙 = 当前 8 只手动持仓（588170/600089/600481/600584/002261/002275/002451/002536）；
  · 数据 = t_io/cache/daily_kline/*.json（前复权，截至 2026-12-28，剔除 12-29 盘中根）；
  · 组合风险分（描述性，百分比相加）：
        risk_abs = ATR波动率 + |5日乖离率|
        risk_mul = ATR波动率 × (1 + |5日乖离率| / 10)
    bias5=(close/MA5−1)×100；ATR%=14日Wilder ATR/close×100（与生产 UI 同口径）；
  · Backtrader 组合：每只目标 12.5% 仓位；空仓且 risk < 阈值时建仓；
    持仓且 risk >= 阈值时清仓；risk 回落到 阈值−2 以下再入场（滞回，防抖）；
  · 对照：买入持有（阈值=999，等同 never exit）；
  · 指标：总收益、年化、最大回撤、Calmar、清仓次数、清仓后触发点后续5日最大回撤。
运行：python scripts/experiment/holdings_risk_backtrader_20261229.py
"""
from __future__ import annotations
import json
from pathlib import Path

import numpy as np
import pandas as pd
import backtrader as bt

CODES = ["588170", "600089", "600481", "600584", "002261", "002275", "002451", "002536"]
ASOF = "2026-12-29"
ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "t_io" / "cache" / "daily_kline"


def load_panel() -> pd.DataFrame:
    rows = []
    for c in CODES:
        p = CACHE / f"{c}.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        rr = d.get("rows") if isinstance(d, dict) else d
        for r in rr:
            rows.append((c, r.get("date"), r.get("open"), r.get("high"), r.get("low"),
                         r.get("close"), r.get("volume")))
    df = pd.DataFrame(rows, columns=["code", "date", "open", "high", "low", "close", "volume"])
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df[df["date"] < ASOF].dropna(subset=["open", "high", "low", "close"])
    df = df[df["close"] > 0].sort_values(["code", "date"]).reset_index(drop=True)
    out = []
    for c, s in df.groupby("code", sort=False):
        s = s.copy().reset_index(drop=True)
        s["ma5"] = s["close"].rolling(5, min_periods=5).mean()
        s["bias5"] = (s["close"] / s["ma5"] - 1.0) * 100.0
        pc = s["close"].shift(1)
        tr = pd.concat([s["high"] - s["low"], (s["high"] - pc).abs(), (s["low"] - pc).abs()],
                       axis=1).max(axis=1)
        s["atr_pct"] = tr.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean() / s["close"] * 100.0
        s["risk_abs"] = s["atr_pct"] + s["bias5"].abs()
        s["risk_mul"] = s["atr_pct"] * (1.0 + s["bias5"].abs() / 10.0)
        s["risk_pos"] = s["atr_pct"] + s["bias5"].clip(lower=0)
        s["code"] = c
        out.append(s)
    return pd.concat(out, ignore_index=True)


class RiskFeed(bt.feeds.PandasData):
    lines = ("risk",)
    params = (("risk", "risk"), ("openinterest", -1))


class RiskOverlay(bt.Strategy):
    params = dict(risk_col="risk", th=999.0, release_gap=2.0, target=0.125,
                  commission=0.0003, slippage=0.001)

    def __init__(self):
        self.active = {}       # data._name -> bool (in market)
        self.pending = set()
        self.exits = []        # list of (date, code, risk, price)
        self.entries = []      # list of (date, code, risk, price)
        self.releases = {}     # data._name -> bool (risk has cooled enough to re-enter)

    def notify_order(self, order):
        if order.status in (order.Completed, order.Canceled, order.Margin, order.Rejected):
            self.pending.discard(order.data._name)

    def next(self):
        th = float(self.p.th)
        for d in self.datas:
            name = d._name
            if name in self.pending:
                continue
            r = getattr(d, self.p.risk_col)[0]
            if r != r:  # NaN
                continue
            pos = self.getposition(d).size
            if pos > 0:
                if r >= th:
                    self.pending.add(name)
                    self.exits.append((d.datetime.date(0).isoformat(), name, round(float(r), 2),
                                       round(float(d.close[0]), 3)))
                    self.order_target_percent(d, 0.0)
                    self.releases[name] = False
            else:
                if r < th - self.p.release_gap:
                    self.releases[name] = True
                if self.releases.get(name, True) and r < th:
                    self.pending.add(name)
                    self.entries.append((d.datetime.date(0).isoformat(), name, round(float(r), 2),
                                         round(float(d.close[0]), 3)))
                    self.order_target_percent(d, self.p.target)


class EquityRecorder(bt.Analyzer):
    """逐 bar 记录组合净值（按所有数据的最大日期轴）。"""
    def start(self):
        self.values = []
        self.dates = []
    def next(self):
        ds = [d.datetime.date(0) for d in self.strategy.datas if len(d)]
        self.dates.append(max(ds))
        self.values.append(self.strategy.broker.getvalue())


def run_bt(panel: pd.DataFrame, risk_col: str, th: float, gap: float = 2.0) -> dict:
    cerebro = bt.Cerebro(stdstats=False)
    cerebro.broker.setcash(1_000_000.0)
    cerebro.broker.setcommission(commission=0.0003)
    cerebro.broker.set_slippage_perc(perc=0.001)
    for c, s in panel.groupby("code", sort=False):
        s = s.copy()
        s["risk"] = s[risk_col]
        s["date"] = pd.to_datetime(s["date"])
        df = s.set_index("date")[["open", "high", "low", "close", "volume", "risk"]]
        cerebro.adddata(RiskFeed(dataname=df), name=c)
    cerebro.addstrategy(RiskOverlay, th=th, release_gap=gap)
    cerebro.addanalyzer(EquityRecorder, _name="eq")
    strat = cerebro.run()[0]
    vals = pd.Series(strat.analyzers.eq.values, dtype=float)
    dates = pd.to_datetime(strat.analyzers.eq.dates)
    ret = vals.iloc[-1] / vals.iloc[0] - 1.0
    years = max((dates[-1] - dates[0]).days / 365.25, 1e-9)
    cagr = (1.0 + ret) ** (1.0 / years) - 1.0 if ret > -1 else -1.0
    dd = (vals / vals.cummax() - 1.0).min()
    calmar = (cagr / abs(dd)) if dd < 0 else np.nan
    return {"th": th, "total_ret_pct": round(ret * 100, 2), "cagr_pct": round(cagr * 100, 2),
            "mdd_pct": round(dd * 100, 2), "calmar": round(calmar, 2),
            "exits": len(strat.exits), "entries": len(strat.entries),
            "exit_log": strat.exits, "entry_log": strat.entries}


def main():
    panel = load_panel()
    print("panel:", panel.groupby("code")["date"].agg(["min", "max", "count"]).to_string())
    for risk_col, ths in [("risk_abs", [8, 9, 10, 11, 12, 13, 14, 16, 18, 999]),
                          ("risk_pos", [10, 12, 14, 16, 999]),
                          ("risk_mul", [7, 8, 9, 10, 11, 12, 14, 999])]:
        print("\n===", risk_col)
        print(f"{'th':>5} {'total%':>9} {'cagr%':>8} {'mdd%':>8} {'calmar':>7} {'exits':>6} {'entries':>7}")
        for th in ths:
            r = run_bt(panel, risk_col, th)
            print(f"{th:>5} {r['total_ret_pct']:>9.2f} {r['cagr_pct']:>8.2f} {r['mdd_pct']:>8.2f} "
                  f"{r['calmar']:>7.2f} {r['exits']:>6} {r['entries']:>7}")
            if risk_col == "risk_abs" and th in (10, 12, 14):
                print("   exits:", r["exit_log"][-12:])
    # 最新持仓风险分
    last = panel.sort_values("date").groupby("code").tail(1)[
        ["code", "date", "close", "bias5", "atr_pct", "risk_abs", "risk_pos", "risk_mul"]].copy()
    print("\nlatest risk:")
    print(last.round(2).to_string(index=False))


if __name__ == "__main__":
    main()
