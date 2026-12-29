# -*- coding: utf-8 -*-
"""主升浪 V0.12 量能维度细化研究（2026-12-29 owner）+ Backtrader 组合复验。

背景（owner）：双良节能 2024-09-24~11-05 案例——触发前量能平平，9/24 后一段时间的
平均量能异常放大（持续放量），随后缩量回踩再启动，主升浪捕捉较好。要求把量能维度
细化为可量化指标并在大样本 / Backtrader 上看整体收益是否提升。

本研究（只读、离线，不改生产）：
  1. 在 V0.9 全量候选买点日上补算「持续放量」特征（信号日 T 可知，无未来数据）：
       · act_ratio      = 触发日 T0 至 min(T, T0+9) 平均成交额 / 触发前 20 日均额
       · pre10_surge    = T0 前 10 日均额 / T0 前 30~10 日均额
       · pre10_vs_base  = T0 前 10 日均额 / T0 前 20 日均额
       · act_vs_early   = 触发后均额 / 触发前早期 20 日均额
  2. 事件层：沿用 V0.9 口径（first per pool / 质量 convdd / comp≥45 合成 comp），
     训练 2018-2022、检验 2023-2026，看新量能筛选是否改善净收益/超额。
  3. Backtrader 组合层：2023-10-11~2026-12-22（comp 正式数据区间），主升浪现行
     规则（5 槽×20%、T+1 开盘买、收盘破 MA10 次日卖、comp<45 清仓、0.26908% 往返成本），
     对比基线 vs act_ratio/pre10_surge 过滤变体的组合收益。
输出：t_io/validation/main_wave_volume_refine_v12_20261229/ 与
      reports/main_wave_volume_refine_20261229/。
"""
from __future__ import annotations

import argparse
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

CAND = ROOT / "t_io" / "validation" / "main_wave_v09_entry_filters_20261228" / "candidates_v09.parquet"
PANEL = ROOT / "t_io" / "validation" / "main_wave_timing_v06_20261228" / "ext_panel_ext_20261225.npz"
COMP_SYN = ROOT / "t_io" / "validation" / "main_wave_v10_comp_history_20261228" / "comp_synth_2018_2026.csv"
COMP_ACT = ROOT / "t_io" / "index_regime" / "composite_temp.json"
OUT_VAL = ROOT / "t_io" / "validation" / "main_wave_volume_refine_v12_20261229"
OUT_REP = ROOT / "reports" / "main_wave_volume_refine_20261229"
SEED = 20261229
COST = 0.0000954 + 0.0005954 + 2 * 0.001   # 0.26908% 往返
FEE_SIDE = COST / 2.0
MAX_SLOTS = 5
SLOT_PCT = 0.20
INIT_CASH = 1_000_000.0
BT_START = "2023-10-11"
BT_END = "2026-12-22"
WARMUP_START = "2023-09-01"
FEED_TOP_K = 5


def _month_ci(vals, months):
    vals = np.asarray(vals, dtype=float)
    months = np.asarray(months, dtype=object)
    ok = np.isfinite(vals)
    vals, months = vals[ok], months[ok]
    if len(vals) == 0:
        return math.nan, math.nan, 0
    codes, uniq = pd.factorize(pd.Series(months))
    M = len(uniq)
    if M < 3:
        return math.nan, math.nan, int(M)
    sums = np.bincount(codes, weights=vals, minlength=M)
    cnts = np.bincount(codes, minlength=M).astype(float)
    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, M, size=(300, M))
    boot = sums[idx].sum(axis=1) / np.maximum(cnts[idx].sum(axis=1), 1e-9)
    boot = boot[np.isfinite(boot)]
    return float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975)), int(M)


def compute_features():
    """给 V0.9 全部候选买点日补算持续放量特征并落盘。"""
    OUT_VAL.mkdir(parents=True, exist_ok=True)
    out_fp = OUT_VAL / "candidates_volume_features.parquet"
    if out_fp.exists():
        return pd.read_parquet(out_fp)
    t0 = time.time()
    df = pd.read_parquet(CAND)
    comp = pd.read_csv(COMP_SYN)
    cm = dict(zip(comp["date"].astype(str), comp["comp_syn"]))
    df["comp_syn"] = df["signal_date"].astype(str).map(cm)
    z = np.load(PANEL, allow_pickle=True)
    dates = [str(x) for x in z["dates"]]
    codes = [str(x) for x in z["codes"]]
    di = {d: i for i, d in enumerate(dates)}
    ci = {c: i for i, c in enumerate(codes)}
    T = len(dates); N = len(codes)
    amt = z["amount"].astype(np.float32)
    amt = np.where(np.isfinite(amt) & (amt > 0), amt, 0.0).astype(np.float64)
    cs = np.concatenate([np.zeros((N, 1)), np.cumsum(amt, axis=1)], axis=1)
    j = np.array([ci.get(str(c), -1) for c in df["code"]], dtype=np.int32)
    t = df["t_idx"].to_numpy(dtype=np.int32)
    t0i = np.array([di.get(str(d), -1) for d in df["trigger_date"]], dtype=np.int32)
    valid = (j >= 0) & (t0i >= 0) & (t > t0i)
    jj = np.where(valid, j, 0)

    def seg_mean(a, b):
        a = np.maximum(a, 0)
        b = np.maximum(b, a)
        width = np.maximum(b - a, 1)
        ok = valid & (b > a)
        out = np.full(len(df), np.nan, dtype=np.float64)
        out[ok] = (cs[jj[ok], b[ok]] - cs[jj[ok], a[ok]]) / width[ok]
        return out

    base20 = seg_mean(t0i - 20, t0i)
    pre10 = seg_mean(t0i - 10, t0i)
    early = seg_mean(t0i - 30, t0i - 10)
    act_end = np.minimum(t, t0i + 9) + 1
    act = seg_mean(t0i, act_end)
    with np.errstate(invalid="ignore", divide="ignore"):
        df["act_ratio"] = (act / base20).astype(np.float32)
        df["pre10_surge"] = (pre10 / early).astype(np.float32)
        df["pre10_vs_base"] = (pre10 / base20).astype(np.float32)
        df["act_vs_early"] = (act / early).astype(np.float32)
    df.to_parquet(out_fp, index=False)
    print(f"[feat] rows={len(df)} saved {out_fp.name} ({time.time()-t0:.1f}s)", flush=True)
    return df


def event_eval(df):
    """事件层预注册过滤评估（V0.9 同口径：first per pool / 训练检验拆分 / 月聚类 bootstrap）。"""
    conv = df["pre_spread_min5_pct"] <= 6.0
    dd = (df["dd_from_peak_pct"] >= -25.0) & (df["dd_from_peak_pct"] <= -8.0)
    A = conv & dd
    A45 = A & (df["comp_syn"] >= 45.0)
    filters = {
        "A_base": A45,
        "A+act>=2": A45 & (df["act_ratio"] >= 2),
        "A+act>=3": A45 & (df["act_ratio"] >= 3),
        "A+act>=5": A45 & (df["act_ratio"] >= 5),
        "A+pre10_surge>=1.5": A45 & (df["pre10_surge"] >= 1.5),
        "A+pre10_surge>=2.0": A45 & (df["pre10_surge"] >= 2.0),
        "A+pre10_vs_base>=1.2": A45 & (df["pre10_vs_base"] >= 1.2),
        "A+pre10_vs_base>=1.5": A45 & (df["pre10_vs_base"] >= 1.5),
        "A+act_vs_early>=3": A45 & (df["act_vs_early"] >= 3),
        "A+act>=3+volmin<=0.6": A45 & (df["act_ratio"] >= 3) & (df["vol_min_v520"] <= 0.6),
        "A+act>=3+buy_v520<=0.8": A45 & (df["act_ratio"] >= 3) & (df["buy_v520"] <= 0.8),
    }
    rows = []
    for name, mask in filters.items():
        sub = df[mask].sort_values(["pool_id", "t_idx"]).drop_duplicates("pool_id", keep="first")
        for split, s in (("train_2018_2022", sub[sub["entry_year"] <= 2022]),
                         ("test_2023_2026", sub[sub["entry_year"] >= 2023]),
                         ("all", sub)):
            if len(s) == 0:
                continue
            r = {"filter": name, "split": split, "n": int(len(s)),
                 "mean_net40_pct": round(float(s["net_f40"].mean()), 2),
                 "median_net40_pct": round(float(s["net_f40"].median()), 2),
                 "mean_ex40_pct": round(float(s["ex_f40_pct"].mean()), 2),
                 "win40_pct": round(float((s["net_f40"] > 0).mean() * 100.0), 1)}
            lo, hi, nm = _month_ci(s["ex_f40_pct"].to_numpy(), s["entry_date"].astype(str).str[:7].to_numpy())
            r.update({"ex40_ci_lo": round(lo, 2) if np.isfinite(lo) else None,
                      "ex40_ci_hi": round(hi, 2) if np.isfinite(hi) else None, "months": nm})
            rows.append(r)
    ev = pd.DataFrame(rows)
    ev.to_csv(OUT_VAL / "event_filter_eval.csv", index=False, encoding="utf-8-sig")
    return ev


# ---------------- Backtrader 组合复验 ----------------
class MainWavePortfolio(bt.Strategy):
    params = dict(
        signals_by_date=None,    # signal_date -> [ {code, ...}, ... ]（按生产优先级排序）
        comp_map=None,           # date -> comp
        start_date=BT_START, end_date=BT_END,
        max_slots=MAX_SLOTS, slot_pct=SLOT_PCT, fee_side=FEE_SIDE,
    )

    def __init__(self):
        self.code_to_data = {str(d._name): d for d in self.datas}
        self.held = set()
        self.pending_buy = set()
        self.pending_sell = set()
        self.buy_meta = {}
        self.order_meta = {}
        self.daily = []
        self.fills = []
        self.closed = []

    def _comp(self, date):
        try:
            v = self.p.comp_map.get(date)
            return None if v is None else float(v)
        except Exception:
            return None

    def next(self):
        d = self.datas[0].datetime.date(0).isoformat()
        comp = self._comp(d)
        # 记录市值/权益
        self.daily.append({"date": d, "equity": round(float(self.broker.getvalue()), 2),
                           "cash": round(float(self.broker.getcash()), 2),
                           "n_pos": len(self.held)})
        if d < self.p.start_date or d > self.p.end_date:
            return
        # 1) 卖出信号（次日开盘执行）：comp<45 清仓；或收盘破 MA10
        if comp is not None and comp < 45.0:
            for code in list(self.held):
                if code in self.pending_sell:
                    continue
                data = self.code_to_data.get(code)
                if data is None:
                    continue
                pos = self.getposition(data).size
                if pos > 0:
                    self.sell(data=data, size=pos)
                    self.pending_sell.add(code)
        else:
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
        # 2) 买入信号（signal_date == d → 次日开盘买入）
        sigs = (self.p.signals_by_date or {}).get(d) or []
        if not sigs or (comp is not None and comp < 45.0):
            return
        # 先卖后买：可用槽位 = 5 - (现有持仓 - 已挂待卖)
        held_after_sell = [c for c in self.held if c not in self.pending_sell]
        free = int(self.p.max_slots) - len(held_after_sell) - len(self.pending_buy)
        if free <= 0:
            return
        equity = float(self.broker.getvalue())
        cash = float(self.broker.getcash())
        for sig in sigs:
            if free <= 0:
                break
            code = str(sig.get("code") or "").split("_")[0]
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
            qty = int(math.floor(budget / (limit_px * (1.0 + 0.0000954)) / 100.0)) * 100
            if qty <= 0:
                continue
            ordr = self.buy(data=data, size=qty)
            self.order_meta[int(ordr.ref)] = {"code": code, "signal_date": d, "qty": qty}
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
                                   "price": round(price, 4), "commission": round(comm, 2)})
            else:
                self.pending_sell.discard(code)
                qty_left = self.getposition(order.data).size
                if qty_left <= 0:
                    self.held.discard(code)
                self.fills.append({"date": dt, "code": code, "side": "SELL", "qty": size,
                                   "price": round(price, 4), "commission": round(comm, 2)})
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
        "closed_trades": len(closed), "win_rate_pct": round(len(win) / len(closed) * 100.0, 1) if closed else None,
        "mean_pnlcomm": round(float(np.mean([t["pnlcomm"] for t in closed])), 2) if closed else None,
        "flat_days_pct": round(sum(1 for d in daily if d["n_pos"] == 0) / len(daily) * 100.0, 1),
    }


def run_backtrader(df, ev):
    OUT_REP.mkdir(parents=True, exist_ok=True)
    OUT_VAL.mkdir(parents=True, exist_ok=True)
    # 正式 comp（2023-10-11 起）
    raw = json.loads(COMP_ACT.read_text(encoding="utf-8"))
    comp_map = {str(k)[:10]: float(v["comp"]) for k, v in raw.items()
                if isinstance(v, dict) and v.get("comp") is not None}
    # 主升浪现行口径候选：质量 convdd & comp>=45 & entry 在回测窗口
    conv = df["pre_spread_min5_pct"] <= 6.0
    dd = (df["dd_from_peak_pct"] >= -25.0) & (df["dd_from_peak_pct"] <= -8.0)
    base = df[conv & dd & df["comp"].notna() & (df["comp"] >= 45.0)].copy()
    base = base[(base["entry_date"] >= BT_START) & (base["entry_date"] <= BT_END)]
    base = base.sort_values(["signal_date", "days_since_trig", "code"])
    variants_all = {
        "base": base,
        "act_ratio>=3": base[base["act_ratio"] >= 3.0],
        "pre10_surge>=1.5": base[base["pre10_surge"] >= 1.5],
        "act>=3&volmin<=0.6": base[(base["act_ratio"] >= 3.0) & (base["vol_min_v520"] <= 0.6)],
    }
    wanted = [x.strip() for x in str(getattr(run_backtrader, "variants", "base,act>=3&volmin<=0.6")).split(",") if x.strip()]
    variants = {k: variants_all[k] for k in wanted if k in variants_all}
    # 每日信号去重（同代码同日取 days_since_trig 靠前）& 只取前 K 个不同代码（生产 5 槽最多买 5 只）
    sigs_by_var = {}
    all_codes = set()
    for name, sub in variants.items():
        by = {}
        for d, g in sub.groupby("signal_date"):
            arr, seen = [], set()
            for r in g.itertuples():
                if r.code in seen:
                    continue
                seen.add(r.code)
                arr.append({"code": r.code, "days_since_trig": int(r.days_since_trig)})
                if len(arr) >= FEED_TOP_K:
                    break
            by[str(d)] = arr
            all_codes.update(x["code"] for x in arr)
        sigs_by_var[name] = by
    print(f"[bt] variants={list(variants)} feeds={len(all_codes)}", flush=True)
    # 构建面板 feeds（warmup from 2023-06-01 供 MA10 计算）
    z = np.load(PANEL, allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]])
    codes = [str(x) for x in z["codes"]]
    ci = {c: i for i, c in enumerate(codes)}
    sel_t = np.where((dates >= WARMUP_START) & (dates <= BT_END))[0]
    cal = dates[sel_t]
    # ⚠️ npz 每次 z[key] 都会重新解压整个数组：必须先一次性取出，不能放在循环里
    full_o = np.asarray(z["open"], dtype=float)
    full_h = np.asarray(z["high"], dtype=float)
    full_l = np.asarray(z["low"], dtype=float)
    full_c = np.asarray(z["close"], dtype=float)
    full_v = np.asarray(z["volume"], dtype=float)
    bars = {}
    for code in sorted(all_codes):
        j = ci.get(code)
        if j is None:
            continue
        o = full_o[j, sel_t]
        h = full_h[j, sel_t]
        l = full_l[j, sel_t]
        c = full_c[j, sel_t]
        v = full_v[j, sel_t]
        dfb = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": v},
                           index=pd.to_datetime(cal))
        if not np.isfinite(dfb["close"].to_numpy(dtype=float)).any():
            continue
        for col in ("open", "high", "low", "close"):
            dfb[col] = pd.to_numeric(dfb[col], errors="coerce").ffill().bfill()
        dfb["volume"] = pd.to_numeric(dfb["volume"], errors="coerce").fillna(0.0).clip(lower=0.0)
        bars[code] = dfb
    print(f"[bt] bars={len(bars)} cals={len(cal)}", flush=True)
    summary = []
    for name, by in sigs_by_var.items():
        t0 = time.time()
        cerebro = bt.Cerebro(stdstats=False)
        cerebro.broker.setcash(INIT_CASH)
        cerebro.broker.setcommission(commission=FEE_SIDE)
        for code in sorted(bars):
            d = bt.feeds.PandasData(dataname=bars[code], name=code,
                                    open="open", high="high", low="low", close="close",
                                    volume="volume", openinterest=None)
            cerebro.adddata(d, name=code)
        cerebro.addstrategy(MainWavePortfolio, signals_by_date=by, comp_map=comp_map,
                            start_date=BT_START, end_date=BT_END,
                            max_slots=MAX_SLOTS, slot_pct=SLOT_PCT, fee_side=FEE_SIDE)
        res = cerebro.run()
        strat = res[0]
        m = _metrics(strat.daily, strat.closed, INIT_CASH, BT_START, BT_END)
        m.update({"variant": name, "signals_total": sum(len(v) for v in by.values()),
                  "signal_days": len(by), "feeds": len(bars)})
        summary.append(m)
        od = OUT_VAL / f"bt_{name.replace('>=', 'ge').replace('&', '_').replace('<', 'lt').replace('=', '')}"
        od.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(strat.fills).to_csv(od / "fills.csv", index=False, encoding="utf-8-sig")
        pd.DataFrame(strat.closed).to_csv(od / "closed_trades.csv", index=False, encoding="utf-8-sig")
        pd.DataFrame(strat.daily).to_csv(od / "daily_equity.csv", index=False, encoding="utf-8-sig")
        (od / "result.json").write_text(json.dumps({"metrics": m, "closed_trades": strat.closed},
                                                   ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"[bt] {name} done ({time.time()-t0:.1f}s) {m}", flush=True)
    sdf = pd.DataFrame(summary)
    sdf.to_csv(OUT_REP / "bt_variant_summary.csv", index=False, encoding="utf-8-sig")
    return sdf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-bt", action="store_true")
    ap.add_argument("--variants", default="base,act>=3&volmin<=0.6")
    a = ap.parse_args()
    run_backtrader.variants = a.variants
    OUT_VAL.mkdir(parents=True, exist_ok=True)
    OUT_REP.mkdir(parents=True, exist_ok=True)
    df = compute_features()
    ev = event_eval(df)
    print(ev.to_string(), flush=True)
    if not a.skip_bt:
        sdf = run_backtrader(df, ev)
        print(sdf.to_string(), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
