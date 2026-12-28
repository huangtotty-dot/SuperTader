# -*- coding: utf-8 -*-
"""主升浪策略 V0.6：S1（ret5 广度择时）2026 年可交易代理 Backtrader 复验。

口径：
  · 信号 S1：沿用 V0.5 预注册定义（每日合格股票 ret5_confirm 触发广度 >= 过去 250 日
    80 分位阈值，不含当日，至少 120 个观测；个股触发 20 日冷却；资格=有效历史>=120 日
    且 20 日均成交额>=2000 万）。
  · 数据区间：2026-01-05 ~ 2026-12-25（2026-12-28 腾讯日线为盘中未完工 bar，按仓库
    纪律剔除，等收盘后再补）。信号历史由 2018-06-01 起算；尾段 2026-12-23~25 由
    t_io/cache/daily_kline 补入 ext_panel。
  · 可交易代理：中证 2000 ETF 159531（深市，日线腾讯源；小盘宽基，与 V0.5 等权
    全合格篮子最接近的场内品种之一；见 proxy_comparison 对 512100/563300/159628 的
    代理敏感性）。买 100 股整数倍；初始资金 1,000,000 元。
  · 执行：信号日 T 收盘后确认；T+1 开盘（Backtrader cheat_on_open）全仓买入；
    持有 20 个交易日，T+20 收盘卖出（Backtrader Order.Close，于 T+19 收盘挂单）。
    持有期内新信号忽略；平仓日收盘若为信号日可于次日开盘再入场。
  · 成本：单边 0.13454%（对称拆分 V0.5 的往返 0.26908%）；无额外滑点。
  · 2026-01-05 初始空仓起步（不继承 2025-12-09 信号持仓）。

输出（reports/main_wave_timing_v06_20261228/）：
  equity_curve.csv/png、holdings_daily.csv、trades.csv、fills.csv、monthly_returns.csv/png、
  signal_panel_2026.csv、proxy_comparison_2026.csv、metrics.json；
  数据缓存（t_io/validation/main_wave_timing_v06_20261228/）：ext_panel_ext_20261225.npz、
  etf_159531_daily.csv 等。离线只读研究，不碰生产状态/订单/账本。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import backtrader as bt

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SRC = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
V05_DIR = ROOT / "t_io" / "validation" / "main_wave_timing_v05_20261228"
KLINE_DIR = ROOT / "t_io" / "cache" / "daily_kline"
OUT = ROOT / "t_io" / "validation" / "main_wave_timing_v06_20261228"
REPORT = ROOT / "reports" / "main_wave_timing_v06_20261228"

START = "2026-01-05"
END_COMPLETE = "2026-12-25"   # 2026-12-28 日线为盘中 forming bar，不纳入回测
NEW_DATES = ["2026-12-23", "2026-12-24", "2026-12-25"]
MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
COOLDOWN = 20
REBOUND_MIN = 0.05
BREADTH_WINDOW = 250
BREADTH_MIN_PERIODS = 120
BREADTH_Q = 0.80
EXIT_GAP = 20
INIT_CASH = 1_000_000.0
ROUND_TRIP_COST = 0.0000954 + 0.0005954 + 2 * 0.001   # 0.26908% (V0.5)
FEE_SIDE = ROUND_TRIP_COST / 2.0                       # 0.13454% per side
PRIMARY_ETF = "159531"
PRIMARY_SYM = "sz159531"
COMPARE_ETFS = {"159531": "sz159531", "512100": "sh512100", "563300": "sh563300", "159628": "sz159628"}


# ---------------- helpers ----------------
def first_starts(mask: np.ndarray, cooldown: int) -> np.ndarray:
    m = np.asarray(mask, dtype=bool)
    cs = np.concatenate([[0], np.cumsum(m.astype(np.int64))])
    idx = np.arange(len(m))
    lo = np.maximum(idx - cooldown, 0)
    return m & ((cs[idx] - cs[lo]) == 0)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_or_build_extended() -> dict:
    """扩展面板 2018-06-01~2026-12-25：ext_panel + daily_kline(12-23~12-25)。"""
    cache = OUT / "ext_panel_ext_20261225.npz"
    if cache.exists():
        try:
            z = np.load(cache, allow_pickle=True)
            dates = np.array([str(x) for x in z["dates"]])
            if len(dates) and dates[-1] == END_COMPLETE:
                return {"dates": dates, "codes": [str(x) for x in z["codes"]],
                        "open": z["open"].astype(np.float32), "high": z["high"].astype(np.float32),
                        "low": z["low"].astype(np.float32), "close": z["close"].astype(np.float32),
                        "volume": z["volume"].astype(np.float32), "amount": z["amount"].astype(np.float32),
                        "source": "cache"}
        except Exception:
            pass
    print("[ext] building extended panel from ext_panel + daily_kline ...", flush=True)
    z = np.load(SRC / "ext_panel.npz", allow_pickle=True)
    dates0 = np.array([str(x) for x in z["dates"]])
    # 面板有效列到 2026-12-22（12-23 列在 ext_panel 中基本为空）
    keep = dates0 <= "2026-12-22"
    dates0 = dates0[keep]
    T0 = len(dates0)
    codes = [str(x) for x in z["codes"]]
    N = len(codes)
    K = len(NEW_DATES)
    T = T0 + K
    arrs = {}
    for k in ("open", "high", "low", "close", "volume", "amount"):
        a = np.full((N, T), np.nan, dtype=np.float32)
        a[:, :T0] = np.asarray(z[k], dtype=np.float32)[:, :T0][:, keep]
        arrs[k] = a
    di_new = {d: i for i, d in enumerate(NEW_DATES)}
    for j, code in enumerate(codes):
        fp = KLINE_DIR / f"{code}.json"
        if not fp.exists():
            continue
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        by = {str(r.get("date"))[:10]: r for r in (d.get("rows") or [])}
        for nd, ii in di_new.items():
            r = by.get(nd)
            if not r or r.get("close") is None:
                continue
            try:
                o = float(r.get("open")); h = float(r.get("high")); l = float(r.get("low"))
                c = float(r.get("close")); v = float(r.get("volume") or 0.0) * 100.0
            except Exception:
                continue
            if not (np.isfinite(c) and c > 0):
                continue
            arrs["close"][j, T0 + ii] = c
            arrs["open"][j, T0 + ii] = o if np.isfinite(o) else np.nan
            arrs["high"][j, T0 + ii] = h if np.isfinite(h) else np.nan
            arrs["low"][j, T0 + ii] = l if np.isfinite(l) else np.nan
            arrs["volume"][j, T0 + ii] = v
            arrs["amount"][j, T0 + ii] = c * v
    dates = np.concatenate([dates0, np.array(NEW_DATES)])
    data = {"dates": dates, "codes": codes, **arrs, "source": "built"}
    OUT.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache, dates=dates, codes=np.array(codes), open=arrs["open"], high=arrs["high"],
                        low=arrs["low"], close=arrs["close"], volume=arrs["volume"], amount=arrs["amount"])
    return data


def compute_signals(data: dict) -> tuple[pd.DataFrame, dict]:
    dates = data["dates"]
    codes = data["codes"]
    T = len(dates)
    N = len(codes)
    close = data["close"]
    open_ = data["open"]
    volume = data["volume"]
    amount_raw = data["amount"]
    bar_ok = np.isfinite(close) & (close > 0)
    hist = np.cumsum(bar_ok, axis=1)
    amt = np.where(np.isfinite(amount_raw) & (amount_raw > 0), amount_raw, close * volume)
    amt = np.where(np.isfinite(amt) & (amt > 0), amt, 0.0).astype(np.float64)
    cs = np.concatenate([np.zeros((N, 1)), np.cumsum(amt, axis=1)], axis=1)
    a20 = np.full((N, T), np.nan, dtype=np.float32)
    a20[:, 19:] = ((cs[:, 20:] - cs[:, :-20]) / 20.0).astype(np.float32)
    E = bar_ok & (hist >= MIN_HISTORY) & (a20 >= MIN_AMOUNT20)
    cff = pd.DataFrame(close.T).ffill().to_numpy().T.astype(np.float32)
    low_prev = pd.DataFrame(cff.T).rolling(20, min_periods=20).min().shift(1).to_numpy().T.astype(np.float32)
    above5 = np.isfinite(low_prev) & (low_prev > 0) & (cff >= low_prev * (1.0 + REBOUND_MIN))
    b = np.zeros(T, dtype=np.int32)
    for j in range(N):
        if int(bar_ok[j].sum()) < MIN_HISTORY:
            continue
        m = first_starts(E[j] & above5[j], COOLDOWN)
        if m.any():
            b += m.astype(np.int32)
    bs = pd.Series(b.astype(float), index=dates)
    thr = bs.shift(1).rolling(BREADTH_WINDOW, min_periods=BREADTH_MIN_PERIODS).quantile(BREADTH_Q).to_numpy()
    S1 = (b >= thr) & np.isfinite(thr) & (thr > 0) & (b > 0) & (dates >= "2019-01-01")
    panel = pd.DataFrame({
        "date": dates, "eligible_n": E.sum(axis=0).astype(int),
        "breadth_count": b.astype(int),
        "breadth_frac": np.round(b / np.maximum(E.sum(axis=0), 1), 5),
        "breadth_thr_q80_250d": np.round(thr, 2),
        "S1": S1.astype(int),
    })
    # 与 V0.5 输出重叠段一致性核对
    qa = {}
    v05 = V05_DIR / "daily_signal_panel.csv"
    if v05.exists():
        old = pd.read_csv(v05)
        m = panel[["date", "breadth_count", "S1"]].merge(old[["date", "breadth_count", "S1"]], on="date",
                                                         suffixes=("_ext", "_old"))
        qa = {"overlap_days": int(len(m)),
              "breadth_equal": int((m["breadth_count_ext"] == m["breadth_count_old"]).sum()),
              "s1_equal": int((m["S1_ext"] == m["S1_old"]).sum())}
    extra = {"E": E, "a20": a20, "cff": cff, "panel": panel, "S1": S1, "qa": qa}
    return panel, extra


def fetch_etf(code: str, sym: str, start: str = "2025-12-01", end: str = "2026-12-28",
              save_dir: Path | None = None, suffix: str = "") -> pd.DataFrame:
    """腾讯日线（ETF 前复权/不复权；ETF 无拆股，两者等价）；剔除未完工的 2026-12-28。"""
    save_dir = save_dir or OUT
    save_dir.mkdir(parents=True, exist_ok=True)
    cache = save_dir / f"etf_{code}_daily{suffix}.csv"
    rows = None
    try:
        from core.market_data.http_pool import pooled_get
        txt = pooled_get(
            "web.ifzq.gtimg.cn",
            f"/appstock/app/fqkline/get?param={sym},day,{start},{end},640,qfq",
            8, {"User-Agent": "Mozilla/5.0"}, encoding="utf-8")
        d = json.loads(txt)
        node = d["data"][sym]
        rows = node.get("qfqday") or node.get("day")
    except Exception as e:
        print(f"[etf] fetch {code} failed: {type(e).__name__}: {str(e)[:120]}", flush=True)
    if rows:
        recs = []
        for r in rows:
            if len(r) < 6:
                continue
            try:
                recs.append({"date": str(r[0])[:10], "open": float(r[1]), "close": float(r[2]),
                             "high": float(r[3]), "low": float(r[4]), "volume": float(r[5])})
            except Exception:
                continue
        df = pd.DataFrame(recs).drop_duplicates("date").sort_values("date")
        # 2026-12-28 为盘中未完工数据：剔除
        df = df[df["date"] != "2026-12-28"]
        df.to_csv(cache, index=False, encoding="utf-8-sig")
        return df
    if cache.exists():
        print(f"[etf] using cached {cache.name}", flush=True)
        return pd.read_csv(cache)
    raise RuntimeError(f"ETF {code} data unavailable")


# ---------------- Backtrader strategy ----------------
class SymmetricFeeComm(bt.CommInfoBase):
    params = (("buy_fee", FEE_SIDE), ("sell_fee", FEE_SIDE), ("margin", None), ("mult", 1.0),
              ("commtype", bt.CommInfoBase.COMM_PERC), ("stocklike", True), ("percabs", True))

    def _getcommission(self, size, price, pseudoexec):
        rate = self.p.buy_fee if size > 0 else self.p.sell_fee
        return abs(float(size)) * float(price) * rate


class TimingETFStrategy(bt.Strategy):
    params = dict(signal_dates=set(), calendar=[], exit_gap=EXIT_GAP, fee_side=FEE_SIDE,
                  comp_map=None, comp_entry_min=None, comp_exit_min=None, max_hold=None)

    def __init__(self):
        self.cal = list(self.p.calendar)
        self.cal_idx = {d: i for i, d in enumerate(self.cal)}
        self.pending_signal = None
        self.pending_exit_day = None
        self.pending_exit_submit_day = None
        self.exit_day = None
        self.exit_submit_day = None
        self.exit_submitted = False
        self.trade_no = 0
        self.cur_trade = None
        self.entry_info = None
        self.order_meta = {}
        self.fills = []
        self.trade_records = []
        self.rejects = []
        self.anomalies = []
        self.daily = []
        self.exit_order = None
        self.comp_exit_pending = False
        self.comp_exit_order_ref = None

    def next(self):
        d = self.datas[0].datetime.date(0).isoformat()
        close = float(self.data.close[0])
        pos = int(self.position.size)
        eq = float(self.broker.getvalue())
        cash = float(self.broker.getcash())
        comp_t = (self.p.comp_map or {}).get(d)
        self.daily.append({
            "date": d, "close": close, "position": pos, "cash": cash, "equity": eq,
            "market_value": pos * close, "invested_pct": (pos * close / eq * 100.0) if eq > 0 else 0.0,
            "signal_today": int(d in self.p.signal_dates),
            "comp": comp_t,
        })
        # 综合情绪退出：收盘 comp < 阈值 → 次日开盘市价卖出（优先于固定 20 日到期）
        if (pos > 0 and self.p.comp_exit_min is not None and comp_t is not None
                and float(comp_t) < float(self.p.comp_exit_min)
                and not self.comp_exit_pending and not self.exit_submitted):
            order = self.sell(size=pos)
            self.order_meta[order.ref] = {"side": "sell", "reason": "comp_exit",
                                          "trade_no": self.cur_trade["trade_no"] if self.cur_trade else None}
            self.comp_exit_pending = True
            self.comp_exit_order_ref = order.ref
        # 固定持有期卖出：在到期前一日收盘挂 Close 单 → 到期日收盘成交
        if pos > 0 and self.exit_submit_day == d and not self.exit_submitted and not self.comp_exit_pending:
            self.exit_order = self.sell(size=pos, exectype=bt.Order.Close)
            self.order_meta[self.exit_order.ref] = {"side": "sell", "reason": "fixed_close",
                                                    "trade_no": self.cur_trade["trade_no"] if self.cur_trade else None}
            self.exit_submitted = True
        # 信号：空仓，或今日为到期平仓日 → 明日开盘可买；可叠加 comp 进入门槛
        exiting_today = (pos > 0 and self.exit_day == d)
        if d in self.p.signal_dates and (pos == 0 or exiting_today) and not self.comp_exit_pending:
            entry_gate = True
            if self.p.comp_entry_min is not None:
                entry_gate = comp_t is not None and float(comp_t) >= float(self.p.comp_entry_min)
            if entry_gate:
                self.pending_signal = d
                i = self.cal_idx.get(d)
                hold = int(self.p.max_hold) if self.p.max_hold is not None else int(self.p.exit_gap)
                if i is not None and hold > 0:
                    ex_i = i + hold
                    if ex_i < len(self.cal):
                        self.pending_exit_day = self.cal[ex_i]
                        self.pending_exit_submit_day = self.cal[ex_i - 1]
                    else:
                        self.pending_exit_day = None
                        self.pending_exit_submit_day = None
                else:
                    self.pending_exit_day = None
                    self.pending_exit_submit_day = None

    def next_open(self):
        d = self.datas[0].datetime.date(0).isoformat()
        if self.pending_signal is None:
            return
        if self.position.size > 0:
            self.anomalies.append({"date": d, "issue": "position not flat at next_open", "pos": int(self.position.size),
                                   "pending_signal": self.pending_signal})
            self.pending_signal = None
            return
        price = float(self.data.open[0])
        cash = float(self.broker.getcash())
        if not np.isfinite(price) or price <= 0:
            self.anomalies.append({"date": d, "issue": "invalid open", "price": price})
            self.pending_signal = None
            return
        size = int((cash / (1.0 + float(self.p.fee_side))) / (price * 100.0)) * 100
        if size <= 0:
            self.anomalies.append({"date": d, "issue": "size zero", "price": price, "cash": cash})
            self.pending_signal = None
            return
        self.trade_no += 1
        self.cur_trade = {"trade_no": self.trade_no, "signal_date": self.pending_signal, "entry_date": d,
                          "planned_exit_day": self.pending_exit_day}
        order = self.buy(size=size)
        self.order_meta[order.ref] = {"side": "buy", "trade_no": self.trade_no}
        self.exit_day = self.pending_exit_day
        self.exit_submit_day = self.pending_exit_submit_day
        self.exit_submitted = False
        self.comp_exit_pending = False
        self.pending_signal = None

    def notify_order(self, order):
        if order.status == order.Completed:
            d = order.data.datetime.date(0).isoformat()
            side = "buy" if order.isbuy() else "sell"
            meta = self.order_meta.get(order.ref, {})
            tn = meta.get("trade_no")
            exit_reason = meta.get("reason", "fixed_close") if side == "sell" else None
            price = float(order.executed.price)
            size = int(order.executed.size)
            comm = float(order.executed.comm)
            self.fills.append({"date": d, "side": side, "trade_no": tn, "price": round(price, 6),
                               "size": abs(size), "commission": round(comm, 4),
                               "value": round(abs(size) * price, 2)})
            if side == "buy":
                self.entry_info = {"trade_no": tn, "entry_date": d, "entry_price": price,
                                   "shares": abs(size), "buy_commission": comm,
                                   "signal_date": self.cur_trade["signal_date"] if self.cur_trade else None}
            else:
                if self.entry_info and self.entry_info.get("trade_no") == tn:
                    e = self.entry_info
                    buy_amt = e["entry_price"] * e["shares"] + e["buy_commission"]
                    sell_amt = price * e["shares"] - comm
                    self.trade_records.append({
                        "trade_no": tn, "signal_date": e.get("signal_date"),
                        "entry_date": e["entry_date"], "entry_price": round(e["entry_price"], 6),
                        "exit_date": d, "exit_price": round(price, 6), "shares": e["shares"],
                        "buy_commission": round(e["buy_commission"], 4), "sell_commission": round(comm, 4),
                        "gross_pct": round((price / e["entry_price"] - 1.0) * 100.0, 4),
                        "net_pct": round((sell_amt / buy_amt - 1.0) * 100.0, 4),
                        "net_pnl": round(sell_amt - buy_amt, 2),
                        "holding_sessions": self.cal_idx.get(d, -1) - self.cal_idx.get(e["entry_date"], 0) + 1,
                        "exit_reason": exit_reason,
                        "status": "closed",
                    })
                    if meta.get("reason") == "comp_exit":
                        self.comp_exit_pending = False
                    self.entry_info = None
        elif order.status in (order.Canceled, order.Margin, order.Rejected):
            d = order.data.datetime.date(0).isoformat()
            meta = self.order_meta.get(order.ref, {})
            if meta.get("reason") == "comp_exit":
                self.comp_exit_pending = False
            self.rejects.append({"date": d, "ref": order.ref, "status": str(order.getstatusname())})

    def stop(self):
        # 期末未平仓：按最后一日收盘估值，扣预估卖出费
        if self.position.size > 0 and self.entry_info is not None and self.entry_info.get("trade_no") == (self.cur_trade or {}).get("trade_no"):
            e = self.entry_info
            d = self.daily[-1]["date"] if self.daily else ""
            close = float(self.daily[-1]["close"]) if self.daily else float(self.data.close[0])
            shares = int(self.position.size)
            est_sell_comm = close * shares * float(FEE_SIDE)
            buy_amt = e["entry_price"] * shares + e["buy_commission"]
            sell_amt = close * shares - est_sell_comm
            self.trade_records.append({
                "trade_no": e["trade_no"], "signal_date": e.get("signal_date"),
                "entry_date": e["entry_date"], "entry_price": round(e["entry_price"], 6),
                "exit_date": d, "exit_price": round(close, 6), "shares": shares,
                "buy_commission": round(e["buy_commission"], 4), "sell_commission": round(est_sell_comm, 4),
                "gross_pct": round((close / e["entry_price"] - 1.0) * 100.0, 4),
                "net_pct": round((sell_amt / buy_amt - 1.0) * 100.0, 4),
                "net_pnl": round(sell_amt - buy_amt, 2),
                "holding_sessions": self.cal_idx.get(d, len(self.cal) - 1) - self.cal_idx.get(e["entry_date"], 0) + 1,
                "exit_reason": "open_mark_to_market",
                "status": "open_mark_to_market",
            })
            self.entry_info = None


def _metrics_from_equity(eq: np.ndarray, init_cash: float) -> dict:
    eq = np.asarray(eq, dtype=float)
    peak = np.maximum.accumulate(np.concatenate([[init_cash], eq]))[1:]
    dd = eq / peak - 1.0
    rets = np.concatenate([[eq[0] / init_cash - 1.0], eq[1:] / eq[:-1] - 1.0]) if len(eq) else np.array([])
    sharpe = float(np.mean(rets) / np.std(rets, ddof=1) * math.sqrt(252.0)) if len(rets) > 1 and np.std(rets, ddof=1) > 0 else math.nan
    n = len(eq)
    total = eq[-1] / init_cash - 1.0
    cagr = (eq[-1] / init_cash) ** (252.0 / n) - 1.0 if n > 0 and eq[-1] > 0 else math.nan
    return {"total_return_pct": round(total * 100.0, 4), "cagr_pct": round(cagr * 100.0, 4),
            "max_drawdown_pct": round(float(dd.min()) * 100.0, 4) if len(dd) else math.nan,
            "sharpe": round(sharpe, 4) if np.isfinite(sharpe) else None,
            "n_days": int(n), "final_equity": round(float(eq[-1]), 2)}


def build_charts(daily: pd.DataFrame, monthly: pd.DataFrame, out_dir: Path, title: str = "", subtitle: str = "",
                 monthly_title: str = "") -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 150
    C_STRAT, C_BENCH = "#257de0", "#f47230"
    TEXT, SUB, GRID = "#191919", "#666666", "#e6e6e6"

    import matplotlib.dates as mdates
    d = daily.copy()
    d["date"] = pd.to_datetime(d["date"])
    fig, ax = plt.subplots(figsize=(12.2, 5.6))
    fig.subplots_adjust(left=0.075, right=0.865, top=0.79, bottom=0.14)
    ax.plot(d["date"], d["strategy_nav"], color=C_STRAT, lw=2.0, label="S1 择时 · 159531 ETF（Backtrader）")
    ax.plot(d["date"], d["benchmark_nav"], color=C_BENCH, lw=2.0, label="基准：159531 买入持有（同费用）")
    ax.axhline(1.0, color="#9c9c9c", lw=0.8, ls="--", alpha=0.7)
    s_end, b_end = float(d["strategy_nav"].iloc[-1]), float(d["benchmark_nav"].iloc[-1])
    ax.annotate(f"S1择时 {s_end:.3f}", xy=(d["date"].iloc[-1], s_end), xytext=(8, 0),
                textcoords="offset points", va="center", fontsize=9, color=C_STRAT, fontweight="bold")
    ax.annotate(f"159531持有 {b_end:.3f}", xy=(d["date"].iloc[-1], b_end), xytext=(8, 0),
                textcoords="offset points", va="center", fontsize=9, color=C_BENCH, fontweight="bold")
    fig.text(0.06, 0.945, title or "主升浪 V0.6 · S1 ret5广度择时｜2026 可交易代理（中证2000ETF 159531）Backtrader 净值曲线",
             fontsize=12.5, color=TEXT, weight="bold")
    fig.text(0.06, 0.902, subtitle,
             fontsize=8.5, color=SUB)
    ax.set_ylabel("净值（初始 = 1.00）", color=SUB, fontsize=9)
    ax.grid(axis="y", color=GRID, lw=0.6)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    ax.tick_params(colors=SUB, labelsize=8.5)
    ax.xaxis.set_major_locator(mdates.MonthLocator(bymonthday=1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    ax.set_xlim(d["date"].iloc[0], d["date"].iloc[-1])
    ax.legend(loc="lower left", frameon=False, fontsize=9)
    fig.savefig(out_dir / "equity_curve.png", dpi=150, facecolor="white")
    plt.close(fig)

    # monthly bars
    m = monthly.copy()
    x = np.arange(len(m))
    w = 0.38
    fig, ax = plt.subplots(figsize=(11.5, 3.7))
    ax.bar(x - w / 2, m["strategy_return_pct"], width=w, color=C_STRAT, label="S1 择时")
    ax.bar(x + w / 2, m["benchmark_return_pct"], width=w, color=C_BENCH, label="159531 买入持有")
    ax.axhline(0, color="#666666", lw=0.8)
    ax.set_xticks(x); ax.set_xticklabels([s.split("-")[-1] + "月" for s in m["month"]], fontsize=8.5)
    ax.set_ylabel("当月收益率（%）", color=SUB, fontsize=9)
    ax.set_title(monthly_title or "主升浪 V0.6 · 2026 每月收益：S1 择时（159531）vs 买入持有", fontsize=11.5, color=TEXT, loc="left")
    ax.grid(axis="y", color=GRID, lw=0.6)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    ax.tick_params(colors=SUB, labelsize=8.5)
    ax.legend(loc="upper right", frameon=False, fontsize=9)
    fig.tight_layout()
    fig.savefig(out_dir / "monthly_returns.png", dpi=150, facecolor="white")
    plt.close(fig)


def main() -> int:
    t0 = time.time()
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(REPORT))
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=END_COMPLETE)
    ap.add_argument("--fetch-start", default="2025-12-01", help="腾讯日线抓取起始日（须早于回测起点）")
    ap.add_argument("--cache-suffix", default="", help="ETF 缓存文件后缀（避免覆盖 2026 主缓存），如 _2025")
    ap.add_argument("--year-label", default="", help="可选年份标签，默认取 start 年份")
    ap.add_argument("--comp-entry-min", type=float, default=None, help="入场日 comp 门槛（>=；缺省不过滤）")
    ap.add_argument("--comp-exit-min", type=float, default=None, help="持仓日收盘 comp 低于该值 → 次日开盘卖（缺省不启用）")
    ap.add_argument("--comp-file", default=str(ROOT / "t_io" / "index_regime" / "composite_temp.json"))
    ap.add_argument("--max-hold", type=int, default=EXIT_GAP, help="固定持有交易日上限；<=0 表示无固定上限")
    args = ap.parse_args()
    start_date, end_date = str(args.start)[:10], str(args.end)[:10]
    year = str(args.year_label) if args.year_label else start_date[:4]
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    # 1) 扩展面板 + S1 信号
    data = load_or_build_extended()
    print(f"[ext] dates={len(data['dates'])} last={data['dates'][-1]} ({time.time()-t0:.1f}s)", flush=True)
    panel, extra = compute_signals(data)
    panel[(panel["date"] >= f"{year}-01-01") & (panel["date"] <= end_date)].to_csv(
        out_dir / f"signal_panel_{year}.csv", index=False, encoding="utf-8-sig")
    dates = [str(d) for d in data["dates"]]
    S1 = extra["S1"]
    sig_dates_year = [d for d, s in zip(dates, S1) if d >= start_date and d <= end_date and s]
    print(f"[signal] {year} S1 days={len(sig_dates_year)}; V0.5 overlap QA={extra['qa']} ({time.time()-t0:.1f}s)", flush=True)

    # 2) ETF 数据（主代理 + 对比代理）
    etf = fetch_etf(PRIMARY_ETF, PRIMARY_SYM, start=args.fetch_start, suffix=args.cache_suffix)
    etf = etf[(etf["date"] >= start_date) & (etf["date"] <= end_date)].reset_index(drop=True)
    cal = etf["date"].tolist()
    cal_set = set(cal)
    missing_cal = [d for d in dates if start_date <= d <= end_date and d not in cal_set]
    assert not missing_cal, f"ETF calendar missing dates: {missing_cal[:5]}"
    print(f"[etf] {PRIMARY_ETF} rows={len(etf)} {etf['date'].iloc[0]}~{etf['date'].iloc[-1]} ({time.time()-t0:.1f}s)", flush=True)

    # 3) Backtrader
    feed_df = etf.copy()
    feed_df["datetime"] = pd.to_datetime(feed_df["date"])
    feed_df = feed_df.set_index("datetime")[["open", "high", "low", "close", "volume"]]
    cerebro = bt.Cerebro(cheat_on_open=True, stdstats=False)
    cerebro.broker.setcash(INIT_CASH)
    cerebro.broker.addcommissioninfo(SymmetricFeeComm(buy_fee=FEE_SIDE, sell_fee=FEE_SIDE))
    data_feed = bt.feeds.PandasData(dataname=feed_df, open="open", high="high", low="low", close="close", volume="volume")
    cerebro.adddata(data_feed, name=PRIMARY_ETF)
    comp_map = None
    if args.comp_entry_min is not None or args.comp_exit_min is not None:
        raw_comp = json.loads(Path(args.comp_file).read_text(encoding="utf-8"))
        comp_map = {str(k)[:10]: float(v["comp"]) for k, v in raw_comp.items()
                    if isinstance(v, dict) and v.get("comp") is not None}
    cerebro.addstrategy(TimingETFStrategy, signal_dates=set(sig_dates_year), calendar=cal,
                        comp_map=comp_map, comp_entry_min=args.comp_entry_min,
                        comp_exit_min=args.comp_exit_min, max_hold=args.max_hold)
    results = cerebro.run()
    strat = results[0]
    print(f"[bt] fills={len(strat.fills)} trades={len(strat.trade_records)} rejects={len(strat.rejects)} anomalies={len(strat.anomalies)} ({time.time()-t0:.1f}s)", flush=True)

    # 4) 输出明细
    daily = pd.DataFrame(strat.daily)
    fills = pd.DataFrame(strat.fills)
    trades = pd.DataFrame(strat.trade_records)
    # 基准：回测首日开盘按同一费率/整手买入持有
    o0 = float(etf["open"].iloc[0])
    b_shares = int((INIT_CASH / (1.0 + FEE_SIDE)) / (o0 * 100.0)) * 100
    b_cash = INIT_CASH - b_shares * o0 * (1.0 + FEE_SIDE)
    etf["benchmark_equity"] = b_cash + b_shares * etf["close"].astype(float)
    # 对齐日度
    bmap = etf.set_index("date")["benchmark_equity"].to_dict()
    daily["benchmark_equity"] = daily["date"].map(bmap)
    daily["strategy_nav"] = daily["equity"] / INIT_CASH
    daily["benchmark_nav"] = daily["benchmark_equity"] / INIT_CASH
    peak = np.maximum.accumulate(np.concatenate([[INIT_CASH], daily["equity"].to_numpy()]))[1:]
    daily["drawdown_pct"] = (daily["equity"].to_numpy() / peak - 1.0) * 100.0
    daily["bench_drawdown_pct"] = (daily["benchmark_equity"].to_numpy() /
                                   np.maximum.accumulate(np.concatenate([[INIT_CASH], daily["benchmark_equity"].to_numpy()]))[1:] - 1.0) * 100.0
    daily.to_csv(out_dir / "equity_curve.csv", index=False, encoding="utf-8-sig")
    daily[["date", "position", "close", "market_value", "cash", "equity", "invested_pct"]].to_csv(
        out_dir / "holdings_daily.csv", index=False, encoding="utf-8-sig")
    if len(fills):
        fills.to_csv(out_dir / "fills.csv", index=False, encoding="utf-8-sig")
    if len(trades):
        trades = trades.sort_values("trade_no").reset_index(drop=True)
        trades.to_csv(out_dir / "trades.csv", index=False, encoding="utf-8-sig")

    # 5) 月度收益
    daily["month"] = daily["date"].str[:7]
    monthly_rows = []
    prev_s = INIT_CASH
    prev_b = INIT_CASH
    # 基准从首个交易日开盘买入，首月基准起点即 INIT_CASH
    for mth, g in daily.groupby("month", sort=True):
        s_end = float(g["equity"].iloc[-1])
        b_end = float(g["benchmark_equity"].iloc[-1])
        monthly_rows.append({
            "month": mth, "last_date": g["date"].iloc[-1],
            "strategy_return_pct": round((s_end / prev_s - 1.0) * 100.0, 4),
            "benchmark_return_pct": round((b_end / prev_b - 1.0) * 100.0, 4),
            "excess_pp": round(((s_end / prev_s - 1.0) - (b_end / prev_b - 1.0)) * 100.0, 4),
            "strategy_equity_end": round(s_end, 2),
            "benchmark_equity_end": round(b_end, 2),
        })
        prev_s, prev_b = s_end, b_end
    monthly = pd.DataFrame(monthly_rows)
    monthly.to_csv(out_dir / "monthly_returns.csv", index=False, encoding="utf-8-sig")

    # 6) 指标
    sm = _metrics_from_equity(daily["equity"].to_numpy(), INIT_CASH)
    bm = _metrics_from_equity(daily["benchmark_equity"].to_numpy(), INIT_CASH)
    closed = trades[trades["status"] == "closed"] if len(trades) else trades
    open_tr = trades[trades["status"] != "closed"] if len(trades) else trades
    exposure = float((daily["position"] > 0).mean() * 100.0)
    win_rate = float((closed["net_pct"] > 0).mean() * 100.0) if len(closed) else math.nan
    data_end_note = ("2026-12-28 腾讯日线为盘中未完工 forming bar，按仓库纪律剔除；最新完整交易日 2026-12-25"
                     if end_date == "2026-12-25" else f"完整年度数据 {start_date}~{end_date}（159531 ETF 日线完整）")
    metrics = {
        "schema": f"main-wave-timing-v0.6-backtrader-{year}",
        "date": "2026-12-28",
        "engine": "backtrader", "backtrader_version": getattr(bt, "__version__", ""),
        "period": [start_date, end_date],
        "requested_period": [f"{year}-01-01", "2026-12-28" if year == "2026" else f"{year}-12-31"],
        "data_end_note": data_end_note,
        "proxy": {"code": PRIMARY_ETF, "name": "中证2000ETF 159531", "source": f"Tencent fqkline day (cached etf_159531_daily{args.cache_suffix}.csv)"},
        "initial_cash": INIT_CASH, "fee_side": FEE_SIDE, "round_trip_cost": ROUND_TRIP_COST, "slippage": 0.0,
        "signal": {"definition": "S1 breadth >= trailing 250d q80; ret5_confirm triggers; cooldown 20",
                   f"s1_days_{year}": len(sig_dates_year), f"signal_dates_{year}": sig_dates_year,
                   "v05_overlap_qa": extra["qa"], "start_flat_at": start_date},
        "comp_overlay": {"entry_min": args.comp_entry_min, "exit_min": args.comp_exit_min,
                         "max_hold": int(args.max_hold), "comp_file": str(args.comp_file),
                         "rule": "entry requires comp>=entry_min (if set); while holding, comp<exit_min at close -> sell next open; fixed max_hold cap"},
        "trades_hold_note": f"max_hold={int(args.max_hold)}",
        "strategy": sm,
        "benchmark_buy_hold_159531": bm,
        "excess_total_pct": round(sm["total_return_pct"] - bm["total_return_pct"], 4),
        "trades": {"n": int(len(trades)) if len(trades) else 0, "closed": int(len(closed)), "open": int(len(open_tr)),
                   "win_rate_closed_pct": round(win_rate, 2) if np.isfinite(win_rate) else None,
                   "avg_net_closed_pct": round(float(closed["net_pct"].mean()), 4) if len(closed) else None,
                   "avg_gross_closed_pct": round(float(closed["gross_pct"].mean()), 4) if len(closed) else None,
                   "median_net_closed_pct": round(float(closed["net_pct"].median()), 4) if len(closed) else None,
                   "sum_net_pnl_closed": round(float(closed["net_pnl"].sum()), 2) if len(closed) else 0.0,
                   "open_mark_to_market_net_pnl": round(float(open_tr["net_pnl"].sum()), 2) if len(open_tr) else 0.0,
                   "sum_net_pnl_incl_open_mtm": round(float(trades["net_pnl"].sum()), 2) if len(trades) else 0.0},
        "exposure_pct_days": round(exposure, 2),
        "anomalies": strat.anomalies, "rejects": strat.rejects,
        "monthly_returns": monthly_rows,
        "production_change_authorized": False,
        "hashes": {"script": _sha256(Path(__file__)),
                   "ext_panel_cache": _sha256(OUT / "ext_panel_ext_20261225.npz") if (OUT / "ext_panel_ext_20261225.npz").exists() else None,
                   "etf_csv": _sha256(OUT / f"etf_{PRIMARY_ETF}_daily{args.cache_suffix}.csv") if (OUT / f"etf_{PRIMARY_ETF}_daily{args.cache_suffix}.csv").exists() else None},
        "notes": [
            "market-level timing strategy on a tradable ETF proxy; not stock selection",
            f"{start_date} flat start; prior carried positions are NOT inherited",
            f"open positions at {end_date} are marked to market (estimated sell fee), not 20-session exits",
            "cost symmetric 0.13454% per side = 0.26908% round trip matching V0.5; no extra slippage",
        ],
    }
    (out_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # 7) 代理敏感性 + 全等权篮子参照（同交易日程）
    proxy_rows = []
    # 确定交易日程（只依赖信号日历）
    schedule = []
    i = 0
    cal_idx = {d: k for k, d in enumerate(cal)}
    while i < len(cal):
        d = cal[i]
        if d in set(sig_dates_year):
            j = i + EXIT_GAP
            if j < len(cal):
                schedule.append({"signal_date": d, "entry_date": cal[i + 1], "exit_date": cal[j], "open": False})
                i = j  # 从 exit_date 当天收盘后可再观察信号
                continue
            else:
                schedule.append({"signal_date": d, "entry_date": cal[i + 1], "exit_date": cal[-1], "open": True})
                break
        i += 1
    # ETF 代理对比
    etf_data = {PRIMARY_ETF: etf[["date", "open", "close"]]}
    for code, sym in COMPARE_ETFS.items():
        if code == PRIMARY_ETF:
            continue
        try:
            etf_data[code] = fetch_etf(code, sym, start=args.fetch_start, suffix=args.cache_suffix)[["date", "open", "close"]]
        except Exception as e:
            print(f"[compare] skip {code}: {e}", flush=True)
    for sched in schedule:
        row = {"signal_date": sched["signal_date"], "entry_date": sched["entry_date"],
               "exit_date": sched["exit_date"], "status": "open" if sched["open"] else "closed"}
        for code, dfe in etf_data.items():
            by = dfe.set_index("date")
            if sched["entry_date"] in by.index and sched["exit_date"] in by.index:
                o = float(by.loc[sched["entry_date"], "open"]); c = float(by.loc[sched["exit_date"], "close"])
                row[f"etf{code}_gross_pct"] = round((c / o - 1.0) * 100.0, 4)
            else:
                row[f"etf{code}_gross_pct"] = math.nan
        proxy_rows.append(row)
    # 全等权合格篮子参照（同一交易日程）
    E = extra["E"]; cff = extra["cff"]; a20 = extra["a20"]
    close_arr = data["close"]; open_arr = data["open"]
    lim = np.array([0.20 if c.startswith(("30", "68")) else 0.10 for c in data["codes"]], dtype=float)
    def full_basket_return(sd, ed, xd):
        t = dates.index(sd); t1 = dates.index(ed); tx = dates.index(xd)
        entry = open_arr[:, t1].astype(float); sig = cff[:, t].astype(float); cc = cff[:, tx].astype(float)
        with np.errstate(invalid="ignore", divide="ignore"):
            gap = entry / sig - 1.0; r = cc / entry - 1.0
        ok = (E[:, t] & np.isfinite(entry) & (entry > 0) & np.isfinite(sig) & (sig > 0)
              & (gap < (lim - 0.005)) & np.isfinite(r) & (np.abs(r) <= 3.0))
        return float(r[ok].mean() * 100.0) if ok.any() else math.nan, int(ok.sum())
    for row in proxy_rows:
        fb, n = full_basket_return(row["signal_date"], row["entry_date"], row["exit_date"])
        row["full_basket_gross_pct"] = round(fb, 4) if np.isfinite(fb) else math.nan
        row["full_basket_n"] = n
    pc = pd.DataFrame(proxy_rows)
    pc.to_csv(out_dir / f"proxy_comparison_{year}.csv", index=False, encoding="utf-8-sig")

    # 8) 图表
    n_open_now = int((trades["status"] != "closed").sum()) if len(trades) else 0
    comp_note = ""
    if args.comp_entry_min is not None or args.comp_exit_min is not None:
        comp_note = f"｜comp 门槛 入≥{args.comp_entry_min if args.comp_entry_min is not None else '-'} / 退<{args.comp_exit_min if args.comp_exit_min is not None else '-'}"
    subtitle = (f"区间 {start_date} ~ {end_date}｜初始 1,000,000｜单边费 0.13454%｜"
                f"S1 信号 {len(sig_dates_year)} 日，交易 {len(trades)} 笔（{n_open_now} 笔期末持有）{comp_note}")
    build_charts(daily, monthly, out_dir,
                 title=f"主升浪 V0.6 · S1 ret5广度择时｜{year} 可交易代理（中证2000ETF 159531）Backtrader 净值曲线",
                 subtitle=subtitle,
                 monthly_title=f"主升浪 V0.6 · {year} 每月收益：S1 择时（159531）vs 买入持有")
    print(f"[done] {metrics['strategy']} | bench {metrics['benchmark_buy_hold_159531']}", flush=True)
    print(f"monthly:\n{monthly.round(2).to_string(index=False)}", flush=True)
    print(f"trades:\n{trades.round(2).to_string(index=False)}", flush=True)
    print(f"out={out_dir} ({time.time()-t0:.1f}s)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
