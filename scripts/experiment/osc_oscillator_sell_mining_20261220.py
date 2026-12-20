# -*- coding: utf-8 -*-
"""OSC 卖侧震荡指标挖掘（2026-12-20，探索性研究，不改生产）。

目标：在现行 OSC 生产卖出引擎（早盘 pop + 14:50 SL5/到期）基础上，挖掘
5 分钟级别震荡指标（RSI / KDJ / Stochastic RSI / CCI / WR / BIAS / MFI /
Bollinger %B / ROC）的超买衰竭卖点；信号在 5 分钟棒收盘形成，下一棒 open
记反事实成交，未触发则回退当日真实 A 退出。

数据：生产账本 t_io/state/weak_strong_book/positions.json 中结构化闭合交易；
      本地 5 分钟缓存 t_io/cache/tushare_mins/*_5min.json（只读）。
边界：只写 t_io/validation/osc_oscillator_sell_mining_20261220/；不调网关、
      不改生产参数/账本；全部 5 分钟棒缺失的交易整笔剔除，绝不补价。
"""
from __future__ import annotations

import json
import math
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.indicators import wilder_rsi  # noqa: E402

BOOK_DIR = ROOT / "t_io" / "state" / "weak_strong_book"
MINS_DIR = ROOT / "t_io" / "cache" / "tushare_mins"
CAL_FP = ROOT / "t_io" / "cache" / "daily_kline" / "index_sh000001.json"
OUT = ROOT / "t_io" / "validation" / "osc_oscillator_sell_mining_20261220"
COST = 0.0006908
IMPACT20 = 0.0020
MIN_CHANGED = 5
MIN_CHANGED_DAYS = 3


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def suffix(code):
    if str(code).startswith(("6", "9")):
        return ".SH"
    if str(code).startswith(("4", "8")):
        return ".BJ"
    return ".SZ"


def calendar_days():
    p = read_json(CAL_FP, {}) or {}
    return sorted({str(r.get("date"))[:10] for r in p.get("rows") or [] if r.get("date")})


def expected_times(pop_day=False):
    morning = ([f"09:{m:02d}" for m in range(35, 60, 5)]
               + [f"10:{m:02d}" for m in range(0, 60, 5)]
               + [f"11:{m:02d}" for m in range(0, 31, 5)])
    if pop_day:
        return morning[:6]          # 09:35..10:00
    afternoon = ([f"13:{m:02d}" for m in range(5, 60, 5)]
                 + [f"14:{m:02d}" for m in range(0, 51, 5)])
    return morning + afternoon


def load_trades():
    book = read_json(BOOK_DIR / "positions.json", {}) or {}
    rows, invalid = [], []
    for code, rec in (book.get("closed") or {}).items():
        ed = str(rec.get("entry_date") or "")
        xd = str(rec.get("exit_date") or "")
        rsn = str(rec.get("exit_reason") or "")
        try:
            ep = float(rec.get("entry_price") or 0)
            xp = float(rec.get("exit_price") or 0)
        except (TypeError, ValueError):
            ep = xp = 0.0
        base = {"code": str(code), "entry_date": ed, "exit_date": xd,
                "reason": rsn, "entry_price": ep, "exit_price": xp,
                "board": rec.get("board") or "", "temp": rec.get("temp"),
                "dev20": rec.get("dev20")}
        if not (ed and xd and ep > 0 and xp > 0 and rsn in
                ("pop_sell", "sl5_deep", "horizon_expired")):
            invalid.append({**base, "invalid_reason": "structured_fields"})
            continue
        base.update(a_net=xp / ep - 1.0 - COST, qty=int(rec.get("qty") or 0))
        rows.append(base)
    return rows, invalid


def compute_features(df):
    """在整段 5 分钟序列上因果计算震荡指标；返回 DataFrame 带 prev_* 列。"""
    df = df.sort_values("time").reset_index(drop=True)
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]
    # RSI
    for n in (6, 12, 14, 24):
        df[f"rsi{n}"] = wilder_rsi(c, n)
    # KDJ(9,3,3)
    ll = l.rolling(9, min_periods=9).min()
    hh = h.rolling(9, min_periods=9).max()
    rsv = ((c - ll) / (hh - ll).replace(0, np.nan) * 100.0).fillna(50.0)
    df["kdj_k"] = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    df["kdj_d"] = df["kdj_k"].ewm(alpha=1 / 3, adjust=False).mean()
    df["kdj_j"] = 3.0 * df["kdj_k"] - 2.0 * df["kdj_d"]
    # Stochastic RSI (14,14,3,3)
    r14 = df["rsi14"]
    rmin = r14.rolling(14, min_periods=14).min()
    rmax = r14.rolling(14, min_periods=14).max()
    st = ((r14 - rmin) / (rmax - rmin).replace(0, np.nan) * 100.0).fillna(50.0)
    df["srsi_k"] = st.ewm(alpha=1 / 3, adjust=False).mean()
    df["srsi_d"] = df["srsi_k"].ewm(alpha=1 / 3, adjust=False).mean()
    # CCI
    tp = (h + l + c) / 3.0
    for n in (14, 20):
        ma = tp.rolling(n, min_periods=n).mean()
        md = tp.rolling(n, min_periods=n).apply(
            lambda x: float(np.mean(np.abs(x - np.mean(x)))), raw=True)
        df[f"cci{n}"] = (tp - ma) / (0.015 * md.replace(0, np.nan))
    # Williams %R14
    hh14 = h.rolling(14, min_periods=14).max()
    ll14 = l.rolling(14, min_periods=14).min()
    df["wr14"] = (hh14 - c) / (hh14 - ll14).replace(0, np.nan) * -100.0
    # BIAS
    for n in (6, 12, 24):
        ma = c.rolling(n, min_periods=n).mean()
        df[f"bias{n}"] = (c / ma - 1.0) * 100.0
    # MFI14
    mf = tp * v
    pos = mf.where(tp > tp.shift(1), 0.0)
    neg = mf.where(tp < tp.shift(1), 0.0)
    pos_s = pos.rolling(14, min_periods=14).sum()
    neg_s = neg.rolling(14, min_periods=14).sum()
    mfr = pos_s / neg_s.replace(0, np.nan)
    df["mfi14"] = 100.0 - 100.0 / (1.0 + mfr)
    df["mfi14"] = df["mfi14"].where(mfr.notna(), np.where(pos_s > 0, 100.0, 50.0))
    # ROC
    for n in (5, 10):
        df[f"roc{n}"] = c.pct_change(n) * 100.0
    # Bollinger %B / zscore (20,2)
    ma20 = c.rolling(20, min_periods=20).mean()
    sd20 = c.rolling(20, min_periods=20).std(ddof=0)
    df["bb_pctb"] = (c - (ma20 - 2.0 * sd20)) / (4.0 * sd20.replace(0, np.nan))
    df["bb_z"] = (c - ma20) / sd20.replace(0, np.nan)
    feat_cols = ["rsi6", "rsi12", "rsi14", "rsi24", "kdj_k", "kdj_d", "kdj_j",
                 "srsi_k", "srsi_d", "cci14", "cci20", "wr14", "bias6", "bias12",
                 "bias24", "mfi14", "roc5", "roc10", "bb_pctb", "bb_z"]
    for col in feat_cols:
        df["prev_" + col] = df[col].shift(1)
    return df


def load_code_bars(code):
    fp = MINS_DIR / f"{code}{suffix(code)}_5min.json"
    if not fp.exists():
        return None
    raw = read_json(fp, {}) or {}
    rows = []
    for item in raw.get("rows") or []:
        try:
            t = str(item.get("time") or "")[:16]
            o, hi, lo, cl = (float(item[k]) for k in ("open", "high", "low", "close"))
            vol = float(item.get("volume") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if len(t) != 16 or min(o, hi, lo, cl) <= 0 or hi < lo or vol < 0:
            continue
        rows.append({"time": t, "open": o, "high": hi, "low": lo, "close": cl,
                     "volume": vol})
    if not rows:
        return None
    df = compute_features(pd.DataFrame(rows))
    return df


def build_events(trades, cal):
    idx = {d: i for i, d in enumerate(cal)}
    by_code = {}
    valid, invalid = [], []
    event_rows = []
    for tid, tr in enumerate(trades):
        code = tr["code"]
        if code not in by_code:
            by_code[code] = load_code_bars(code)
        df = by_code[code]
        ed, xd, rsn = tr["entry_date"], tr["exit_date"], tr["reason"]
        if df is None or ed not in idx or xd not in idx:
            invalid.append({**tr, "invalid_reason": "no_5min_or_calendar"})
            continue
        by_time = {r["time"]: r for r in df.to_dict("records")}
        recs = df.to_dict("records")
        pos = {r["time"]: i for i, r in enumerate(recs)}
        # 覆盖检查（全部 expected 5min 棒）
        missing = []
        for di in range(idx[ed] + 1, idx[xd] + 1):
            day = cal[di]
            pop = rsn == "pop_sell" and day == xd
            for hhmm in expected_times(pop):
                if f"{day} {hhmm}" not in by_time:
                    missing.append(f"{day} {hhmm}")
        if missing:
            invalid.append({**tr, "invalid_reason": "missing_5min",
                            "missing_n": len(missing), "missing_first": missing[0]})
            continue
        valid.append({**tr, "trade_id": tid})
        peak_high = tr["entry_price"]
        seq = 0
        first_held_day = cal[idx[ed] + 1]
        held_recs = [r for r in recs
                     if first_held_day <= r["time"][:10] <= xd]
        hp = 0
        # 按时间顺序生成事件；峰值用持有期所有已出现棒 high（含所有中间棒）
        for di in range(idx[ed] + 1, idx[xd] + 1):
            day = cal[di]
            held = di - idx[ed]
            pop_day = rsn == "pop_sell" and day == xd
            exp = expected_times(pop_day)
            for j, hhmm in enumerate(exp[:-1]):
                t = f"{day} {hhmm}"
                nt = f"{day} {exp[j + 1]}"
                cur = by_time[t]
                nxt = by_time[nt]
                while hp < len(held_recs) and held_recs[hp]["time"] <= t:
                    peak_high = max(peak_high, held_recs[hp]["high"])
                    hp += 1
                pi = pos[t]
                pct_ret = cur["close"] / tr["entry_price"] - 1.0
                peak_ret = peak_high / tr["entry_price"] - 1.0
                next_open = nxt["open"]
                nxt_net = next_open / tr["entry_price"] - 1.0 - COST
                delta_pp = 100.0 * (nxt_net - tr["a_net"])
                # 短周期前瞻（同日内，从下一棒 open 起算）
                fwd3 = fwd6 = None
                if pi + 3 < len(recs) and recs[pi + 3]["time"][:10] == day:
                    fwd3 = recs[pi + 3]["close"] / next_open - 1.0
                if pi + 6 < len(recs) and recs[pi + 6]["time"][:10] == day:
                    fwd6 = recs[pi + 6]["close"] / next_open - 1.0
                row = {
                    "trade_id": tid, "code": code, "entry_date": ed,
                    "exit_date": xd, "reason": rsn, "board": tr["board"],
                    "entry_price": tr["entry_price"], "a_net": tr["a_net"],
                    "time": t, "day": day, "clock": hhmm, "held_day": held,
                    "seq": seq, "next_time": nt, "next_open": next_open,
                    "cur_close": cur["close"], "cur_ret": pct_ret,
                    "peak_ret": peak_ret, "peak_high": peak_high,
                    "next_net": nxt_net, "delta_next_pp": delta_pp,
                    "fwd3": fwd3, "fwd6": fwd6,
                    "bar_ret_next": next_open / cur["close"] - 1.0,
                }
                for col in ("rsi6", "rsi12", "rsi14", "rsi24", "kdj_k", "kdj_d",
                            "kdj_j", "srsi_k", "srsi_d", "cci14", "cci20", "wr14",
                            "bias6", "bias12", "bias24", "mfi14", "roc5", "roc10",
                            "bb_pctb", "bb_z"):
                    row[col] = float(cur[col]) if cur[col] == cur[col] else np.nan
                    pv = cur["prev_" + col]
                    row["prev_" + col] = float(pv) if pv == pv else np.nan
                event_rows.append(row)
                seq += 1
    ev = pd.DataFrame(event_rows).sort_values(["trade_id", "seq"]).reset_index(drop=True)
    return valid, invalid, ev, by_code


def gen_rules():
    rules = []

    def add(name, family, conds, profit_min=None, peak_min=None, window=None):
        rules.append({"name": name, "family": family, "conds": conds,
                      "profit_min": profit_min, "peak_min": peak_min,
                      "window": window})

    def ge_turn(col, thr):
        return {"col": col, "op": "ge_turn", "thr": float(thr)}

    def cross_down(col, thr):
        return {"col": col, "op": "cross_down", "thr": float(thr)}

    for col in ("rsi6", "rsi12", "rsi14", "rsi24"):
        for thr in (60, 65, 70, 75, 80, 85):
            add(f"{col}_ge{thr}_turn", "rsi", [ge_turn(col, thr)])
        for thr in (60, 65, 70, 75, 80):
            add(f"{col}_cross_down{thr}", "rsi", [cross_down(col, thr)])
    for thr in (80, 90, 100, 110, 120):
        add(f"kdj_j_ge{thr}_turn", "kdj", [ge_turn("kdj_j", thr)])
    for thr in (70, 80, 85, 90):
        add(f"kdj_k_ge{thr}_turn", "kdj", [ge_turn("kdj_k", thr)])
    for thr in (60, 70, 80):
        add(f"kdj_dead_high{thr}", "kdj",
            [{"col": "kdj_k", "op": "dead_cross", "thr": float(thr)}])
    for thr in (70, 80, 90):
        add(f"srsi_k_ge{thr}_turn", "stochrsi", [ge_turn("srsi_k", thr)])
    for thr in (70, 80):
        add(f"srsi_dead_high{thr}", "stochrsi",
            [{"col": "srsi_k", "op": "srsi_dead", "thr": float(thr)}])
    for col in ("cci14", "cci20"):
        for thr in (80, 100, 120, 150, 200):
            add(f"{col}_ge{thr}_turn", "cci", [ge_turn(col, thr)])
        for thr in (80, 100, 120, 150):
            add(f"{col}_cross_down{thr}", "cci", [cross_down(col, thr)])
    for thr in (-30, -20, -10):
        add(f"wr14_ge{thr}_turn", "wr", [ge_turn("wr14", thr)])
        add(f"wr14_cross_down{thr}", "wr", [cross_down("wr14", thr)])
    for col in ("bias6", "bias12", "bias24"):
        for thr in (2, 3, 5, 8, 10, 15):
            add(f"{col}_ge{thr}_turn", "bias", [ge_turn(col, thr)])
        for thr in (2, 3, 5, 8, 10):
            add(f"{col}_cross_down{thr}", "bias", [cross_down(col, thr)])
    for thr in (70, 80, 85, 90):
        add(f"mfi14_ge{thr}_turn", "mfi", [ge_turn("mfi14", thr)])
    for thr in (70, 80, 85):
        add(f"mfi14_cross_down{thr}", "mfi", [cross_down("mfi14", thr)])
    for thr in (0.8, 1.0, 1.05, 1.1):
        add(f"bb_pctb_ge{thr}_turn", "bb", [ge_turn("bb_pctb", thr)])
    for thr in (1.5, 2.0, 2.5, 3.0):
        add(f"bb_z_ge{thr}_turn", "bb", [ge_turn("bb_z", thr)])
    for col in ("roc5", "roc10"):
        for thr in (2, 3, 5, 8, 10):
            add(f"{col}_ge{thr}_turn", "roc", [ge_turn(col, thr)])
        for thr in (2, 3, 5, 8):
            add(f"{col}_cross_down{thr}", "roc", [cross_down(col, thr)])
    return rules


def _cond_mask(ev, cond):
    col = cond["col"]
    cur = ev[col].to_numpy(dtype=float)
    prev = ev["prev_" + col].to_numpy(dtype=float)
    op, thr = cond["op"], cond["thr"]
    if op == "ge_turn":
        return (cur >= thr) & (cur < prev)
    if op == "cross_down":
        return (prev >= thr) & (cur < thr)
    if op == "dead_cross":
        k = ev["kdj_k"].to_numpy(dtype=float)
        d = ev["kdj_d"].to_numpy(dtype=float)
        pk = ev["prev_kdj_k"].to_numpy(dtype=float)
        pd_ = ev["prev_kdj_d"].to_numpy(dtype=float)
        return (pk >= pd_) & (k < d) & (pk >= thr)
    if op == "srsi_dead":
        k = ev["srsi_k"].to_numpy(dtype=float)
        d = ev["srsi_d"].to_numpy(dtype=float)
        pk = ev["prev_srsi_k"].to_numpy(dtype=float)
        pd_ = ev["prev_srsi_d"].to_numpy(dtype=float)
        return (pk >= pd_) & (k < d) & (pk >= thr)
    raise ValueError(op)


def filter_mask(ev, rule):
    m = np.ones(len(ev), dtype=bool)
    for c in rule.get("conds") or []:
        m &= _cond_mask(ev, c)
    if rule.get("profit_min") is not None:
        m &= ev["cur_ret"].to_numpy(dtype=float) >= float(rule["profit_min"])
    if rule.get("peak_min") is not None:
        m &= ev["peak_ret"].to_numpy(dtype=float) >= float(rule["peak_min"])
    win = rule.get("window")
    if win == "am":
        m &= ev["clock"].astype(str).str[:5].to_numpy() <= "11:30"
    elif win == "before10":
        m &= ev["clock"].astype(str).str[:5].to_numpy() < "10:00"
    elif win == "d1":
        m &= ev["held_day"].to_numpy(dtype=int) == 1
    elif win == "d2plus":
        m &= ev["held_day"].to_numpy(dtype=int) >= 2
    return m


def tstat(vals):
    a = np.asarray([float(v) for v in vals if v is not None and math.isfinite(float(v))])
    if len(a) < 3:
        return None
    sd = float(a.std(ddof=1))
    return float(a.mean() / (sd / math.sqrt(len(a)))) if sd > 0 else None


def metrics_for(deltas, trades, changed_mask):
    """deltas 与 trades 按顺序对齐（未改变交易 delta=0）。"""
    d = np.asarray(deltas, dtype=float)
    if len(d) == 0:
        return {"n": 0}
    by_exit = defaultdict(list)
    for dd, tr in zip(d, trades):
        by_exit[tr["exit_date"]].append(float(dd))
    day_deltas = [float(np.mean(by_exit[k])) for k in sorted(by_exit)]
    changed = d[np.asarray(changed_mask, dtype=bool)]
    return {
        "n": int(len(d)),
        "changed_n": int(len(changed)),
        "changed_days": int(len({tr["exit_date"] for tr, ch in zip(trades, changed_mask) if ch})),
        "delta_mean_pp": float(d.mean()),
        "delta_median_pp": float(np.median(d)),
        "delta_min_pp": float(d.min()),
        "delta_max_pp": float(d.max()),
        "changed_mean_pp": float(changed.mean()) if len(changed) else None,
        "improved_n": int((changed > 0).sum()),
        "worsened_n": int((changed < 0).sum()),
        "naive_t": tstat(d),
        "cluster_days": len(day_deltas),
        "cluster_t": tstat(day_deltas),
        "delta20bp_mean_pp": float(np.mean([x - (100 * IMPACT20 if ch else 0.0)
                                           for x, ch in zip(d, changed_mask)])),
        "delta_remove_max_pp": float(np.mean(np.sort(d)[:-1])) if len(d) > 1 else float(d[0]),
        "pop_changed_n": int(sum(1 for tr, ch in zip(trades, changed_mask)
                                  if ch and tr["reason"] == "pop_sell")),
        "nonpop_changed_n": int(sum(1 for tr, ch in zip(trades, changed_mask)
                                    if ch and tr["reason"] != "pop_sell")),
    }


def eval_rule(ev, trades, rule):
    m = filter_mask(ev, rule)
    if not m.any():
        return None, []
    sub = ev.loc[m, ["trade_id", "seq", "time", "next_open", "entry_price", "a_net"]]
    first = sub.drop_duplicates("trade_id", keep="first")
    changed_ids = set(int(x) for x in first["trade_id"].tolist())
    deltas = []
    details = []
    for tid, tr in enumerate(trades):
        if tid in changed_ids:
            row = first.loc[first["trade_id"] == tid].iloc[0]
            nxt_net = float(row["next_open"]) / tr["entry_price"] - 1.0 - COST
            delta = 100.0 * (nxt_net - tr["a_net"])
            deltas.append(delta)
            details.append({"code": tr["code"], "entry_date": tr["entry_date"],
                            "exit_date": tr["exit_date"], "reason": tr["reason"],
                            "signal_time": str(row["time"]), "delta_pp": delta,
                            "a_net": tr["a_net"], "next_net": nxt_net})
        else:
            deltas.append(0.0)
    changed_mask = [i in changed_ids for i in range(len(trades))]
    return metrics_for(deltas, trades, changed_mask), details


def event_feature_stats(ev):
    """事件级：各基础触发条件下，下一棒卖出 vs A 的 delta、短周期前瞻。"""
    out = []
    base_rules = gen_rules()
    for rule in base_rules:
        if rule["profit_min"] is not None or rule["peak_min"] is not None or rule["window"] is not None:
            continue
        m = filter_mask(ev, rule)
        sub = ev.loc[m]
        if len(sub) < 20:
            continue
        out.append({
            "rule": rule["name"], "family": rule["family"], "events": int(len(sub)),
            "trades": int(sub["trade_id"].nunique()),
            "delta_next_mean_pp": float(sub["delta_next_pp"].mean()),
            "delta_next_median_pp": float(sub["delta_next_pp"].median()),
            "fwd3_mean_pct": float(sub["fwd3"].dropna().mean()) * 100 if sub["fwd3"].notna().any() else None,
            "fwd6_mean_pct": float(sub["fwd6"].dropna().mean()) * 100 if sub["fwd6"].notna().any() else None,
            "fwd3_neg_rate": float((sub["fwd3"].dropna() < 0).mean()) if sub["fwd3"].notna().any() else None,
            "delta_t_naive": tstat(sub["delta_next_pp"].tolist()),
        })
    return sorted(out, key=lambda x: x["delta_next_mean_pp"], reverse=True)


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    cal = calendar_days()
    raw_trades, invalid_fields = load_trades()
    valid, invalid_cov, ev, by_code = build_events(raw_trades, cal)
    valid = sorted(valid, key=lambda r: (r["entry_date"], r["code"]))
    # rebuild events order matching sorted valid trades for eval
    # map trade keys -> sorted index
    key_to_new = {(tr["code"], tr["entry_date"]): i for i, tr in enumerate(valid)}
    ev["trade_id"] = [key_to_new[(c, e)] for c, e in zip(ev["code"], ev["entry_date"])]
    ev = ev.sort_values(["trade_id", "seq"]).reset_index(drop=True)
    # trades aligned to trade_id 0..N-1
    trades = valid
    if not trades:
        print("no valid trades")
        return

    entry_dates = sorted({tr["entry_date"] for tr in trades})
    split_idx = len(trades) // 2
    split_date = trades[split_idx]["entry_date"]
    disc_idx = [i for i, tr in enumerate(trades) if tr["entry_date"] < split_date]
    val_idx = [i for i, tr in enumerate(trades) if tr["entry_date"] >= split_date]
    print("valid trades", len(trades), "events", len(ev),
          "split_date", split_date, "disc", len(disc_idx), "val", len(val_idx))

    ev.to_csv(OUT / "events.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(trades).to_csv(OUT / "trades.csv", index=False, encoding="utf-8-sig")

    # ── 固定时间基准（用于检验震荡信号是否只是"早卖"代理）──
    cal_idx = {d: i for i, d in enumerate(cal)}

    def bar_open(code, day, hhmm):
        df = by_code.get(code)
        if df is None:
            return None
        m = df[df["time"] == f"{day} {hhmm}"]
        return float(m.iloc[0]["open"]) if len(m) else None

    def fixed_exit_net(tr, kind):
        """返回固定时间策略净收益；None 表示保持原 A 退出。"""
        di = cal_idx.get(tr["entry_date"])
        if di is None:
            return None
        pop = tr["reason"] == "pop_sell"
        px = None
        if kind == "all_d1_after0935":
            if di + 1 < len(cal):
                px = bar_open(tr["code"], cal[di + 1], "09:40")
        elif kind == "all_d1_after0940":
            if di + 1 < len(cal):
                px = bar_open(tr["code"], cal[di + 1], "09:45")
        elif kind == "all_d1_after0955":
            if di + 1 < len(cal):
                px = bar_open(tr["code"], cal[di + 1], "10:00")
        elif kind == "keep_pop_d1_after0940":
            if not pop and di + 1 < len(cal):
                px = bar_open(tr["code"], cal[di + 1], "09:45")
        elif kind == "keep_pop_d1_after0955":
            if not pop and di + 1 < len(cal):
                px = bar_open(tr["code"], cal[di + 1], "10:00")
        elif kind == "keep_pop_d1_at1000":
            if not pop and di + 1 < len(cal):
                px = bar_open(tr["code"], cal[di + 1], "10:05")
        elif kind == "keep_pop_d2_after0935":
            if not pop and di + 2 < len(cal):
                px = bar_open(tr["code"], cal[di + 2], "09:40")
        elif kind == "keep_pop_d2_at1000":
            if not pop and di + 2 < len(cal):
                px = bar_open(tr["code"], cal[di + 2], "10:05")
        if px is None:
            return tr["a_net"]
        return px / tr["entry_price"] - 1.0 - COST

    baseline_metrics = {}
    for kind in ("all_d1_after0935", "all_d1_after0940", "all_d1_after0955",
                 "keep_pop_d1_after0940", "keep_pop_d1_after0955",
                 "keep_pop_d1_at1000", "keep_pop_d2_after0935", "keep_pop_d2_at1000"):
        nets = [fixed_exit_net(tr, kind) for tr in trades]
        deltas = [100.0 * (net - tr["a_net"]) for net, tr in zip(nets, trades)]
        changed = [abs(d) > 1e-12 for d in deltas]
        baseline_metrics[kind] = {
            "metrics": metrics_for(deltas, trades, changed),
            "nets": nets,
        }
    fixed_early_nets = baseline_metrics["keep_pop_d1_at1000"]["nets"]

    # 事件级统计
    ev_stats = event_feature_stats(ev)
    pd.DataFrame(ev_stats).to_csv(OUT / "event_feature_stats.csv", index=False, encoding="utf-8-sig")

    # 规则网格：基础触发 + 有限过滤（profit/peak/window）
    base_rules = gen_rules()
    all_rules = []
    for r in base_rules:
        # 保持可解释的有限网格：仅对基础规则叠加 3 种利润门槛 / 2 种峰值门槛 / 4 种时间窗
        all_rules.append(r)
        for pm in (0.0, 0.01, 0.02):
            rp = dict(r); rp["profit_min"] = pm; rp["peak_min"] = None; rp["window"] = None
            rp["name"] = r["name"] + f"__ret>={pm}"
            all_rules.append(rp)
        for pk in (0.02, 0.03):
            rp = dict(r); rp["profit_min"] = None; rp["peak_min"] = pk; rp["window"] = None
            rp["name"] = r["name"] + f"__peak>={pk}"
            all_rules.append(rp)
        for win in ("am", "before10", "d1", "d2plus"):
            rp = dict(r); rp["profit_min"] = None; rp["peak_min"] = None; rp["window"] = win
            rp["name"] = r["name"] + f"__win={win}"
            all_rules.append(rp)
    print("rules", len(all_rules))

    results = []
    for ri, rule in enumerate(all_rules):
        m, details = eval_rule(ev, trades, rule)
        if not m:
            continue
        # discovery / validation split metrics
        def sub_metrics(ids):
            d = []
            ch = []
            for i in ids:
                if any(x["code"] == trades[i]["code"] and x["entry_date"] == trades[i]["entry_date"]
                       for x in details):
                    det = next(x for x in details
                               if x["code"] == trades[i]["code"] and x["entry_date"] == trades[i]["entry_date"])
                    d.append(det["delta_pp"]); ch.append(True)
                else:
                    d.append(0.0); ch.append(False)
            return metrics_for(d, [trades[i] for i in ids], ch)
        md = sub_metrics(disc_idx)
        mv = sub_metrics(val_idx)
        results.append({
            "rule": rule["name"], "family": rule["family"],
            "profit_min": rule["profit_min"], "peak_min": rule["peak_min"],
            "window": rule["window"],
            "all": m, "discovery": md, "validation": mv,
            "changed_codes": [x["code"] for x in details],
            "changed_details": details,
        })
    results.sort(key=lambda x: (x["discovery"].get("delta_mean_pp") or -999,
                                x["discovery"].get("changed_n") or 0), reverse=True)
    # flatten CSV
    flat = []
    for r in results:
        row = {"rule": r["rule"], "family": r["family"],
               "profit_min": r["profit_min"], "peak_min": r["peak_min"],
               "window": r["window"]}
        for pref in ("all", "discovery", "validation"):
            for k, v in r[pref].items():
                row[f"{pref}_{k}"] = v
        row["changed_codes"] = "|".join(r["changed_codes"])
        flat.append(row)
    pd.DataFrame(flat).to_csv(OUT / "rules_all.csv", index=False, encoding="utf-8-sig")

    # 候选筛选：同时看全样本与分段，严格标记
    def candidate_filter(r):
        a, d, v = r["all"], r["discovery"], r["validation"]
        return (a["changed_n"] >= MIN_CHANGED
                and a["changed_days"] >= MIN_CHANGED_DAYS
                and a["delta_mean_pp"] > 0
                and (a["cluster_t"] or -999) >= 1.5
                and a["delta_min_pp"] >= -2.0
                and a["delta20bp_mean_pp"] > 0
                and a["delta_remove_max_pp"] > 0
                and d["delta_mean_pp"] > 0
                and v["delta_mean_pp"] > 0
                and d["changed_n"] >= 2 and v["changed_n"] >= 2)
    candidates = [r for r in results if candidate_filter(r)]
    # 发现集 top：按 discovery_mean，且全样本 changed>=3
    top_disc = [r for r in results if r["all"]["changed_n"] >= 3][:40]

    fixed_early = baseline_metrics["keep_pop_d1_at1000"]["metrics"]
    fixed_early_mean = fixed_early["delta_mean_pp"]

    def stress_rule(r):
        det = r["changed_details"]
        ds = [float(x["delta_pp"]) for x in det]
        vals = sorted(ds, reverse=True)
        total = sum(ds)
        n = len(trades)
        by_key = {(x["code"], x["entry_date"]): x for x in det}
        ov_d, ov_ch = [], []
        for i, tr in enumerate(trades):
            d = by_key.get((tr["code"], tr["entry_date"]))
            di = cal_idx.get(tr["entry_date"])
            pre10 = False
            if d and di is not None and di + 1 < len(cal):
                next_day = cal[di + 1]
                pre10 = (d["signal_time"][:10] == next_day
                         and d["signal_time"][11:16] < "10:00")
            if pre10:
                ov_d.append(100.0 * (d["next_net"] - fixed_early_nets[i]))
                ov_ch.append(True)
            else:
                ov_d.append(0.0)
                ov_ch.append(False)
        ovm = metrics_for(ov_d, trades, ov_ch)
        return {
            "changed_mean_pp": float(np.mean(ds)) if ds else None,
            "changed_median_pp": float(np.median(ds)) if ds else None,
            "changed_pos_n": int(sum(1 for x in ds if x > 0)),
            "changed_neg_n": int(sum(1 for x in ds if x < 0)),
            "remove_top1_mean_pp": (total - sum(vals[:1])) / n if n else None,
            "remove_top3_mean_pp": (total - sum(vals[:3])) / n if n else None,
            "remove_top5_mean_pp": (total - sum(vals[:5])) / n if n else None,
            "standalone_vs_fixed_early_pp": (r["all"]["delta_mean_pp"] - fixed_early_mean),
            "overlay_pre10_vs_fixed_early": ovm,
        }

    top_stress = {}
    for r in top_disc[:20] + candidates[:30]:
        top_stress[r["rule"]] = stress_rule(r)

    summary = {
        "schema": "osc-oscillator-sell-mining.v2",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "data": {
            "book": str(BOOK_DIR / "positions.json"),
            "bars": str(MINS_DIR),
            "closed_structured_trades": len(raw_trades),
            "valid_5min_trades": len(trades),
            "invalid_fields": len(invalid_fields),
            "invalid_coverage": len(invalid_cov),
            "events": int(len(ev)),
            "date_range": [min(tr["entry_date"] for tr in trades),
                           max(tr["exit_date"] for tr in trades)],
            "split_date": split_date,
            "discovery_n": len(disc_idx), "validation_n": len(val_idx),
            "reason_counts": dict(Counter(tr["reason"] for tr in trades)),
            "cost_roundtrip": COST, "impact_20bp": IMPACT20,
        },
        "invalid_coverage_sample": invalid_cov[:20],
        "fixed_time_baselines": {k: v["metrics"] for k, v in baseline_metrics.items()},
        "stress_top_rules": top_stress,
        "top_event_states_by_delta_next": ev_stats[:30],
        "top_discovery_rules": top_disc[:20],
        "candidates_passing_screen": candidates[:30],
        "method_notes": [
            "5分钟收盘形成信号，下一根预期5分钟棒 open 记反事实成交；未触发回退当日实际 A 退出。",
            "valid 样本必须覆盖全部预期5分钟棒；缺失样本整笔剔除，不补价。",
            "all/discovery/validation 的 delta 均为相对生产实际退出 A 的配对 pp 差；未改变的交易 delta=0。",
            "cluster_t 按实际退出日聚类；delta20bp 对独立触发成交额外扣 20bp。",
            "固定时间基准用于识别'只是早卖代理'：若震荡规则不优于固定早卖，不能归因于震荡指标。",
            "本脚本只做探索性挖掘；任何候选都需独立预注册/前向影子/执行链验收，禁止直接改生产。",
        ],
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2,
                                                   default=str), encoding="utf-8")
    # decision.md
    lines = ["# OSC 卖侧震荡指标挖掘（2026-12-20）", "",
             f"- 结构化闭合交易 {len(raw_trades)} 笔；5分钟全覆盖有效 {len(trades)} 笔；"
             f"覆盖率剔除 {len(invalid_cov)} 笔（+字段无效 {len(invalid_fields)} 笔）",
             f"- 事件 {len(ev)} 根；分段 split_date={split_date} "
             f"(discovery {len(disc_idx)} / validation {len(val_idx)})",
             f"- 原因分布: {dict(Counter(tr['reason'] for tr in trades))}",
             "", "## 固定时间基准（关键对照：早卖效应 vs 震荡指标）", ""]
    for k in ("all_d1_after0935", "all_d1_after0955", "keep_pop_d1_at1000",
              "keep_pop_d2_after0935"):
        m = baseline_metrics[k]["metrics"]
        lines.append(
            f"- `{k}`: n={m['changed_n']} mean={m['delta_mean_pp']:+.3f}pp "
            f"median={m['delta_median_pp']:+.3f}pp min={m['delta_min_pp']:+.2f}pp "
            f"cluster_t={None if m['cluster_t'] is None else round(m['cluster_t'], 2)} "
            f"20bp={m['delta20bp_mean_pp']:+.3f}pp")
    lines += ["", "## 通过筛选的候选规则（全样本+两段均正+聚簇t>=1.5+尾部/20bp/去最大贡献）", ""]
    if candidates:
        for r in candidates[:15]:
            a, d, v = r["all"], r["discovery"], r["validation"]
            lines.append(
                f"- `{r['rule']}`: all n={a['changed_n']} mean={a['delta_mean_pp']:+.3f}pp "
                f"cluster_t={a['cluster_t']} min={a['delta_min_pp']:+.2f}pp | "
                f"disc mean={d['delta_mean_pp']:+.3f}pp (n={d['changed_n']}) | "
                f"val mean={v['delta_mean_pp']:+.3f}pp (n={v['changed_n']}) "
                f"codes={','.join(r['changed_codes'])}")
    else:
        lines.append("- 无规则通过严格筛选（见 summary.json 中的 top 探索候选与事件级统计）")
    lines += ["", "## 发现集 Top 规则（仅供参考，未过筛选不代表可用）", ""]
    for r in top_disc[:15]:
        a, d, v = r["all"], r["discovery"], r["validation"]
        st = top_stress.get(r["rule"]) or {}
        ov = st.get("overlay_pre10_vs_fixed_early") or {}
        lines.append(
            f"- `{r['rule']}`: all n={a['changed_n']} mean={a['delta_mean_pp']:+.3f}pp "
            f"t={a['naive_t'] if a['naive_t'] is None else round(a['naive_t'],2)} "
            f"cluster_t={a['cluster_t'] if a['cluster_t'] is None else round(a['cluster_t'],2)} "
            f"min={a['delta_min_pp']:+.2f}pp | disc={d['delta_mean_pp']:+.3f}pp(n={d['changed_n']}) | "
            f"val={v['delta_mean_pp']:+.3f}pp(n={v['changed_n']}) | "
            f"rm_top3={st.get('remove_top3_mean_pp')} | vs_fixed_early={st.get('standalone_vs_fixed_early_pp')} | "
            f"overlay_pre10_vs_fixed_early={ov.get('delta_mean_pp')}")
    lines += ["", "## 通过筛选候选的压力测试（去 top3/top5 与固定早卖叠加）", ""]
    for r in candidates[:10]:
        st = top_stress.get(r["rule"]) or {}
        ov = st.get("overlay_pre10_vs_fixed_early") or {}
        lines.append(
            f"- `{r['rule']}`: changed_mean={st.get('changed_mean_pp')} "
            f"rm_top3={st.get('remove_top3_mean_pp')} rm_top5={st.get('remove_top5_mean_pp')} "
            f"vs_fixed_early={st.get('standalone_vs_fixed_early_pp')} "
            f"overlay_pre10_vs_fixed_early={ov.get('delta_mean_pp')}"
            f"(n={ov.get('changed_n')}, t={ov.get('cluster_t')})")
    lines += ["", "## 事件级最强状态 Top 10（sell next open vs A，不等同可实现规则）", ""]
    for x in ev_stats[:10]:
        lines.append(f"- `{x['rule']}`: events={x['events']} trades={x['trades']} "
                     f"delta_next={x['delta_next_mean_pp']:+.3f}pp fwd3={x['fwd3_mean_pct']}% "
                     f"fwd3_neg={x['fwd3_neg_rate']}")
    lines += ["", "> 注意：本结果为探索性历史挖掘，不是独立前向证据；无任何生产代码/参数变更。"]
    (OUT / "decision.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("done in %.1fs -> %s" % (time.time() - t0, OUT))
    print("candidates", len(candidates), "top_disc", len(top_disc))


if __name__ == "__main__":
    main()
