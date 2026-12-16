# -*- coding: utf-8 -*-
"""候选㊲全持有期盈利保护 + 板块退潮：独立前向影子。

只读账本、EOD 排名和调用方注入的真实历史棒；只写 validation。
不 import gateway、不调用委托、不改 positions/fills/params。旧 A/B/C 不受影响。

每日两次：
- 09:31：对全部 T+1 可卖真实持仓冻结目标、温度、板块退潮信号；
- 14:57：用截至 14:50 的真实 60s 棒结算当日 P1/P2 影子状态。

P1/P2 各有持久 completed 键，目标或退潮退出后不在后续日期重复开仓。
迟到计划进入 late_start，不写正式状态、不进入自然样本汇总。
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import math
import os

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COST = 0.0006908
TICK = 0.01
SCHEMA = 1


def _now(now=None):
    value = now or dt.datetime.now()
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _read(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1, allow_nan=False)
    os.replace(tmp, path)


def _positive(value):
    try:
        x = float(value)
        return x if math.isfinite(x) and x > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def target_pct(temp):
    try:
        value = float(temp)
    except (TypeError, ValueError, OverflowError):
        return 0.03
    return 0.02 if value <= 40 else (0.05 if value > 60 else 0.03)


def _key(code, entry_date):
    return "%s|%s" % (code, entry_date)


def _base_dir(root, late=False):
    return os.path.join(root, "t_io", "validation", "osc_full_hold_exit_shadow",
                        "late_start" if late else "shadow")


def _plan_path(root, date, late=False):
    return os.path.join(_base_dir(root, late), "%s.json" % date)


def _state_path(root):
    return os.path.join(_base_dir(root), "state.json")


def _calendar(root):
    path = os.path.join(root, "t_io", "cache", "daily_kline", "index_sh000001.json")
    rows = (_read(path, {}) or {}).get("rows") or []
    return sorted({str(r.get("date"))[:10] for r in rows if r.get("date")})


def _rank_inputs(root, today):
    path = os.path.join(root, "stock_hunter", "history", "daily_summary.json")
    raw = _read(path, {}) or {}
    cal = [d for d in _calendar(root) if d < str(today)]
    cal_set = set(cal)
    ranks = {}
    for compact, items in raw.items():
        compact = str(compact)
        if len(compact) != 8 or not compact.isdigit():
            continue
        day = "%s-%s-%s" % (compact[:4], compact[4:6], compact[6:])
        if day in cal_set and len(items or []) >= 16:
            ranks[day] = {str(x.get("板块") or "").strip(): int(x.get("排名") or 9999)
                          for x in items if str(x.get("板块") or "").strip()}
    days = sorted(ranks)
    if len(days) < 2:
        return {}, {"status": "insufficient_rank_history", "source": os.path.relpath(path, root)}
    prev2, prev1 = days[-2], days[-1]
    signals = {}
    for board, old_rank in ranks[prev2].items():
        new_rank = ranks[prev1].get(board)
        if new_rank is not None and old_rank <= 5 < new_rank:
            signals[board] = {"p2_armed": True, "rank_prev2": old_rank,
                              "rank_prev1": new_rank, "rank_signal_date": prev1}
    proof = {"status": "ok", "prev2": prev2, "prev1": prev1,
             "execution_date": str(today), "source": os.path.relpath(path, root),
             "rule": "前一EOD由前5跌至第6名或更后，次日10:00退出"}
    return signals, proof


def build_plan(book_open, today, rank_signals=None, completed_p1=None,
               completed_p2=None):
    """全部 T+1 可卖真实持仓；D+1 与更老持仓使用同一目标，不再过滤 not_next_day。"""
    completed_p1, completed_p2 = completed_p1 or {}, completed_p2 or {}
    rows = []
    for code, rec in sorted((book_open or {}).items()):
        rec = rec or {}
        entry_date = str(rec.get("entry_date") or "")
        entry = _positive(rec.get("entry_price"))
        if not entry_date or entry_date == str(today) or entry is None:
            continue
        key = _key(code, entry_date)
        temp = rec.get("temp")
        tp = target_pct(temp)
        board = str(rec.get("board") or "")
        p2 = (rank_signals or {}).get(board) or {}
        rows.append({
            "key": key, "code": str(code), "entry_date": entry_date,
            "entry_price": entry, "qty": int(rec.get("qty") or 0),
            "days_held": int(rec.get("days_held") or 0), "dev20": rec.get("dev20"),
            "board": board, "temp": temp, "target_pct": tp,
            "target_px": round(entry * (1 + tp) + 1e-9, 2),
            "hold_days": 3 if temp is not None and float(temp) <= 40 else 5,
            "p1_active": key not in completed_p1,
            "p1_prior": completed_p1.get(key),
            "p2_active": key not in completed_p2,
            "p2_prior": completed_p2.get(key),
            "p2_armed": bool(p2.get("p2_armed")) and key not in completed_p2,
            "p2_rank_prev2": p2.get("rank_prev2"), "p2_rank_prev1": p2.get("rank_prev1"),
            "p2_signal_date": p2.get("rank_signal_date"),
        })
    return rows


def save_plan(root, date, book_open, now=None, natural=True, out_dir=None):
    now = now or dt.datetime.now()
    # 只有 09:31 或之前形成的计划才可标记自然；不得由调用方用 natural=True 洗白。
    natural = bool(natural and now.strftime("%H:%M") <= "09:31")
    state = _read(_state_path(root), {}) if natural else {}
    signals, proof = _rank_inputs(root, str(date))
    rows = build_plan(book_open, str(date), signals,
                      state.get("p1_completed"), state.get("p2_completed"))
    payload = {"schema": SCHEMA, "candidate": "37", "date": str(date),
               "generated_at": _now(now), "phase": "plan", "natural": natural,
               "late_start": not natural, "production_gate": False,
               "rank_proof": proof, "positions": rows}
    path = os.path.join(out_dir, "%s.json" % date) if out_dir else _plan_path(root, str(date), not natural)
    _write(path, payload)
    return payload, path


def _bars(history, codes):
    """GM history df → {code:[bar]}；只保留有效正 OHLC，按 eob 排序。"""
    out = {str(c): [] for c in codes}
    if history is None or len(history) == 0:
        return out
    frame = history.copy()
    frame["_code"] = frame["symbol"].astype(str).str.split(".").str[-1]
    frame["_eob"] = pd.to_datetime(frame.get("eob"), errors="coerce")
    try:
        frame["_eob"] = frame["_eob"].dt.tz_localize(None)
    except (TypeError, AttributeError):
        pass
    for col in ("open", "high", "low", "close"):
        frame[col] = pd.to_numeric(frame.get(col), errors="coerce")
    frame = frame.dropna(subset=["_eob", "open", "high", "low", "close"])
    for row in frame.sort_values("_eob").to_dict("records"):
        code = str(row["_code"])
        if code not in out or min(row[k] for k in ("open", "high", "low", "close")) <= 0:
            continue
        if row["high"] < row["low"]:
            continue
        out[code].append({"time": row["_eob"].strftime("%Y-%m-%d %H:%M:%S"),
                          **{k: float(row[k]) for k in ("open", "high", "low", "close")}})
    return out


def _actual(book, code, entry_date):
    rec = ((book or {}).get("closed") or {}).get(code)
    if rec and str(rec.get("entry_date")) == str(entry_date):
        exits = list(rec.get("partial_exits") or [])
        if _positive(rec.get("exit_price")) and _positive(rec.get("exit_qty")):
            exits.append({"price": rec["exit_price"], "qty": rec["exit_qty"]})
        valid = [(_positive(x.get("price")), _positive(x.get("qty"))) for x in exits]
        valid = [(p, q) for p, q in valid if p is not None and q is not None]
        if valid and rec.get("exit_date"):
            qty = sum(q for _, q in valid)
            px = sum(p * q for p, q in valid) / qty
            return {"a_status": "settled", "a_reason": rec.get("exit_reason"),
                    "a_date": str(rec["exit_date"]), "a_price": px,
                    "a_net": px / float((book["closed"][code]["entry_price"])) - 1 - COST}
    if code in ((book or {}).get("open") or {}):
        return {"a_status": "open", "a_reason": "open", "a_date": None,
                "a_price": None, "a_net": None}
    return {"a_status": "missing", "a_reason": "missing", "a_date": None,
            "a_price": None, "a_net": None}


def _first_fill(rows, target, cutoff):
    for bar in rows:
        hhmm = bar["time"][11:16]
        if hhmm > cutoff:
            break
        if hhmm < "09:31":
            continue
        if bar["high"] >= target + TICK - 1e-9:
            return max(target, bar["open"]), bar["time"]
    return None, None


def _at_close(rows, hhmm):
    eligible = [b for b in rows if b["time"][11:16] <= hhmm]
    return eligible[-1]["close"] if eligible else None


def load_plan(root, date):
    """优先读自然计划；不存在时才读明确隔离的 late_start 计划。"""
    natural_path = _plan_path(root, str(date), False)
    plan = _read(natural_path)
    if plan:
        return plan, natural_path
    late_path = _plan_path(root, str(date), True)
    return _read(late_path), late_path


def finalize(root, date, book, history, now=None, out_dir=None, state_path=None):
    """结算一个已有计划；自然状态幂等更新，late_start 永不写正式 state。"""
    plan, path = load_plan(root, str(date))
    if not plan or plan.get("phase") != "plan":
        return {"status": "plan_missing_or_final", "date": str(date), "positions": []}
    late = not bool(plan.get("natural"))
    if out_dir:
        path = os.path.join(out_dir, "%s.json" % date)
    codes = [r["code"] for r in plan.get("positions") or []]
    bars = _bars(history, codes)
    state = _read(_state_path(root), {}) if not late else {}
    p1_done = dict(state.get("p1_completed") or {})
    p2_done = dict(state.get("p2_completed") or {})
    paired_p1 = dict(state.get("paired_p1") or {})
    paired_p2 = dict(state.get("paired_p2") or {})
    rows = []
    for original in plan.get("positions") or []:
        row = dict(original)
        code, key = row["code"], row["key"]
        actual = _actual(book, code, row["entry_date"])
        row.update(actual)
        day_bars = [b for b in bars.get(code) or [] if b["time"][:10] == str(date)]
        px10 = _at_close(day_bars, "10:00")
        row["px_10am_ref"] = px10
        row["bar_count"] = len(day_bars)

        if not row.get("p1_active") or key in p1_done:
            prior = row.get("p1_prior") or p1_done.get(key) or {}
            prior_px = _positive(prior.get("price"))
            row.update(p1_status="completed_prior", p1_price=prior_px,
                       p1_exit_date=prior.get("date"),
                       p1_net=(prior_px / row["entry_price"] - 1 - COST) if prior_px else None)
        else:
            # 真实 D+1 pop 在 10:00 已退出，之后不得再制造影子成交。
            cutoff = "10:00" if actual.get("a_status") == "settled" and actual.get("a_reason") == "pop_sell" and actual.get("a_date") == str(date) else "14:50"
            px, tm = _first_fill(day_bars, float(row["target_px"]), cutoff)
            if px is not None:
                row.update(p1_status="filled_pre10" if tm[11:16] <= "10:00" else "filled_intraday",
                           p1_price=px, p1_fill_time=tm, p1_exit_date=str(date),
                           p1_net=px / row["entry_price"] - 1 - COST)
                p1_done[key] = {"date": str(date), "price": px, "reason": "target_limit"}
            elif actual.get("a_status") == "settled" and actual.get("a_date") == str(date) and actual.get("a_price"):
                px = actual["a_price"]
                row.update(p1_status="original_exit_no_limit_fill", p1_price=px,
                           p1_fill_time=None, p1_exit_date=str(date),
                           p1_net=px / row["entry_price"] - 1 - COST,
                           p1_same_day_baseline_assumption=True)
                p1_done[key] = {"date": str(date), "price": px,
                                "reason": "original_exit_no_limit_fill"}
            elif not day_bars:
                row.update(p1_status="pending_bars", p1_price=None, p1_net=None)
            else:
                row.update(p1_status="no_fill_open" if actual.get("a_status") == "open" else "no_fill_unsettled",
                           p1_price=None, p1_net=None)

        if not row.get("p2_active") or key in p2_done:
            prior = row.get("p2_prior") or p2_done.get(key) or {}
            prior_px = _positive(prior.get("price"))
            row.update(p2_status="completed_prior", p2_price=prior_px,
                       p2_exit_date=prior.get("date"),
                       p2_net=(prior_px / row["entry_price"] - 1 - COST) if prior_px else None)
        elif row.get("p2_armed"): 
            if px10 is not None:
                row.update(p2_status="triggered_10am", p2_price=px10,
                           p2_exit_date=str(date), p2_net=px10 / row["entry_price"] - 1 - COST,
                           p2_price_source="gm_60s_close_at_or_before_1000")
                p2_done[key] = {"date": str(date), "price": px10, "reason": "sector_dropout_top5"}
            else:
                row.update(p2_status="missing_10am_price", p2_price=None, p2_net=None)
        elif actual.get("a_status") == "settled" and actual.get("a_date") == str(date):
            row.update(p2_status="no_dropout_before_actual_exit", p2_price=None, p2_net=None)
            p2_done[key] = {"date": str(date), "price": None, "reason": "no_dropout_before_actual_exit"}
        else:
            row.update(p2_status="no_dropout", p2_price=None, p2_net=None)
        if row.get("a_net") is not None:
            row["p1_delta_pp"] = 100 * (row["p1_net"] - row["a_net"]) if row.get("p1_net") is not None else None
            row["p2_delta_pp"] = 100 * (row["p2_net"] - row["a_net"]) if row.get("p2_net") is not None else None
            if row.get("p1_delta_pp") is not None:
                paired_p1[key] = str(date)
            if row.get("p2_delta_pp") is not None:
                paired_p2[key] = str(date)
        rows.append(row)

    # 影子可能先于真实仓位退出。真实平仓日它已不在 09:31 open 清单中，
    # 仍须从 completed 状态恢复一次最终配对；paired_* 防止以后每天重复计数。
    represented = {r["key"] for r in rows}
    for code, rec in ((book or {}).get("closed") or {}).items():
        key = _key(code, rec.get("entry_date"))
        if key in represented:
            continue
        prior1, prior2 = p1_done.get(key), p2_done.get(key)
        need1 = bool(_positive((prior1 or {}).get("price")) and key not in paired_p1)
        need2 = bool(_positive((prior2 or {}).get("price")) and key not in paired_p2)
        if not need1 and not need2:
            continue
        actual = _actual(book, code, rec.get("entry_date"))
        if actual.get("a_status") != "settled" or actual.get("a_net") is None:
            continue
        entry = _positive(rec.get("entry_price"))
        if entry is None:
            continue
        px1 = _positive((prior1 or {}).get("price")) if need1 else None
        px2 = _positive((prior2 or {}).get("price")) if need2 else None
        recovered = {"key": key, "code": str(code), "entry_date": str(rec.get("entry_date")),
                     "entry_price": entry, "board": rec.get("board"), "temp": rec.get("temp"),
                     "recovery_reason": "shadow_completed_before_actual_settlement", **actual,
                     "p1_status": "completed_prior_recovered", "p1_price": px1,
                     "p1_exit_date": (prior1 or {}).get("date"),
                     "p1_net": (px1 / entry - 1 - COST) if px1 else None,
                     "p2_status": "completed_prior_recovered", "p2_price": px2,
                     "p2_exit_date": (prior2 or {}).get("date"),
                     "p2_net": (px2 / entry - 1 - COST) if px2 else None}
        recovered["p1_delta_pp"] = 100 * (recovered["p1_net"] - actual["a_net"]) if recovered["p1_net"] is not None else None
        recovered["p2_delta_pp"] = 100 * (recovered["p2_net"] - actual["a_net"]) if recovered["p2_net"] is not None else None
        if recovered["p1_delta_pp"] is not None:
            paired_p1[key] = str(date)
        if recovered["p2_delta_pp"] is not None:
            paired_p2[key] = str(date)
        rows.append(recovered)

    payload = dict(plan, generated_at=_now(now), phase="final", positions=rows,
                   note="只读反事实；目标成交为全成假设，不代表真实排队成交")
    _write(path, payload)
    if not late:
        state_path = state_path or _state_path(root)
        _write(state_path, {"schema": SCHEMA, "date": str(date), "updated_at": _now(now),
                            "p1_completed": p1_done, "p2_completed": p2_done,
                            "paired_p1": paired_p1, "paired_p2": paired_p2})
    return {"status": "ok", "date": str(date), "phase": "final", "natural": not late,
            "path": path, "positions": rows, "production_gate": False}


def build_summary(root=ROOT):
    directory = _base_dir(root)
    files = [f for f in sorted(glob.glob(os.path.join(directory, "2026-*.json")))]
    positions = []
    dates = []
    for fp in files:
        payload = _read(fp, {}) or {}
        if payload.get("phase") != "final" or not payload.get("natural"):
            continue
        dates.append(payload.get("date"))
        positions.extend(payload.get("positions") or [])

    def paired(arm):
        vals = [float(p[arm + "_delta_pp"]) for p in positions
                if p.get(arm + "_delta_pp") is not None]
        return {"n": len(vals), "mean_pp": sum(vals) / len(vals) if vals else None,
                "improved_n": sum(v > 0 for v in vals), "worsened_n": sum(v < 0 for v in vals)}

    summary = {"schema": SCHEMA, "candidate": "37", "updated_at": _now(),
               "natural_dates": dates, "n_dates": len(dates), "positions": len(positions),
               "p1": {"filled": sum(str(p.get("p1_status") or "").startswith("filled_") for p in positions),
                      "open": sum(p.get("p1_status") == "no_fill_open" for p in positions),
                      "paired": paired("p1")},
               "p2": {"triggered": sum(p.get("p2_status") == "triggered_10am" for p in positions),
                      "trigger_dates": len({p.get("p2_signal_date") for p in positions
                                            if p.get("p2_status") == "triggered_10am"}),
                      "missing_10am": sum(p.get("p2_status") == "missing_10am_price" for p in positions),
                      "paired": paired("p2")},
               "production_gate": False}
    _write(os.path.join(directory, "summary.json"), summary)
    return summary
