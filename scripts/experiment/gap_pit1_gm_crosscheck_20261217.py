# -*- coding: utf-8 -*-
"""OSC GAP-PIT-1 · 本地参考审计与掘金回测产物离线比较器。

只读本地 PIT 快照/缓存与两次 GM 回测输出（asc/desc），只写研究目录。
差异分为 input_data_mismatch / selection_mismatch / quantity_mismatch /
native_fill_difference / fee_difference / exit_semantics_mismatch / eod_difference /
unexplained；存在 unexplained 不得判 PASS。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "execution" / "auto"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import osc_gap_pit1 as G  # noqa: E402
from core import osc_gap_pit1_close as C  # noqa: E402
from core import osc_gap_pit1_gm_adapter as A  # noqa: E402

SCHEMA = "osc-gap-pit1-gm-crosscheck.v1"
TOL = 0.01


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _read_csv(path: Path):
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def _write_json(path: Path, payload):
    path.write_text(json.dumps(A.json_safe(payload), ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def _write_csv(path: Path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            out = {}
            for field in fields:
                value = row.get(field)
                if value is None:
                    out[field] = "NA"
                elif isinstance(value, (dict, list)):
                    out[field] = json.dumps(A.json_safe(value), ensure_ascii=False,
                                            sort_keys=True, allow_nan=False)
                else:
                    out[field] = value
            writer.writerow(out)


def _valid_cash(report):
    summary = (report or {}).get("summary") or {}
    try:
        cash = float(summary.get("cash_available"))
    except (TypeError, ValueError, OverflowError):
        return None, ["exec_report_cash_available_missing_or_invalid"]
    problems = []
    if not math.isfinite(cash) or cash < 0:
        problems.append("exec_report_cash_available_missing_or_invalid")
    if summary.get("cash_read_ok") is not True:
        problems.append("exec_report_cash_read_not_ok")
    return (cash if not problems else None), problems


def _pool(snapshot, audit, temp):
    rows = []
    for code in audit.get("decision_replay", {}).get("qualified_codes") or []:
        rec = snapshot["candidates"][code]
        bar = snapshot["bars"][code]
        prev = float(rec["prev_close"])
        ma20 = float(rec["ma20"])
        rows.append({
            "code": str(code), "entry_date": str(snapshot["date"]),
            "gap": A._w50().gap_at_1000(bar["close"], prev),
            "entry_price": float(bar["close"]), "entry_bar": dict(bar),
            "prev_close": prev, "ma20": ma20, "dev20": prev / ma20 - 1.0,
            "board": rec.get("board") or "", "temp": temp,
        })
    return rows


def _events(path: Path):
    out = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            continue
    return out


def _num(value):
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


def _run_meta(run_dir: Path):
    config = _load_json(run_dir / "config.json")
    summary = _load_json(run_dir / "summary.json")
    intentions = _read_csv(run_dir / "intentions.csv")
    orders = _read_csv(run_dir / "orders.csv")
    fills = _read_csv(run_dir / "fills.csv")
    equity = _read_csv(run_dir / "equity_daily.csv")
    events = _events(run_dir / "events.jsonl")
    return {"dir": str(run_dir), "config": config, "summary": summary,
            "intentions": intentions, "orders": orders, "fills": fills,
            "equity": equity, "events": events}


def _local_reference(root: Path, entry_date: str, as_of: str):
    state = root / "t_io" / "state" / "weak_strong_book"
    samples = root / "t_io" / "validation" / "gate_samples"
    snapshot = _load_json(samples / f"{entry_date}.json")
    decision = _load_json(state / f"decision_{entry_date}.json")
    prescreen = _load_json(state / f"prescreen_{entry_date}.json")
    day_state = _load_json(state / f"day_state_{entry_date}.json")
    report = _load_json(state / f"exec_report_{entry_date}.json")
    audit = G.audit_day(snapshot, decision, prescreen, day_state, entry_date)
    params = snapshot.get("execution_params") if isinstance(snapshot, dict) else None
    cash, cash_problems = _valid_cash(report)
    problems = []
    if not audit.get("entry_snapshot_ready"):
        problems.extend(audit.get("reasons") or ["entry_snapshot_not_ready"])
    problems.extend(A.validate_execution_params(params))
    problems.extend(cash_problems)
    cal_payload = _load_json(root / "t_io" / "cache" / "daily_kline" / "index_sh000001.json")
    cutoff = datetime.fromisoformat(as_of)
    trading_days = sorted({str(r.get("date"))[:10] for r in (cal_payload.get("rows") or [])
                           if isinstance(r, dict) and r.get("date")})
    trading_days = [d for d in trading_days if d <= cutoff.date().isoformat()]
    if problems:
        return {"ready": False, "reasons": problems, "audit": audit,
                "trading_days": trading_days, "params": params,
                "starting_cash": cash, "arms": {}}
    minute_dir = root / "t_io" / "cache" / "tushare_mins"
    daily_dir = root / "t_io" / "cache" / "daily_kline"
    pool = _pool(snapshot, audit, params.get("temp"))
    selected = A._w50().select_arms(pool, top_n=int(params["top_n"]))
    arms = {}
    for arm in A.ARMS:
        intent = A.build_intentions_from_audited(entry_date, arm, snapshot, audit, cash, params)
        entries, _ = A._w50().allocate_entries(
            selected[arm], cash, single_budget=params["single_budget"],
            daily_budget=params["daily_budget"], cash_headroom=params["cash_headroom"])
        filled = [r for r in entries if r.get("entry_status") == "filled"
                  and int(r.get("qty") or 0) > 0]
        audits = []
        for row in filled:
            code = row["code"]
            suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
            minute = _load_json(minute_dir / f"{code}.{suffix}_5min.json")
            daily = _load_json(daily_dir / f"{code}.json")
            audits.append(C.audit_trade(row, minute, daily, trading_days, cutoff))
        equity = C.build_daily_equity(entry_date, cash, filled, audits,
                                      trading_days, cutoff) if filled else []
        arms[arm] = {"intent": intent, "entries": entries, "filled": filled,
                     "audits": audits, "equity": equity}
    return {"ready": True, "audit": audit, "trading_days": trading_days,
            "params": params, "starting_cash": cash, "arms": arms,
            "daily_by_code": {str(r["code"]): _load_json(daily_dir / f"{r['code']}.json")
                              for arm_rows in arms.values() for r in arm_rows["filled"]},
            "as_of": as_of}


def _fill_signature(fills, code):
    rows = [f for f in fills if str(f.get("code")) == str(code)]
    qty = sum(int(_num(f.get("incremental_qty")) or 0) for f in rows)
    notional = sum((_num(f.get("incremental_qty")) or 0) * (_num(f.get("fill_vwap")) or 0)
                   for f in rows)
    vwap = notional / qty if qty > 0 else None
    native_fee = sum((_num(f.get("native_fee")) or 0) for f in rows)
    norm_fee = sum((_num(f.get("normalized_fee")) or 0) for f in rows)
    return {"qty": qty, "vwap": vwap, "native_fee": native_fee,
            "normalized_fee": norm_fee, "rows": rows}


ATTRIBUTABLE_CLASSES = {"match", "input_data_mismatch", "native_fill_difference",
                        "fee_difference", "eod_difference"}


def _explained_for(classes) -> bool:
    clean = {c for c in classes if c and c != "match"}
    return bool(clean) and clean <= ATTRIBUTABLE_CLASSES if clean else True


def _order_code(row) -> str:
    iid = str((row or {}).get("intent_id") or "")
    parts = iid.split("|")
    return parts[2] if len(parts) >= 3 else ""


def _orders_for(gm, code, side):
    return [o for o in (gm.get("orders") or [])
            if str(o.get("side") or "").upper() == side and _order_code(o) == str(code)]


def _order_no_fill_reason(orders):
    """返回 (is_explained, note)。有订单无成交且无原因必须保持 unknown/unexplained。"""
    if not orders:
        return False, "no_gm_order_recorded"
    statuses = [str(o.get("status") or "") for o in orders]
    reasons = [str(o.get("reject_reason") or "").strip() for o in orders]
    terminal = {"Rejected", "Canceled", "Expired", "Stopped", "DoneForDay"}
    if all(s in terminal for s in statuses) and all(r or s in {"Canceled", "Expired", "Stopped"} for s, r in zip(statuses, reasons)):
        return True, "order_status=" + "|".join(statuses) + (";reason=" + "|".join(r for r in reasons if r) if any(reasons) else "")
    return False, "order_without_fill_without_recorded_reason:status=" + "|".join(statuses)


def _classify_selection(local_intents, gm_intents, input_mismatch_codes):
    local_map = {str(r["code"]): r for r in local_intents}
    gm_map = {str(r["code"]): r for r in gm_intents}
    rows = []
    for code in sorted(set(local_map) | set(gm_map)):
        lr = local_map.get(code)
        gr = gm_map.get(code)
        diffs = []
        note = ""
        if code in input_mismatch_codes:
            diffs.append("input_data_mismatch")
            note = "qualified_entry_bar_mismatch"
        if bool(lr) != bool(gr):
            diffs.append("selection_mismatch")
        elif lr and gr:
            if int(_num(lr.get("rank")) or 0) != int(_num(gr.get("rank")) or 0):
                diffs.append("selection_mismatch")
            if int(_num(lr.get("reference_qty")) or 0) != int(_num(gr.get("reference_qty")) or 0):
                diffs.append("quantity_mismatch")
            lg, gg = _num(lr.get("gap")), _num(gr.get("gap"))
            if (lg is None) != (gg is None) or (lg is not None and abs(lg - gg) > 1e-8):
                diffs.append("selection_mismatch")
        classes = sorted(set(diffs)) or ["match"]
        rows.append({
            "entry_date": "", "arm": "", "code": code,
            "local_selected": lr is not None, "gm_selected": gr is not None,
            "local_rank": lr.get("rank") if lr else None,
            "gm_rank": gr.get("rank") if gr else None,
            "local_qty": lr.get("reference_qty") if lr else None,
            "gm_qty": gr.get("reference_qty") if gr else None,
            "local_gap": lr.get("gap") if lr else None,
            "gm_gap": gr.get("gap") if gr else None,
            "diff_class": "|".join(classes),
            "explained": _explained_for(classes),
            "note": note,
        })
    return rows


def _classify_fills(arm, local, gm, input_mismatch_codes):
    rows = []
    local_entries = {str(r["code"]): r for r in local["entries"]}
    buy_fills = [f for f in gm["fills"] if str(f.get("side")).upper() == "BUY"]
    codes = sorted(set(local_entries) | {str(f.get("code")) for f in buy_fills})
    for code in codes:
        le = local_entries.get(code)
        sig = _fill_signature(buy_fills, code)
        lqty = int(_num(le.get("qty")) or 0) if le else 0
        lprice = _num(le.get("entry_price")) if le else None
        lnotional = _num(le.get("buy_notional")) if le else None
        lfee = _num(le.get("entry_fee")) if le else None
        diffs = []
        notes = []
        if code in input_mismatch_codes:
            diffs.append("input_data_mismatch")
            notes.append("qualified_entry_bar_mismatch")
        if lqty != int(sig["qty"]):
            diffs.append("native_fill_difference")
            if lqty > 0 and int(sig["qty"]) == 0:
                orders = _orders_for(gm, code, "BUY")
                known, why = _order_no_fill_reason(orders)
                notes.append(why)
                if not known:
                    diffs.append("unexplained")
            elif lqty == 0 and int(sig["qty"]) > 0:
                notes.append("native_fill_on_unexecutable_reference")
        if lprice is not None and sig["vwap"] is not None and abs(lprice - sig["vwap"]) > 1e-6:
            diffs.append("native_fill_difference")
        if sig["native_fee"] and sig["normalized_fee"] and abs(sig["native_fee"] - sig["normalized_fee"]) > TOL:
            diffs.append("fee_difference")
        if lfee is not None and sig["normalized_fee"] and abs(lfee - sig["normalized_fee"]) > TOL:
            diffs.append("fee_difference")
        classes = sorted(set(diffs)) or ["match"]
        rows.append({
            "entry_date": "", "arm": arm, "code": code, "side": "BUY",
            "reference_qty": lqty, "reference_price": lprice,
            "reference_notional": lnotional, "reference_fee": lfee,
            "native_qty": sig["qty"], "native_vwap": sig["vwap"],
            "native_fee": sig["native_fee"], "normalized_fee": sig["normalized_fee"],
            "diff_class": "|".join(classes),
            "explained": _explained_for(classes),
            "note": ";".join(n for n in notes if n),
        })
    return rows


def _classify_exits(arm, local, gm, input_mismatch_codes):
    rows = []
    local_audits = {str(r["code"]): r for r in local["audits"]}
    signals = {}
    for ev in gm["events"]:
        if ev.get("event") == "exit_signal":
            signals.setdefault(str(ev.get("code")), ev)
    sell_fills = [f for f in gm["fills"] if str(f.get("side")).upper() == "SELL"]
    codes = sorted(set(local_audits) | set(signals))
    for code in codes:
        la = local_audits.get(code) or {}
        sig = signals.get(code)
        sf = _fill_signature(sell_fills, code)
        l_exit_date = la.get("exit_date")
        l_reason = la.get("exit_reason")
        l_price = _num(la.get("exit_price"))
        l_qty = int(_num((local_audits.get(code) or {}).get("qty")) or 0)
        g_date = sig.get("date") if sig else None
        g_reason = sig.get("reason") if sig else None
        g_price = _num(sig.get("reference_exit_price")) if sig else None
        diffs = []
        notes = []
        if code in input_mismatch_codes:
            diffs.append("input_data_mismatch")
            notes.append("qualified_entry_bar_mismatch")
        if l_exit_date or g_date:
            if str(l_exit_date or "") != str(g_date or "") or str(l_reason or "") != str(g_reason or ""):
                diffs.append("exit_semantics_mismatch")
        if l_price is not None and g_price is not None and abs(l_price - g_price) > 1e-6:
            diffs.append("exit_semantics_mismatch")
        if g_date and sf["vwap"] is None:
            orders = _orders_for(gm, code, "SELL")
            known, why = _order_no_fill_reason(orders)
            notes.append(why)
            if known:
                diffs.append("native_fill_difference")
            else:
                diffs.append("unexplained")
        if l_price is not None and sf["vwap"] is not None and abs(l_price - sf["vwap"]) > 1e-6:
            diffs.append("native_fill_difference")
        if sf["native_fee"] and sf["normalized_fee"] and abs(sf["native_fee"] - sf["normalized_fee"]) > TOL:
            diffs.append("fee_difference")
        classes = sorted(set(diffs)) or ["match"]
        rows.append({
            "entry_date": "", "arm": arm, "code": code,
            "local_exit_date": l_exit_date, "local_exit_reason": l_reason,
            "local_exit_price": l_price, "local_qty": l_qty,
            "gm_exit_date": g_date, "gm_exit_reason": g_reason,
            "gm_reference_exit_price": g_price,
            "gm_sell_qty": sf["qty"], "gm_sell_vwap": sf["vwap"],
            "gm_native_fee": sf["native_fee"], "gm_normalized_fee": sf["normalized_fee"],
            "diff_class": "|".join(classes),
            "explained": _explained_for(classes),
            "note": ";".join(n for n in notes if n),
        })
    return rows


def _flow_add(flow, key, qty, notional, fee, native_fee=0.0):
    row = flow[key]
    row["qty"] += int(qty)
    row["notional"] += float(notional)
    row["fee"] += float(fee)
    row["native_fee"] += float(native_fee or 0.0)


def _local_ref_flows(local_arm, date):
    flow = defaultdict(lambda: {"qty": 0, "notional": 0.0, "fee": 0.0, "native_fee": 0.0})
    for row in local_arm.get("filled") or []:
        code = str(row.get("code"))
        qty = int(_num(row.get("qty")) or 0)
        price = _num(row.get("entry_price")) or 0.0
        if qty > 0:
            _flow_add(flow, (code, "BUY"), qty, qty * price,
                      _num(row.get("entry_fee")) or 0.0)
    for audit in local_arm.get("audits") or []:
        if not audit.get("exit_date") or str(audit.get("exit_date")) > str(date):
            continue
        code = str(audit.get("code"))
        qty = int(_num(audit.get("qty")) or 0)
        price = _num(audit.get("exit_price")) or 0.0
        if qty > 0 and price > 0:
            _flow_add(flow, (code, "SELL"), qty, qty * price,
                      _num(audit.get("sell_fee")) or 0.0)
    return flow


def _gm_flows(gm, date):
    flow = defaultdict(lambda: {"qty": 0, "notional": 0.0, "fee": 0.0, "native_fee": 0.0})
    for fill in gm.get("fills") or []:
        fdate = str(fill.get("fill_time") or "")[:10]
        if not fdate or fdate > str(date):
            continue
        code = str(fill.get("code"))
        side = str(fill.get("side") or "").upper()
        qty = int(_num(fill.get("incremental_qty")) or 0)
        vwap = _num(fill.get("fill_vwap"))
        if qty <= 0 or vwap is None or side not in ("BUY", "SELL"):
            continue
        _flow_add(flow, (code, side), qty, qty * vwap,
                  _num(fill.get("normalized_fee")) or 0.0,
                  _num(fill.get("native_fee")) or 0.0)
    return flow


def _local_open_qty(local_arm, date):
    out = defaultdict(int)
    audits = {str(a.get("code")): a for a in local_arm.get("audits") or []}
    for row in local_arm.get("filled") or []:
        code = str(row.get("code"))
        audit = audits.get(code) or {}
        exit_date = audit.get("exit_date")
        if exit_date is None or str(exit_date) > str(date):
            out[code] += int(_num(row.get("qty")) or 0)
    return out


def _net_positions(flow, side_balance=None):
    out = defaultdict(int)
    for (code, side), row in flow.items():
        if side == "BUY":
            out[code] += int(row["qty"])
        else:
            out[code] -= int(row["qty"])
    return {k: v for k, v in out.items() if v > 0}


def _parse_eod_closes(raw):
    if isinstance(raw, dict):
        return {str(k): _num(v) for k, v in raw.items()}
    if not raw:
        return {}
    try:
        obj = json.loads(str(raw))
        if isinstance(obj, dict):
            return {str(k): _num(v) for k, v in obj.items()}
    except Exception:
        pass
    return {}


def _classify_equity(arm, local, gm, input_mismatch_codes):
    rows = []
    local_eq = {(str(r.get("date")), str(r.get("arm", arm)) if r.get("arm") else arm): r
                for r in local["equity"]}
    gm_eq = {str(r.get("date")): r for r in gm["equity"]}
    for date in sorted(set(k[0] for k in local_eq) | set(gm_eq)):
        le = local_eq.get((date, arm)) or {}
        ge = gm_eq.get(date) or {}
        lval = _num(le.get("total_equity"))
        gval = _num(ge.get("total_equity"))
        lstatus = le.get("status")
        gstatus = ge.get("status")
        diffs = []
        notes = []
        tol = TOL
        if input_mismatch_codes:
            diffs.append("input_data_mismatch")
            notes.append("qualified_entry_bar_mismatch")
        # 非 complete 或缺失值场景：已知缺失原因归 eod_difference，否则未知。
        if lval is None or gval is None:
            if lstatus == gstatus and lval is None and gval is None:
                classes = ["match"]
            elif (lstatus == "open_censored" and gstatus == "open_censored"):
                classes = ["match"]
            elif gstatus == "not_run/insufficient_data" or lstatus == "not_run/insufficient_data":
                gm_reasons = (ge.get("reasons") or "") if isinstance(ge.get("reasons"), str) else " ".join(ge.get("reasons") or [])
                if any(k in str(gm_reasons) for k in ("eod", "daily", "missing", "insufficient")):
                    classes = ["eod_difference"]
                    notes.append("missing_required_daily_data")
                else:
                    classes = ["unexplained"]
                    notes.append("missing_equity_without_known_reason")
            else:
                classes = ["eod_difference"] if (lval is None) != (gval is None) else ["unexplained"]
            rows.append({
                "entry_date": "", "arm": arm, "date": date,
                "local_status": lstatus, "gm_status": gstatus,
                "local_total_equity": lval, "gm_total_equity": gval,
                "total_diff": None if lval is None or gval is None else gval - lval,
                "price_effect": None, "qty_effect_cash": None, "fee_effect": None,
                "qty_effect_market": None, "eod_effect": None,
                "explained_diff": None, "residual": None,
                "native_vs_normalized_fee_effect": None,
                "native_bridge_residual": None,
                "gm_native_cash": _num(ge.get("native_cash")),
                "gm_native_equity": _num(ge.get("native_equity")),
                "gm_native_market_value": _num(ge.get("native_market_value")),
                "gm_native_fee_total": _num(ge.get("native_fee_total")),
                "gm_normalized_fee_total": _num(ge.get("normalized_fee_total")),
                "gm_eod_source": ge.get("eod_source"),
                "diff_class": "|".join(sorted(set(classes))),
                "explained": _explained_for(classes),
                "note": ";".join(notes),
            })
            continue
        # 双侧 complete：逐笔残差桥接
        ref_flow = _local_ref_flows(local, date)
        gm_flow = _gm_flows(gm, date)
        price_eff = qty_cash_eff = fee_eff = native_fee_eff = 0.0
        for key in sorted(set(ref_flow) | set(gm_flow)):
            code, side = key
            if side not in ("BUY", "SELL"):
                continue
            r = ref_flow.get(key) or {"qty": 0, "notional": 0.0, "fee": 0.0}
            g = gm_flow.get(key) or {"qty": 0, "notional": 0.0, "fee": 0.0, "native_fee": 0.0}
            rq, gq = int(r["qty"]), int(g["qty"])
            if rq == 0 and gq == 0:
                continue
            rv = (r["notional"] / rq) if rq > 0 else 0.0
            sign = -1.0 if side == "BUY" else 1.0
            qty_eff = (gq - rq) * rv
            price_eff_i = (g["notional"] - r["notional"]) - qty_eff
            qty_cash_eff += sign * qty_eff
            price_eff += sign * price_eff_i
            fee_eff += -(g["fee"] - r["fee"])
            native_fee_eff += -(g["native_fee"] - g["fee"])
        # 持仓市值差：数量差 + EOD close 差
        ref_open = _local_open_qty(local, date)
        gm_open = _net_positions(gm_flow)
        gm_closes = _parse_eod_closes(ge.get("eod_closes"))
        local_closes = {}
        for code in set(ref_open) | set(gm_open):
            payload = (local.get("daily_by_code") or {}).get(code)
            if payload:
                aud = C.audit_eod_cache(payload, date, local.get("as_of") or ge.get("as_of") or str(date) + " 23:59:59")
                if aud.get("status") == "complete":
                    local_closes[code] = aud.get("close")
        qty_mkt_eff = eod_eff = 0.0
        for code in sorted(set(ref_open) | set(gm_open)):
            rq, gq = int(ref_open.get(code, 0)), int(gm_open.get(code, 0))
            if rq == 0 and gq == 0:
                continue
            rc = local_closes.get(code)
            gc = gm_closes.get(code)
            if gc is None and rc is None:
                continue
            if gc is None:
                gc = rc
            if rc is None:
                rc = gc
            qty_mkt_eff += (gq - rq) * gc
            eod_eff += rq * (gc - rc)
        total_diff = gval - lval
        explained_diff = price_eff + qty_cash_eff + fee_eff + qty_mkt_eff + eod_eff
        residual = total_diff - explained_diff
        if abs(price_eff) > tol or abs(qty_cash_eff) > tol or abs(qty_mkt_eff) > tol:
            diffs.append("native_fill_difference")
        if abs(fee_eff) > tol:
            diffs.append("fee_difference")
        if abs(eod_eff) > tol or (ge.get("eod_source") not in (None, "", "local_verified_eod", "not_applicable_no_position")):
            diffs.append("eod_difference")
        if lstatus and gstatus and lstatus != gstatus:
            diffs.append("eod_difference")
        if abs(residual) > tol:
            diffs.append("unexplained")
            notes.append(f"residual={residual:.6f}")
        classes = sorted(set(diffs)) or ["match"]
        native_cash = _num(ge.get("native_cash"))
        native_eq = _num(ge.get("native_equity"))
        native_mv = _num(ge.get("native_market_value"))
        native_fee_total = _num(ge.get("native_fee_total"))
        norm_fee_total = _num(ge.get("normalized_fee_total"))
        native_bridge_residual = None
        if native_eq is not None and gval is not None and native_cash is not None and native_mv is not None:
            # native_equity = native_available + native_market_value；
            # gm_total_equity = normalized_cash + gm_market_value
            # 差额 = -(native_fee - normalized_fee) + (native_mv - gm_mv) 才在桥内。
            native_bridge_residual = ((native_eq - gval)
                                      - (native_fee_eff + (native_mv - (_num(ge.get("market_value")) or 0.0))))
        rows.append({
            "entry_date": "", "arm": arm, "date": date,
            "local_status": lstatus, "gm_status": gstatus,
            "local_total_equity": lval, "gm_total_equity": gval,
            "total_diff": total_diff,
            "price_effect": price_eff, "qty_effect_cash": qty_cash_eff,
            "fee_effect": fee_eff, "qty_effect_market": qty_mkt_eff,
            "eod_effect": eod_eff, "explained_diff": explained_diff,
            "residual": residual,
            "native_vs_normalized_fee_effect": native_fee_eff,
            "native_bridge_residual": native_bridge_residual,
            "gm_native_cash": native_cash,
            "gm_native_equity": native_eq,
            "gm_native_market_value": native_mv,
            "gm_native_fee_total": native_fee_total,
            "gm_normalized_fee_total": norm_fee_total,
            "gm_eod_source": ge.get("eod_source"),
            "diff_class": "|".join(classes),
            "explained": _explained_for(classes),
            "note": ";".join(notes),
        })
    return rows


def run_comparison(root: Path, entry_date: str, asc_dir: Path, desc_dir: Path,
                   out_dir: Path, as_of: str):
    root = root.resolve()
    out = A.validate_output_dir(root, out_dir)
    if out.exists() and any(out.iterdir()):
        raise FileExistsError("comparison_out_exists_nonempty:" + str(out))
    out.mkdir(parents=True, exist_ok=True)
    runs = {A.ARMS[0]: _run_meta(Path(asc_dir).resolve()),
            A.ARMS[1]: _run_meta(Path(desc_dir).resolve())}
    local = _local_reference(root, entry_date, as_of)
    summary = {
        "schema": SCHEMA,
        "entry_date": entry_date, "as_of": as_of,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "runs": {arm: {"dir": meta["dir"],
                       "status": (meta["summary"] or {}).get("status"),
                       "sample_role": (meta["summary"] or {}).get("sample_role"),
                       "run_id": (meta["summary"] or {}).get("run_id")}
                 for arm, meta in runs.items()},
        "local_entry_ready": bool(local.get("ready")),
        "local_entry_reasons": local.get("reasons") or [],
        "research_only": True,
        "production_change_authorized": False,
        "unexplained_count": 0,
        "diff_counts": {},
    }
    fields_selection = ["entry_date", "arm", "code", "local_selected", "gm_selected",
                        "local_rank", "gm_rank", "local_qty", "gm_qty", "local_gap",
                        "gm_gap", "diff_class", "explained", "note"]
    fields_fill = ["entry_date", "arm", "code", "side", "reference_qty",
                   "reference_price", "reference_notional", "reference_fee",
                   "native_qty", "native_vwap", "native_fee", "normalized_fee",
                   "diff_class", "explained", "note"]
    fields_exit = ["entry_date", "arm", "code", "local_exit_date",
                   "local_exit_reason", "local_exit_price", "local_qty",
                   "gm_exit_date", "gm_exit_reason", "gm_reference_exit_price",
                   "gm_sell_qty", "gm_sell_vwap", "gm_native_fee",
                   "gm_normalized_fee", "diff_class", "explained", "note"]
    fields_equity = ["entry_date", "arm", "date", "local_status", "gm_status",
                     "local_total_equity", "gm_total_equity", "total_diff",
                     "price_effect", "qty_effect_cash", "fee_effect",
                     "qty_effect_market", "eod_effect", "explained_diff",
                     "residual", "native_vs_normalized_fee_effect",
                     "native_bridge_residual", "gm_native_cash",
                     "gm_native_equity", "gm_native_market_value",
                     "gm_native_fee_total", "gm_normalized_fee_total",
                     "gm_eod_source", "diff_class", "explained", "note"]
    sel_rows, fill_rows, exit_rows, eq_rows = [], [], [], []
    blocked_reasons = []
    if not local.get("ready"):
        blocked_reasons.extend(local.get("reasons") or ["local_entry_not_ready"])
    for arm, meta in runs.items():
        s = meta["summary"] or {}
        if str(s.get("status")) != "completed_research_crosscheck":
            blocked_reasons.append(f"{arm}:{(s.get('status') or 'missing_summary')}")
        if not s.get("research_only"):
            blocked_reasons.append(f"{arm}:not_research_only")
    if not all((m.get("summary") or {}).get("research_only") for m in runs.values()):
        summary["status"] = "not_applicable/engineering_only"
        summary["blocked_reasons"] = ["run_is_engineering_only"]
        conclusion = "BLOCKED_DATA"
    elif blocked_reasons:
        summary["status"] = "not_run/insufficient_data"
        summary["blocked_reasons"] = sorted(set(blocked_reasons))
        conclusion = "BLOCKED_DATA"
    else:
        for arm, meta in runs.items():
            la = local["arms"][arm]
            # input mismatch codes from events in this run
            mismatch_codes = set()
            for ev in meta["events"]:
                if ev.get("event") == "entry_bar_compare" and not ev.get("input_match", True):
                    mismatch_codes.add(str(ev.get("code")))
            sel = _classify_selection(
                la["intent"].get("intentions") or [], meta["intentions"], mismatch_codes)
            for row in sel:
                row.update(entry_date=entry_date, arm=arm)
            sel_rows.extend(sel)
            fill_rows.extend(_classify_fills(arm, la, meta, mismatch_codes))
            exit_rows.extend(_classify_exits(arm, la, meta, mismatch_codes))
            eq_rows.extend(_classify_equity(arm, la, meta, mismatch_codes))
        for row in fill_rows + exit_rows:
            row["entry_date"] = entry_date
        for row in eq_rows:
            row["entry_date"] = entry_date
        diff_counts = {}
        for rows in (sel_rows, fill_rows, exit_rows, eq_rows):
            for row in rows:
                cls = str(row.get("diff_class") or "match")
                if cls == "match":
                    continue
                for part in cls.split("|"):
                    diff_counts[part] = diff_counts.get(part, 0) + 1
        summary["diff_counts"] = diff_counts
        summary["unexplained_count"] = int(diff_counts.get("unexplained", 0))
        fatal = any(diff_counts.get(k) for k in (
            "selection_mismatch", "quantity_mismatch", "exit_semantics_mismatch", "unexplained"))
        if summary["unexplained_count"]:
            conclusion = "FAIL_IMPLEMENTATION"
        elif fatal:
            conclusion = "FAIL_IMPLEMENTATION"
        elif any(diff_counts.get(k) for k in (
                "native_fill_difference", "fee_difference", "eod_difference")):
            conclusion = "EXECUTION_SEMANTICS_DIFF"
        elif diff_counts.get("input_data_mismatch"):
            conclusion = "EXECUTION_SEMANTICS_DIFF"
        else:
            conclusion = "PASS_CROSSCHECK"
        summary["status"] = "compared"
    summary["comparison_conclusion"] = conclusion
    summary["boundary"] = ("本结果只验证实现、数据和执行语义；不改变 GAP-PIT-1 "
                           "独立样本计数，不授权修改生产排序或卖点，不构成实盘放行。")
    _write_csv(out / "selection_diff.csv", fields_selection, sel_rows)
    _write_csv(out / "fill_diff.csv", fields_fill, fill_rows)
    _write_csv(out / "exit_diff.csv", fields_exit, exit_rows)
    _write_csv(out / "equity_diff.csv", fields_equity, eq_rows)
    _write_json(out / "comparison_summary.json", summary)
    lines = [
        "# GAP-PIT-1 掘金回测交叉比较", "",
        f"- 入场日：{entry_date}；as_of：{as_of}",
        f"- 本地入场闸门：{'通过' if local.get('ready') else '未通过'}",
        f"- 状态：`{summary.get('status')}`；判词：`{conclusion}`",
        f"- unexplained 行数：{summary['unexplained_count']}",
        "", "## 阻断原因", "",
    ]
    if summary.get("blocked_reasons") or local.get("reasons"):
        for reason in sorted(set((summary.get("blocked_reasons") or []) + (local.get("reasons") or []))):
            lines.append(f"- `{reason}`")
    else:
        lines.append("- 无")
    lines += ["", "## 差异计数", ""]
    if summary["diff_counts"]:
        for k, v in sorted(summary["diff_counts"].items()):
            lines.append(f"- `{k}`：{v}")
    else:
        lines.append("- 无（尚未形成可比较研究样本）")
    lines += ["", "> " + summary["boundary"], ""]
    (out / "comparison.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--entry-date", required=True)
    ap.add_argument("--asc-run", required=True)
    ap.add_argument("--desc-run", required=True)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", default=None)
    ap.add_argument("--as-of", default=None)
    args = ap.parse_args()
    root = Path(args.root).resolve()
    as_of = args.as_of or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out = (Path(args.out) if args.out else
           A.research_root(root) / f"comparison_{args.entry_date}_{datetime.now():%Y%m%d_%H%M%S}")
    summary = run_comparison(root, args.entry_date, Path(args.asc_run), Path(args.desc_run),
                             Path(out), as_of)
    print(json.dumps({"out": str(Path(out).resolve()),
                      "status": summary["status"],
                      "comparison_conclusion": summary["comparison_conclusion"],
                      "unexplained_count": summary["unexplained_count"]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
