# -*- coding: utf-8 -*-
"""OSC 卖侧 A/B/C 影子日检 · 构建器（只读账本/行情，只写 validation 目录）。

预注册：`doc/review/复盘清单.md` §10.6（V3.9，2026-12-07 起）。
本模块被两处调用：
  * `execution/auto/oversold_gap_confirm/hooks.py` —— 策略进程内 14:59 每日自动刷新；
  * `scripts/shadow_osc_exit.py` —— 手工 CLI / 复盘补算。

三臂：
  A = 现行真实结局（pop_sell / sl5_deep / horizon_expired / open）
  B = D+1 09:31 挂目标价限价、14:50 撤单；目标价 = layered_exit_params(持仓 temp)；
      09:30–10:00 用 S0 探测 60s 最高价，10:00 后用本地 5 分钟缓存，取不到标 `pending_5min`
  C = D+1 10:00 无条件全部卖出（反事实），价格用探测 `px_10am_ref`；缺失记 `px_na`

安全边界：只读 `t_io/state/weak_strong_book/*`、`t_io/cache/daily_kline`、
`t_io/cache/tushare_mins`、`t_io/index_regime/composite_temp.json`；
只写 `t_io/validation/osc_exit_high/shadow/`；不调用 gateway、不下单、不改账本。
"""
from __future__ import annotations

import datetime as _dt
import glob
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WINDOW_START = "2026-12-07"
COST = 0.0006908
TICK = 0.01
POP_TARGET = {"cold": 0.02, "mid": 0.03, "hot": 0.05}


def _book_dir(root):
    return os.path.join(root, "t_io", "state", "weak_strong_book")


def _daily_dir(root):
    return os.path.join(root, "t_io", "cache", "daily_kline")


def _mins_dir(root):
    return os.path.join(root, "t_io", "cache", "tushare_mins")


def _comp_path(root):
    return os.path.join(root, "t_io", "index_regime", "composite_temp.json")


def _shadow_dir(root):
    return os.path.join(root, "t_io", "validation", "osc_exit_high", "shadow")


def layered(temp):
    """与生产 `executor.layered_exit_params` 同档：≤40 +2% / >60 +5% / 其余 +3%。"""
    if temp is not None:
        try:
            t = float(temp)
        except (TypeError, ValueError):
            t = None
        if t is not None:
            if t <= 40:
                return POP_TARGET["cold"]
            if t > 60:
                return POP_TARGET["hot"]
    return POP_TARGET["mid"]


def _load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_atomic(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1, allow_nan=False)
    os.replace(tmp, path)


def _now():
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load_book_meta(root):
    meta = {}
    b = _load_json(os.path.join(_book_dir(root), "positions.json"), {}) or {}
    for bucket in ("closed", "open"):
        for code, rec in (b.get(bucket) or {}).items():
            ed = rec.get("entry_date")
            if ed:
                meta[(str(code), str(ed))] = dict(rec)
    return meta


def _load_sells(root):
    out = {}
    for f in sorted(glob.glob(os.path.join(_book_dir(root), "sells_*.json"))):
        d = _load_json(f, {}) or {}
        for s in d.get("sells", []):
            if not (s.get("filled_qty") and s.get("filled_price") and s.get("entry_date")):
                continue
            key = (str(s["code"]), str(s["entry_date"]))
            cur = out.get(key)
            if cur is None or str(d.get("date")) < cur["sell_date"]:
                out[key] = {"price": float(s["filled_price"]), "qty": int(s["filled_qty"]),
                            "reason": s.get("reason"), "sell_date": str(d.get("date")),
                            "fee": s.get("fee_actual")}
    return out


def _load_composite(root):
    comp = _load_json(_comp_path(root), {}) or {}
    cal = sorted(comp)
    idx = {d: i for i, d in enumerate(cal)}

    def bucket(entry_date):
        s = (comp.get(entry_date) or {}).get("sent_ma")
        i = idx.get(entry_date)
        slope = None
        if i is not None and i >= 5 and s is not None:
            prev = (comp.get(cal[i - 5]) or {}).get("sent_ma")
            if prev is not None:
                slope = s - prev
        if s is not None and slope is not None and s <= 40 and slope < 0:
            return "cold+down"
        if s is None or slope is None:
            return "na"
        return "rest"

    return bucket


def _suffix(code):
    if code.startswith(("6", "9")):
        return ".SH"
    if code.startswith(("4", "8")):
        return ".BJ"
    return ".SZ"


def _minutes_bars(root, code, date):
    fp = os.path.join(_mins_dir(root), code + _suffix(code) + "_5min.json")
    d = _load_json(fp)
    if not d:
        return None
    rows = [r for r in (d.get("rows") or []) if str(r.get("time", "")).startswith(date)]
    if not rows:
        return None
    out = []
    for r in rows:
        hhmm = str(r["time"])[11:16]
        if "09:35" <= hhmm <= "14:50":
            out.append(r)
    return out or None


def _b_arm(root, target_px, probe_row, code, date):
    hi10 = probe_row.get("bar_high_to_10")
    if hi10 is not None and float(hi10) >= target_px + TICK:
        return "filled_pre10", target_px, "probe_60s"
    bars = _minutes_bars(root, code, date)
    if bars is None:
        return "pending_5min", None, "no_local_5min"
    for r in bars:
        try:
            if float(r["high"]) >= target_px + TICK:
                return "filled_intraday", max(target_px, float(r["open"])), "tushare_5min"
        except (TypeError, ValueError):
            continue
    return "no_fill", None, "tushare_5min"


def _latest_close(root, code):
    rows = (_load_json(os.path.join(_daily_dir(root), code + ".json"), {}) or {}).get("rows") or []
    if not rows:
        return None, None
    return float(rows[-1]["close"]), str(rows[-1].get("date"))


def build_date(date, root=ROOT, out_dir=None):
    """构建单个交易日的影子记录；返回 (payload, status)。"""
    probe = _load_json(os.path.join(_book_dir(root), "preplace_probe_%s.json" % date))
    if not probe:
        return None, "probe_missing"
    if probe.get("phase") != "final":
        return None, "probe_not_final"
    rows = probe.get("rows") or []
    if not rows:
        payload = {"date": date, "generated_at": _now(), "positions": [], "note": "no_positions"}
        _write_atomic(os.path.join(out_dir or _shadow_dir(root), "%s.json" % date), payload)
        return payload, "ok"

    meta = _load_book_meta(root)
    sells = _load_sells(root)
    bucket_of = _load_composite(root)

    positions = []
    for r in rows:
        code = str(r.get("code"))
        ed = str(r.get("entry_date"))
        try:
            entry = float(r.get("entry_price"))
        except (TypeError, ValueError):
            continue
        if entry <= 0:
            continue
        rec = meta.get((code, ed), {})
        temp = rec.get("temp")
        tp = layered(temp)
        target_px = round(entry * (1.0 + tp), 2)

        s = sells.get((code, ed))
        if s:
            a_reason, a_price, a_date, a_settled = s["reason"], s["price"], s["sell_date"], True
        else:
            cl, cl_date = _latest_close(root, code)
            a_reason, a_price, a_date, a_settled = "open", cl, cl_date, False

        c_px = r.get("px_10am_ref")
        c_px_src = "probe_60s" if c_px is not None else "px_na"
        c_px = float(c_px) if c_px is not None else None

        b_status, b_price, b_src = _b_arm(root, target_px, r, code, date)

        a_net = (a_price / entry - 1.0) - COST if a_price else None
        b_fallback = None
        if b_status == "no_fill":
            b_price, b_fallback = a_price, "a"
        b_net = (b_price / entry - 1.0) - COST if b_price else None
        c_net = (c_px / entry - 1.0) - COST if c_px else None

        positions.append({
            "code": code, "entry_date": ed, "entry_price": entry,
            "qty": int(r.get("qty") or 0), "temp": temp, "target_pct": tp,
            "target_px": target_px,
            "a_reason": a_reason, "a_price": a_price, "a_date": a_date,
            "a_settled": a_settled, "a_net": a_net,
            "b_status": b_status, "b_price": b_price, "b_src": b_src, "b_net": b_net,
            "b_fallback": b_fallback,
            "c_px": c_px, "c_px_src": c_px_src, "c_net": c_net,
            "bucket": bucket_of(ed),
            "pop": (a_reason == "pop_sell") if a_settled else None,
        })

    payload = {"date": date, "generated_at": _now(), "positions": positions,
               "sources": {"probe": os.path.relpath(os.path.join(_book_dir(root), "preplace_probe_%s.json" % date), root),
                           "book": os.path.relpath(os.path.join(_book_dir(root), "positions.json"), root)}}
    _write_atomic(os.path.join(out_dir or _shadow_dir(root), "%s.json" % date), payload)
    return payload, "ok"


def _stats(vals):
    if not vals:
        return {"n": 0}
    v = sorted(vals)
    n = len(v)
    mean = sum(v) / n
    med = v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0
    return {"n": n, "mean": mean, "median": med, "win": sum(1 for x in v if x > 0) / n}


def _paired(xs, ys):
    diffs = [x - y for x, y in zip(xs, ys) if x is not None and y is not None]
    if not diffs:
        return {"n": 0}
    m = sum(diffs) / len(diffs)
    if len(diffs) > 2:
        sd = (sum((d - m) ** 2 for d in diffs) / (len(diffs) - 1)) ** 0.5
        t = m / (sd / len(diffs) ** 0.5) if sd > 0 else None
    else:
        t = None
    return {"n": len(diffs), "mean": m, "t": t, "improve": sum(1 for d in diffs if d > 0)}


def build_summary(root=ROOT, out_dir=None):
    out_dir = out_dir or _shadow_dir(root)
    files = sorted(glob.glob(os.path.join(out_dir, "2026-*.json")))
    files = [f for f in files if os.path.basename(f) != "shadow_summary.json"]
    dates = [os.path.basename(f)[:-5] for f in files]
    allp = []
    for f in files:
        d = _load_json(f, {}) or {}
        for p in d.get("positions") or []:
            p = dict(p)
            p["_date"] = d.get("date")
            allp.append(p)

    settled = [p for p in allp if p.get("a_settled")]
    c_ok = [p for p in settled if p.get("c_net") is not None]
    b_ok = [p for p in settled if p.get("b_net") is not None]

    def arm(ps, key):
        return _stats([p[key] for p in ps if p.get(key) is not None])

    summary = {
        "updated_at": _now(),
        "window_start": WINDOW_START,
        "dates": dates,
        "n_dates": len(dates),
        "dates_no_positions": len([d for d in dates
                                   if not ((_load_json(os.path.join(out_dir, d + ".json"), {}) or {}).get("positions"))]),
        "positions": {
            "total": len(allp),
            "settled": len(settled),
            "open": len(allp) - len(settled),
            "c_px_ok": len([p for p in allp if p.get("c_net") is not None]),
            "px_na": len([p for p in allp if p.get("c_px") is None]),
            "b_pending_5min": len([p for p in allp if p.get("b_status") == "pending_5min"]),
            "b_no_fill": len([p for p in allp if p.get("b_status") == "no_fill"]),
        },
        "b_by_src": {src: len([p for p in allp if p.get("b_src") == src])
                     for src in sorted({p.get("b_src") or "unknown" for p in allp})},
        "arms": {"a": arm(settled, "a_net"), "b": arm(b_ok, "b_net"), "c": arm(c_ok, "c_net")},
        "paired": {
            "a_minus_b": _paired([p["a_net"] for p in b_ok], [p["b_net"] for p in b_ok]),
            "a_minus_c": _paired([p["a_net"] for p in c_ok], [p["c_net"] for p in c_ok]),
        },
        "progress": {
            "pop": len([p for p in settled if p.get("pop")]),
            "non_pop": len([p for p in settled if p.get("pop") is False]),
            "c_all": len(c_ok),
        },
        "by_bucket": {},
        "by_reason": {},
    }
    for b in ("cold+down", "rest", "na"):
        sub = [p for p in settled if p.get("bucket") == b]
        summary["by_bucket"][b] = {
            "n": len(sub),
            "a": arm(sub, "a_net"),
            "c": arm([p for p in sub if p.get("c_net") is not None], "c_net"),
            "a_minus_c": _paired([p["a_net"] for p in sub], [p["c_net"] for p in sub]),
        }
    for reason in ("pop_sell", "sl5_deep", "horizon_expired"):
        sub = [p for p in settled if p.get("a_reason") == reason]
        summary["by_reason"][reason] = {
            "n": len(sub), "a": arm(sub, "a_net"), "c": arm(sub, "c_net"),
        }
    _write_atomic(os.path.join(out_dir, "shadow_summary.json"), summary)
    return summary


def refresh_window(today, root=ROOT, out_dir=None, start=WINDOW_START):
    """重算 [start, today] 内所有已有 probe 的日期（幂等；不补造缺失日期）。"""
    today = str(today)
    dates = sorted({os.path.basename(f)[len("preplace_probe_"):-5]
                    for f in glob.glob(os.path.join(_book_dir(root), "preplace_probe_2026-*.json"))})
    done = []
    for d in dates:
        if d < start or d > today:
            continue
        payload, st = build_date(d, root=root, out_dir=out_dir)
        if st == "ok":
            done.append(d)
    summary = build_summary(root=root, out_dir=out_dir)
    return {"dates": len(done), "selected_dates": done,
            "positions": summary.get("positions", {}).get("total", 0),
            "summary": summary}
