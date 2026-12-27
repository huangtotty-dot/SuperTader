# -*- coding: utf-8 -*-
"""OSC 实盘 vs 回测 归因（2026-12-25）：为什么仿真盘已平仓 -2.1%/笔、而回测正？

数据（只读）：
  · t_io/state/weak_strong_book/positions.json（实盘/仿真账本：closed/open）
  · t_io/state/weak_strong_book/{fills,sells_morning,sells_close}_*.json
  · t_io/metrics/equity_daily_*.json（仿真账户净值）
  · t_io/cache/daily_kline/*.json、t_io/cache/tushare_mins/*_30min.json
方法：
  对每笔已平仓交易（实际入场价），分别计算反事实：
    bt_legacy        回测 legacy 口径：D+1 全天最高>=entry*(1+pop) → 按目标价成交（max(target, open)）
    sim_live_target  live 触发（D+1 早盘 09:30-10:00 最高>=target）但按目标价成交
    sim_live         完全按生产实盘口径：早盘触发后按 10:00 收盘价成交；止损/到期按收盘价近似 14:50
  按版本分段：
    legacy(<11-26)：pop3% / 5日 / SL5只深
    tcombo_v1(11-26~12-19)：弱(<=40) pop2%/3日/-3%普适；强(>60) pop5%；中 pop3%/5日/SL5只深
    tcombo_pop05(>=12-20)：三档 pop -0.5%，holding/stop 分层同上
输出 t_io/validation/osc_live_attribution_1/{summary.json,closed_attribution.csv,run.log}
"""
from __future__ import annotations

import collections
import csv
import glob
import json
import math
import os
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOOK = ROOT / "t_io" / "state" / "weak_strong_book"
KLINE = ROOT / "t_io" / "cache" / "daily_kline"
MINS = ROOT / "t_io" / "cache" / "tushare_mins"
METRICS = ROOT / "t_io" / "metrics"
OUT = ROOT / "t_io" / "validation" / "osc_live_attribution_1"
FEE_BUY, FEE_SELL = 0.0000954, 0.0005954

_KL = {}
_M30 = {}


def net(b, s):
    return (s * (1 - FEE_SELL) - b * (1 + FEE_BUY)) / b * 100.0


def load_kline(code):
    if code in _KL:
        return _KL[code]
    fp = KLINE / f"{code}.json"
    try:
        rows = json.loads(fp.read_text(encoding="utf-8"))["rows"]
    except Exception:
        _KL[code] = None
        return None
    rows = sorted([r for r in rows if r.get("date")], key=lambda r: r["date"])
    _KL[code] = {
        "d": [r["date"] for r in rows],
        "o": [float(r["open"]) for r in rows],
        "h": [float(r["high"]) for r in rows],
        "l": [float(r["low"]) for r in rows],
        "c": [float(r["close"]) for r in rows],
    }
    return _KL[code]


def load30(code):
    if code in _M30:
        return _M30[code]
    out = {}
    for fp in glob.glob(str(MINS / f"{code}.*_30min.json")):
        try:
            x = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        for r in (x.get("rows") or []):
            day = str(r.get("time"))[:10]
            hm = str(r.get("time"))[11:16]
            d = out.setdefault(day, {})
            if hm == "10:00":
                d["c1000"] = float(r["close"])
                d["h1000"] = float(r["high"])
            elif hm == "15:00":
                d["c1500"] = float(r["close"])
    _M30[code] = out
    return out


def rule_params(period, temp):
    """返回 (pop, hold, stop, stop_universal, deep_only)。"""
    if period == "legacy":
        return 0.03, 5, 0.05, False, True
    if period == "tcombo_v1":
        if temp is not None and temp <= 40:
            return 0.02, 3, 0.03, True, False
        if temp is not None and temp > 60:
            return 0.05, 5, 0.05, False, True
        return 0.03, 5, 0.05, False, True
    # tcombo_pop05 (>=12-20)
    if temp is not None and temp <= 40:
        return -0.005, 3, 0.03, True, False
    return -0.005, 5, 0.05, False, True


def sim_bt_legacy(code, entry_date, entry, dev20):
    kl = load_kline(code)
    if not kl or entry_date not in kl["d"]:
        return None
    i = kl["d"].index(entry_date)
    deep = dev20 is not None and dev20 < -0.07
    for hold in range(1, 6):
        j = i + hold
        if j >= len(kl["d"]):
            return None
        if hold == 1 and kl["h"][j] >= entry * 1.03:
            return net(entry, max(entry * 1.03, kl["o"][j])), "pop_sell"
        if deep and kl["c"][j] < entry * 0.95:
            return net(entry, kl["c"][j]), "sl5_deep"
        if hold == 5:
            return net(entry, kl["c"][j]), "horizon_expired"
    return None


def sim_live_rule(code, entry_date, entry, dev20, temp, period, fill_mode):
    """fill_mode: 'target'（早盘触发→目标价成交）或 'live'（早盘触发→10:00收盘价成交）。
    非 pop 的止损/到期用日线收盘价近似 14:50。返回 (ret, why, notes)。"""
    kl = load_kline(code)
    if not kl or entry_date not in kl["d"]:
        return None
    pop, hold_days, stop, stop_univ, deep_only = rule_params(period, temp)
    i = kl["d"].index(entry_date)
    deep = dev20 is not None and dev20 < -0.07
    bars30 = load30(code)
    note = []
    for hold in range(1, hold_days + 1):
        j = i + hold
        if j >= len(kl["d"]):
            return None
        d = kl["d"][j]
        b30 = bars30.get(d) or {}
        if hold == 1:
            mh = b30.get("h1000")
            if mh is None:
                mh = kl["h"][j]
                note.append("h1000_fallback_daily")
            if mh > 0 and mh >= entry * (1 + pop):
                if fill_mode == "target":
                    px = entry * (1 + pop)
                else:
                    px = b30.get("c1000")
                    if px is None:
                        px = kl["c"][j]
                        note.append("c1000_fallback_close")
                return net(entry, px), "pop_sell", note
        close_j = b30.get("c1500") or kl["c"][j]
        if hold >= hold_days:
            return net(entry, close_j), "horizon_expired", note
        if (stop_univ or (deep and deep_only)) and close_j < entry * (1 - stop):
            return net(entry, close_j), "sl5_deep", note
    return None


def period_of(entry_date):
    if entry_date < "2026-11-26":
        return "legacy"
    if entry_date < "2026-12-20":
        return "tcombo_v1"
    return "tcombo_pop05"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    book = json.loads((BOOK / "positions.json").read_text(encoding="utf-8"))
    closed = book.get("closed") or {}
    openp = book.get("open") or {}

    rows = []
    for code, v in closed.items():
        ed, xd = v.get("entry_date"), v.get("exit_date")
        ep, xp = v.get("entry_price"), v.get("exit_price")
        if not (ed and xd and ep and xp):
            continue
        ep, xp = float(ep), float(xp)
        qty = float(v.get("qty") or 0)
        temp = v.get("temp")
        dev20 = v.get("dev20")
        period = period_of(ed)
        actual = net(ep, xp)
        bt = sim_bt_legacy(code, ed, ep, dev20)
        slt = sim_live_rule(code, ed, ep, dev20, temp, period, "target")
        slv = sim_live_rule(code, ed, ep, dev20, temp, period, "live")
        rows.append({
            "code": code, "entry_date": ed, "exit_date": xd, "qty": qty,
            "entry_price": ep, "exit_price": xp, "actual_ret": actual,
            "actual_why": v.get("exit_reason"), "days_held": v.get("days_held"),
            "temp": temp, "dev20": dev20, "board": v.get("board"), "gap": v.get("gap"),
            "period": period,
            "bt_legacy_ret": bt[0] if bt else None,
            "bt_legacy_why": bt[1] if bt else None,
            "sim_live_target_ret": slt[0] if slt else None,
            "sim_live_target_why": slt[1] if slt else None,
            "sim_live_ret": slv[0] if slv else None,
            "sim_live_why": slv[1] if slv else None,
            "sim_note": ";".join(slv[2]) if slv else "",
            "pnl_est": actual / 100.0 * qty * ep,
        })
    rows.sort(key=lambda r: (r["entry_date"], r["code"]))

    # 汇总
    def agg(rs, key):
        vals = [r[key] for r in rs if r.get(key) is not None]
        if not vals:
            return {"n": 0}
        return {"n": len(vals), "mean": statistics.mean(vals),
                "median": statistics.median(vals),
                "win_rate": sum(1 for x in vals if x > 0) / len(vals) * 100.0,
                "min": min(vals), "max": max(vals)}

    summary = {"date": "2026-12-25", "periods": {}, "by_month": {},
               "by_exit_reason": {}, "by_board": {}, "fills": {}, "equity": {},
               "open_positions": {}, "dispersion": {}}
    for p in ("legacy", "tcombo_v1", "tcombo_pop05", "ALL"):
        rs = rows if p == "ALL" else [r for r in rows if r["period"] == p]
        if not rs:
            continue
        summary["periods"][p] = {
            "n": len(rs),
            "actual": agg(rs, "actual_ret"),
            "bt_legacy": agg(rs, "bt_legacy_ret"),
            "sim_live_target": agg(rs, "sim_live_target_ret"),
            "sim_live": agg(rs, "sim_live_ret"),
            "pnl_est": sum(r["pnl_est"] for r in rs),
            "exit_reasons": dict(collections.Counter(r["actual_why"] for r in rs)),
        }
    for m in sorted({r["entry_date"][:7] for r in rows}):
        rs = [r for r in rows if r["entry_date"].startswith(m)]
        summary["by_month"][m] = {
            "n": len(rs), "actual": agg(rs, "actual_ret"),
            "bt_legacy": agg(rs, "bt_legacy_ret"),
            "sim_live": agg(rs, "sim_live_ret"),
            "pnl_est": sum(r["pnl_est"] for r in rs),
            "temp_known": sum(1 for r in rs if r["temp"] is not None),
        }
    for why in sorted({r["actual_why"] for r in rows}):
        rs = [r for r in rows if r["actual_why"] == why]
        summary["by_exit_reason"][why] = {
            "n": len(rs), "actual": agg(rs, "actual_ret"),
            "bt_legacy": agg(rs, "bt_legacy_ret"),
            "sim_live": agg(rs, "sim_live_ret"),
        }
    for b in sorted({r["board"] for r in rows if r["board"]}):
        rs = [r for r in rows if r["board"] == b]
        if len(rs) >= 2:
            summary["by_board"][b] = {"n": len(rs), "actual_mean": statistics.mean(
                r["actual_ret"] for r in rs)}

    # 对账：sim_live vs actual 的差异分布；bt_legacy vs sim_live 的分解
    valid = [r for r in rows if r["sim_live_ret"] is not None and r["bt_legacy_ret"] is not None]
    summary["dispersion"] = {
        "n": len(valid),
        "actual_minus_sim_live": {
            "mean": statistics.mean(r["actual_ret"] - r["sim_live_ret"] for r in valid),
            "mae": statistics.mean(abs(r["actual_ret"] - r["sim_live_ret"]) for r in valid),
        },
        "bt_legacy_minus_sim_live": statistics.mean(
            r["bt_legacy_ret"] - r["sim_live_ret"] for r in valid),
        "sim_live_target_minus_sim_live": statistics.mean(
            (r["sim_live_target_ret"] or 0) - r["sim_live_ret"] for r in valid
            if r["sim_live_target_ret"] is not None),
    }

    # 入场价 vs 当日开盘（历史 legacy 回测用 D 开盘入场，live 为 10:00 成交）
    prem = []
    bt_open_rows = []
    for r in rows:
        kl = load_kline(r["code"])
        if not kl or r["entry_date"] not in kl["d"]:
            continue
        i = kl["d"].index(r["entry_date"])
        op = kl["o"][i]
        pc = kl["c"][i - 1] if i > 0 else None
        prem.append({
            "code": r["code"], "entry_date": r["entry_date"],
            "open": op, "entry": r["entry_price"],
            "premium_pct": (r["entry_price"] / op - 1) * 100,
            "open_gap_pct": ((op / pc - 1) * 100) if pc else None,
            "gap10_pct": ((r["entry_price"] / pc - 1) * 100) if pc else None,
        })
        # 反事实：同一个信号/日期，若按历史 legacy 的 D 开盘价入场 + 全天高 pop3 目标价成交
        entry = op
        deep = r["dev20"] is not None and r["dev20"] < -0.07
        for hold in range(1, 6):
            j = i + hold
            if j >= len(kl["d"]):
                break
            if hold == 1 and kl["h"][j] >= entry * 1.03:
                bt_open_rows.append({"period": r["period"], "entry_date": r["entry_date"],
                                     "ret_open_entry_legacy": net(entry, max(entry * 1.03, kl["o"][j]))})
                break
            if deep and kl["c"][j] < entry * 0.95:
                bt_open_rows.append({"period": r["period"], "entry_date": r["entry_date"],
                                     "ret_open_entry_legacy": net(entry, kl["c"][j])})
                break
            if hold == 5:
                bt_open_rows.append({"period": r["period"], "entry_date": r["entry_date"],
                                     "ret_open_entry_legacy": net(entry, kl["c"][j])})
    if prem:
        pv = [x["premium_pct"] for x in prem]
        summary["entry_timing"] = {
            "n": len(prem),
            "premium_vs_open_pct": {
                "mean": statistics.mean(pv), "median": statistics.median(pv),
                "p90": sorted(pv)[int(len(pv) * 0.9)], "pct_gt3": sum(1 for x in pv if x > 3) / len(pv) * 100,
            },
            "open_gap_mean_pct": statistics.mean([x["open_gap_pct"] for x in prem if x["open_gap_pct"] is not None]),
            "gap10_mean_pct": statistics.mean([x["gap10_pct"] for x in prem if x["gap10_pct"] is not None]),
            "bt_legacy_open_entry": {
                "all": {"n": len(bt_open_rows), "mean": statistics.mean(x["ret_open_entry_legacy"] for x in bt_open_rows),
                        "win_rate": sum(1 for x in bt_open_rows if x["ret_open_entry_legacy"] > 0) / len(bt_open_rows) * 100},
                "by_period": {p: {"n": len([x for x in bt_open_rows if x["period"] == p]),
                                  "mean": statistics.mean([x["ret_open_entry_legacy"] for x in bt_open_rows if x["period"] == p])}
                              for p in sorted({x["period"] for x in bt_open_rows})},
            },
        }

    # 参考：E1 真实 10:00 入场/30分钟口径的离线回测（2026-07~12）
    try:
        with (ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1" / "e1_trades.csv").open(
                encoding="utf-8-sig", newline="") as f:
            e1 = list(csv.DictReader(f))
        e1_ret = [float(r["ret_net"]) for r in e1 if r.get("ret_net") not in (None, "")]
        e1_month = {}
        for m in sorted({r["date"][:7] for r in e1}):
            vv = [float(r["ret_net"]) for r in e1 if r["date"].startswith(m) and r.get("ret_net")]
            e1_month[m] = {"n": len(vv), "mean": statistics.mean(vv)} if vv else None
        summary["e1_realistic_reference"] = {
            "note": "e1_trades.csv：10:00 入场、30分钟当前卖侧近似；与 live 同量级，用于对照 legacy 日线开盘近似的乐观偏差",
            "n": len(e1_ret), "mean_ret": statistics.mean(e1_ret),
            "win_rate": sum(1 for x in e1_ret if x > 0) / len(e1_ret) * 100.0,
            "by_month": e1_month,
        }
    except Exception as exc:
        summary["e1_realistic_reference"] = {"error": str(exc)}

    # 买入 fills 统计
    buys = []
    for fp in sorted(glob.glob(str(BOOK / "fills_*.json"))):
        try:
            x = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        day = x.get("date") or os.path.basename(fp)[6:16]
        for b in (x.get("buys") or []):
            fp_price = b.get("filled_price")
            ref = b.get("price")
            buys.append({
                "date": day, "code": b.get("code"), "filled_qty": b.get("filled_qty") or 0,
                "status": b.get("status"), "defer_reason": b.get("defer_reason"),
                "ref": ref, "filled_price": fp_price,
                "slippage_pct": ((fp_price / ref - 1) * 100) if (fp_price and ref) else None,
            })
    filled = [b for b in buys if b["filled_qty"] > 0]
    slips = [b["slippage_pct"] for b in filled if b["slippage_pct"] is not None]
    status_cnt = collections.Counter(b["status"] for b in buys)
    defer_cnt = collections.Counter(b.get("defer_reason") for b in buys)
    summary["fills"] = {
        "buy_orders": len(buys), "buy_filled": len(filled),
        "status_counts": dict(status_cnt),
        "defer_reasons": {str(k): v for k, v in defer_cnt.items()},
        "fill_rate": len(filled) / len(buys) * 100 if buys else None,
        "slippage_mean_pct": statistics.mean(slips) if slips else None,
        "slippage_median_pct": statistics.median(slips) if slips else None,
        "slippage_p10": sorted(slips)[int(len(slips) * 0.1)] if slips else None,
        "slippage_p90": sorted(slips)[int(len(slips) * 0.9)] if slips else None,
    }

    # 净值 / 基准
    eq_rows = []
    for fp in sorted(glob.glob(str(METRICS / "equity_daily_*.json"))):
        try:
            d = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("equity") is None:
            continue
        eq_rows.append(d)
    if eq_rows:
        eq_rows.sort(key=lambda x: x["date"])
        monthly = {}
        for r in eq_rows:
            m = r["date"][:7]
            monthly.setdefault(m, []).append(r)
        mm = {}
        for m, arr in monthly.items():
            first, last = arr[0], arr[-1]
            acc = 1.0
            for x in arr:
                if x.get("account_ret") is not None:
                    acc *= 1 + x["account_ret"]
            bm = 1.0
            for x in arr:
                if x.get("benchmark_ret") is not None:
                    bm *= 1 + x["benchmark_ret"]
            mm[m] = {"equity_start": first["equity"], "equity_end": last["equity"],
                     "account_ret_pct": (acc - 1) * 100, "benchmark_ret_pct": (bm - 1) * 100}
        summary["equity"] = {
            "first": {"date": eq_rows[0]["date"], "equity": eq_rows[0]["equity"]},
            "last": {"date": eq_rows[-1]["date"], "equity": eq_rows[-1]["equity"]},
            "monthly": mm,
            "source_note": "equity_daily 为仿真账户口径（heartbeat 全部持仓+现金）；需确认与 OSC 账本/出入金一致",
        }

    # 当前 open 浮盈亏
    op = []
    for code, v in openp.items():
        ep = float(v.get("entry_price") or 0)
        kl = load_kline(code)
        close = kl["c"][-1] if kl else None
        last_date = kl["d"][-1] if kl else None
        if ep and close:
            op.append({"code": code, "entry_date": v.get("entry_date"), "entry": ep,
                       "qty": v.get("qty"), "close_20261225": close,
                       "ret_pct": net(ep, close), "pnl_est": net(ep, close) / 100 * float(v.get("qty") or 0) * ep,
                       "why_open": "open", "temp": v.get("temp")})
    summary["open_positions"] = op

    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    if rows:
        with (OUT / "closed_attribution.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            for r in rows:
                w.writerow({k: (round(v, 4) if isinstance(v, float) else v)
                            for k, v in r.items()})

    # 控制台摘要
    print("== periods ==")
    for p, v in summary["periods"].items():
        print(f"{p:15s} n={v['n']:3d} actual={v['actual'].get('mean',0):+.2f}% "
              f"(win{v['actual'].get('win_rate',0):.0f}%) bt_legacy={v['bt_legacy'].get('mean',0):+.2f}% "
              f"sim_target={v['sim_live_target'].get('mean',0):+.2f}% "
              f"sim_live={v['sim_live'].get('mean',0):+.2f}% pnl_est={v['pnl_est']:+.0f}")
    print("\n== by month ==")
    for m, v in summary["by_month"].items():
        print(f"{m} n={v['n']:2d} actual={v['actual'].get('mean',0):+.2f}% "
              f"bt_legacy={v['bt_legacy'].get('mean',0):+.2f}% sim_live={v['sim_live'].get('mean',0):+.2f}% "
              f"pnl={v['pnl_est']:+.0f} temp_known={v['temp_known']}")
    print("\n== by exit reason ==")
    for w, v in summary["by_exit_reason"].items():
        print(f"{w:16s} n={v['n']:2d} actual={v['actual'].get('mean',0):+.2f}% "
              f"bt_legacy={v['bt_legacy'].get('mean',0):+.2f}% sim_live={v['sim_live'].get('mean',0):+.2f}%")
    print("\n== dispersion ==")
    print(json.dumps(summary["dispersion"], ensure_ascii=False))
    print("\n== entry timing ==")
    print(json.dumps(summary.get("entry_timing"), ensure_ascii=False, indent=1))
    print("\n== E1 realistic reference ==")
    print(json.dumps(summary.get("e1_realistic_reference"), ensure_ascii=False, indent=1))
    print("\n== fills ==")
    print(json.dumps(summary["fills"], ensure_ascii=False))
    print("\n== equity ==")
    if summary["equity"]:
        print("first", summary["equity"]["first"], "last", summary["equity"]["last"])
        for m, v in summary["equity"]["monthly"].items():
            print(m, {k: round(x, 2) if isinstance(x, float) else x for k, x in v.items()})
    print("\n== open ==")
    for o in sorted(op, key=lambda x: x["entry_date"] or ""):
        print(o)


if __name__ == "__main__":
    main()
