# -*- coding: utf-8 -*-
"""OSC 卖侧深挖：用 S0 预挂探测 40 天的数据，比较「目标限价」与「D+1 10:00 无条件卖」。

背景
- 生产现状：10:00 看到早盘高点触发后用**市价**卖；没冲高的继续持有到 5 日到期 / −5% 深止损。
- S0 探测（`execution/auto/oversold_gap_confirm/preplace_probe.py`）自 2026-10-12 起
  每天为 D+1 持仓记录：平 3% 目标限价、触及时间、10:00 参照价、早盘最高价。
  只记录，不下单。

本脚本只用本地文件，不改生产：
  A  = 实际（市价 pop / 到期 / 止损）
  B  = 平 3% 目标限价（触及且打印过目标+1tick 才按目标价成交，否则走实际）
  Bt = 温度分层目标（2%/3%/5%，与生产 layered_exit_params 一致）
  C  = 全部在 D+1 10:00 卖出（用探测记录的 10:00 参照价）
  D  = 目标限价优先、10:00 未成交则 10:00 卖出
  E  = D+1 收盘卖（日线缓存）
  F  = D+2 开盘卖（日线缓存）

运行：python scripts/experiment/osc_exit_10am_probe_20261205.py
产物：t_io/validation/osc_exit_high/probe_10am.json
"""
import glob
import json
import math
import os
import sys

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BOOK = os.path.join(ROOT, "t_io", "state", "weak_strong_book")
DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
OUT = os.path.join(ROOT, "t_io", "validation", "osc_exit_high", "probe_10am.json")
COST = 0.0006908


def layered(t):
    if t is not None:
        if t <= 40:
            return 0.02
        if t > 60:
            return 0.05
    return 0.03


def main():
    probe = {}
    for f in sorted(glob.glob(os.path.join(BOOK, "preplace_probe_*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        if d.get("phase") != "final":
            continue
        for r in d.get("rows", []):
            if r.get("n_bars", 0) > 0:
                probe[(r["code"], r["entry_date"])] = dict(r, probe_date=d["date"])

    sells = {}
    for f in sorted(glob.glob(os.path.join(BOOK, "sells_*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        for s in d.get("sells", []):
            if s.get("filled_qty") and s.get("filled_price") and s.get("entry_date"):
                sells[(s["code"], s["entry_date"])] = {
                    "price": float(s["filled_price"]), "reason": s.get("reason"), "date": d["date"]}

    book = json.load(open(os.path.join(BOOK, "positions.json"), encoding="utf-8"))
    temps = {}
    for bucket in ("open", "closed"):
        for c, rec in (book.get(bucket) or {}).items():
            ed = rec.get("entry_date")
            if ed is not None and rec.get("temp") is not None:
                temps[(c, ed)] = float(rec["temp"])

    marks = {}
    for c in ("603633", "600071", "300892", "002633"):
        try:
            marks[c] = float(json.load(open(os.path.join(DAILY, c + ".json"), encoding="utf-8"))["rows"][-1]["close"])
        except Exception:
            pass

    cache = {}
    rows = []
    for key, p in probe.items():
        code, ed = key
        ep = float(p["entry_price"])
        q = int(p.get("qty") or 0)
        s = sells.get(key)
        actual = s["price"] if s else marks.get(code)
        if not actual:
            continue
        reason = s["reason"] if s else "OPEN"
        ref = p.get("px_10am_ref")
        lim = float(p.get("limit_px") or 0)
        hi = p.get("bar_high_to_10")
        cons = bool(p.get("conservative_fill"))
        t = temps.get(key)
        tgt = ep * (1.0 + layered(t))
        b_flat = lim if (cons and lim > 0) else actual
        b_temp = tgt if (hi is not None and hi >= tgt + 0.01) else actual
        d_rule = lim if (cons and lim > 0) else (ref if ref else actual)

        cd = cache.get(code)
        if cd is None:
            try:
                cd = {r["date"]: r for r in json.load(open(os.path.join(DAILY, code + ".json"), encoding="utf-8"))["rows"]}
            except Exception:
                cd = {}
            cache[code] = cd
        ds = sorted(cd)
        d1 = p["probe_date"]
        close1 = (cd.get(d1) or {}).get("close")
        open2 = None
        try:
            i = ds.index(d1)
            if i + 1 < len(ds):
                open2 = cd[ds[i + 1]]["open"]
        except ValueError:
            pass

        rows.append({"code": code, "entry_date": ed, "entry": ep, "qty": q,
                     "reason": reason, "actual": actual, "ref": ref, "limit": lim,
                     "b_flat": b_flat, "b_temp": b_temp, "d": d_rule,
                     "close1": close1, "open2": open2,
                     "trigger": bool(p.get("would_trigger_control")), "cons": cons,
                     "temp": t})

    def arr(key):
        return np.array([(r[key] / r["entry"] - 1.0) - COST for r in rows if r.get(key) is not None])

    def diff(key):
        return np.array([(r[key] - r["actual"]) / r["entry"] for r in rows if r.get(key) is not None])

    def st(v):
        if len(v) == 0:
            return {"n": 0}
        t = float(v.mean() / (v.std(ddof=1) / math.sqrt(len(v)))) if len(v) > 2 and v.std(ddof=1) > 0 else None
        return {"n": int(len(v)), "mean": float(v.mean()), "median": float(np.median(v)),
                "win": float((v > 0).mean()), "t": t}

    out = {"meta": {"probe_positions": len(rows), "dates": sorted({p["probe_date"] for p in probe.values()}),
                    "target_flat": 0.03, "cost": COST},
           "levels": {k: st(arr(k)) for k in ("actual", "b_flat", "b_temp", "d", "ref", "close1", "open2")},
           "paired": {k: st(diff(k)) for k in ("b_flat", "b_temp", "d", "ref", "close1", "open2")},
           "by_reason": {}, "by_month": {}}
    for reason in sorted({r["reason"] for r in rows}):
        sub = [r for r in rows if r["reason"] == reason]
        out["by_reason"][reason] = {
            "n": len(sub),
            "actual": float(np.mean([r["actual"] / r["entry"] - 1 for r in sub])),
            "c": float(np.mean([r["ref"] / r["entry"] - 1 for r in sub])) if all(r["ref"] for r in sub) else None}
    months = sorted({r["entry_date"][:7] for r in rows})
    for m in months:
        sub = [r for r in rows if r["entry_date"][:7] == m]
        a = sum((r["actual"] - r["entry"]) * r["qty"] for r in sub)
        c = sum((r["ref"] - r["entry"]) * r["qty"] for r in sub if r["ref"])
        out["by_month"][m] = {"n": len(sub), "actual_rmb": a, "c_rmb": c, "diff_rmb": c - a}

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print("probe positions %d (dates %s ~ %s)" % (
        len(rows), out["meta"]["dates"][0][:10], out["meta"]["dates"][-1][:10]))
    for k, lab in (("actual", "A actual"), ("b_flat", "B flat3"), ("b_temp", "Bt layered"),
                   ("d", "D limit+10am"), ("ref", "C all 10am"), ("close1", "E D+1 close"), ("open2", "F D+2 open")):
        s = out["levels"][k]
        if s.get("n"):
            print("%-13s n=%2d mean %+6.2f%% med %+6.2f%% win %4.1f%%" % (
                lab, s["n"], 100 * s["mean"], 100 * s["median"], 100 * s["win"]))
    print("-- paired vs A")
    for k, lab in (("b_flat", "B-A"), ("b_temp", "Bt-A"), ("d", "D-A"), ("ref", "C-A"),
                   ("close1", "E-A"), ("open2", "F-A")):
        s = out["paired"][k]
        if s.get("n"):
            imp = sum(1 for r in rows if r.get(k) is not None and r[k] > r["actual"])
            print("%-6s mean %+6.2f%% med %+6.2f%% t=%5.2f improve %d/%d" % (
                lab, 100 * s["mean"], 100 * s["median"], s["t"] or 0, imp, s["n"]))
    print("-- by reason")
    for k, v in out["by_reason"].items():
        print("%-16s n=%2d A %+6.2f%% C %+6.2f%%" % (k, v["n"], 100 * v["actual"], 100 * (v["c"] or 0)))
    print("-- by month (RMB)")
    for k, v in out["by_month"].items():
        print("%s n=%2d A %+8.0f C %+8.0f diff %+8.0f" % (k, v["n"], v["actual_rmb"], v["c_rmb"], v["diff_rmb"]))
    print("wrote", OUT)


if __name__ == "__main__":
    main()
