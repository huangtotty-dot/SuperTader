# -*- coding: utf-8 -*-
"""板块轮动主策略 · TP20 止盈前向只读影子（2026-12-27，owner 批准）。

背景：历史研究（doc/research/2026-12-27_板块轮动策略_离场与盈利保护研究.md）发现
主策略在“收盘浮盈 ≥ +20% → 次日开盘卖（TP20）”规则下，2018-2026 Backtrader
全周期 +423.87% vs 基线 +318.91%；但阈值敏感（TP15/25/30 结果差异大）且会截断
右尾大牛，需自然前向确认。

规则（冻结，不自动调参）：
  · 观察对象：生产主策略（slot_ledger 中 strategy == main 的买入；defense_weak 不计）；
  · 入场：ledger 中买入执行日 D 的开盘价（同一入场同时比较两臂）；
  · 基线臂 baseline_ma5：收盘 close < MA5 → 次日开盘卖；
  · 挑战臂 tp20_20pct：收盘浮盈 ≥ +20% → 次日开盘卖；若未到 +20% 则同基线破 MA5 卖
    （两臂取先触发者，卖出均为触发日后的下一交易日开盘）；
  · 费用：买 9.54bp / 卖 59.54bp；T+1 自动满足（最早次日开盘卖）。

纪律：
  · 自然前向起点 START_DATE=2026-12-28，禁止回填；开始日前返回 not_started；
  · 只读 t_io/state/sector_rotation_ma5/slot_ledger.json、t_io/cache/daily_kline/*.json、
    t_io/cache/daily_kline/index_sh000001.json、stock_hunter/watchlist_concept.json；
  · 只写 t_io/validation/sector_rotation_tp20_shadow/{book,summary}.json 与 records/{date}.json；
  · 不读 gateway、不下单、不改评分/生产参数/订单/账本/持仓/通知；
    production_change_authorized=False。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
START_DATE = "2026-12-28"
VERSION = "sector-rotation-tp20-shadow-v1"
SCHEMA = 1
OUT_REL = Path("t_io") / "validation" / "sector_rotation_tp20_shadow"
STATE_REL = Path("t_io") / "state" / "sector_rotation_ma5"
KLINE_REL = Path("t_io") / "cache" / "daily_kline"
CAL_REL = KLINE_REL / "index_sh000001.json"
WL_REL = Path("stock_hunter") / "watchlist_concept.json"
TP_PCT = 20.0
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
MIN_TRADING_DAYS = 60
MIN_SETTLED_PAIRS = 30
MIN_EXIT_DAYS = 15


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _atomic_write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def out_dir(root=ROOT):
    return Path(root) / OUT_REL


def state_dir(root=ROOT):
    return Path(root) / STATE_REL


def trading_days(root=ROOT):
    payload = _read_json(Path(root) / CAL_REL, {}) or {}
    days = sorted({str(r.get("date"))[:10] for r in (payload.get("rows") or [])
                   if isinstance(r, dict) and r.get("date")})
    return days


def _input_hash(root=ROOT):
    h = hashlib.sha256()
    for rel in (STATE_REL / "slot_ledger.json",):
        fp = Path(root) / rel
        try:
            h.update(rel.as_posix().encode("utf-8"))
            h.update(fp.read_bytes())
        except Exception:
            h.update(b"<missing>")
    h.update(VERSION.encode("utf-8"))
    return h.hexdigest()


def _load_names(root=ROOT):
    wl = _read_json(Path(root) / WL_REL, {}) or {}
    out = {}
    if isinstance(wl, dict):
        for c, info in wl.items():
            if isinstance(info, dict):
                out[str(c).zfill(6)] = str(info.get("name") or "").strip()
    return out


_BARS = {}


def _load_bars(root, code):
    key = (str(Path(root).resolve()), str(code))
    if key in _BARS:
        return _BARS[key]
    payload = _read_json(Path(root) / KLINE_REL / f"{code}.json")
    if not isinstance(payload, dict):
        _BARS[key] = (None, {})
        return _BARS[key]
    rows = [r for r in (payload.get("rows") or []) if isinstance(r, dict) and r.get("date")]
    rows.sort(key=lambda r: str(r.get("date"))[:10])
    dates = [str(r.get("date"))[:10] for r in rows]
    bars = {}
    for r in rows:
        d = str(r.get("date"))[:10]
        bars[d] = {"open": _f(r.get("open")), "close": _f(r.get("close"))}
    _BARS[key] = (dates, bars)
    return _BARS[key]


def _ma5_on(dates, bars, day):
    """截至 day（含当日）最近 5 个交易日收盘均值（缺失日不顺延造数；不足5返回 None）。"""
    if day not in bars or bars[day]["close"] is None:
        return None
    try:
        idx = dates.index(day)
    except ValueError:
        return None
    if idx < 4:
        return None
    vals = []
    for k in range(idx - 4, idx + 1):
        c = bars.get(dates[k], {}).get("close")
        if c is None:
            return None
        vals.append(c)
    return sum(vals) / 5.0


def _next_trading_day(days, day):
    try:
        i = days.index(day)
    except ValueError:
        return None
    return days[i + 1] if i + 1 < len(days) else None


def _net_return(buy, sell):
    if not buy or not sell or buy <= 0:
        return None
    return (sell * (1.0 - FEE_SELL) - buy * (1.0 + FEE_BUY)) / buy * 100.0


def _extract_main_entries(root, as_of, days):
    """从 slot_ledger 读取 ≥START_DATE 且 ≤as_of 的主策略买入（剔除 defense_weak）。"""
    ledger = _read_json(state_dir(root) / "slot_ledger.json", {}) or {}
    out = []
    for ent in (ledger.get("entries") or []):
        if not isinstance(ent, dict):
            continue
        date = str(ent.get("date") or "")[:10]
        if not date or date < START_DATE or date > as_of:
            continue
        code = str(ent.get("code") or "").split("_")[0].zfill(6)
        if not (len(code) == 6 and code.isdigit()):
            continue
        strategy = str(ent.get("strategy") or "main")
        if strategy == "defense_weak":
            continue
        if strategy != "main":
            continue
        # 2026-12-30 任务书 B3：优先使用实际成交数量/价格；未成交（submitted/rejected/canceled）不进自然样本
        fs = str(ent.get("fill_status") or "")
        if fs in ("submitted", "rejected", "canceled") and not (_f(ent.get("actual_fill_qty")) or 0) > 0:
            continue
        act_q = _f(ent.get("actual_fill_qty"))
        act_p = _f(ent.get("actual_fill_price"))
        qty = int((act_q if act_q and act_q > 0 else _f(ent.get("qty"))) or 0)
        if qty <= 0:
            continue
        key = f"{date}|{code}|{ent.get('slot')}|{qty}"
        out.append({"key": key, "code": code, "entry_date": date, "qty": qty,
                    "ledger_price": act_p if act_p and act_p > 0 else _f(ent.get("price")),
                    "fill_status": fs or "legacy", "slot": ent.get("slot"), "strategy": strategy})
    return out


def _evaluate_entry(base, root, days, as_of, names):
    code = base["code"]
    e = base["entry_date"]
    dates, bars = _load_bars(root, code)
    if not bars:
        return dict(base, status="issue_missing_kline", issue="missing_daily_kline")
    entry_bar = bars.get(e) or {}
    entry = entry_bar.get("open")
    if entry is None:
        return dict(base, status="issue_missing_entry_bar", issue="entry_open_missing")

    # 两臂独立寻找首个触发日 d（d 从 entry_date 当日收盘开始；卖出=下一交易日开盘）
    base_trigger = None; base_reason = None
    tp_trigger = None; tp_reason = None
    last_day = None; last_close = None; peak_close = None
    ma5_cache = {}
    for d in days:
        if d < e or d > as_of:
            continue
        if d not in bars:
            continue
        c = bars[d].get("close")
        if c is None:
            continue
        last_day = d; last_close = c
        peak_close = max(peak_close, c) if peak_close is not None else c
        ma5 = ma5_cache.get(d, "__missing__")
        if ma5 == "__missing__":
            ma5 = _ma5_on(dates, bars, d)
            ma5_cache[d] = ma5
        is_ma5_break = bool(ma5 is not None and c < ma5)
        if base_trigger is None and is_ma5_break:
            base_trigger = d; base_reason = "ma5_break"
        if tp_trigger is None:
            if is_ma5_break:
                tp_trigger = d; tp_reason = "ma5_break"
            elif (c / entry - 1.0) * 100.0 >= TP_PCT - 1e-9:
                tp_trigger = d; tp_reason = "tp20"
        if base_trigger is not None and tp_trigger is not None and d > max(base_trigger, tp_trigger):
            # 已找到两臂触发日，后续仅需跟踪到 as_of 的标记（如已持有到 as_of）；不需要继续查
            pass
        if base_trigger is not None and tp_trigger is not None:
            # 两臂触发日均已确定；不再可能更早，停止扫描（除非需算 peak 到触发；已足够）
            # 若两臂触发日相同，也无需继续
            break

    def _settle(trigger_day, reason):
        if trigger_day is None:
            return {"status": "open", "trigger_date": None, "reason": None,
                    "trigger_close": None, "trigger_gain_pct": None,
                    "exit_date": None, "exit_price": None, "net_return_pct": None}
        tc = bars.get(trigger_day, {}).get("close")
        ex_date = _next_trading_day(days, trigger_day)
        ex_bar = bars.get(ex_date, {}) if ex_date else {}
        ex_px = ex_bar.get("open") if ex_date and ex_date <= as_of else None
        if ex_px is not None and ex_date:
            return {"status": "settled", "trigger_date": trigger_day, "reason": reason,
                    "trigger_close": tc,
                    "trigger_gain_pct": round((tc / entry - 1.0) * 100.0, 2) if tc else None,
                    "exit_date": ex_date, "exit_price": ex_px,
                    "net_return_pct": round(_net_return(entry, ex_px), 4)}
        return {"status": "pending_exit", "trigger_date": trigger_day, "reason": reason,
                "trigger_close": tc,
                "trigger_gain_pct": round((tc / entry - 1.0) * 100.0, 2) if tc else None,
                "exit_date": ex_date, "exit_price": None, "net_return_pct": None}

    b_arm = _settle(base_trigger, base_reason)
    t_arm = _settle(tp_trigger, tp_reason)
    out = dict(base)
    out.update({
        "name": names.get(code, ""),
        "entry_price": entry,
        "last_date": last_day, "last_close": last_close,
        "peak_close": peak_close,
        "peak_gain_pct": round((peak_close / entry - 1.0) * 100.0, 2) if peak_close else None,
        "baseline": b_arm,
        "tp20": t_arm,
    })
    tp_early = bool(t_arm["trigger_date"] and (
        b_arm["trigger_date"] is None or t_arm["trigger_date"] < b_arm["trigger_date"]))
    out["tp20_early"] = tp_early
    if b_arm["status"] == "settled" and t_arm["status"] == "settled":
        out["status"] = "settled"
        out["paired_diff_pp"] = round(t_arm["net_return_pct"] - b_arm["net_return_pct"], 4)
        out["exit_dates"] = sorted({b_arm["exit_date"], t_arm["exit_date"]})
    elif t_arm["status"] == "settled" and b_arm["status"] != "settled":
        out["status"] = "tp20_exited_baseline_open"
    else:
        out["status"] = "open"
    out["updated_on"] = as_of
    return out


def _summary(book_entries, records, root, as_of, days):
    entries = list(book_entries.values())
    settled = [e for e in entries if e.get("status") == "settled" and e.get("paired_diff_pp") is not None]
    base_settled = [e for e in entries if (e.get("baseline") or {}).get("status") == "settled"]
    tp_settled = [e for e in entries if (e.get("tp20") or {}).get("status") == "settled"]
    open_n = len(entries) - len(settled)

    def _arm_stats(items, arm):
        vals = [((x.get(arm) or {}).get("net_return_pct")) for x in items]
        vals = [v for v in vals if v is not None]
        if not vals:
            return {"n": 0, "win_rate_pct": None, "mean_ret_pct": None, "median_ret_pct": None,
                    "sum_ret_pct": None}
        vals_s = sorted(vals)
        return {
            "n": len(vals),
            "win_rate_pct": round(sum(1 for v in vals if v > 0) / len(vals) * 100.0, 2),
            "mean_ret_pct": round(sum(vals) / len(vals), 4),
            "median_ret_pct": round((vals_s[(len(vals_s) - 1) // 2] + vals_s[len(vals_s) // 2]) / 2.0, 4),
            "sum_ret_pct": round(sum(vals), 4),
        }

    diffs = [e["paired_diff_pp"] for e in settled]
    exits = sorted({d for e in entries for d in (e.get("exit_dates") or [])})
    early_settled = [e for e in settled if e.get("tp20_early")]
    early_n = sum(1 for e in entries if e.get("tp20_early"))
    # 自然日：从 START_DATE 到 as_of 的交易日数（按日历）；以及已落盘记录天数
    try:
        start_i = days.index(START_DATE)
        as_i = days.index(as_of)
        elapsed_days = as_i - start_i + 1 if as_i >= start_i else 0
    except ValueError:
        elapsed_days = 0
    recorded_days = sum(1 for d in records if d >= START_DATE)
    progress_ready = bool(elapsed_days >= MIN_TRADING_DAYS and len(settled) >= MIN_SETTLED_PAIRS
                          and len(exits) >= MIN_EXIT_DAYS)
    by_trigger = {}
    for e in settled:
        reason = (e.get("tp20") or {}).get("reason") or "unknown"
        row = by_trigger.setdefault(reason, {"n": 0, "mean_diff_pp": 0.0})
        row["n"] += 1; row["mean_diff_pp"] += e["paired_diff_pp"]
    for row in by_trigger.values():
        if row["n"]:
            row["mean_diff_pp"] = round(row["mean_diff_pp"] / row["n"], 4)
    summary = {
        "schema": SCHEMA, "version": VERSION, "updated_at": _now(),
        "start_date": START_DATE, "as_of": as_of,
        "rule": "main strategy buy; baseline close<MA5 -> next open sell; "
                "TP20 close gain>=+20% -> next open sell (earlier of MA5/TP20)",
        "threshold_pct": TP_PCT, "fee_buy": FEE_BUY, "fee_sell": FEE_SELL,
        "production_change_authorized": False,
        "freeze": {"start_date_prohibits_backfill": True, "threshold_frozen": True},
        "sample": {
            "entries_n": len(entries),
            "settled_pairs_n": len(settled),
            "open_n": open_n,
            "baseline_settled_n": len(base_settled),
            "tp20_settled_n": len(tp_settled),
            "early_tp20_entries_n": early_n,
            "early_tp20_settled_n": len(early_settled),
            "distinct_exit_days_n": len(exits),
            "forward_trading_days": elapsed_days,
            "records_days_n": recorded_days,
        },
        "progress": {
            "min_trading_days": MIN_TRADING_DAYS,
            "min_settled_pairs": MIN_SETTLED_PAIRS,
            "min_exit_days": MIN_EXIT_DAYS,
            "ready_for_review": progress_ready,
        },
        "arms": {
            "baseline_ma5": _arm_stats(settled, "baseline"),
            "tp20_20pct": _arm_stats(settled, "tp20"),
        },
        "paired": {
            "n": len(settled),
            "mean_diff_pp": round(sum(diffs) / len(diffs), 4) if diffs else None,
            "median_diff_pp": round(sorted(diffs)[len(diffs) // 2], 4) if diffs else None,
            "sum_diff_pp": round(sum(diffs), 4) if diffs else None,
            "improved_n": sum(1 for v in diffs if v > 1e-9),
            "worsened_n": sum(1 for v in diffs if v < -1e-9),
            "equal_n": sum(1 for v in diffs if abs(v) <= 1e-9),
            "max_improve_pp": round(max(diffs), 4) if diffs else None,
            "max_worsen_pp": round(min(diffs), 4) if diffs else None,
        },
        "by_tp_trigger_reason": by_trigger,
        "exit_dates": exits,
        "open_entries": [{"key": e["key"], "code": e["code"], "entry_date": e["entry_date"],
                          "status": e.get("status")} for e in entries if e.get("status") != "settled"],
        "issues": [e for e in entries if str(e.get("status") or "").startswith("issue")],
    }
    return summary


def record_day(as_of, root=ROOT):
    """EOD 只读影子：读生产主策略买入、逐日结算 baseline 与 TP20 两臂，写 records/book/summary。"""
    root = Path(root)
    day = str(as_of or "")[:10]
    days = trading_days(root)
    if not days or day not in days:
        return {"status": "no_action", "reason": "not_trading_day", "as_of": day, "version": VERSION}
    if day < START_DATE:
        return {"status": "not_started", "reason": "before_start_date",
                "as_of": day, "start_date": START_DATE, "version": VERSION}
    odir = out_dir(root)
    book_fp = odir / "book.json"
    summary_fp = odir / "summary.json"
    records_dir = odir / "records"
    book = _read_json(book_fp, {}) or {}
    entries = dict(book.get("entries") or {})
    names = _load_names(root)
    # 1) 新发现主策略买入 (取 ledger 中 ≥START_DATE 且 ≤as_of)
    new_keys = []
    for ent in _extract_main_entries(root, day, days):
        if ent["key"] not in entries:
            entries[ent["key"]] = ent
            new_keys.append(ent["key"])
    # 2) 逐日更新所有观察项（只用 ≤as_of 的日线）
    updated = {}
    for k, e0 in entries.items():
        ev = _evaluate_entry(e0, root, days, day, names)
        # 保留首次观察日
        ev.setdefault("first_observed_on", day)
        updated[k] = ev
    entries = updated
    # 3) 写 book / summary（先写 book 再 summary）
    _atomic_write(book_fp, {"schema": SCHEMA, "version": VERSION, "start_date": START_DATE,
                            "updated_at": _now(), "entries": entries})
    # 读取今日之前 records 以计算 records_days_n（当前日随后落盘）
    records = {}
    if records_dir.is_dir():
        for fp in sorted(records_dir.glob("*.json")):
            rec = _read_json(fp, {}) or {}
            if isinstance(rec, dict) and rec.get("as_of"):
                records[str(rec["as_of"])[:10]] = rec
    ih = _input_hash(root)
    summary = _summary(entries, records, root, day, days)
    summary["input_hash"] = ih
    summary["records_days_n"] = len({d for d in records if d >= START_DATE} | {day})
    _atomic_write(summary_fp, summary)
    rec_path = records_dir / f"{day}.json"
    # 单日自然样本冻结：已有记录不覆盖；输入变化只标记 late_input_observed
    existing = _read_json(rec_path)
    if isinstance(existing, dict):
        out = dict(existing)
        out["written"] = False
        out["idempotent"] = (existing.get("input_hash") == ih and existing.get("version") == VERSION)
        if not out["idempotent"]:
            out["natural_sample_frozen"] = True
            out["late_input_observed"] = True
            out["observed_input_hash"] = existing.get("input_hash")
            out["current_input_hash"] = ih
        return out
    record = {
        "schema": SCHEMA, "version": VERSION, "as_of": day, "generated_at": _now(),
        "input_hash": ih, "status": "ok",
        "natural_sample_frozen": True, "late_input_observed": False,
        "observed_input_hash": ih,
        "new_entry_keys": new_keys,
        "summary_snapshot": {
            "sample": summary["sample"],
            "arms": summary["arms"],
            "paired": summary["paired"],
            "progress": summary["progress"],
        },
        "entries": list(entries.values()),
        "production_change_authorized": False,
        "written": True,
    }
    _atomic_write(rec_path, record)
    return {"status": "ok", "as_of": day, "version": VERSION,
            "written": True, "new_entries": len(new_keys),
            "entries_n": summary["sample"]["entries_n"],
            "settled_pairs_n": summary["sample"]["settled_pairs_n"],
            "paired_mean_diff_pp": summary["paired"]["mean_diff_pp"],
            "summary_path": str(summary_fp)}


if __name__ == "__main__":
    import sys
    d = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y-%m-%d")
    print(json.dumps(record_day(d), ensure_ascii=False, indent=1))
