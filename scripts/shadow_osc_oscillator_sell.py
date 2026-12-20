# -*- coding: utf-8 -*-
"""OSC 卖侧双假设 · 只读前向影子记录器（H-A 早盘卖点 + H-B 冻结超买衰竭）。

预注册：doc/research/2026-12-20_OSC卖侧双假设_阶段二冻结复核与预注册.md
边界：
  · 只读生产账本 t_io/state/weak_strong_book/* 与 5 分钟缓存，只写
    t_io/validation/osc_oscillator_shadow/；
  · 不调 gateway/order_volume、不改真实账本/参数/通知；
  · 前向样本起点默认 2026-12-21；2026-12-21 之前日期拒绝（除非 --allow-pre-start 仅测试）。
用法：python scripts/shadow_osc_oscillator_sell.py --date 2026-12-21
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from analysis.indicators import wilder_rsi  # noqa: E402

COST = 0.0006908
START_DATE = "2026-12-21"
FROZEN = (
    ("bias6_ge2_turn", "bias6", 2.0),
    ("bias12_ge3_turn", "bias12", 3.0),
    ("bias12_ge2_turn", "bias12", 2.0),
    ("cci14_ge200_turn", "cci14", 200.0),
    ("cci20_ge150_turn", "cci20", 150.0),
    ("rsi12_ge70_turn", "rsi12", 70.0),
    ("bb_pctb_ge1.05_turn", "bb_pctb", 1.05),
    ("bb_z_ge2.0_turn", "bb_z", 2.0),
    ("kdj_j_ge100_turn", "kdj_j", 100.0),
)


def suffix(code):
    return ".SH" if code.startswith(("6", "9")) else (".BJ" if code.startswith(("4", "8")) else ".SZ")


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False, default=str),
                   encoding="utf-8")
    os.replace(tmp, path)


def expected_times(pop_day=False):
    morning = ([f"09:{m:02d}" for m in range(35, 60, 5)]
               + [f"10:{m:02d}" for m in range(0, 60, 5)]
               + [f"11:{m:02d}" for m in range(0, 31, 5)])
    if pop_day:
        return morning[:6]
    afternoon = ([f"13:{m:02d}" for m in range(5, 60, 5)]
                 + [f"14:{m:02d}" for m in range(0, 51, 5)])
    return morning + afternoon


def load_calendar(root):
    p = read_json(Path(root) / "t_io" / "cache" / "daily_kline" / "index_sh000001.json", {}) or {}
    return sorted({str(r.get("date"))[:10] for r in p.get("rows") or [] if r.get("date")})


def load_5min_with_features(root, code):
    fp = Path(root) / "t_io" / "cache" / "tushare_mins" / f"{code}{suffix(code)}_5min.json"
    raw = read_json(fp)
    if not raw:
        return None
    rows = []
    for x in raw.get("rows") or []:
        try:
            t = str(x.get("time") or "")[:16]
            o, hi, lo, cl = (float(x[k]) for k in ("open", "high", "low", "close"))
            vol = float(x.get("volume") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if len(t) == 16 and min(o, hi, lo, cl) > 0 and hi >= lo and vol >= 0:
            rows.append({"time": t, "open": o, "high": hi, "low": lo, "close": cl, "volume": vol})
    if not rows:
        return None
    df = pd.DataFrame(rows).sort_values("time").reset_index(drop=True)
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]
    for n in (6, 12, 14):
        df[f"rsi{n}"] = wilder_rsi(c, n)
    ll = l.rolling(9, min_periods=9).min()
    hh = h.rolling(9, min_periods=9).max()
    rsv = ((c - ll) / (hh - ll).replace(0, np.nan) * 100.0).fillna(50.0)
    k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d = k.ewm(alpha=1 / 3, adjust=False).mean()
    df["kdj_j"] = 3.0 * k - 2.0 * d
    tp = (h + l + c) / 3.0
    for n in (14, 20):
        ma = tp.rolling(n, min_periods=n).mean()
        md = tp.rolling(n, min_periods=n).apply(
            lambda x: float(np.mean(np.abs(x - np.mean(x)))), raw=True)
        df[f"cci{n}"] = (tp - ma) / (0.015 * md.replace(0, np.nan))
    for n in (6, 12):
        ma = c.rolling(n, min_periods=n).mean()
        df[f"bias{n}"] = (c / ma - 1.0) * 100.0
    ma20 = c.rolling(20, min_periods=20).mean()
    sd20 = c.rolling(20, min_periods=20).std(ddof=0)
    df["bb_pctb"] = (c - (ma20 - 2.0 * sd20)) / (4.0 * sd20.replace(0, np.nan))
    df["bb_z"] = (c - ma20) / sd20.replace(0, np.nan)
    for col in ("bias6", "bias12", "cci14", "cci20", "rsi12", "bb_pctb", "bb_z", "kdj_j"):
        df["prev_" + col] = df[col].shift(1)
    return df


def _exit_info(code, entry_date, date, book, sells):
    """从账本 closed / 当日报单恢复实际退出信息。"""
    rec = (book.get("closed") or {}).get(str(code)) or {}
    if str(rec.get("entry_date") or "") == str(entry_date) and str(rec.get("exit_date") or "") == str(date):
        try:
            px = float(rec.get("exit_price") or 0)
        except (TypeError, ValueError):
            px = 0.0
        if px > 0:
            return {"date": str(date), "reason": str(rec.get("exit_reason") or ""),
                    "price": px}
    hit = None
    for row in sells:
        try:
            q = int(row.get("filled_qty") or 0)
            px = float(row.get("filled_price") or 0)
        except (TypeError, ValueError):
            q, px = 0, 0.0
        if (str(row.get("code")) == str(code)
                and str(row.get("entry_date") or "") == str(entry_date)
                and q > 0 and px > 0):
            hit = {"date": str(date), "reason": str(row.get("reason") or ""), "price": px}
    return hit


def _metrics(deltas, exit_dates, changed):
    d = np.asarray(deltas, dtype=float)
    if len(d) == 0:
        return {"n": 0}
    changed = np.asarray(changed, dtype=bool)
    by_day = {}
    for x, ed in zip(d, exit_dates):
        by_day.setdefault(str(ed), []).append(float(x))
    day_vals = [float(np.mean(by_day[k])) for k in sorted(by_day)]
    def tstat(vals):
        if len(vals) < 3:
            return None
        sd = float(np.std(vals, ddof=1))
        return float(np.mean(vals) / (sd / math.sqrt(len(vals)))) if sd > 0 else None
    return {
        "n": int(len(d)), "changed_n": int(changed.sum()),
        "mean_pp": float(d.mean()), "median_pp": float(np.median(d)),
        "min_pp": float(d.min()), "max_pp": float(d.max()),
        "cluster_t": tstat(day_vals),
        "mean_20bp_pp": float(np.mean([x - (0.20 if ch else 0.0)
                                       for x, ch in zip(d, changed)])),
        "changed_mean_pp": float(d[changed].mean()) if changed.any() else None,
    }


def run_date(root, date, out_dir=None, allow_pre_start=False):
    root = Path(root)
    date = str(date)[:10]
    if date < START_DATE and not allow_pre_start:
        raise SystemExit("拒绝：%s 早于预注册前向起点 %s（测试请显式 --allow-pre-start）"
                         % (date, START_DATE))
    out_dir = Path(out_dir) if out_dir else (root / "t_io" / "validation" / "osc_oscillator_shadow")
    state_fp = out_dir / "state.json"
    state = read_json(state_fp, {}) or {}
    if state.get("schema") != 1:
        state = {"schema": 1, "version": "osc-osc-shadow-v1",
                 "start_date": START_DATE, "positions": {}, "dates": []}
    calendar = load_calendar(root)
    if date not in calendar:
        return {"status": "not_trading_day", "date": date}
    book_dir = root / "t_io" / "state" / "weak_strong_book"
    book = read_json(book_dir / "positions.json", {}) or {}
    sells_rows = []
    for tag in ("analysis",):
        pass
    for fp in (book_dir / f"sells_morning_{date}.json", book_dir / f"sells_close_{date}.json"):
        payload = read_json(fp, {}) or {}
        sells_rows.extend(payload.get("sells") or [])
    probe = read_json(book_dir / f"preplace_probe_{date}.json", {}) or {}

    # 1) 收集当日持有中的仓位（entry_date < date）
    active = {}
    def add(code, entry_date, entry_price, qty=0, board="", source=""):
        code = str(code or "")
        entry_date = str(entry_date or "")
        try:
            ep = float(entry_price or 0)
        except (TypeError, ValueError):
            ep = 0.0
        if not code or not entry_date or entry_date >= date or ep <= 0:
            return
        key = f"{code}|{entry_date}"
        cur = active.get(key)
        if cur is None or (source == "book" and ep > 0):
            active[key] = {"code": code, "entry_date": entry_date, "entry_price": ep,
                           "qty": int(qty or (cur or {}).get("qty") or 0),
                           "board": board or (cur or {}).get("board") or "", "source": source}

    for code, rec in (book.get("open") or {}).items():
        add(code, rec.get("entry_date"), rec.get("entry_price"), rec.get("qty"),
            rec.get("board") or "", "book")
    for code, rec in (book.get("closed") or {}).items():
        if str(rec.get("exit_date") or "") == date:
            add(code, rec.get("entry_date"), rec.get("entry_price"), rec.get("qty"),
                rec.get("board") or "", "book_closed")
    for row in (probe.get("rows") or []):
        add(row.get("code"), row.get("entry_date"), row.get("entry_price"), row.get("qty"), "", "probe")
    for row in sells_rows:
        if int(row.get("qty_placed") or 0) > 0:
            add(row.get("code"), row.get("entry_date"), row.get("entry_price"),
                row.get("filled_qty") or row.get("qty_placed"), "", "sells")

    idx_cal = {d: i for i, d in enumerate(calendar)}
    # 2) 逐仓位更新
    records = []
    for key in sorted(active):
        info = active[key]
        code, ed, ep = info["code"], info["entry_date"], info["entry_price"]
        rec = state["positions"].setdefault(key, {
            "code": code, "entry_date": ed, "entry_price": ep,
            "qty": info["qty"], "board": info["board"],
            "first_seen_date": date, "d1": {}, "triggers": {},
            "closed": False, "exit": None, "invalid": [],
        })
        di = idx_cal.get(ed)
        next_day = calendar[di + 1] if (di is not None and di + 1 < len(calendar)) else None
        df = load_5min_with_features(root, code)
        by_time = {r["time"]: r for r in df.to_dict("records")} if df is not None else {}
        exit_info = _exit_info(code, ed, date, book, sells_rows)
        # H-A：仅 D+1 记录 09:35/10:00 价格（09:40/10:05 bar open）
        if date == next_day and not rec.get("d1"):
            p935 = by_time.get(f"{date} 09:40")
            p1000 = by_time.get(f"{date} 10:05")
            rec["d1"] = {
                "date": date,
                "s0935": float(p935["open"]) if p935 else None,
                "s1000": float(p1000["open"]) if p1000 else None,
                "pop_probe_px": ((probe.get("rows") or [{}])[0].get("px_10am_ref")
                                 if False else None),
            }
        # H-B：扫描当日 5 分钟棒（pop 退出日只到 09:55）
        pop_today = bool(exit_info and exit_info.get("reason") == "pop_sell")
        exp = expected_times(pop_day=pop_today)
        scan_times = exp[:-1]
        missing = [t for t in exp if f"{date} {t}" not in by_time]
        if missing:
            rec.setdefault("invalid", []).append(f"{date}:missing_5min:{len(missing)}")
        elif df is not None:
            for sname, col, thr in FROZEN:
                if sname in rec["triggers"]:
                    continue
                for j, hhmm in enumerate(scan_times):
                    t = f"{date} {hhmm}"
                    row = by_time[t]
                    cur = row.get(col, np.nan)
                    prev = row.get("prev_" + col, np.nan)
                    if cur == cur and prev == prev and float(cur) >= thr and float(cur) < float(prev):
                        nxt = by_time[f"{date} {exp[j + 1]}"]
                        rec["triggers"][sname] = {
                            "date": date, "time": t,
                            "next_time": f"{date} {exp[j + 1]}",
                            "next_open": float(nxt["open"]),
                            "net": float(nxt["open"]) / ep - 1.0 - COST,
                        }
                        break
        # 终态（卖出/账本 closed）
        if exit_info and not rec.get("closed"):
            rec["closed"] = True
            rec["exit"] = {**exit_info, "net": exit_info["price"] / ep - 1.0 - COST}
        records.append({"key": key, "code": code, "entry_date": ed,
                        "d1": rec.get("d1"), "triggers": sorted(rec["triggers"]),
                        "closed": rec.get("closed"), "exit": rec.get("exit"),
                        "invalid": rec.get("invalid")[-3:]})
    if date not in state["dates"]:
        state["dates"].append(date)
        state["dates"] = sorted(state["dates"])
    write_json(state_fp, state)
    write_json(out_dir / "records" / f"{date}.json",
               {"date": date, "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
                "positions": records})

    # 3) 汇总已完成仓位
    closed = [p for p in state["positions"].values() if p.get("closed") and p.get("exit")]
    def pos_early_net(p, kind):
        d1 = p.get("d1") or {}
        if kind == "s0935":
            px = d1.get("s0935")
        elif kind == "s1000":
            px = d1.get("s1000")
        else:
            px = None
        return (px / p["entry_price"] - 1.0 - COST) if px else None

    summary = {"schema": 1, "updated_date": date, "start_date": START_DATE,
               "positions_total": len(state["positions"]), "closed_n": len(closed),
               "dates": state["dates"], "H_A": {}, "H_B": {}}
    if closed:
        # H-A:
        for kind in ("s0935", "s1000"):
            deltas, eds, ch = [], [], []
            for p in closed:
                a = p["exit"]["net"]
                n = pos_early_net(p, kind)
                d = 100.0 * (n - a) if n is not None else 0.0
                deltas.append(d); eds.append(p["exit"]["date"]); ch.append(n is not None)
            summary["H_A"][kind] = _metrics(deltas, eds, ch)
        deltas, eds, ch = [], [], []
        for p in closed:
            a = p["exit"]["net"]
            if p["exit"].get("reason") == "pop_sell":
                d = 0.0; chf = False
            else:
                n = pos_early_net(p, "s1000")
                d = 100.0 * (n - a) if n is not None else 0.0
                chf = n is not None
            deltas.append(d); eds.append(p["exit"]["date"]); ch.append(chf)
        summary["H_A"]["keep_pop_nonpop_d1_1000"] = _metrics(deltas, eds, ch)
        # H-B standalone vs A
        for sname, _, _ in FROZEN:
            deltas, eds, ch = [], [], []
            for p in closed:
                a = p["exit"]["net"]
                tr = (p.get("triggers") or {}).get(sname)
                if tr:
                    deltas.append(100.0 * (tr["net"] - a)); eds.append(p["exit"]["date"]); ch.append(True)
                else:
                    deltas.append(0.0); eds.append(p["exit"]["date"]); ch.append(False)
            summary["H_B"][sname] = _metrics(deltas, eds, ch)
    write_json(out_dir / "summary.json", summary)
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--allow-pre-start", action="store_true")
    a = ap.parse_args()
    res = run_date(a.root, a.date, a.out_dir, allow_pre_start=a.allow_pre_start)
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
