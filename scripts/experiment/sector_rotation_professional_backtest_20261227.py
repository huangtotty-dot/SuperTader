# -*- coding: utf-8 -*-
"""板块轮动策略近三年专业组合回测（确定性、可复现、离线）。

主口径：T 日收盘信号，T+1 开盘执行；5 槽、每槽含费不超过当时总权益 20%；
收盘破 MA5 后次日开盘卖出；A 股 T+1、100 股整数手、停牌与开盘涨跌停约束。
基准为本地全 A 等权收益（含面板内退市股），并给出 20% 等权 + 80% 现金参考。
所有绩效均由本脚本计算并落盘，不触碰生产账户或状态。
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
EXT = BASE / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
WORK = BASE / "t_io" / "validation" / "sector_rotation_professional_20261227"
SCHEDULE = WORK / "schedule.json"
START_DATE = "2023-12-22"
END_DATE = "2026-12-22"
INITIAL_CASH = 500_000.0
TRADING_DAYS = 242
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
BASE_SLIPPAGE = 0.001  # 单边 10 bp
LOT = 100
MAX_SLOTS = 5
SLOT_PCT = 0.20
PRICE_PROTECT = 0.02


@dataclass(frozen=True)
class Scenario:
    name: str
    label: str
    fee_buy: float = FEE_BUY
    fee_sell: float = FEE_SELL
    slippage: float = BASE_SLIPPAGE
    exit_mode: str = "close_next_open"  # 或 intraday_ma5
    entry_delay: int = 0
    min_exec_amount: float = 0.0


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _finite(x) -> bool:
    try:
        return bool(np.isfinite(float(x)))
    except (TypeError, ValueError, OverflowError):
        return False


def _max_drawdown(eq: pd.Series, initial: float, start_date: str) -> dict:
    vals = np.r_[float(initial), eq.to_numpy(dtype=float)]
    labels = [pd.Timestamp(start_date)] + list(eq.index)
    peaks = np.maximum.accumulate(vals)
    dd = vals / peaks - 1.0
    trough_i = int(np.argmin(dd))
    peak_i = int(np.argmax(vals[: trough_i + 1])) if trough_i > 0 else 0
    recovery_i = None
    if trough_i > 0:
        target = vals[peak_i]
        for j in range(trough_i + 1, len(vals)):
            if vals[j] >= target:
                recovery_i = j
                break
    return {
        "max_drawdown_pct": float(dd[trough_i] * 100.0),
        "peak_date": str(labels[peak_i].date()),
        "trough_date": str(labels[trough_i].date()),
        "recovery_date": str(labels[recovery_i].date()) if recovery_i is not None else None,
        "underwater_days_to_end": int((labels[-1] - labels[peak_i]).days) if recovery_i is None else 0,
        "recovery_calendar_days": int((labels[recovery_i] - labels[peak_i]).days) if recovery_i is not None else None,
    }


def _performance(eq: pd.Series, initial: float, start_date: str, end_date: str,
                 bench_returns: pd.Series | None = None) -> dict:
    eq = eq.dropna()
    rets = eq.pct_change()
    rets.iloc[0] = eq.iloc[0] / initial - 1.0
    rets = rets.dropna()
    total = float(eq.iloc[-1] / initial - 1.0)
    years = max((pd.Timestamp(end_date) - pd.Timestamp(start_date)).days / 365.25, 1e-9)
    cagr = float((1.0 + total) ** (1.0 / years) - 1.0) if total > -1 else -1.0
    vol = float(rets.std(ddof=1) * np.sqrt(TRADING_DAYS)) if len(rets) > 1 else np.nan
    downside = np.minimum(rets.to_numpy(dtype=float), 0.0)
    downside_dev = float(np.sqrt(np.mean(downside ** 2)) * np.sqrt(TRADING_DAYS))
    sharpe = float(rets.mean() / rets.std(ddof=1) * np.sqrt(TRADING_DAYS)) if rets.std(ddof=1) > 0 else np.nan
    sortino = float(rets.mean() * TRADING_DAYS / downside_dev) if downside_dev > 0 else np.nan
    dd = _max_drawdown(eq, initial, start_date)
    var95 = float(rets.quantile(0.05))
    es95 = float(rets[rets <= var95].mean())
    out = {
        "start": start_date, "end": end_date, "sessions": int(len(eq)),
        "initial_equity": float(initial), "final_equity": float(eq.iloc[-1]),
        "total_return_pct": total * 100.0, "cagr_pct": cagr * 100.0,
        "annual_volatility_pct": vol * 100.0, "sharpe_rf0": sharpe,
        "sortino_rf0": sortino, "calmar": float(cagr / abs(dd["max_drawdown_pct"] / 100.0)) if dd["max_drawdown_pct"] < 0 else np.nan,
        "daily_var95_pct": var95 * 100.0, "daily_es95_pct": es95 * 100.0,
        "positive_days_pct": float((rets > 0).mean() * 100.0),
        "negative_days_pct": float((rets < 0).mean() * 100.0),
        **dd,
    }
    if bench_returns is not None and len(rets):
        b = bench_returns.reindex(rets.index).fillna(0.0).to_numpy(dtype=float)
        s = rets.to_numpy(dtype=float)
        var_b = float(np.var(b, ddof=1))
        beta = float(np.cov(s, b, ddof=1)[0, 1] / var_b) if var_b > 0 else np.nan
        alpha_daily = float(np.mean(s) - beta * np.mean(b)) if np.isfinite(beta) else np.nan
        active = s - b
        # HAC(Newey-West, lag=5) alpha t 值，降低短期自相关对显著性的高估。
        X = np.column_stack([np.ones(len(s)), b])
        coef = np.linalg.lstsq(X, s, rcond=None)[0]
        resid = s - X @ coef
        xtx_inv = np.linalg.inv(X.T @ X)
        xu = X * resid[:, None]
        meat = xu.T @ xu
        hac_lag = 5
        for lag in range(1, min(hac_lag, len(s) - 1) + 1):
            weight = 1.0 - lag / (hac_lag + 1.0)
            meat += weight * (xu[lag:].T @ xu[:-lag] + xu[:-lag].T @ xu[lag:])
        hac_cov = xtx_inv @ meat @ xtx_inv
        alpha_se = float(np.sqrt(max(hac_cov[0, 0], 0.0)))
        alpha_t = float(coef[0] / alpha_se) if alpha_se > 0 else np.nan
        alpha_p = float(math.erfc(abs(alpha_t) / math.sqrt(2.0))) if np.isfinite(alpha_t) else np.nan
        out.update({
            "beta_vs_equal_weight_all_a": beta,
            "alpha_annualized_rf0_pct": alpha_daily * TRADING_DAYS * 100.0,
            "alpha_hac5_t_stat": alpha_t,
            "alpha_hac5_p_value_normal_approx": alpha_p,
            "correlation_vs_benchmark": float(np.corrcoef(s, b)[0, 1]) if np.std(s) > 0 and np.std(b) > 0 else np.nan,
            "tracking_error_pct": float(np.std(active, ddof=1) * np.sqrt(TRADING_DAYS) * 100.0),
            "information_ratio": float(np.mean(active) / np.std(active, ddof=1) * np.sqrt(TRADING_DAYS)) if np.std(active, ddof=1) > 0 else np.nan,
        })
    return out


def _period_table(daily: pd.DataFrame, initial: float) -> tuple[pd.DataFrame, pd.DataFrame]:
    cols = ["strategy_nav", "benchmark_nav", "benchmark_20pct_nav", "exposure_matched_nav"]
    rows = []
    d = daily.copy()
    d["year"] = d.index.year
    d["month"] = d.index.to_period("M").astype(str)
    for key, g in list(d.groupby("year")):
        idx = d.index.get_loc(g.index[0])
        rec = {"period": str(key)}
        for col in cols:
            prev = initial if idx == 0 else float(d.iloc[idx - 1][col])
            rec[col.replace("_nav", "_return_pct")] = (float(g.iloc[-1][col]) / prev - 1.0) * 100.0
        rows.append(rec)
    yearly = pd.DataFrame(rows)
    rows = []
    for key, g in d.groupby("month"):
        idx = d.index.get_loc(g.index[0])
        rec = {"period": str(key), "sessions": int(len(g))}
        for col in cols:
            prev = initial if idx == 0 else float(d.iloc[idx - 1][col])
            rec[col.replace("_nav", "_return_pct")] = (float(g.iloc[-1][col]) / prev - 1.0) * 100.0
        rows.append(rec)
    return yearly, pd.DataFrame(rows)


def _cluster_bootstrap(trades: pd.DataFrame, n_boot: int = 2000, seed: int = 20261227) -> dict:
    if trades.empty:
        return {"mean_trade_return_ci95_low_pct": np.nan, "mean_trade_return_ci95_high_pct": np.nan}
    groups = [g["net_return_pct"].to_numpy(dtype=float) for _, g in trades.groupby("signal_date")]
    if len(groups) < 2:
        return {"mean_trade_return_ci95_low_pct": np.nan, "mean_trade_return_ci95_high_pct": np.nan}
    rng = np.random.default_rng(seed)
    boot = np.empty(n_boot, dtype=float)
    for b in range(n_boot):
        chosen = rng.integers(0, len(groups), size=len(groups))
        vals = np.concatenate([groups[i] for i in chosen])
        boot[b] = float(np.mean(vals))
    return {
        "bootstrap_signal_date_clusters": int(len(groups)),
        "bootstrap_replicates": int(n_boot),
        "mean_trade_return_ci95_low_pct": float(np.quantile(boot, 0.025)),
        "mean_trade_return_ci95_high_pct": float(np.quantile(boot, 0.975)),
    }


class Backtester:
    def __init__(self):
        self.schedule = json.loads(SCHEDULE.read_text(encoding="utf-8"))
        meta = json.loads((EXT / "ext_meta.json").read_text(encoding="utf-8"))
        z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
        self.codes = list(meta["codes"])
        self.dates = list(self.schedule["dates"])
        self.ci = {c: i for i, c in enumerate(self.codes)}
        self.di = {d: i for i, d in enumerate(self.dates)}
        self.start_i = self.di[START_DATE]
        self.end_i = self.di[END_DATE]
        self.open = z["open"][:, : len(self.dates)]
        self.high = z["high"][:, : len(self.dates)]
        self.low = z["low"][:, : len(self.dates)]
        self.close = z["close"][:, : len(self.dates)]
        self.amount = z["amount"][:, : len(self.dates)]
        self.close_ff = pd.DataFrame(self.close.T).ffill().to_numpy().T
        buy_codes = sorted(self.schedule["buy_by_date"] and set(
            s["code"] for sigs in self.schedule["buy_by_date"].values() for s in sigs) or set())
        self.buy_codes = buy_codes
        self.ma5, self.prev4 = {}, {}
        for code in buy_codes:
            i = self.ci[code]
            cff = self.close_ff[i].astype(np.float64)
            self.ma5[code] = pd.Series(cff).rolling(5, min_periods=5).mean().to_numpy()
            p4 = np.full(len(self.dates), np.nan)
            for d in range(4, len(self.dates)):
                p4[d] = float(np.mean(cff[d - 4:d]))
            self.prev4[code] = p4
        self.market_returns = self._build_market_returns()

    def _build_market_returns(self) -> pd.Series:
        c = self.close.astype(np.float64)
        prev = np.full_like(c, np.nan)
        prev[:, 1:] = c[:, :-1]
        with np.errstate(invalid="ignore", divide="ignore"):
            r = c / prev - 1.0
        valid = np.isfinite(r) & (np.abs(r) <= 0.50)
        rr = np.where(valid, r, np.nan)
        with np.errstate(invalid="ignore"):
            mkt = np.nanmean(rr, axis=0)
        return pd.Series(mkt, index=pd.to_datetime(self.dates), name="equal_weight_all_a_return")

    def _limit(self, code: str) -> float:
        return 0.20 if code.startswith(("30", "68")) else 0.10

    def _is_open_limit(self, code: str, i: int, d: int, side: str) -> bool:
        if d <= 0 or not _finite(self.open[i, d]) or not _finite(self.close_ff[i, d - 1]):
            return False
        gap = float(self.open[i, d] / self.close_ff[i, d - 1] - 1.0)
        threshold = self._limit(code) - 0.005
        return gap >= threshold if side == "up" else gap <= -threshold

    def _buys_for_scenario(self, scenario: Scenario) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {}
        for exec_date, sigs in self.schedule["buy_by_date"].items():
            if exec_date not in self.di:
                continue
            d = self.di[exec_date] + scenario.entry_delay
            if self.start_i <= d <= self.end_i:
                out.setdefault(d, []).extend(dict(s, original_exec_date=exec_date) for s in sigs)
        return out

    def run(self, scenario: Scenario) -> dict:
        cash = INITIAL_CASH
        positions: dict[str, dict] = {}
        daily_rows, trades, exclusions, events = [], [], [], []
        buys_by_d = self._buys_for_scenario(scenario)
        previous_equity = INITIAL_CASH

        for d in range(self.start_i, self.end_i + 1):
            date = self.dates[d]
            buy_gross = sell_gross = 0.0
            # 开盘先卖；EOD 模式使用上一收盘离场标记，盘中模式另做日线阈值近似。
            for code, p in list(positions.items()):
                i = p["i"]
                if d <= p["entry_idx"] or not p.get("exit_pending", False):
                    continue
                if not _finite(self.open[i, d]):
                    events.append({"date": date, "code": code, "event": "sell_blocked_suspension"})
                    continue
                if self._is_open_limit(code, i, d, "down"):
                    events.append({"date": date, "code": code, "event": "sell_blocked_open_limit_down"})
                    continue
                fill = float(self.open[i, d]) * (1.0 - scenario.slippage)
                gross = p["qty"] * fill
                fee = gross * scenario.fee_sell
                cash += gross - fee
                sell_gross += gross
                pnl = gross - fee - p["entry_cost"]
                trades.append({
                    "code": code, "board": p["board"], "slot": p["slot"],
                    "signal_date": p["signal_date"], "entry_date": p["entry_date"], "exit_date": date,
                    "qty": p["qty"], "entry_price": p["entry_price"], "exit_price": fill,
                    "entry_gross": p["entry_gross"], "entry_fee": p["entry_fee"],
                    "exit_gross": gross, "exit_fee": fee, "net_pnl": pnl,
                    "net_return_pct": pnl / p["entry_cost"] * 100.0,
                    "holding_sessions": d - p["entry_idx"],
                    "holding_calendar_days": (pd.Timestamp(date) - pd.Timestamp(p["entry_date"])).days,
                    "exit_reason": "close_break_ma5_next_open",
                    "entry_day_amount": p["entry_day_amount"],
                    "entry_amount_participation_pct": p["entry_participation_pct"],
                })
                del positions[code]

            # 盘中版本：仅在买入次日以后，按前 4 日收盘均价阈值近似成交。
            if scenario.exit_mode == "intraday_ma5":
                for code, p in list(positions.items()):
                    i = p["i"]
                    if d <= p["entry_idx"] or p.get("exit_pending", False):
                        continue
                    threshold = self.prev4[code][d]
                    if not _finite(threshold) or not _finite(self.low[i, d]) or not _finite(self.open[i, d]):
                        continue
                    if float(self.low[i, d]) >= float(threshold):
                        continue
                    if self._is_open_limit(code, i, d, "down"):
                        events.append({"date": date, "code": code, "event": "intraday_sell_blocked_limit_down"})
                        continue
                    raw_fill = min(float(self.open[i, d]), float(threshold))
                    fill = raw_fill * (1.0 - scenario.slippage)
                    gross = p["qty"] * fill
                    fee = gross * scenario.fee_sell
                    cash += gross - fee
                    sell_gross += gross
                    pnl = gross - fee - p["entry_cost"]
                    trades.append({
                        "code": code, "board": p["board"], "slot": p["slot"],
                        "signal_date": p["signal_date"], "entry_date": p["entry_date"], "exit_date": date,
                        "qty": p["qty"], "entry_price": p["entry_price"], "exit_price": fill,
                        "entry_gross": p["entry_gross"], "entry_fee": p["entry_fee"],
                        "exit_gross": gross, "exit_fee": fee, "net_pnl": pnl,
                        "net_return_pct": pnl / p["entry_cost"] * 100.0,
                        "holding_sessions": d - p["entry_idx"],
                        "holding_calendar_days": (pd.Timestamp(date) - pd.Timestamp(p["entry_date"])).days,
                        "exit_reason": "intraday_break_prev4_mean_daily_approx",
                        "entry_day_amount": p["entry_day_amount"],
                        "entry_amount_participation_pct": p["entry_participation_pct"],
                    })
                    del positions[code]

            # 开盘总权益：停牌持仓用上一有效收盘估值。
            open_mv = 0.0
            for code, p in positions.items():
                i = p["i"]
                mark = self.open[i, d] if _finite(self.open[i, d]) else self.close_ff[i, d - 1]
                open_mv += p["qty"] * float(mark)
            total_cap_open = cash + open_mv
            cap = total_cap_open * SLOT_PCT

            for sig in buys_by_d.get(d, []):
                code = str(sig["code"])
                i = self.ci[code]
                base_ex = {"date": date, "signal_date": sig["signal_date"], "code": code,
                           "board": sig["board"], "original_exec_date": sig["original_exec_date"]}
                if code in positions:
                    exclusions.append(dict(base_ex, reason="already_held_or_bought"))
                    continue
                if len(positions) >= MAX_SLOTS:
                    exclusions.append(dict(base_ex, reason="no_free_slot"))
                    continue
                if not _finite(self.open[i, d]) or not _finite(self.close_ff[i, d - 1]):
                    exclusions.append(dict(base_ex, reason="no_valid_open_or_suspended"))
                    continue
                if self._is_open_limit(code, i, d, "up"):
                    exclusions.append(dict(base_ex, reason="open_limit_up_not_chased"))
                    continue
                exec_amount = float(self.amount[i, d]) if _finite(self.amount[i, d]) else 0.0
                if scenario.min_exec_amount > 0 and exec_amount < scenario.min_exec_amount:
                    exclusions.append(dict(base_ex, reason="below_liquidity_stress_threshold"))
                    continue
                raw_open = float(self.open[i, d])
                protection_price = raw_open * (1.0 + PRICE_PROTECT)
                budget = min(cap, cash)
                qty = int(budget // (protection_price * (1.0 + scenario.fee_buy) * LOT)) * LOT
                if qty <= 0:
                    exclusions.append(dict(base_ex, reason="insufficient_cash_for_one_lot"))
                    continue
                fill = raw_open * (1.0 + scenario.slippage)
                gross = qty * fill
                fee = gross * scenario.fee_buy
                total_cost = gross + fee
                if total_cost > cash + 1e-6 or total_cost > cap + 1e-6:
                    exclusions.append(dict(base_ex, reason="cash_or_slot_cap_check_failed"))
                    continue
                used_slots = {p["slot"] for p in positions.values()}
                free_slots = [s for s in range(1, MAX_SLOTS + 1) if s not in used_slots]
                if not free_slots:
                    exclusions.append(dict(base_ex, reason="no_free_slot"))
                    continue
                slot = free_slots[0]
                cash -= total_cost
                buy_gross += gross
                positions[code] = {
                    "i": i, "qty": qty, "slot": slot, "board": sig["board"],
                    "signal_date": sig["signal_date"], "entry_idx": d, "entry_date": date,
                    "entry_price": fill, "entry_gross": gross, "entry_fee": fee,
                    "entry_cost": total_cost, "exit_pending": False,
                    "entry_day_amount": exec_amount,
                    "entry_participation_pct": gross / exec_amount * 100.0 if exec_amount > 0 else np.nan,
                }
                events.append({"date": date, "code": code, "event": "buy_filled", "qty": qty,
                               "slot": slot, "cost_pct_open_equity": total_cost / total_cap_open * 100.0})

            # 收盘更新离场标记与估值。买入当天只标记，绝不当卖（T+1）。
            market_value = 0.0
            for code, p in positions.items():
                i = p["i"]
                c = self.close[i, d]
                ma5 = self.ma5[code][d]
                if _finite(c) and _finite(ma5) and float(c) < float(ma5):
                    p["exit_pending"] = True
                mark = c if _finite(c) else self.close_ff[i, d]
                market_value += p["qty"] * float(mark)
            equity = cash + market_value
            turnover = 0.5 * (buy_gross + sell_gross) / previous_equity if previous_equity > 0 else 0.0
            daily_rows.append({
                "date": date, "equity": equity, "cash": cash, "market_value": market_value,
                "positions_n": len(positions), "exposure_pct": market_value / equity * 100.0 if equity > 0 else np.nan,
                "buy_gross": buy_gross, "sell_gross": sell_gross,
                "daily_turnover_one_side": turnover,
                "strategy_return": equity / previous_equity - 1.0,
            })
            previous_equity = equity

        daily = pd.DataFrame(daily_rows)
        daily["date"] = pd.to_datetime(daily["date"])
        daily = daily.set_index("date")
        trades_df = pd.DataFrame(trades)
        exclusions_df = pd.DataFrame(exclusions)
        events_df = pd.DataFrame(events)
        open_rows = []
        for code, p in positions.items():
            i = p["i"]
            mark = self.close[i, self.end_i] if _finite(self.close[i, self.end_i]) else self.close_ff[i, self.end_i]
            mv = p["qty"] * float(mark)
            open_rows.append({"code": code, "board": p["board"], "signal_date": p["signal_date"],
                              "entry_date": p["entry_date"], "qty": p["qty"], "entry_price": p["entry_price"],
                              "mark_price": float(mark), "market_value": mv,
                              "unrealized_pnl_after_estimated_exit_fee": mv * (1.0 - scenario.fee_sell) - p["entry_cost"],
                              "exit_pending": p.get("exit_pending", False)})
        open_df = pd.DataFrame(open_rows)

        mkt = self.market_returns.reindex(daily.index).copy()
        if len(mkt):
            # 起点按开盘建仓，基准首日用开盘到收盘；其余为收盘到收盘。
            i = self.start_i
            oc = self.close[:, i].astype(float) / self.open[:, i].astype(float) - 1.0
            oc = oc[np.isfinite(oc) & (np.abs(oc) <= 0.50)]
            mkt.iloc[0] = float(np.mean(oc)) if len(oc) else 0.0
        mkt = mkt.fillna(0.0)
        bench20 = 0.20 * mkt
        prev_exposure = daily["exposure_pct"].shift(1).fillna(0.0) / 100.0
        exposure_matched_ret = prev_exposure * mkt
        daily["benchmark_return"] = mkt
        daily["benchmark_20pct_return"] = bench20
        daily["exposure_matched_return"] = exposure_matched_ret
        daily["strategy_nav"] = daily["equity"]
        daily["benchmark_nav"] = INITIAL_CASH * (1.0 + mkt).cumprod()
        daily["benchmark_20pct_nav"] = INITIAL_CASH * (1.0 + bench20).cumprod()
        daily["exposure_matched_nav"] = INITIAL_CASH * (1.0 + exposure_matched_ret).cumprod()
        daily["strategy_drawdown_pct"] = (daily["strategy_nav"] / daily["strategy_nav"].cummax().clip(lower=INITIAL_CASH) - 1.0) * 100.0

        metrics = _performance(daily["strategy_nav"], INITIAL_CASH, START_DATE, END_DATE, mkt)
        bench_metrics = _performance(daily["benchmark_nav"], INITIAL_CASH, START_DATE, END_DATE)
        bench20_metrics = _performance(daily["benchmark_20pct_nav"], INITIAL_CASH, START_DATE, END_DATE)
        exposure_metrics = _performance(daily["exposure_matched_nav"], INITIAL_CASH, START_DATE, END_DATE)
        years = (pd.Timestamp(END_DATE) - pd.Timestamp(START_DATE)).days / 365.25
        metrics.update({
            "scenario": scenario.name, "label": scenario.label,
            "average_exposure_pct": float(daily["exposure_pct"].mean()),
            "median_exposure_pct": float(daily["exposure_pct"].median()),
            "max_exposure_pct": float(daily["exposure_pct"].max()),
            "average_positions": float(daily["positions_n"].mean()),
            "max_positions": int(daily["positions_n"].max()),
            "flat_days_pct": float((daily["positions_n"] == 0).mean() * 100.0),
            "annualized_one_side_turnover": float(daily["daily_turnover_one_side"].sum() / years),
            "total_buy_value": float(daily["buy_gross"].sum()),
            "total_sell_value": float(daily["sell_gross"].sum()),
            "candidate_signals": int(sum(len(v) for v in buys_by_d.values())),
            "filled_buys": int((events_df.get("event", pd.Series(dtype=str)) == "buy_filled").sum()),
            "excluded_signals": int(len(exclusions_df)),
            "open_positions_at_end": int(len(open_df)),
        })
        if not trades_df.empty:
            pnl = trades_df["net_pnl"]
            tr = trades_df["net_return_pct"]
            top5 = float(pnl.nlargest(5).sum())
            metrics.update({
                "closed_trades": int(len(trades_df)), "trade_win_rate_pct": float((tr > 0).mean() * 100.0),
                "mean_trade_return_pct": float(tr.mean()), "median_trade_return_pct": float(tr.median()),
                "mean_trade_pnl": float(pnl.mean()), "median_trade_pnl": float(pnl.median()),
                "profit_factor": float(pnl[pnl > 0].sum() / abs(pnl[pnl < 0].sum())) if (pnl < 0).any() else np.nan,
                "average_holding_sessions": float(trades_df["holding_sessions"].mean()),
                "median_holding_sessions": float(trades_df["holding_sessions"].median()),
                "largest_win_pct": float(tr.max()), "largest_loss_pct": float(tr.min()),
                "top5_pnl": top5, "top5_pnl_over_net_pnl_pct": top5 / float(pnl.sum()) * 100.0 if pnl.sum() != 0 else np.nan,
                "ex_top5_mean_trade_return_pct": float(trades_df.sort_values("net_return_pct", ascending=False).iloc[5:]["net_return_pct"].mean()) if len(trades_df) > 5 else np.nan,
                "mean_entry_day_amount_million": float(trades_df["entry_day_amount"].mean() / 1e6),
                "median_entry_day_amount_million": float(trades_df["entry_day_amount"].median() / 1e6),
                "max_entry_participation_pct": float(trades_df["entry_amount_participation_pct"].max()),
                **_cluster_bootstrap(trades_df),
            })
        yearly, monthly = _period_table(daily, INITIAL_CASH)
        realized_pnl = float(trades_df["net_pnl"].sum()) if not trades_df.empty else 0.0
        open_unrealized_before_exit_fee = (float((open_df["unrealized_pnl_after_estimated_exit_fee"]
                                                  + open_df["market_value"] * scenario.fee_sell).sum())
                                           if not open_df.empty else 0.0)
        accounting_identity = INITIAL_CASH + realized_pnl + open_unrealized_before_exit_fee
        buy_events = events_df[events_df.get("event", pd.Series(dtype=str)) == "buy_filled"] if not events_df.empty else pd.DataFrame()
        audit = {
            "cash_min": float(daily["cash"].min()),
            "negative_cash": bool((daily["cash"] < -1e-6).any()),
            "max_positions_observed": int(daily["positions_n"].max()),
            "max_slot_cost_pct_open_equity": float(buy_events["cost_pct_open_equity"].max()) if not buy_events.empty else 0.0,
            "t_plus_1_violations": int((pd.to_datetime(trades_df["exit_date"]) <= pd.to_datetime(trades_df["entry_date"])).sum()) if not trades_df.empty else 0,
            "duplicate_daily_buy_fills": int(buy_events.duplicated(["date", "code"]).sum()) if not buy_events.empty else 0,
            "realized_net_pnl": realized_pnl,
            "open_unrealized_before_estimated_exit_fee": open_unrealized_before_exit_fee,
            "accounting_identity_equity": float(accounting_identity),
            "accounting_identity_difference": float(accounting_identity - daily["equity"].iloc[-1]),
        }
        assert not audit["negative_cash"]
        assert audit["max_positions_observed"] <= MAX_SLOTS
        assert audit["max_slot_cost_pct_open_equity"] <= SLOT_PCT * 100.0 + 1e-6
        assert audit["t_plus_1_violations"] == 0
        assert audit["duplicate_daily_buy_fills"] == 0
        assert abs(audit["accounting_identity_difference"]) < 1e-6
        return {"scenario": scenario, "daily": daily, "trades": trades_df, "exclusions": exclusions_df,
                "events": events_df, "open_positions": open_df, "metrics": metrics, "audit": audit,
                "benchmark_metrics": bench_metrics, "benchmark_20pct_metrics": bench20_metrics,
                "exposure_matched_metrics": exposure_metrics, "yearly": yearly, "monthly": monthly}


def _json_safe(obj):
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        return None if not np.isfinite(obj) else float(obj)
    return obj


def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    bt = Backtester()
    scenarios = [
        Scenario("baseline", "基准：实际费率 + 单边10bp滑点"),
        Scenario("zero_cost_diagnostic", "零成本诊断（非可交易结果）", fee_buy=0.0, fee_sell=0.0, slippage=0.0),
        Scenario("cost_5bp", "实际费率 + 单边5bp滑点", slippage=0.0005),
        Scenario("cost_20bp", "压力：实际费率 + 单边20bp滑点", slippage=0.002),
        Scenario("intraday_exit", "盘中破MA5日线近似 + 单边10bp滑点", exit_mode="intraday_ma5"),
        Scenario("delayed_one_session", "入场延迟一个交易日 + 单边10bp滑点", entry_delay=1),
        Scenario("liquidity_50m", "压力：剔除执行日成交额低于5000万元", min_exec_amount=50_000_000.0),
    ]
    results = []
    baseline = None
    for scenario in scenarios:
        print(f"[backtest] {scenario.name}", flush=True)
        result = bt.run(scenario)
        results.append(result)
        if scenario.name == "baseline":
            baseline = result
    assert baseline is not None
    # 导出主结果。
    baseline["daily"].to_csv(WORK / "daily.csv", encoding="utf-8-sig")
    baseline["trades"].to_csv(WORK / "trades.csv", index=False, encoding="utf-8-sig")
    baseline["exclusions"].to_csv(WORK / "exclusions.csv", index=False, encoding="utf-8-sig")
    baseline["events"].to_csv(WORK / "events.csv", index=False, encoding="utf-8-sig")
    baseline["open_positions"].to_csv(WORK / "open_positions.csv", index=False, encoding="utf-8-sig")
    baseline["yearly"].to_csv(WORK / "yearly_returns.csv", index=False, encoding="utf-8-sig")
    baseline["monthly"].to_csv(WORK / "monthly_returns.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame([r["metrics"] for r in results]).to_csv(WORK / "scenario_metrics.csv", index=False, encoding="utf-8-sig")
    for r in results:
        if r["scenario"].name != "baseline":
            r["trades"].to_csv(WORK / f"trades_{r['scenario'].name}.csv", index=False, encoding="utf-8-sig")
            r["daily"].to_csv(WORK / f"daily_{r['scenario'].name}.csv", encoding="utf-8-sig")

    exclusion_counts = (baseline["exclusions"].groupby("reason").size().sort_values(ascending=False).to_dict()
                        if not baseline["exclusions"].empty else {})
    data_quality = {
        "source": "GM ADJUST_PREV local all-A daily panel",
        "panel_rows": len(bt.codes), "panel_sessions": len(bt.dates),
        "requested_end": END_DATE,
        "excluded_date": "2026-12-23",
        "excluded_date_reason": "only 1 stock has a close; incomplete session",
        "complete_session_2026_12_22_stocks": int(np.isfinite(bt.close[:, bt.end_i]).sum()),
        "market_return_abs_gt_50pct_policy": "excluded from equal-weight benchmark as adjustment/data anomaly",
        "risk_free_rate": 0.0, "annualization_sessions": TRADING_DAYS,
        "price_adjustment": "ADJUST_PREV; adjusted-price portfolio approximation, no separate dividend cash ledger",
    }
    bias_checks = [
        {"item": "PIT / 前视偏差", "status": "PASS_WITH_LIMITATION", "evidence": "T收盘信号、T+1开盘执行；特征仅使用T及以前数据；样本内阈值仍可能过拟合"},
        {"item": "幸存者偏差", "status": "PARTIAL", "evidence": "价格面板含退市股；但概念板块与watchlist为当前快照，历史成员未被完整重建"},
        {"item": "250根K线宇宙", "status": "PASS", "evidence": "信号与板块横截面均按当时历史根数>=250过滤"},
        {"item": "残缺末日数据", "status": "PASS", "evidence": "剔除2026-12-23，仅使用至2026-12-22"},
        {"item": "T+1与100股", "status": "PASS", "evidence": "买入当日不可卖；数量按100股向下取整"},
        {"item": "停牌与涨跌停", "status": "PASS_DAILY_APPROX", "evidence": "无开盘不交易；开盘涨停不买、开盘跌停不卖；主板10%/创业科创20%近似"},
        {"item": "盘中离场精度", "status": "LIMITATION", "evidence": "基准为收盘破线次日开盘；盘中版仅用日线OHLC近似，不能还原真实触发顺序"},
        {"item": "停牌股均线口径", "status": "LIMITATION", "evidence": "日线面板用前收盘填充计算MA5；近期停牌股与实盘按个股实际bar序列计算可能有差异"},
        {"item": "公司行动", "status": "LIMITATION", "evidence": "前复权价格近似，未单独建立分红送股现金与份额台账"},
        {"item": "流动性/冲击成本", "status": "PARTIAL", "evidence": "计入滑点并另做5000万元成交额压力；基准未设参与率硬上限"},
        {"item": "样本外验证", "status": "NOT_PASSED", "evidence": "规则阈值来自历史研究；近三年不是冻结参数后的纯样本外，结论降级为历史假设表现"},
    ]
    pd.DataFrame(bias_checks).to_csv(WORK / "bias_checks.csv", index=False, encoding="utf-8-sig")
    summary = {
        "schema": "sector-rotation-professional-backtest.v1",
        "config": {
            "start": START_DATE, "end": END_DATE, "initial_cash": INITIAL_CASH,
            "max_slots": MAX_SLOTS, "slot_pct": SLOT_PCT, "lot_size": LOT,
            "price_protect": PRICE_PROTECT, "base_fee_buy": FEE_BUY, "base_fee_sell": FEE_SELL,
            "base_slippage_each_side": BASE_SLIPPAGE,
            "schedule_sha256": _sha256(SCHEDULE),
            "script_sha256": _sha256(Path(__file__)),
            "scenarios": [asdict(s) for s in scenarios],
        },
        "baseline": baseline["metrics"],
        "audit": baseline["audit"],
        "scenario_audits": {r["scenario"].name: r["audit"] for r in results},
        "benchmark_equal_weight_all_a": baseline["benchmark_metrics"],
        "benchmark_20pct_equal_weight_80pct_cash": baseline["benchmark_20pct_metrics"],
        "diagnostic_dynamic_exposure_matched": baseline["exposure_matched_metrics"],
        "exclusion_counts": exclusion_counts,
        "data_quality": data_quality,
        "bias_checks": bias_checks,
        "scenario_metrics": [r["metrics"] for r in results],
        "yearly_returns": baseline["yearly"].to_dict("records"),
    }
    (WORK / "summary.json").write_text(json.dumps(_json_safe(summary), ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(_json_safe({"baseline": baseline["metrics"],
                                 "benchmark": baseline["benchmark_metrics"],
                                 "benchmark20": baseline["benchmark_20pct_metrics"],
                                 "exclusions": exclusion_counts,
                                 "yearly": baseline["yearly"].to_dict("records")}),
                    ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
