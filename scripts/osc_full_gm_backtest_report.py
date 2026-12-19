# -*- coding: utf-8 -*-
"""汇总 OSC 完整逻辑掘金离线回测产物 → summary.json / summary.md。"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import statistics
from collections import Counter, defaultdict
from pathlib import Path


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _load_jsonl(path):
    rows = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        pass
    return rows


def _fnum(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def build(run_dir: Path):
    cfg = _load_json(run_dir / "run_config.json") or {}
    finish = _load_json(run_dir / "finish_summary.json") or {}
    book_dir = Path(cfg.get("book_dir") or (run_dir / "sandbox/t_io/state/weak_strong_book"))
    initial = float(cfg.get("initial_cash") or 200000.0)

    eq_rows = _load_jsonl(run_dir / "daily_equity.jsonl")
    if not eq_rows:
        eq_rows = list(finish.get("daily_equity") or [])
    eq_by_date = {}
    for r in eq_rows:
        d = str(r.get("date") or "")[:10]
        if d:
            eq_by_date[d] = r
    dates = sorted(eq_by_date)
    curve = []
    for d in dates:
        a = (eq_by_date[d] or {}).get("account") or {}
        eq = _fnum(a.get("equity"))
        if eq is None:
            avail, mv = _fnum(a.get("available")), _fnum(a.get("market_value"))
            if avail is not None and mv is not None:
                eq = avail + mv
        curve.append({"date": d, "equity": eq, "available": _fnum(a.get("available")),
                      "market_value": _fnum(a.get("market_value")),
                      "nav": _fnum(a.get("nav"))})
    equity_vals = [(c["date"], c["equity"]) for c in curve if c["equity"] is not None]
    peak = None
    max_dd = 0.0
    dd_date = ""
    rets = []
    prev = None
    for d, eq in equity_vals:
        if peak is None or eq > peak:
            peak = eq
        dd = eq / peak - 1.0 if peak else 0.0
        if dd < max_dd:
            max_dd = dd
            dd_date = d
        if prev is not None and prev > 0:
            rets.append(eq / prev - 1.0)
        prev = eq
    final_eq = equity_vals[-1][1] if equity_vals else None
    total_ret = (final_eq / initial - 1.0) if final_eq is not None and initial else None
    ann = None
    if total_ret is not None and len(equity_vals) > 1:
        try:
            ann = (1.0 + total_ret) ** (252.0 / max(1, len(equity_vals) - 1)) - 1.0
        except Exception:
            ann = None
    sharpe = None
    if len(rets) > 1:
        sd = statistics.pstdev(rets)
        if sd > 1e-12:
            sharpe = statistics.mean(rets) / sd * math.sqrt(252)

    # book positions
    book = _load_json(book_dir / "positions.json") or {}
    open_pos = book.get("open") or {}
    closed_pos = book.get("closed") or {}

    # fills / sells
    buys, sells = [], []
    for fp in sorted(book_dir.glob("fills_*.json")):
        payload = _load_json(fp) or {}
        for rec in payload.get("buys") or []:
            if not isinstance(rec, dict):
                continue
            r = dict(rec)
            r["_file"] = fp.name
            r["_date"] = str(payload.get("date") or fp.stem.split("_")[-1])
            buys.append(r)
    for fp in sorted(book_dir.glob("sells_morning_*.json")) + sorted(book_dir.glob("sells_close_*.json")):
        payload = _load_json(fp) or {}
        tag = "morning" if fp.name.startswith("sells_morning_") else "close"
        for rec in payload.get("sells") or []:
            if not isinstance(rec, dict):
                continue
            r = dict(rec)
            r["_file"] = fp.name
            r["_tag"] = tag
            r["_date"] = str(payload.get("date") or "")
            sells.append(r)

    buy_status = Counter(str(r.get("status") or "") for r in buys)
    buy_placed = [r for r in buys if int(r.get("qty_placed") or 0) > 0]
    buy_filled = [r for r in buy_placed if int(r.get("filled_qty") or 0) > 0]
    breaches = [r for r in buys if r.get("budget_bound_breach")]
    buy_fees = sum(_fnum(r.get("fee_actual") or r.get("fee") or 0) or 0 for r in buy_filled)
    buy_notional = sum((_fnum(r.get("filled_notional")) or
                        ((_fnum(r.get("filled_price")) or _fnum(r.get("price")) or 0) *
                         int(r.get("filled_qty") or 0))) for r in buy_filled)
    buy_slip_bp = []
    for r in buy_filled:
        ref = _fnum(r.get("price"))
        fp_ = _fnum(r.get("filled_price"))
        if ref and fp_ and ref > 0:
            buy_slip_bp.append((fp_ / ref - 1.0) * 10000.0)

    sell_status = Counter(str(r.get("status") or "") for r in sells)
    sell_placed = [r for r in sells if int(r.get("qty_placed") or 0) > 0]
    sell_filled = [r for r in sell_placed if int(r.get("filled_qty") or 0) > 0]
    sell_reason = Counter(str(r.get("reason") or "") for r in sell_placed)
    sell_fees = sum(_fnum(r.get("fee_actual") or r.get("fee") or 0) or 0 for r in sell_filled)
    sell_notional = sum((_fnum(r.get("filled_qty") or 0) * (_fnum(r.get("filled_price")) or 0)) for r in sell_filled)
    sell_slip_bp = []
    for r in sell_filled:
        ref = _fnum(r.get("price"))
        fp_ = _fnum(r.get("filled_price"))
        if ref and fp_ and ref > 0:
            sell_slip_bp.append((fp_ / ref - 1.0) * 10000.0)

    # daily buy/sell counts
    buys_by_date = Counter(r.get("_date") for r in buy_filled)
    sells_by_date = Counter(r.get("_date") for r in sell_filled)
    decision_summary = {}
    for fp in sorted(book_dir.glob("fills_*.json")):
        payload = _load_json(fp) or {}
        d = str(payload.get("date") or fp.stem.split("_")[-1])
        decision_summary[d] = {
            "buys": len(payload.get("buys") or []),
            "buys_placed": sum(1 for b in (payload.get("buys") or []) if int(b.get("qty_placed") or 0) > 0),
            "picks": [p.get("code") for p in (payload.get("picks") or [])],
            "skip_reason": payload.get("skip_reason") or payload.get("note") or "",
        }
    no_buy_days = []
    for d in dates:
        info = decision_summary.get(d)
        if not info or not info.get("buys_placed"):
            no_buy_days.append({"date": d, "info": info or {"missing_fills_file": True}})

    prescreen_stats = {}
    for fp in sorted(book_dir.glob("prescreen_*.json")):
        p = _load_json(fp) or {}
        d = str(p.get("date") or fp.stem.split("_")[-1])
        prescreen_stats[d] = {"candidates_n": p.get("candidates_n"), "ok": p.get("ok"),
                              "freshness": p.get("freshness")}
    # 10:00 数据门控样本（失败日通常这里是全候选/非法原因的唯一结构化证据）
    gate_failures = []
    gate_dir = book_dir.parents[1] / "validation" / "gate_samples"
    for fp in sorted(gate_dir.glob("*.json")) if gate_dir.exists() else []:
        p = _load_json(fp) or {}
        ds = p.get("data_status") or {}
        if ds.get("incomplete") or ds.get("invalid") or ds.get("missing") or ds.get("duplicates"):
            gate_failures.append({
                "date": p.get("date") or fp.stem,
                "requested_count": ds.get("requested_count"),
                "valid_count": ds.get("valid_count"),
                "incomplete_count": len(ds.get("incomplete") or []),
                "invalid": ds.get("invalid") or {},
                "missing": (ds.get("missing") or [])[:20],
                "duplicates": (ds.get("duplicates") or [])[:20],
                "errors": (ds.get("errors") or [])[:10],
                "stop_reason": ds.get("stop_reason") or "",
            })
    no_buy_reason_counts = Counter()
    for row in no_buy_days:
        info = row.get("info") or {}
        reason = str(info.get("skip_reason") or "")
        if info.get("missing_fills_file"):
            reason = "missing_fills_file"
        elif not reason:
            reason = "no_placed_orders"
        no_buy_reason_counts[reason] += 1
        row["reason"] = reason
        gf = next((g for g in gate_failures if g["date"] == row["date"]), None)
        if gf:
            row["gate_failure"] = gf

    callbacks = _load_jsonl(run_dir / "order_callbacks.jsonl")
    cb_status = Counter(str(c.get("status")) for c in callbacks)
    cb_orders = {}
    for c in callbacks:
        oid = str(c.get("order_id") or c.get("cl_ord_id") or c.get("seq"))
        cb_orders[oid] = c
    rejects = [c for c in callbacks if c.get("status") in (4, 8)]
    audit_rows = _load_jsonl(run_dir / "audit.jsonl")
    audit_events = Counter(str(r.get("event") or "") for r in audit_rows)
    risk_rows = _load_jsonl(run_dir / "risk.jsonl")
    risk_kinds = Counter(str(r.get("kind") or "") for r in risk_rows)
    lifecycle = _load_jsonl(run_dir / "lifecycle.jsonl")
    on_bar_exceptions = [r for r in lifecycle if r.get("event") == "on_bar_exception"]

    native_positions = finish.get("native_positions") or []
    native_map = {}
    for p in native_positions:
        sym = str(p.get("symbol") or "")
        code = sym.split(".")[-1]
        native_map[code] = int(p.get("volume") or 0)
    book_map = {str(c): int((v or {}).get("qty") or 0) for c, v in open_pos.items() if int((v or {}).get("qty") or 0) > 0}
    pos_keys = sorted(set(native_map) | set(book_map))
    pos_diff = {k: {"account": native_map.get(k, 0), "book": book_map.get(k, 0)}
                for k in pos_keys if native_map.get(k, 0) != book_map.get(k, 0)}

    # closed trades rough pnl
    closed_trades = []
    for code, rec in sorted(closed_pos.items()):
        if not isinstance(rec, dict):
            continue
        ep = _fnum(rec.get("entry_price"))
        xp = _fnum(rec.get("exit_price"))
        q = int(rec.get("exit_qty") or rec.get("qty") or 0)
        pnl = (xp - ep) * q if (ep is not None and xp is not None) else None
        closed_trades.append({"code": code, "entry_date": rec.get("entry_date"),
                              "exit_date": rec.get("exit_date"), "qty": q,
                              "entry_price": ep, "exit_price": xp,
                              "exit_reason": rec.get("exit_reason"), "pnl_approx": pnl,
                              "pnl_pct": (xp / ep - 1.0) if (ep and xp) else None})

    def _agg(vals):
        if not vals:
            return None
        return {"n": len(vals), "mean": statistics.mean(vals),
                "median": statistics.median(vals), "min": min(vals), "max": max(vals)}

    # 月度收益（权益曲线首尾）
    monthly = {}
    for ym in sorted({d[:7] for d in dates}):
        month_dates = [d for d in dates if d[:7] == ym]
        if not month_dates:
            continue
        start_eq = None
        prev_dates = [d for d in dates if d < month_dates[0]]
        if prev_dates:
            for c in curve:
                if c["date"] == prev_dates[-1]:
                    start_eq = c["equity"]
        else:
            start_eq = initial
        end_eq = None
        for c in curve:
            if c["date"] == month_dates[-1]:
                end_eq = c["equity"]
        monthly[ym] = ((end_eq / start_eq - 1.0)
                       if (start_eq and end_eq is not None) else None)
    cand_counts = [v.get("candidates_n") for v in prescreen_stats.values()
                   if isinstance(v.get("candidates_n"), (int, float))]
    stale_counts = []
    for v in prescreen_stats.values():
        fr = v.get("freshness") or {}
        if isinstance(fr.get("stale_dropped"), (int, float)):
            stale_counts.append(fr.get("stale_dropped"))

    summary = {
        "schema": "osc-full-gm-backtest-summary.v1",
        "run_dir": str(run_dir),
        "config": {k: cfg.get(k) for k in (
            "strategy_id", "start", "end", "initial_cash", "commission_ratio",
            "commission_unit", "slippage_ratio", "match_mode", "adjust",
            "is_production_strategy_id")},
        "engine_indicator": finish.get("indicator"),
        "equity": {
            "initial_cash": initial, "final_equity": final_eq,
            "final_available": curve[-1]["available"] if curve else None,
            "final_market_value": curve[-1]["market_value"] if curve else None,
            "total_return": total_ret, "annualized_return": ann,
            "max_drawdown": max_dd, "max_drawdown_date": dd_date,
            "sharpe_daily_approx": sharpe,
            "trading_days_recorded": len(dates),
            "first_date": dates[0] if dates else None,
            "last_date": dates[-1] if dates else None,
            "monthly_returns": monthly,
        },
        "trades": {
            "buy_orders_placed": len(buy_placed), "buy_orders_filled": len(buy_filled),
            "buy_status_counts": dict(buy_status),
            "buy_notional": buy_notional, "buy_fees": buy_fees,
            "buy_slippage_bp_vs_reference": _agg(buy_slip_bp),
            "budget_bound_breach_count": len(breaches),
            "budget_bound_breach_codes": [r.get("code") for r in breaches],
            "sell_orders_placed": len(sell_placed), "sell_orders_filled": len(sell_filled),
            "sell_status_counts": dict(sell_status),
            "sell_reason_counts": dict(sell_reason),
            "sell_notional": sell_notional, "sell_fees": sell_fees,
            "sell_slippage_bp_vs_reference": _agg(sell_slip_bp),
            "closed_in_book": len(closed_trades),
            "closed_win_rate_approx": (
                sum(1 for t in closed_trades if t.get("pnl_pct") is not None and t["pnl_pct"] > 0) /
                max(1, sum(1 for t in closed_trades if t.get("pnl_pct") is not None))),
        },
        "days": {
            "prescreen_days": len(prescreen_stats),
            "buy_days": len([d for d, n in buys_by_date.items() if n > 0]),
            "sell_days": len([d for d, n in sells_by_date.items() if n > 0]),
            "no_buy_days_count": len(no_buy_days),
            "no_buy_reason_counts": dict(no_buy_reason_counts),
            "no_buy_days": no_buy_days,
            "gate_data_failure_count": len(gate_failures),
            "gate_data_failures": gate_failures,
        },
        "positions_end": {
            "book_open_count": len(book_map), "native_open_count": len(native_map),
            "book_vs_account_diff": pos_diff,
            "book_closed_count": len(closed_pos),
        },
        "order_callbacks": {
            "total": len(callbacks), "status_counts": dict(cb_status),
            "reject_count": len(rejects),
            "rejects": rejects[:20],
        },
        "events": {"audit_counts": dict(audit_events), "risk_counts": dict(risk_kinds),
                   "on_bar_exceptions": on_bar_exceptions[:10]},
        "prescreen": prescreen_stats,
        "prescreen_agg": {
            "days": len(prescreen_stats),
            "candidates": _agg(cand_counts),
            "stale_dropped": _agg(stale_counts),
        },
        "closed_trades": closed_trades,
        "equity_curve": curve,
        "history_calls": finish.get("history_calls"),
        "history_errors": finish.get("history_errors"),
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return summary


def markdown(summary):
    c = summary["config"]
    e = summary["equity"]
    t = summary["trades"]
    d = summary["days"]
    p = summary["positions_end"]
    lines = [
        "# OSC 完整逻辑掘金离线回测汇总", "",
        "- 策略 ID: `%s` (production=%s)" % (c.get("strategy_id"), c.get("is_production_strategy_id")),
        "- 区间: `%s` ~ `%s`" % (c.get("start"), c.get("end")),
        "- 参数: 初始资金 %.2f / 佣金 %.6f / 滑点 %.6f / match_mode=%s / adjust=%s" % (
            float(c.get("initial_cash") or 0), float(c.get("commission_ratio") or 0),
            float(c.get("slippage_ratio") or 0), c.get("match_mode"), c.get("adjust")),
        "", "## 净值（账户口径 available+market_value）", "",
        "- 初始资金: %.2f" % e["initial_cash"],
        "- 期末权益: %s" % ("%.2f" % e["final_equity"] if e.get("final_equity") is not None else "NA"),
        "- 区间收益: %s" % ("%.4f%%" % (e["total_return"] * 100) if e.get("total_return") is not None else "NA"),
        "- 最大回撤: %.4f%% (%s)" % ((e.get("max_drawdown") or 0) * 100, e.get("max_drawdown_date")),
        "- 年化(近似): %s" % ("%.4f%%" % (e["annualized_return"] * 100) if e.get("annualized_return") is not None else "NA"),
        "- 交易日记录数: %s (%s ~ %s)" % (e["trading_days_recorded"], e["first_date"], e["last_date"]),
        "- GM engine `indicator`: `%s`" % json.dumps(summary.get("engine_indicator"), ensure_ascii=False),
        "", "## 交易统计", "",
        "- 买入委托 %s / 成交 %s；状态 %s" % (t["buy_orders_placed"], t["buy_orders_filled"], t["buy_status_counts"]),
        "- 买入名义 %.2f；买入费用 %.2f；买入滑点(bp vs 参考价) %s" % (
            t["buy_notional"], t["buy_fees"], json.dumps(t["buy_slippage_bp_vs_reference"], ensure_ascii=False)),
        "- `budget_bound_breach` 笔数 %s （GM 回测滑点施加于限价单成交价，非策略下单价）" % t["budget_bound_breach_count"],
        "- 卖出委托 %s / 成交 %s；原因 %s；状态 %s" % (
            t["sell_orders_placed"], t["sell_orders_filled"], t["sell_reason_counts"], t["sell_status_counts"]),
        "- 卖出名义 %.2f；卖出费用 %.2f；卖出滑点(bp，相对信号参考价非执行限价) %s" % (
            t["sell_notional"], t["sell_fees"], json.dumps(t["sell_slippage_bp_vs_reference"], ensure_ascii=False)),
        "- 账本已平仓 %s 笔（近似胜率 %.3f）" % (t["closed_in_book"], t["closed_win_rate_approx"]),
        "", "## 天数与覆盖", "",
        "- 预筛日数 %s / 买入日数 %s / 卖出日数 %s / 无买入日数 %s" % (
            d["prescreen_days"], d["buy_days"], d["sell_days"], d["no_buy_days_count"]),
        "- 无买入原因分布: %s" % json.dumps(d.get("no_buy_reason_counts"), ensure_ascii=False),
        "- 10:00 行情门控失败日数: %s" % d.get("gate_data_failure_count"),
        "- 期末持仓: 账本 %s / 账户 %s；差异 %s" % (
            p["book_open_count"], p["native_open_count"], p["book_vs_account_diff"]),
        "", "## 月度收益（账户权益口径）", "",
    ]
    for ym, ret in (summary.get("equity", {}).get("monthly_returns") or {}).items():
        lines.append("- %s: %s" % (ym, ("%.4f%%" % (ret * 100)) if ret is not None else "NA"))
    lines += [
        "",
        "- 审计事件 top: %s" % json.dumps(
            dict(sorted(summary["events"]["audit_counts"].items(), key=lambda kv: -kv[1])[:15]), ensure_ascii=False),
        "- risk 事件: %s" % json.dumps(summary["events"]["risk_counts"], ensure_ascii=False),
    ]
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    a = ap.parse_args()
    run_dir = Path(a.run_dir).resolve()
    s = build(run_dir)
    (run_dir / "summary.md").write_text(markdown(s), encoding="utf-8")
    print(run_dir / "summary.json")
    print(run_dir / "summary.md")


if __name__ == "__main__":
    main()
