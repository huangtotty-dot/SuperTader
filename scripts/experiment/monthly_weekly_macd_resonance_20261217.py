# -*- coding: utf-8 -*-
"""月线 MACD 刚翻红 × 周线 MACD 共振 的质量检验（2026-12-17 owner）。

问题：选股猎手「月线MACD翻红」里「本月刚翻红」的票，若周线 MACD 同时为红柱（共振），
      后续 5/10/20/60 个交易日收益是否比非共振更好？若更好 → 前端着重标注。

数据：t_io/validation/xsection/panel（前复权 PIT 日线，含退市/ST；2010-2026-11-27）。
口径：
  · 月线：自然月最后一个交易日收盘；EMA12/26/9 → DIF/DEA/柱；柱 > 0 为红柱；
    事件 = 本月柱 > 0 且上月柱 <= 0（即「本月刚翻红」），且至少 35 个月历史。
  · 周线共振：在事件日（当月最后交易日）按截至当日的日线重建周收盘
    （最后一周用事件日收盘作为临时周收盘；已完成周用每周最后交易日收盘），算周线 MACD(12,26,9)；
    定义多种共振口径：
      w_red      周柱 > 0（周线红柱，最宽松）
      w_dif_pos  周线 DIF > 0
      w_recent4  周柱 > 0 且最近一次翻红距事件周 < 4 周
      w_recent8  周柱 > 0 且最近一次翻红距事件周 < 8 周
      w_flip0    本周刚翻红（周柱 > 0 且上周 <= 0）
  · 前向收益：事件日收盘买入、持有 H 个交易日后的收盘（close[t+H]/close[t]−1），
    H ∈ {5,10,20,60}；不足未来行情的事件跳过。未扣交易成本，仅作相对比较。
"""
from __future__ import annotations

import glob
import json
import math
import os
import sys
from datetime import datetime

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PANEL_GLOB = os.path.join(ROOT, "t_io", "validation", "xsection", "panel", "shards", "*.parquet")
OUT_DIR = os.path.join(ROOT, "t_io", "validation", "monthly_weekly_macd_20261217")
HORIZONS = (5, 10, 20, 60)
EVAL_START = "2016-01-01"
EVAL_END = "2026-09-30"


def macd_series(closes):
    c = np.asarray([float(x) for x in closes if x == x], dtype=float)
    if len(c) < 35:
        return None
    a12, a26, a9 = 2.0 / 13.0, 2.0 / 27.0, 2.0 / 10.0
    e12 = e26 = c[0]
    dif = np.empty(len(c))
    for i, v in enumerate(c):
        e12 = a12 * v + (1.0 - a12) * e12
        e26 = a26 * v + (1.0 - a26) * e26
        dif[i] = e12 - e26
    dea = np.empty(len(c))
    d = dif[0]
    for i, v in enumerate(dif):
        d = a9 * v + (1.0 - a9) * d
        dea[i] = d
    hist = dif - dea
    return dif, dea, hist


def macd_state(hist):
    if hist is None or len(hist) < 2:
        return None
    flip_idx = None
    for i in range(len(hist) - 1, 0, -1):
        if hist[i] > 0 and hist[i - 1] <= 0:
            flip_idx = i
            break
    return {"red": bool(hist[-1] > 0),
            "flip": bool(hist[-1] > 0 and hist[-2] <= 0),
            "flip_bars_ago": (None if flip_idx is None else len(hist) - 1 - flip_idx)}


def weekly_closes_upto(dates_i, closes, d_idx, week_group):
    """截至 d_idx（含）的周收盘序列（每周最后交易日收盘；当前周用 d_idx 当日收盘）。"""
    wg = week_group[: d_idx + 1]
    if len(wg) == 0:
        return np.array([])
    ends = np.where(np.r_[wg[1:] != wg[:-1], True])[0]
    return closes[ends]


def process_symbol(sym, dates_i, closes, week_group, start_i, end_i):
    """单只票 → 事件列表。dates_i: int days since epoch（升序），closes: qfq close。"""
    if len(dates_i) < 300:
        return []
    # 月线最后交易日索引（按自然月）
    m = dates_i // 30  # 仅用于快速分组? 不可靠；用真实日期重新算
    # 用 pandas 仅对单票日期转换月份（快）
    dt = pd.to_datetime(dates_i, unit="D")
    mkey = (dt.year * 12 + dt.month).to_numpy()
    mends = np.where(np.r_[mkey[1:] != mkey[:-1], True])[0]
    mcloses = closes[mends]
    if len(mcloses) < 36:
        return []
    ser = macd_series(mcloses)
    if ser is None:
        return []
    mdif, mdea, mhist = ser
    out = []
    for i in range(35, len(mcloses)):      # mhist[i-1] 至少有 35 根（i-1 >=34）
        if not (mhist[i] > 0 and mhist[i - 1] <= 0):
            continue
        d_idx = int(mends[i])
        _sig_day = int(dates_i[d_idx])
        if _sig_day < start_i or _sig_day > end_i:
            continue
        # 未来收益
        rets = {}
        ok = True
        for H in HORIZONS:
            if d_idx + H < len(closes):
                p0 = closes[d_idx]
                p1 = closes[d_idx + H]
                rets[f"r{H}"] = (p1 / p0 - 1.0) * 100.0 if p0 > 0 else None
            elif H == 5:
                ok = False
                break
            else:
                rets[f"r{H}"] = None
        if not ok:
            continue
        # 周线状态（截至事件日）
        wc = weekly_closes_upto(dates_i, closes, d_idx, week_group)
        wser = macd_series(wc)
        wstate = macd_state(wser[2]) if wser is not None else None
        w_red = bool(wstate and wstate["red"])
        w_dif_pos = bool(wser is not None and wser[0][-1] > 0)
        w_ago = wstate.get("flip_bars_ago") if wstate else None
        # 日期字符串
        d = dt[d_idx]
        ds = d.strftime("%Y-%m-%d")
        out.append({
            "code": sym.split(".")[-1], "symbol": sym, "date": ds,
            "ym": f"{d.year:04d}-{d.month:02d}",
            "m_dif": round(float(mdif[i]), 4), "m_dea": round(float(mdea[i]), 4),
            "m_hist": round(float(mhist[i]), 4),
            "w_red": w_red, "w_dif_pos": w_dif_pos,
            "w_flip_ago": w_ago,
            "w_flip0": bool(wstate and wstate["flip"]),
            "w_recent4": bool(w_red and w_ago is not None and w_ago < 4),
            "w_recent8": bool(w_red and w_ago is not None and w_ago < 8),
            **rets,
        })
    return out


def summarize(events, col, pred=None):
    rows = [e for e in events if pred(e)] if pred else events
    res = {"n": len(rows)}
    for H in HORIZONS:
        vals = np.array([e[f"r{H}"] for e in rows if e.get(f"r{H}") is not None], dtype=float)
        if len(vals) == 0:
            res[f"r{H}"] = None
            continue
        mean = float(vals.mean())
        std = float(vals.std(ddof=1)) if len(vals) > 1 else 0.0
        t = mean / (std / math.sqrt(len(vals))) if std > 0 and len(vals) > 1 else None
        res[f"r{H}"] = {
            "n": int(len(vals)), "mean": round(mean, 4),
            "median": round(float(np.median(vals)), 4),
            "win": round(float((vals > 0).mean() * 100), 2),
            "std": round(std, 4), "t": (round(t, 2) if t is not None else None),
        }
    return res


def diff_stats(a, b, H):
    va = np.array([e[f"r{H}"] for e in a if e.get(f"r{H}") is not None], dtype=float)
    vb = np.array([e[f"r{H}"] for e in b if e.get(f"r{H}") is not None], dtype=float)
    if len(va) < 2 or len(vb) < 2:
        return None
    d = va.mean() - vb.mean()
    se = math.sqrt(va.var(ddof=1) / len(va) + vb.var(ddof=1) / len(vb))
    return {"diff_mean": round(float(d), 4),
            "t": round(float(d / se), 2) if se > 0 else None,
            "n_a": int(len(va)), "n_b": int(len(vb)),
            "mean_a": round(float(va.mean()), 4), "mean_b": round(float(vb.mean()), 4),
            "median_a": round(float(np.median(va)), 4),
            "median_b": round(float(np.median(vb)), 4),
            "win_a": round(float((va > 0).mean() * 100), 2),
            "win_b": round(float((vb > 0).mean() * 100), 2)}


def main():
    files = sorted(glob.glob(PANEL_GLOB))
    if not files:
        print("no panel shards")
        return
    start_i = int(pd.Timestamp(EVAL_START).value // 86400_000_000_000)
    end_i = int(pd.Timestamp(EVAL_END).value // 86400_000_000_000)
    events = []
    t0 = datetime.now()
    for fi, fp in enumerate(files):
        df = pd.read_parquet(fp, columns=["symbol", "close", "eob"])
        df["date"] = pd.to_datetime(df["eob"]).dt.tz_localize(None).dt.normalize()
        df = df.sort_values(["symbol", "date"]).drop_duplicates(["symbol", "date"], keep="last")
        for sym, g in df.groupby("symbol", sort=False):
            if not str(sym).startswith(("SHSE.", "SZSE.")):
                continue
            dates = g["date"].to_numpy()
            dates_i = (dates.astype("datetime64[D]").astype(np.int64))
            closes = pd.to_numeric(g["close"], errors="coerce").to_numpy(dtype=float)
            mask = closes > 0
            if mask.sum() < 300:
                continue
            dates_i = dates_i[mask]
            closes = closes[mask]
            # 周分组：按 1970-01-01 起 7 天一组（组内最后交易日为周收盘；对 A 股周一~周五足够）
            week_group = (dates_i + 3) // 7
            ev = process_symbol(str(sym), dates_i, closes, week_group, start_i, end_i)
            events.extend(ev)
        print(f"shard {fi + 1}/{len(files)} done: events={len(events)} elapsed={datetime.now() - t0}", flush=True)
    if not events:
        print("no events")
        return
    os.makedirs(OUT_DIR, exist_ok=True)
    ev_fp = os.path.join(OUT_DIR, "events.csv")
    pd.DataFrame(events).to_csv(ev_fp, index=False, encoding="utf-8-sig")
    res = {"meta": {"eval_start": EVAL_START, "eval_end": EVAL_END,
                    "horizons": list(HORIZONS), "n_events": len(events),
                    "n_codes": len({e["code"] for e in events}),
                    "return_def": "close[t+H]/close[t]-1 (%)，事件日=当月最后交易日，未扣费",
                    "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
           "all": summarize(events, "all"),
           "groups": {}, "diff": {}, "by_year": {}}
    for key, pred in (
        ("w_red", lambda e: e["w_red"]),
        ("w_nonred", lambda e: not e["w_red"]),
        ("w_dif_pos", lambda e: e["w_dif_pos"]),
        ("w_recent4", lambda e: e["w_recent4"]),
        ("w_recent8", lambda e: e["w_recent8"]),
        ("w_flip0", lambda e: e["w_flip0"]),
    ):
        res["groups"][key] = summarize(events, key, pred)
    for a_key, b_key, pred_a, pred_b in (
        ("w_red", "w_nonred", lambda e: e["w_red"], lambda e: not e["w_red"]),
        ("w_dif_pos", "w_dif_neg", lambda e: e["w_dif_pos"], lambda e: not e["w_dif_pos"]),
        ("w_recent4", "w_nonrecent4", lambda e: e["w_recent4"], lambda e: not e["w_recent4"]),
        ("w_recent8", "w_nonrecent8", lambda e: e["w_recent8"], lambda e: not e["w_recent8"]),
        ("w_flip0", "w_nonflip0", lambda e: e["w_flip0"], lambda e: not e["w_flip0"]),
    ):
        a = [e for e in events if pred_a(e)]
        b = [e for e in events if pred_b(e)]
        res["diff"][f"{a_key}_vs_{b_key}"] = {f"r{H}": diff_stats(a, b, H) for H in HORIZONS}
    # 按年拆分（主口径 w_red）
    years = sorted({e["date"][:4] for e in events})
    for y in years:
        ye = [e for e in events if e["date"][:4] == y]
        a = [e for e in ye if e["w_red"]]
        b = [e for e in ye if not e["w_red"]]
        res["by_year"][y] = {f"r{H}": diff_stats(a, b, H) for H in HORIZONS}
    out_fp = os.path.join(OUT_DIR, "results.json")
    with open(out_fp, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print("events", len(events), "codes", res["meta"]["n_codes"])
    print(json.dumps(res["diff"], ensure_ascii=False, indent=1))
    print("saved", ev_fp, out_fp)


if __name__ == "__main__":
    main()
