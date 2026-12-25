# -*- coding: utf-8 -*-
"""OSC 综合情绪冰点入场过滤 · 自然前向只读影子。

固定规则（2026-12-23 owner 批准，2026-12-24 起，禁止回填）：
  · D-1 comp<=30 时，分别观察 gap_cap5（gap<=5%）与 dev3（dev20<=-3%）。
    comp<=25 为正式冰点子层；25<comp<=30 为近冰点子层。
  · 两臂只过滤原 top-4，不补位；全过滤为空仓，日等权按固定 4 槽记 0。
  · 同时结算 baseline、每臂 kept、每臂 removed，显式保留被删交易机会成本。
  · D+1 09:35~10:00 high>=entry*0.995 时按生产规则以 10:00 close 记 pop_sell；
    非 pop 走 SL5 只深与 D+5 到期，退出价均为当日 14:50 5min close。
  · 缺棒/未知收益保持 None/pending；开放仓不进入 full-hold 日均值。

只读 decision/prescreen/composite/交易日历；只写 OUT_REL 下 records/marks/bars/summary。
不读 gateway、不下单、不改评分、预算、订单、现金、账本、持仓或通知。
"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path

from core.osc_fundamental_shadow import (
    _atomic_write, _f, _net_return, _norm_code, _now, _read_json,
    fetch_eastmoney_5min,
)

ROOT = Path(__file__).resolve().parents[1]
START_DATE = "2026-12-24"
TOP_N = 4
SLOTS = 4
SCHEMA = 1
VERSION = "osc-sentiment-entry-shadow-v1.1"
OUT_REL = Path("t_io") / "validation" / "osc_sentiment_entry_shadow"
STATE_REL = Path("t_io") / "state" / "weak_strong_book"
CAL_REL = Path("t_io") / "cache" / "daily_kline" / "index_sh000001.json"
COMP_REL = Path("t_io") / "index_regime" / "composite_temp.json"
ARMS = ("baseline", "gap_cap5", "dev3")
OBS_ARMS = ("gap_cap5", "dev3")
D1_CLOCKS = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")
MEASURES = ("d0_close", "d1_1000", "full_hold")
POP_TARGET = -0.005
DEEP_DEV20 = -0.07
STOP_PCT = -0.05


def out_dir(root=ROOT):
    return Path(root) / OUT_REL


def trading_days(root=ROOT):
    payload = _read_json(Path(root) / CAL_REL, {}) or {}
    return sorted({str(r.get("date"))[:10] for r in (payload.get("rows") or [])
                   if isinstance(r, dict) and r.get("date")})


def _round(v, nd=6):
    return round(v, nd) if v is not None else None


def _input_hash(paths):
    h = hashlib.sha256()
    for fp in paths:
        try:
            h.update(Path(fp).read_bytes())
        except Exception:
            h.update(b"<missing>")
    return h.hexdigest()


def _sentiment(comp, days, day):
    """D 日记录只把 D-1 及更早用于过滤；D 日 comp 仅作 EOD 归因。"""
    i = days.index(day)
    pos = {"D": i, "D-1": i - 1, "D-2": i - 2, "D-3": i - 3}
    values, dates = {}, {}
    for label, j in pos.items():
        dates[label] = days[j] if j >= 0 else None
        row = comp.get(days[j]) if j >= 0 else None
        values[label] = _f((row or {}).get("comp")) if isinstance(row, dict) else None
    c0, c1, c2, c3 = (values[k] for k in ("D", "D-1", "D-2", "D-3"))
    pit1 = None if None in (c1, c2) else bool(c1 < 40 and c1 < c2)
    pit2 = None if None in (c1, c2, c3) else bool(c1 < 40 and c1 < c2 < c3)
    eod2 = None if None in (c0, c1, c2) else bool(c0 < 40 and c0 < c1 < c2)
    if c1 is None:
        band = "UNKNOWN"
    elif c1 <= 25:
        band = "FORMAL_25"
    elif c1 <= 30:
        band = "NEAR_30"
    else:
        band = "NONE"
    return {
        "dates": dates, "comp": values, "pit_down1": pit1, "pit_down2": pit2,
        "eod_down2": eod2, "ice_band": band,
        "status": "ok" if c1 is not None else "missing_comp",
    }


def _arm_plan(name, baseline, applied, reason=None):
    if not applied:
        picks = list(baseline)
        removed = []
    elif name == "gap_cap5":
        picks = [p for p in baseline if p.get("gap") is not None and p["gap"] <= 0.05]
        removed = [p for p in baseline if p not in picks]
    elif name == "dev3":
        picks = [p for p in baseline if p.get("dev20") is not None and p["dev20"] <= -0.03]
        removed = [p for p in baseline if p not in picks]
    else:
        raise ValueError(name)
    return {
        "applied": bool(applied), "reason": reason,
        "filter": "none" if not applied else ("gap<=0.05" if name == "gap_cap5" else "dev20<=-0.03"),
        "picks": picks, "removed": removed, "no_trade": len(picks) == 0,
        "n_kept": len(picks), "n_removed": len(removed),
    }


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
    paths = (state / f"decision_{day}.json", state / f"prescreen_{day}.json", root / COMP_REL)
    rec_path = out_dir(root) / "records" / f"{day}.json"
    input_hash = _input_hash(paths)
    existing = _read_json(rec_path)
    if (isinstance(existing, dict) and existing.get("input_hash") == input_hash
            and existing.get("version") == VERSION):
        return existing, {"written": False, "idempotent": True}
    if isinstance(existing, dict) and existing.get("input_hash") != input_hash:
        # 同日输入版本变化时保留原自然样本；由外层 EOD 发布新的审计 revision。
        return existing, {"written": False, "natural_sample_frozen": True,
                          "late_input_observed": True,
                          "existing_input_hash": existing.get("input_hash"),
                          "observed_input_hash": input_hash}
    if isinstance(existing, dict) and existing.get("status") == "ok":
        return existing, {"written": False, "blocked_existing_ok": True}

    comp = _read_json(paths[2], {}) or {}
    sentiment = _sentiment(comp if isinstance(comp, dict) else {}, days, day)
    record = {
        "schema": SCHEMA, "version": VERSION, "date": day, "natural": True,
        "start_date": START_DATE, "recorded_at": _now(), "input_hash": input_hash,
        "status": "ok", "decision_generated_at": None, "signal_n": 0,
        "sentiment": sentiment, "sentiment_status": sentiment["status"],
        "arms": {"baseline": {"applied": False, "filter": "none", "picks": [],
                              "removed": [], "no_trade": True, "n_kept": 0, "n_removed": 0}},
        "warnings": [],
    }
    for name in OBS_ARMS:
        record["arms"][name] = _arm_plan(name, [], False,
                                         "missing_comp" if sentiment["status"] != "ok" else "outside_comp30")
    dec = _read_json(paths[0])
    pre = _read_json(paths[1])
    if not isinstance(dec, dict):
        record["status"] = "missing_decision"
        record["warnings"].append("decision_file_missing")
        for name in OBS_ARMS:
            record["arms"][name] = _arm_plan(name, [], False, "decision_file_missing")
        _atomic_write(rec_path, record)
        return record, {"written": True}
    if not isinstance(pre, dict):
        record["status"] = "missing_prescreen"
        record["warnings"].append("prescreen_file_missing")
        for name in OBS_ARMS:
            record["arms"][name] = _arm_plan(name, [], False, "prescreen_file_missing")
        _atomic_write(rec_path, record)
        return record, {"written": True}

    gen = str(dec.get("generated_at") or "")
    record["decision_generated_at"] = gen
    if str(dec.get("date") or "") != day:
        record["warnings"].append("decision_date_mismatch")
    if str(dec.get("strategy") or "oversold_gap_confirm") != "oversold_gap_confirm":
        record["warnings"].append("decision_strategy_mismatch")
    stocks = dec.get("stocks") if isinstance(dec.get("stocks"), list) else []
    ok = [x for x in stocks if isinstance(x, dict) and x.get("reason") == "ok"]
    candidates = pre.get("candidates") if isinstance(pre.get("candidates"), dict) else {}
    entries = []
    for x in ok:
        code = _norm_code(x.get("code"))
        gap = _f(x.get("gap"))
        if not code or gap is None:
            record["warnings"].append(f"gap_missing:{code or 'unknown'}")
            continue
        prow = candidates.get(code) or candidates.get(str(x.get("code"))) or {}
        pc = _f(prow.get("prev_close"))
        ma20 = _f(prow.get("ma20"))
        dev20 = pc / ma20 - 1.0 if pc is not None and ma20 is not None and pc > 0 and ma20 > 0 else None
        entries.append({
            "code": code, "name": str(x.get("name") or prow.get("name") or ""),
            "board": str(x.get("board") or prow.get("board") or ""),
            "gap": gap, "prev_close": _round(pc), "ma20": _round(ma20), "dev20": _round(dev20),
            "shallow_main": None if None in (dev20, gap) else bool(-0.03 <= dev20 < 0 and 0 < gap <= 0.015),
            "shallow_wide": None if None in (dev20, gap) else bool(-0.05 <= dev20 < 0 and 0 < gap <= 0.02),
            "entry_price_ref": _round(pc * (1.0 + gap)) if pc is not None and pc > 0 else None,
        })
    entries.sort(key=lambda p: (-p["gap"], p["code"]))
    baseline = entries[:TOP_N]
    record["signal_n"] = len(entries)
    record["baseline_matches_decision_picks"] = (
        {p["code"] for p in baseline}
        == {_norm_code(p.get("code")) for p in (dec.get("picks") or []) if isinstance(p, dict)})
    record["arms"]["baseline"] = {
        "applied": False, "filter": "none", "picks": baseline, "removed": [],
        "no_trade": len(baseline) == 0, "n_kept": len(baseline), "n_removed": 0,
    }
    active = sentiment["status"] == "ok" and sentiment["comp"]["D-1"] <= 30
    reason = None if active else ("missing_comp" if sentiment["status"] != "ok" else "outside_comp30")
    for name in OBS_ARMS:
        record["arms"][name] = _arm_plan(name, baseline, active, reason)
    if sentiment["status"] != "ok":
        record["warnings"].append("missing_comp")
    _atomic_write(rec_path, record)
    return record, {"written": True}


def record_day(as_of, root=ROOT):
    rec, info = build_record(as_of, root=root)
    if rec.get("status") in ("no_action", "not_started"):
        return {"status": rec.get("status"), "as_of": str(as_of)[:10], "reason": rec.get("reason")}
    return {
        "status": rec.get("status"), "as_of": rec.get("date"), "signal_n": rec.get("signal_n"),
        "sentiment_status": rec.get("sentiment_status"), "ice_band": (rec.get("sentiment") or {}).get("ice_band"),
        "arms": {a: {"applied": bool((rec.get("arms") or {}).get(a, {}).get("applied")),
                     "kept": int((rec.get("arms") or {}).get(a, {}).get("n_kept") or 0),
                     "removed": int((rec.get("arms") or {}).get(a, {}).get("n_removed") or 0)} for a in ARMS},
        "written": bool(info.get("written")),
        "natural_sample_frozen": bool(info.get("natural_sample_frozen")),
        "late_input_observed": bool(info.get("late_input_observed")),
        "observed_input_hash": info.get("observed_input_hash"),
        "warnings": rec.get("warnings") or [],
    }


def _bars_path(root, d0, code):
    return out_dir(root) / "bars" / d0 / f"{_norm_code(code)}.json"


def _get_bars(root, code, d0, d5, fetch_fn=None):
    """未闭合样本允许续取；settled 记录在调用前已幂等返回，不重复请求。"""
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


def _bar(bars, day, clock):
    row = ((bars or {}).get(day) or {}).get(clock)
    return row if isinstance(row, dict) else None


def _close(bar):
    value = _f((bar or {}).get("close"))
    return value if value is not None and value > 0 else None


def _trade_outcome(pick, bars, days, i, as_of):
    """返回逐笔结局；缺当前必需棒时 error!=None，开放仓 ret_full_hold=None。"""
    d0 = days[i]
    d1 = days[i + 1] if i + 1 < len(days) else None
    d5 = days[i + 5] if i + 5 < len(days) else None
    entry_bar = _bar(bars, d0, "10:00")
    entry = _close(entry_bar)
    entry_source = "5min_1000"
    if entry is None:
        entry = _f(pick.get("entry_price_ref"))
        entry_source = "decision_ref" if entry is not None and entry > 0 else "missing"
    close0 = _close(_bar(bars, d0, "15:00"))
    out = {k: pick.get(k) for k in ("code", "name", "board", "gap", "dev20", "shallow_main", "shallow_wide")}
    out.update({"entry_price": entry, "entry_source": entry_source,
                "entry_price_ref": pick.get("entry_price_ref"), "d0_close": close0,
                "ret_d0_close": _net_return(entry, close0), "ret_d1_1000": None,
                "ret_full_hold": None, "status": "open", "exit_date": None,
                "exit_reason": None, "exit_px": None, "error": None})
    if not entry or entry <= 0 or close0 is None:
        out["error"] = "missing_d0_entry_or_close"
        return out
    if d1 is None or d1 > as_of:
        return out
    day1 = (bars or {}).get(d1) or {}
    if not all(isinstance(day1.get(c), dict) for c in D1_CLOCKS):
        out["error"] = "missing_d1_morning_bars"
        return out
    c1000 = _close(day1["10:00"])
    if c1000 is None:
        out["error"] = "missing_d1_1000_close"
        return out
    out["d1_1000_close"] = c1000
    out["ret_d1_1000"] = _net_return(entry, c1000)
    morning_high = max(_f(day1[c].get("high")) or 0.0 for c in D1_CLOCKS)
    out["d1_morning_high"] = morning_high
    out["pop_threshold"] = entry * (1.0 + POP_TARGET)
    if morning_high >= out["pop_threshold"]:
        out.update({"status": "closed", "exit_date": d1, "exit_reason": "pop_sell",
                    "exit_px": c1000, "ret_full_hold": _net_return(entry, c1000)})
        return out
    # 非 pop：逐日 14:50 检查 SL5 只深；D+5 到期。尚未到来的日期不索取、不补值。
    last_j = min(i + 5, days.index(as_of)) if as_of in days else i
    if d5 is not None and as_of >= d5:
        last_j = i + 5
    for j in range(i + 1, last_j + 1):
        day = days[j]
        close1450 = _close(_bar(bars, day, "14:50"))
        if close1450 is None:
            out["error"] = f"missing_1450:{day}"
            return out
        deep = pick.get("dev20") is not None and pick["dev20"] < DEEP_DEV20
        if deep and close1450 < entry * (1.0 + STOP_PCT):
            out.update({"status": "closed", "exit_date": day, "exit_reason": "sl5_deep",
                        "exit_px": close1450, "ret_full_hold": _net_return(entry, close1450)})
            return out
        if j == i + 5:
            out.update({"status": "closed", "exit_date": day, "exit_reason": "horizon_expired",
                        "exit_px": close1450, "ret_full_hold": _net_return(entry, close1450)})
            return out
    return out


def _group_result(picks, outcomes):
    rows = []
    for p in picks:
        o = outcomes.get(_norm_code(p.get("code")))
        if o is None or o.get("error"):
            return {"status": "pending_bars", "picks": rows, "n_trades": len(rows),
                    "daily": {m: None for m in MEASURES}, "mean_trade": {m: None for m in MEASURES},
                    "missing": (o or {}).get("error") or "missing_outcome"}
        rows.append(o)
    n = len(rows)
    daily, mean = {}, {}
    for m in MEASURES:
        key = "ret_" + m
        if not rows:
            daily[m], mean[m] = 0.0, None
        elif m == "full_hold" and any(r.get(key) is None for r in rows):
            daily[m], mean[m] = None, None
        elif any(r.get(key) is None for r in rows):
            daily[m], mean[m] = None, None
        else:
            daily[m] = sum(r[key] for r in rows) / SLOTS
            mean[m] = sum(r[key] for r in rows) / n
    status = "settled" if all(r.get("status") == "closed" for r in rows) else "open_censored"
    return {"status": status, "picks": rows, "n_trades": n, "daily": daily, "mean_trade": mean}


def _public_mark(mark):
    return {"status": mark.get("status"), "record_date": mark.get("record_date"),
            "as_of": mark.get("as_of"), "target_d5": mark.get("target_d5"),
            "availability_mode": mark.get("availability_mode"),
            "late_mark": bool(mark.get("late_mark", False)),
            "groups": {g: {"status": (mark.get("groups", {}).get(v) or {}).get("status"),
                           "daily": (mark.get("groups", {}).get(v) or {}).get("daily"),
                           "n_trades": (mark.get("groups", {}).get(v) or {}).get("n_trades")}
                       for g, v in (("baseline", "baseline"), ("gap_cap5_kept", "gap_cap5_kept"),
                                    ("gap_cap5_removed", "gap_cap5_removed"), ("dev3_kept", "dev3_kept"),
                                    ("dev3_removed", "dev3_removed"))}}


def settle_record(record_date, as_of, root=ROOT, fetch_fn=None, repair_mode=False):
    day, as_of = str(record_date)[:10], str(as_of)[:10]
    root = Path(root)
    out = out_dir(root)
    rec = _read_json(out / "records" / f"{day}.json")
    if not isinstance(rec, dict):
        return {"status": "missing_record", "record_date": day}
    if rec.get("status") != "ok":
        return {"status": "skipped_record_status", "record_date": day, "record_status": rec.get("status")}
    days = trading_days(root)
    if day not in days or as_of not in days:
        return {"status": "not_trading_day", "record_date": day, "as_of": as_of}
    i = days.index(day)
    if day > as_of:
        return {"status": "pending_record_day", "record_date": day, "as_of": as_of}
    # D0 当日也生成 marks；未来 D+1/D+5 只保留目标，不提前索取或结算。
    d1 = days[i + 1] if i + 1 < len(days) else None
    # 日历可能只更新到 as_of：D+5 尚未出现时仍须允许 D+1 pop 提前闭合。
    d5 = days[i + 5] if i + 5 < len(days) else None
    mark_path = out / "marks" / f"{day}.json"
    old = _read_json(mark_path)
    if isinstance(old, dict) and old.get("status") == "settled":
        return _public_mark(old)
    attempts = int((old or {}).get("attempts") or 0) + 1 if isinstance(old, dict) else 1
    baseline = (rec.get("arms", {}).get("baseline", {}).get("picks") or [])
    outcomes = {}
    for p in baseline:
        code = _norm_code(p.get("code"))
        request_end = min(d5, as_of) if d5 is not None else as_of
        bars = _get_bars(root, code, day, request_end, fetch_fn=fetch_fn)
        outcomes[code] = _trade_outcome(p, bars, days, i, as_of)
    groups = {"baseline": _group_result(baseline, outcomes)}
    for a in OBS_ARMS:
        arm = rec.get("arms", {}).get(a) or {}
        groups[a + "_kept"] = _group_result(arm.get("picks") or [], outcomes)
        groups[a + "_removed"] = _group_result(arm.get("removed") or [], outcomes)
    statuses = {g.get("status") for g in groups.values()}
    status = "pending_bars" if "pending_bars" in statuses else ("settled" if statuses == {"settled"} else "pending_open")
    mark = {
        "schema": SCHEMA, "version": VERSION, "record_date": day, "as_of": as_of,
        "target_d1": d1, "target_d5": d5, "status": status, "attempts": attempts,
        "updated_at": _now(), "settled_at": _now() if status == "settled" else None,
        "availability_mode": "retrospective_repair" if repair_mode else "natural_scheduled",
        "late_mark": bool(repair_mode),
        "repair_reason": "late_mark_repair" if repair_mode else None,
        "bars_source": "eastmoney_5min", "sentiment": rec.get("sentiment"),
        "groups": groups, "entry_price_policy": "D 10:00 5min close; fallback decision entry_ref",
        "exit_policy": "D+1 -0.5% pop at 10:00 close; non-pop SL5 deep/D+5 at 14:50 close",
        "fixed_slots": SLOTS,
    }
    for a in OBS_ARMS:
        kept, removed = groups[a + "_kept"], groups[a + "_removed"]
        mark[a + "_opportunity_cost"] = {
            "removed_daily": removed["daily"], "removed_mean_trade": removed["mean_trade"],
            "kept_minus_baseline_daily": {m: (kept["daily"][m] - groups["baseline"]["daily"][m]
                                                if kept["daily"][m] is not None and groups["baseline"]["daily"][m] is not None else None)
                                          for m in MEASURES},
        }
    _atomic_write(mark_path, mark)
    return _public_mark(mark)


def settle_pending(as_of, root=ROOT, fetch_fn=None, lookback=12):
    day = str(as_of)[:10]
    days = trading_days(root)
    attempts = []
    if day in days:
        idx = days.index(day)
        for d in days[max(0, idx - int(lookback)):idx + 1]:
            if d < START_DATE:
                continue
            rec = _read_json(out_dir(root) / "records" / f"{d}.json")
            if isinstance(rec, dict) and rec.get("status") == "ok":
                res = settle_record(d, day, root=root, fetch_fn=fetch_fn)
                attempts.append({"record_date": d, "status": res.get("status")})
    summary = build_summary(root)
    return {"status": "ok", "as_of": day, "settled_attempts": attempts, "sample": summary.get("sample")}


def record_and_settle(as_of, root=ROOT, fetch_fn=None):
    rec = record_day(as_of, root=root)
    if rec.get("status") in ("no_action", "not_started"):
        return rec
    stl = settle_pending(as_of, root=root, fetch_fn=fetch_fn)
    return {"status": rec.get("status"), "as_of": str(as_of)[:10], "record": rec,
            "settle": stl.get("settled_attempts"), "sample": stl.get("sample")}


def _cluster_stats(pairs):
    clean = [(str(d), float(v)) for d, v in pairs if v is not None and math.isfinite(float(v))]
    if not clean:
        return {"n_days": 0, "mean_daily": None}
    vals = [v for _, v in clean]
    mean = sum(vals) / len(vals)
    t = None
    if len(vals) >= 2:
        var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)
        if var > 0:
            t = mean / math.sqrt(var / len(vals))
    return {"n_days": len(vals), "mean_daily": mean, "t": t}


def build_summary(root=ROOT):
    root = Path(root)
    out = out_dir(root)
    recs = []
    for fp in sorted((out / "records").glob("*.json")):
        rec = _read_json(fp)
        if isinstance(rec, dict) and str(rec.get("date") or "") >= START_DATE:
            recs.append(rec)
    matched, pending, issues = [], [], []
    for rec in recs:
        if rec.get("status") != "ok":
            issues.append({"date": rec.get("date"), "status": rec.get("status")})
            continue
        mark = _read_json(out / "marks" / f"{rec.get('date')}.json")
        if isinstance(mark, dict) and mark.get("status") == "settled":
            matched.append((rec, mark))
        else:
            pending.append({"date": rec.get("date"), "status": (mark or {}).get("status") if isinstance(mark, dict) else "not_settled"})
    arms = {}
    for a in OBS_ARMS:
        applied = [(r, m) for r, m in matched if (r.get("arms", {}).get(a) or {}).get("applied")]
        diffs, removed_daily = [], []
        kept_n = removed_n = 0
        for rec, mark in applied:
            b = (mark.get("groups", {}).get("baseline") or {}).get("daily") or {}
            k = (mark.get("groups", {}).get(a + "_kept") or {}).get("daily") or {}
            r = (mark.get("groups", {}).get(a + "_removed") or {}).get("daily") or {}
            if b.get("full_hold") is not None and k.get("full_hold") is not None:
                diffs.append((rec["date"], k["full_hold"] - b["full_hold"]))
            if r.get("full_hold") is not None:
                removed_daily.append((rec["date"], r["full_hold"]))
            kept_n += int((mark.get("groups", {}).get(a + "_kept") or {}).get("n_trades") or 0)
            removed_n += int((mark.get("groups", {}).get(a + "_removed") or {}).get("n_trades") or 0)
        arms[a] = {
            "n_applied_days": len(applied), "n_kept_trades": kept_n, "n_removed_trades": removed_n,
            "kept_minus_baseline_full_hold": _cluster_stats(diffs),
            "removed_opportunity_cost_full_hold": _cluster_stats(removed_daily),
            "review_ready": bool(len(applied) >= 15 and kept_n >= 30),
        }
    sample = {
        "n_recorded": len(recs), "n_settled": len(matched), "n_pending": len(pending),
        "n_issue_days": len(issues), "settled_dates": [r.get("date") for r, _ in matched],
        "natural_start_date": START_DATE, "first_natural_sample_generated": bool(recs),
        "min_applied_days_per_arm": 15, "min_kept_trades_per_arm": 30,
        "review_ready": bool(all(v["review_ready"] for v in arms.values())),
        "production_change_authorized": False,
    }
    summary = {
        "schema": SCHEMA, "version": VERSION, "updated_at": _now(), "start_date": START_DATE,
        "sample": sample, "arms": arms, "issues": issues, "pending": pending,
        "arm_definitions": {
            "baseline": "原 top-4，不补位", "gap_cap5": "D-1 comp<=30 时仅保留 gap<=5% 的原 top-4",
            "dev3": "D-1 comp<=30 时仅保留 dev20<=-3% 的原 top-4",
            "opportunity_cost": "每臂 removed 与 baseline/kept 同口径结算；固定4槽，全过滤日=0，缺棒=None",
        },
        "records": [{"date": r.get("date"), "status": r.get("status"),
                     "ice_band": (r.get("sentiment") or {}).get("ice_band"),
                     "arms": {a: {"applied": (r.get("arms", {}).get(a) or {}).get("applied"),
                                  "kept": (r.get("arms", {}).get(a) or {}).get("n_kept"),
                                  "removed": (r.get("arms", {}).get(a) or {}).get("n_removed")} for a in ARMS}}
                    for r in recs],
    }
    _atomic_write(out / "summary.json", summary)
    return summary
