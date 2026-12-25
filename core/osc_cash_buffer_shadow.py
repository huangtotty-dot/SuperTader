# -*- coding: utf-8 -*-
"""OSC-CASH-BUFFER-1 · 下一首选一手保留 · 自然前向只读影子。

冻结规则（2026-12-25 owner 批准，2026-12-28 起，禁止回填）：
  · 原 top-4 顺序、参考价、单票/每日预算、0.95 headroom 与整数手规则不变。
  · 第 i 只计划前，只为第 i+1 只原首选保留一手参考名义额及比例买费；
    扣除该保留额后再走生产 build_buy_plan 的同构纯函数；最后一只保留额为 0。
  · 不补位、不追加预算、不改生产订单。baseline 与 buffered 同口径完美成交仿真。
  · 同步结算 baseline/buffered/removed/added；removed 含减量，added 含新增量。
  · 入场 D 10:00，D+1 -0.5% pop，非 pop 走 SL5 只深与 D+5 到期；费后收益沿用
    core.cost_model 比例费率。缺棒/开放仓保持 None/pending，绝不填 0。

只读 decision/prescreen/fills/交易日历；只写 OUT_REL 下 records/marks/bars/summary。
不读 gateway、不下单、不改评分、预算、订单、现金、账本、持仓或通知。
"""
from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from pathlib import Path

from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK
from core.osc_fundamental_shadow import (
    _atomic_write, _f, _norm_code, _now, _read_json, fetch_eastmoney_5min,
)
from core.osc_sentiment_entry_shadow import (
    CAL_REL, STATE_REL, TOP_N, _cluster_stats, _input_hash, _round,
    _trade_outcome, trading_days,
)

ROOT = Path(__file__).resolve().parents[1]
START_DATE = "2026-12-28"
SCHEMA = 1
VERSION = "osc-cash-buffer-shadow-v1"
EXPERIMENT = "OSC-CASH-BUFFER-1"
RULE = "next_pick_one_lot"
OUT_REL = Path("t_io") / "validation" / "osc_cash_buffer_shadow"
MEASURES = ("d0_close", "d1_1000", "full_hold")
GROUPS = ("baseline", "buffered", "removed", "added")
MIN_APPLIED_DAYS = 15
MIN_TRADES_PER_ARM = 30


def _dec(value, default="0"):
    """与生产 executor._dec 数值口径一致；影子不导入策略包或柜台。"""
    try:
        value = Decimal(str(value))
        return value if value.is_finite() else Decimal(default)
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _floor_lot(cap, price, lot):
    px, lot_d = _dec(price), Decimal(int(lot))
    if px <= 0 or lot_d <= 0:
        return 0
    lots = (_dec(cap) / px / lot_d).to_integral_value(rounding=ROUND_DOWN)
    return max(0, int(lots * lot_d))


def _production_buy_plan(picks, positions, cash_budget, single_budget,
                         min_lot=100, cash_headroom=0.95, code_committed=None):
    """生产 build_buy_plan 的同构纯函数；由源码隔离对照测试防止漂移。"""
    plan, cash_left = [], _dec(cash_budget)
    committed = code_committed or {}
    headroom = _dec(cash_headroom, "0.95")
    for pick in picks:
        code = pick["code"]
        px = _dec(pick.get("price") or pick.get("close") or 0)
        rec = {"code": code, "gap": pick.get("gap"), "price": float(px),
               "qty_target": 0, "qty_place": 0, "truncated": False,
               "defer_reason": None, "cash_left": None}
        held_qty = max(0, int((positions.get(code) or {}).get("qty") or 0))
        avail = max(0, int((positions.get(code) or {}).get("available") or 0))
        if px <= 0:
            rec["defer_reason"] = "no_price(10:00收盘缺失)"
            plan.append(rec)
            continue
        if held_qty > 0 and avail <= 0:
            rec["defer_reason"] = "t1_locked(当日已持无可卖,加仓暂缓)"
            plan.append(rec)
            continue
        used = max(Decimal(0), _dec(committed.get(code) or 0))
        single_left = max(Decimal(0), _dec(single_budget) - used)
        cap = min(single_left, cash_left * headroom)
        qty_target = _floor_lot(cap, px, min_lot)
        rec["qty_target"] = qty_target
        afford = _floor_lot(cash_left, px, min_lot)
        qty_place = min(qty_target, afford)
        if qty_place < qty_target and qty_target >= min_lot:
            rec["truncated"] = True
        rec["qty_place"] = qty_place
        if qty_place < min_lot:
            rec["defer_reason"] = ("cash_insufficient(现金不足截断至0)"
                                   if qty_target >= min_lot else "below_min_lot(不足一手)")
        else:
            cash_left -= Decimal(qty_place) * px
        rec["cash_left"] = float(cash_left.quantize(Decimal("0.01"), rounding=ROUND_DOWN))
        plan.append(rec)
    return plan


def out_dir(root=ROOT):
    return Path(root) / OUT_REL


def _bars_path(root, d0, code):
    return out_dir(root) / "bars" / d0 / f"{_norm_code(code)}.json"


def _get_bars(root, code, d0, d5, fetch_fn=None):
    try:
        bars = (fetch_fn or fetch_eastmoney_5min)(code, d0, d5) or {}
    except Exception:
        bars = {}
    if isinstance(bars, dict) and bars:
        _atomic_write(_bars_path(root, d0, code), {
            "code": _norm_code(code), "d0": d0, "d5": d5, "fetched_at": _now(),
            "source": "eastmoney_5min", "bars": bars,
        })
        return bars
    cached = _read_json(_bars_path(root, d0, code))
    if isinstance(cached, dict) and cached.get("d0") == d0 and cached.get("d5") == d5:
        return cached.get("bars") or {}
    return {}


def _base_record(day, input_hash):
    return {
        "schema": SCHEMA, "version": VERSION, "experiment": EXPERIMENT,
        "rule": RULE, "date": day, "natural": True, "start_date": START_DATE,
        "recorded_at": _now(), "input_hash": input_hash, "status": "ok",
        "signal_n": 0, "cash_available": None, "cash_source": None,
        "cash_budget": None, "params": None, "applied": False,
        "plan_changed": False, "baseline_matches_decision_picks": False,
        "baseline_matches_fills_plan": False,
        "arms": {"baseline": {"picks": []}, "buffered": {"applied": False, "picks": []}},
        "allocations": [], "warnings": [],
    }


def _write_issue(path, record, status, warning):
    record["status"] = status
    record["warnings"].append(warning)
    _atomic_write(path, record)
    return record, {"written": True}


def _params(fills):
    raw = fills.get("params") if isinstance(fills.get("params"), dict) else {}
    single, daily = _f(raw.get("single_budget")), _f(raw.get("daily_budget"))
    headroom = _f(raw.get("cash_headroom"))
    try:
        lot = int(raw.get("min_lot"))
    except (TypeError, ValueError):
        lot = 0
    if (single is None or daily is None or headroom is None or lot <= 0
            or single <= 0 or daily <= 0 or not 0 < headroom <= 1):
        return None
    return {"single_budget": single, "daily_budget": daily,
            "cash_headroom": headroom, "min_lot": lot}


def _entries(decision, prescreen):
    stocks = decision.get("stocks") if isinstance(decision.get("stocks"), list) else []
    candidates = prescreen.get("candidates") if isinstance(prescreen.get("candidates"), dict) else {}
    entries, warnings = [], []
    for row in stocks:
        if not isinstance(row, dict) or row.get("reason") != "ok":
            continue
        code = _norm_code(row.get("code"))
        gap = _f(row.get("gap"))
        prow = candidates.get(code) or candidates.get(str(row.get("code"))) or {}
        prev_close, ma20 = _f(prow.get("prev_close")), _f(prow.get("ma20"))
        dev20 = (prev_close / ma20 - 1.0
                 if prev_close is not None and ma20 is not None and prev_close > 0 and ma20 > 0 else None)
        if not code or gap is None or prev_close is None or prev_close <= 0:
            warnings.append(f"entry_input_missing:{code or 'unknown'}")
            continue
        entries.append({
            "code": code, "name": str(row.get("name") or prow.get("name") or ""),
            "board": str(row.get("board") or prow.get("board") or ""),
            "gap": gap, "prev_close": _round(prev_close), "ma20": _round(ma20),
            "dev20": _round(dev20), "entry_price_ref": _round(prev_close * (1.0 + gap)),
        })
    entries.sort(key=lambda p: (-p["gap"], p["code"]))
    return entries[:TOP_N], warnings


def _with_plan_fields(row):
    return {k: row.get(k) for k in (
        "code", "name", "board", "gap", "dev20", "entry_price_ref", "price",
        "qty_target", "qty_place", "defer_reason", "cash_left", "reserve_for_next",
        "spendable_cash")}


def _build_plans(entries, buy_rows, cash_budget, params):
    price_by_code = {str(row.get("code")): _f(row.get("price")) for row in buy_rows}
    picks = []
    for entry in entries:
        row = dict(entry)
        px = price_by_code.get(entry["code"])
        if px is None or px <= 0:
            px = _f(entry.get("entry_price_ref"))
        row["price"] = px
        picks.append(row)
    if any(p["price"] is None or p["price"] <= 0 for p in picks):
        return None, None, "missing_plan_price"

    baseline = _production_buy_plan(
        picks, {}, cash_budget, params["single_budget"], min_lot=params["min_lot"],
        cash_headroom=params["cash_headroom"])
    metadata = {pick["code"]: pick for pick in picks}
    baseline = [{**metadata[row["code"]], **row} for row in baseline]
    buffered, cash_left = [], float(cash_budget)
    lot = params["min_lot"]
    for index, pick in enumerate(picks):
        reserve = 0.0
        if index + 1 < len(picks):
            reserve = picks[index + 1]["price"] * lot * (1.0 + FEE_BUY_STOCK)
        spendable = max(0.0, cash_left - reserve)
        one = _production_buy_plan(
            [pick], {}, spendable, params["single_budget"], min_lot=lot,
            cash_headroom=params["cash_headroom"])[0]
        one = {**pick, **one}
        qty = int(one.get("qty_place") or 0)
        cash_left = max(0.0, cash_left - qty * pick["price"])
        one["reserve_for_next"] = reserve
        one["spendable_cash"] = spendable
        one["cash_left"] = cash_left
        buffered.append(one)
    return ([_with_plan_fields(row) for row in baseline],
            [_with_plan_fields(row) for row in buffered], None)


def _plan_audit(baseline, buffered, buy_rows):
    actual = {str(row.get("code")): row for row in buy_rows}
    mismatches = []
    for row in baseline:
        code = row["code"]
        got = actual.get(code)
        if got is None:
            mismatches.append(f"{code}:missing_buy_row")
            continue
        for shadow_key, actual_key in (("qty_target", "qty_target"), ("qty_place", "qty_placed")):
            if int(row.get(shadow_key) or 0) != int(got.get(actual_key) or 0):
                mismatches.append(f"{code}:{actual_key}:{row.get(shadow_key)}!={got.get(actual_key)}")
    extra = sorted(set(actual) - {row["code"] for row in baseline})
    # 补单/替代代码不参与原 top-4 预算对照，但必须显式披露。
    return mismatches, extra


def _allocations(baseline, buffered):
    bqty = {row["code"]: int(row.get("qty_place") or 0) for row in baseline}
    sqty = {row["code"]: int(row.get("qty_place") or 0) for row in buffered}
    rows = []
    for code in [row["code"] for row in baseline]:
        b, s = bqty[code], sqty[code]
        removed, added = max(0, b - s), max(0, s - b)
        kind = ("unchanged" if b == s else
                "fully_removed" if s == 0 else "reduced" if removed else
                "added" if b == 0 else "increased")
        rows.append({"code": code, "baseline_qty": b, "buffered_qty": s,
                     "removed_qty": removed, "added_qty": added, "kind": kind})
    return rows


def build_record(as_of, root=ROOT):
    """纯本地冻结当日计划；不联网，不为开始日前日期创建样本。"""
    day = str(as_of or "")[:10]
    days = trading_days(root)
    if not days or day not in days:
        return {"status": "no_action", "reason": "not_trading_day", "as_of": day}, {"written": False}
    if day < START_DATE:
        return {"status": "not_started", "reason": "before_start_date",
                "as_of": day, "start_date": START_DATE}, {"written": False}
    root = Path(root)
    state = root / STATE_REL
    paths = (state / f"decision_{day}.json", state / f"prescreen_{day}.json",
             state / f"fills_{day}.json")
    input_hash = _input_hash(paths)
    rec_path = out_dir(root) / "records" / f"{day}.json"
    existing = _read_json(rec_path)
    if (isinstance(existing, dict) and existing.get("input_hash") == input_hash
            and existing.get("version") == VERSION):
        return existing, {"written": False, "idempotent": True}
    if isinstance(existing, dict) and existing.get("input_hash") != input_hash:
        return existing, {"written": False, "natural_sample_frozen": True,
                          "late_input_observed": True,
                          "existing_input_hash": existing.get("input_hash"),
                          "observed_input_hash": input_hash}
    if isinstance(existing, dict) and existing.get("status") == "ok":
        return existing, {"written": False, "blocked_existing_ok": True}

    record = _base_record(day, input_hash)
    decision, prescreen, fills = (_read_json(path) for path in paths)
    for payload, status, warning in (
            (fills, "missing_fills", "fills_file_missing"),
            (decision, "missing_decision", "decision_file_missing"),
            (prescreen, "missing_prescreen", "prescreen_file_missing")):
        if not isinstance(payload, dict):
            return _write_issue(rec_path, record, status, warning)
    if str(decision.get("date") or "") != day or str(fills.get("date") or "") != day:
        return _write_issue(rec_path, record, "date_mismatch", "input_date_mismatch")
    if str(decision.get("strategy") or "oversold_gap_confirm") != "oversold_gap_confirm":
        return _write_issue(rec_path, record, "strategy_mismatch", "decision_strategy_mismatch")

    summary = fills.get("summary") if isinstance(fills.get("summary"), dict) else {}
    cash, cash_source = _f(summary.get("cash_available")), "cash_available"
    if cash is None:
        cash, cash_source = _f(summary.get("cash_before")), "cash_before_legacy_fallback"
    record["cash_available"], record["cash_source"] = cash, cash_source
    if cash is None or cash <= 0:
        return _write_issue(rec_path, record, "invalid_cash", "cash_available_missing_or_nonpositive")
    params = _params(fills)
    if params is None:
        return _write_issue(rec_path, record, "invalid_params", "budget_params_missing_or_invalid")
    cash_budget = min(cash, params["daily_budget"])
    record["cash_budget"], record["params"] = cash_budget, params

    entries, warnings = _entries(decision, prescreen)
    record["warnings"].extend(warnings)
    record["signal_n"] = len(entries)
    record["baseline_matches_decision_picks"] = (
        {p["code"] for p in entries}
        == {_norm_code(p.get("code")) for p in (decision.get("picks") or []) if isinstance(p, dict)})
    buy_rows = [row for row in (fills.get("buys") or []) if isinstance(row, dict)]
    baseline, buffered, plan_error = _build_plans(entries, buy_rows, cash_budget, params)
    if plan_error:
        return _write_issue(rec_path, record, plan_error, plan_error)
    mismatches, extra = _plan_audit(baseline, buffered, buy_rows)
    record["baseline_matches_fills_plan"] = not mismatches
    record["extra_execution_codes_excluded"] = extra
    record["arms"] = {
        "baseline": {"picks": baseline},
        "buffered": {"applied": len(entries) >= 2, "rule": RULE, "picks": buffered},
    }
    record["applied"] = len(entries) >= 2
    record["allocations"] = _allocations(baseline, buffered)
    record["plan_changed"] = any(row["kind"] != "unchanged" for row in record["allocations"])
    if not record["baseline_matches_decision_picks"]:
        record["warnings"].append("baseline_decision_picks_mismatch")
    if mismatches:
        record["warnings"].extend(f"baseline_plan_mismatch:{x}" for x in mismatches)
        record["status"] = "baseline_plan_mismatch"
    _atomic_write(rec_path, record)
    return record, {"written": True}


def record_day(as_of, root=ROOT):
    rec, info = build_record(as_of, root=root)
    if rec.get("status") in ("no_action", "not_started"):
        return {"status": rec.get("status"), "as_of": str(as_of)[:10], "reason": rec.get("reason")}
    return {
        "status": rec.get("status"), "as_of": rec.get("date"),
        "signal_n": rec.get("signal_n"), "applied": bool(rec.get("applied")),
        "plan_changed": bool(rec.get("plan_changed")),
        "baseline_matches_fills_plan": bool(rec.get("baseline_matches_fills_plan")),
        "baseline_qty": sum(int(p.get("qty_place") or 0) for p in rec["arms"]["baseline"]["picks"]),
        "buffered_qty": sum(int(p.get("qty_place") or 0) for p in rec["arms"]["buffered"]["picks"]),
        "written": bool(info.get("written")),
        "natural_sample_frozen": bool(info.get("natural_sample_frozen")),
        "late_input_observed": bool(info.get("late_input_observed")),
        "observed_input_hash": info.get("observed_input_hash"),
        "warnings": rec.get("warnings") or [],
    }


def _trade_row(outcome, qty):
    row = dict(outcome)
    row["qty"] = qty
    entry = _f(outcome.get("entry_price"))
    row["buy_cost"] = qty * entry * (1.0 + FEE_BUY_STOCK) if entry is not None and qty else 0.0
    for measure in MEASURES:
        ret = _f(outcome.get("ret_" + measure))
        row["pnl_" + measure] = row["buy_cost"] * ret if ret is not None and qty else (0.0 if qty == 0 else None)
    return row


def _group_result(plan, outcomes, qty_key, capital_base):
    rows = []
    for pick in plan:
        qty = max(0, int(pick.get(qty_key) or 0))
        if qty == 0:
            continue
        outcome = outcomes.get(_norm_code(pick.get("code")))
        if outcome is None or outcome.get("error"):
            return {"status": "pending_bars", "picks": [], "n_trades": 0, "quantity": 0,
                    "portfolio": {m: None for m in MEASURES},
                    "mean_trade": {m: None for m in MEASURES},
                    "missing": (outcome or {}).get("error") or "missing_outcome"}
        rows.append(_trade_row(outcome, qty))
    portfolio, mean_trade = {}, {}
    for measure in MEASURES:
        key = "ret_" + measure
        if not rows:
            portfolio[measure] = {"pnl": 0.0, "return": 0.0}
            mean_trade[measure] = None
        elif any(row.get(key) is None for row in rows):
            portfolio[measure] = None
            mean_trade[measure] = None
        else:
            pnl = sum(row["pnl_" + measure] for row in rows)
            portfolio[measure] = {"pnl": pnl, "return": pnl / capital_base}
            mean_trade[measure] = sum(row[key] for row in rows) / len(rows)
    status = "settled" if all(row.get("status") == "closed" for row in rows) else "open_censored"
    return {"status": status, "picks": rows, "n_trades": len(rows),
            "quantity": sum(row["qty"] for row in rows),
            "portfolio": portfolio, "mean_trade": mean_trade}


def _comparison(groups):
    comparison, residuals = {}, {}
    for measure in MEASURES:
        base = groups["baseline"]["portfolio"].get(measure)
        buff = groups["buffered"]["portfolio"].get(measure)
        removed = groups["removed"]["portfolio"].get(measure)
        added = groups["added"]["portfolio"].get(measure)
        comparison[measure] = ({"pnl": buff["pnl"] - base["pnl"],
                                "return": buff["return"] - base["return"]}
                               if base is not None and buff is not None else None)
        residuals[measure] = (buff["pnl"] - base["pnl"] - added["pnl"] + removed["pnl"]
                              if all(v is not None for v in (base, buff, removed, added)) else None)
        if residuals[measure] is not None and abs(residuals[measure]) > 1e-8:
            raise ValueError(f"allocation_pnl_identity:{measure}:{residuals[measure]}")
    return {"buffer_minus_baseline": comparison, "allocation_pnl_identity_residual": residuals}


def _public_mark(mark):
    return {
        "status": mark.get("status"), "record_date": mark.get("record_date"),
        "as_of": mark.get("as_of"), "target_d5": mark.get("target_d5"),
        "availability_mode": mark.get("availability_mode"),
        "groups": {name: {"status": (mark.get("groups", {}).get(name) or {}).get("status"),
                          "n_trades": (mark.get("groups", {}).get(name) or {}).get("n_trades"),
                          "quantity": (mark.get("groups", {}).get(name) or {}).get("quantity"),
                          "portfolio": (mark.get("groups", {}).get(name) or {}).get("portfolio")}
                   for name in GROUPS},
        "comparison": mark.get("comparison"),
    }


def settle_record(record_date, as_of, root=ROOT, fetch_fn=None, repair_mode=False):
    day, as_of = str(record_date)[:10], str(as_of)[:10]
    root = Path(root)
    out = out_dir(root)
    rec = _read_json(out / "records" / f"{day}.json")
    if not isinstance(rec, dict):
        return {"status": "missing_record", "record_date": day}
    if rec.get("status") != "ok":
        return {"status": "skipped_record_status", "record_date": day,
                "record_status": rec.get("status")}
    days = trading_days(root)
    if day not in days or as_of not in days:
        return {"status": "not_trading_day", "record_date": day, "as_of": as_of}
    if day > as_of:
        return {"status": "pending_record_day", "record_date": day, "as_of": as_of}
    i = days.index(day)
    d5 = days[i + 5] if i + 5 < len(days) else None
    mark_path = out / "marks" / f"{day}.json"
    old = _read_json(mark_path)
    if isinstance(old, dict) and old.get("status") == "settled":
        return _public_mark(old)
    attempts = int((old or {}).get("attempts") or 0) + 1 if isinstance(old, dict) else 1
    picks = rec["arms"]["baseline"]["picks"]
    outcomes = {}
    for pick in picks:
        code = _norm_code(pick.get("code"))
        request_end = min(d5, as_of) if d5 is not None else as_of
        bars = _get_bars(root, code, day, request_end, fetch_fn=fetch_fn)
        outcomes[code] = _trade_outcome(pick, bars, days, i, as_of)
    alloc = {row["code"]: row for row in rec.get("allocations", [])}
    removed_plan, added_plan = [], []
    for pick in picks:
        row = alloc.get(pick["code"]) or {}
        removed_plan.append({**pick, "qty": row.get("removed_qty", 0)})
        added_plan.append({**pick, "qty": row.get("added_qty", 0)})
    groups = {
        "baseline": _group_result(picks, outcomes, "qty_place", rec["cash_budget"]),
        "buffered": _group_result(rec["arms"]["buffered"]["picks"], outcomes,
                                  "qty_place", rec["cash_budget"]),
        "removed": _group_result(removed_plan, outcomes, "qty", rec["cash_budget"]),
        "added": _group_result(added_plan, outcomes, "qty", rec["cash_budget"]),
    }
    statuses = {group.get("status") for group in groups.values()}
    status = "pending_bars" if "pending_bars" in statuses else ("settled" if statuses == {"settled"} else "pending_open")
    mark = {
        "schema": SCHEMA, "version": VERSION, "experiment": EXPERIMENT,
        "rule": RULE, "record_date": day, "as_of": as_of, "target_d5": d5,
        "status": status, "attempts": attempts, "updated_at": _now(),
        "settled_at": _now() if status == "settled" else None,
        "availability_mode": "retrospective_repair" if repair_mode else "natural_scheduled",
        "late_mark": bool(repair_mode), "bars_source": "eastmoney_5min",
        "cash_available": rec["cash_available"], "capital_base": rec["cash_budget"],
        "fee_buy": FEE_BUY_STOCK, "fee_sell": FEE_SELL_STOCK,
        "entry_price_policy": "D 10:00 5min close; fallback decision entry_ref",
        "exit_policy": "D+1 -0.5% pop at 10:00 close; non-pop SL5 deep/D+5 at 14:50 close",
        "groups": groups, "comparison": _comparison(groups),
        "opportunity_cost": {
            "removed": groups["removed"]["portfolio"],
            "added": groups["added"]["portfolio"],
            "definition": "removed=原臂减掉的股数；added=缓冲臂新增的股数；两者均独立费后结算",
        },
    }
    _atomic_write(mark_path, mark)
    return _public_mark(mark)


def settle_pending(as_of, root=ROOT, fetch_fn=None, lookback=12):
    day = str(as_of)[:10]
    days = trading_days(root)
    attempts = []
    if day in days:
        idx = days.index(day)
        for date in days[max(0, idx - int(lookback)):idx + 1]:
            if date < START_DATE:
                continue
            rec = _read_json(out_dir(root) / "records" / f"{date}.json")
            if isinstance(rec, dict) and rec.get("status") == "ok":
                result = settle_record(date, day, root=root, fetch_fn=fetch_fn)
                attempts.append({"record_date": date, "status": result.get("status")})
    summary = build_summary(root)
    return {"status": "ok", "as_of": day, "settled_attempts": attempts,
            "sample": summary.get("sample")}


def record_and_settle(as_of, root=ROOT, fetch_fn=None):
    rec = record_day(as_of, root=root)
    if rec.get("status") in ("no_action", "not_started"):
        return rec
    settled = settle_pending(as_of, root=root, fetch_fn=fetch_fn)
    return {"status": rec.get("status"), "as_of": str(as_of)[:10], "record": rec,
            "settle": settled.get("settled_attempts"), "sample": settled.get("sample")}


def build_summary(root=ROOT):
    root = Path(root)
    out = out_dir(root)
    records = []
    for path in sorted((out / "records").glob("*.json")):
        rec = _read_json(path)
        if isinstance(rec, dict) and str(rec.get("date") or "") >= START_DATE:
            records.append(rec)
    matched, pending, issues = [], [], []
    for rec in records:
        if rec.get("status") != "ok":
            issues.append({"date": rec.get("date"), "status": rec.get("status")})
            continue
        mark = _read_json(out / "marks" / f"{rec.get('date')}.json")
        if isinstance(mark, dict) and mark.get("status") == "settled":
            matched.append((rec, mark))
        else:
            pending.append({"date": rec.get("date"),
                            "status": (mark or {}).get("status") if isinstance(mark, dict) else "not_settled"})
    applied = [(rec, mark) for rec, mark in matched if rec.get("applied")]
    diffs, removed_returns, added_returns = [], [], []
    base_n = buff_n = removed_n = added_n = fully_removed_n = 0
    total_diff = total_removed = total_added = 0.0
    for rec, mark in applied:
        groups = mark.get("groups", {})
        comparison = (mark.get("comparison", {}).get("buffer_minus_baseline", {})
                      .get("full_hold"))
        if comparison is not None:
            diffs.append((rec["date"], comparison["return"]))
            total_diff += comparison["pnl"]
        for name, returns, counter in (
                ("removed", removed_returns, "removed"),
                ("added", added_returns, "added")):
            portfolio = (groups.get(name) or {}).get("portfolio") or {}
            full = portfolio.get("full_hold")
            if full is not None:
                returns.append((rec["date"], full["return"]))
                if counter == "removed":
                    total_removed += full["pnl"]
                else:
                    total_added += full["pnl"]
        base_n += int((groups.get("baseline") or {}).get("n_trades") or 0)
        buff_n += int((groups.get("buffered") or {}).get("n_trades") or 0)
        removed_n += int((groups.get("removed") or {}).get("n_trades") or 0)
        added_n += int((groups.get("added") or {}).get("n_trades") or 0)
        fully_removed_n += sum(row.get("kind") == "fully_removed" for row in rec.get("allocations", []))
    arm = {
        "n_applied_days": len(applied),
        "n_changed_days": sum(bool(rec.get("plan_changed")) for rec, _ in applied),
        "n_baseline_trades": base_n, "n_buffered_trades": buff_n,
        "n_removed_trades": removed_n, "n_fully_removed_trades": fully_removed_n,
        "n_added_trades": added_n,
        "buffer_minus_baseline_full_hold": {**_cluster_stats(diffs), "total_pnl": total_diff},
        "removed_opportunity_cost_full_hold": {**_cluster_stats(removed_returns), "total_pnl": total_removed},
        "added_opportunity_benefit_full_hold": {**_cluster_stats(added_returns), "total_pnl": total_added},
        "review_ready": bool(len(applied) >= MIN_APPLIED_DAYS
                             and base_n >= MIN_TRADES_PER_ARM
                             and buff_n >= MIN_TRADES_PER_ARM),
    }
    sample = {
        "n_recorded": len(records), "n_settled": len(matched),
        "n_pending": len(pending), "n_issue_days": len(issues),
        "settled_dates": [rec.get("date") for rec, _ in matched],
        "natural_start_date": START_DATE, "first_natural_sample_generated": bool(records),
        "min_applied_days": MIN_APPLIED_DAYS, "min_trades_per_arm": MIN_TRADES_PER_ARM,
        "review_ready": arm["review_ready"], "production_change_authorized": False,
    }
    summary = {
        "schema": SCHEMA, "version": VERSION, "experiment": EXPERIMENT,
        "updated_at": _now(), "start_date": START_DATE, "sample": sample,
        "arm": arm, "issues": issues, "pending": pending,
        "rule_definition": {
            "baseline": "原 top-4 + 生产 build_buy_plan 的同构纯函数",
            "buffered": "每票仅为下一原首选保留一手*(1+FEE_BUY)，最后一只保留0；不补位",
            "settlement": "baseline/buffered/removed/added 同入口、同卖侧、同比例费率；按原始可用预算收益",
            "fill_assumption": "研究性完美成交，不冒称真实柜台成交；baseline 计划与 fills 不一致则整日 issue",
        },
        "records": [{"date": rec.get("date"), "status": rec.get("status"),
                     "applied": rec.get("applied"), "plan_changed": rec.get("plan_changed")}
                    for rec in records],
    }
    _atomic_write(out / "summary.json", summary)
    return summary
