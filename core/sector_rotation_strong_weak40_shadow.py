# -*- coding: utf-8 -*-
"""板块轮动主策略 · 强势区恢复弱过滤 strong_weak40 前向只读影子（2026-12-27，owner 批准）。

背景：2023-10-11~2026-12-25 Backtrader 回测发现，v1.9 在强势区(comp>=60)把弱过滤降为
0/0 会放进低质量弱信号；恢复 R2 弱过滤 0.4/0.4（保留 launch 放宽/mkt_guard）后
2023-2026 全周期 +159.73% vs 基线 +112.21%，2026 H1 +21.98% vs +6.03%。
本研究为其建立自然前向只读影子，生产 v1.11 暂不修改。

规则（冻结，不自动调参）：
  · 观察对象：生产每日 scan_latest.json 的主策略信号（剔除 defense_weak）；
  · 仅强区（scan sentiment.comp >= 60）参与分类：
      candidate = kept（保留） 当且仅当 pct_ret60_in_board >= 0.4 且 pct_ret20_in_board >= 0.4；
      candidate = removed（基线会买、候选会过滤） 当任一 < 0.4 或缺失；
    comp < 60（非强区）信号一律 kept（两臂相同）；
  · 前向收益（event 级，两臂同口径）：信号次日开盘入场；收盘 close<MA5 → 次日开盘卖；
    费用买 9.54bp / 卖 59.54bp；开放/缺棒保持 pending，不填 0；
  · 主比较：强区 kept 组 vs removed 组费后均值/中位/胜率；kept−removed 差 >0 表示过滤有益；
  · 自然起点 START_DATE=2026-12-28，禁止回填；只读状态与日线缓存，只写 validation 输出；
  · 不改生产策略/参数/订单/账本/持仓/通知；production_change_authorized=False。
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
VERSION = "sector-rotation-strong-weak40-shadow-v1"
SCHEMA = 1
OUT_REL = Path("t_io") / "validation" / "sector_rotation_strong_weak40_shadow"
STATE_REL = Path("t_io") / "state" / "sector_rotation_ma5"
KLINE_REL = Path("t_io") / "cache" / "daily_kline"
CAL_REL = KLINE_REL / "index_sh000001.json"
WL_REL = Path("stock_hunter") / "watchlist_concept.json"
WEAK60_MIN = 0.4
WEAK20_MIN = 0.4
STRONG_COMP_MIN = 60.0
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
MIN_TRADING_DAYS = 60
MIN_SETTLED_KEPT = 30
MIN_SETTLED_REMOVED = 20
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
    return sorted({str(r.get("date"))[:10] for r in (payload.get("rows") or [])
                   if isinstance(r, dict) and r.get("date")})


def _input_hash(root=ROOT):
    h = hashlib.sha256()
    for rel in (STATE_REL / "scan_latest.json", STATE_REL / "pending.json"):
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
    bars = {str(r.get("date"))[:10]: {"open": _f(r.get("open")), "close": _f(r.get("close"))}
            for r in rows}
    _BARS[key] = (dates, bars)
    return _BARS[key]


def _ma5_on(dates, bars, day):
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


def _load_scan(root, day):
    """返回 (scan_payload, source) 或 (None, reason)。优先 scan_latest，其次当日 pending。"""
    scan = _read_json(state_dir(root) / "scan_latest.json")
    if isinstance(scan, dict):
        as_of = str(scan.get("as_of") or "")[:10]
        if as_of == day:
            return scan, "scan_latest"
        return None, f"scan_latest_as_of_{as_of or 'missing'}"
    pending = _read_json(state_dir(root) / "pending.json")
    if isinstance(pending, dict) and str(pending.get("generated_on") or "")[:10] == day:
        return {"as_of": day, "signals": pending.get("buy") or [],
                "sentiment": pending.get("sentiment") or {},
                "top_boards": pending.get("top_boards") or [],
                "diagnostics": pending.get("diagnostics") or {}}, "pending"
    return None, "scan_missing"


def _extract_signals(scan, day, names):
    """从 scan_latest 提取主策略信号并分类 kept / removed_by_strong_weak40。"""
    sent = scan.get("sentiment") or {}
    comp = _f(sent.get("comp"))
    strong = bool(comp is not None and comp >= STRONG_COMP_MIN)
    out = []
    for s in (scan.get("signals") or []):
        if not isinstance(s, dict):
            continue
        if str(s.get("strategy") or "") == "defense_weak":
            continue
        code = str(s.get("code") or "").split("_")[0].zfill(6)
        if not (len(code) == 6 and code.isdigit()):
            continue
        p60 = _f(s.get("pct_ret60_in_board"))
        p20 = _f(s.get("pct_ret20_in_board"))
        removed = bool(strong and (p60 is None or p20 is None
                                   or p60 < WEAK60_MIN or p20 < WEAK20_MIN))
        key = f"{day}|{code}"
        out.append({
            "key": key, "signal_date": day, "code": code,
            "name": s.get("name") or names.get(code, ""),
            "board": s.get("board") or "", "board_rank": s.get("board_rank"),
            "ret1": _f(s.get("ret1")), "core": bool(s.get("core")),
            "relaxed_only": bool(s.get("relaxed_only")),
            "pct_ret60_in_board": p60, "pct_ret20_in_board": p20,
            "comp": comp, "strong_zone": strong,
            "group": "removed_by_strong_weak40" if removed else "kept",
            "removed_by_strong_weak40": removed,
            "first_observed_on": day,
        })
    return out, comp, strong


def _evaluate_entry(base, root, days, as_of):
    """event 级前向：信号次日开盘入场；收盘 close<MA5 → 次日开盘卖。"""
    code = base["code"]
    sd = base["signal_date"]
    entry_date = _next_trading_day(days, sd)
    dates, bars = _load_bars(root, code)
    out = dict(base)
    out["entry_date"] = entry_date
    if not entry_date:
        out.update({"status": "pending_entry", "entry_price": None})
        return out
    if entry_date > as_of:
        out.update({"status": "pending_entry", "entry_price": None})
        return out
    if not bars:
        out.update({"status": "issue_missing_kline", "entry_price": None, "issue": "missing_daily_kline"})
        return out
    entry = bars.get(entry_date, {}).get("open")
    if entry is None:
        out.update({"status": "issue_missing_entry_bar", "entry_price": None, "issue": "entry_open_missing"})
        return out
    out["entry_price"] = entry
    trigger_day = None; trigger_reason = None
    last_day = None; last_close = None
    for d in days:
        if d < entry_date or d > as_of:
            continue
        if d not in bars:
            continue
        c = bars[d].get("close")
        if c is None:
            continue
        last_day = d; last_close = c
        ma5 = _ma5_on(dates, bars, d)
        if ma5 is not None and c < ma5:
            trigger_day = d; trigger_reason = "ma5_break"
            break
    if trigger_day is None:
        out.update({"status": "open", "trigger_date": None, "trigger_reason": None,
                    "trigger_close": None, "exit_date": None, "exit_price": None,
                    "net_return_pct": None, "last_date": last_day, "last_close": last_close})
        return out
    ex_date = _next_trading_day(days, trigger_day)
    ex_px = bars.get(ex_date, {}).get("open") if (ex_date and ex_date <= as_of) else None
    if ex_px is not None:
        out.update({"status": "settled", "trigger_date": trigger_day,
                    "trigger_reason": trigger_reason,
                    "trigger_close": bars.get(trigger_day, {}).get("close"),
                    "exit_date": ex_date, "exit_price": ex_px,
                    "net_return_pct": round(_net_return(entry, ex_px), 4),
                    "last_date": last_day, "last_close": last_close})
    else:
        out.update({"status": "pending_exit", "trigger_date": trigger_day,
                    "trigger_reason": trigger_reason,
                    "trigger_close": bars.get(trigger_day, {}).get("close"),
                    "exit_date": ex_date, "exit_price": None, "net_return_pct": None,
                    "last_date": last_day, "last_close": last_close})
    out["updated_on"] = as_of
    return out


def _group_stats(entries, group=None):
    items = [e for e in entries if group is None or e.get("group") == group]
    vals = [e.get("net_return_pct") for e in items
            if e.get("status") == "settled" and e.get("net_return_pct") is not None]
    if not vals:
        return {"settled_n": 0, "win_rate_pct": None, "mean_ret_pct": None,
                "median_ret_pct": None, "sum_ret_pct": None}
    s = sorted(vals)
    return {
        "settled_n": len(vals),
        "win_rate_pct": round(sum(1 for v in vals if v > 0) / len(vals) * 100.0, 2),
        "mean_ret_pct": round(sum(vals) / len(vals), 4),
        "median_ret_pct": round((s[(len(s) - 1) // 2] + s[len(s) // 2]) / 2.0, 4),
        "sum_ret_pct": round(sum(vals), 4),
    }


def _summary(entries, root, as_of, days, records_days):
    es = list(entries.values())
    kept = [e for e in es if e.get("group") == "kept"]
    kept_strong = [e for e in kept if e.get("strong_zone")]
    kept_non_strong = [e for e in kept if not e.get("strong_zone")]
    removed = [e for e in es if e.get("group") == "removed_by_strong_weak40"]
    strong = [e for e in es if e.get("strong_zone")]
    exits = sorted({e.get("exit_date") for e in es if e.get("exit_date") and e.get("status") == "settled"})
    try:
        elapsed = days.index(as_of) - days.index(START_DATE) + 1
    except ValueError:
        elapsed = 0
    kept_stats = _group_stats(kept, None)
    kept_strong_stats = _group_stats(kept_strong, None)
    kept_non_strong_stats = _group_stats(kept_non_strong, None)
    removed_stats = _group_stats(es, "removed_by_strong_weak40")
    all_stats = _group_stats(es, None)
    strong_stats = _group_stats(strong, None)
    diff_mean = None; diff_med = None
    if kept_strong_stats["mean_ret_pct"] is not None and removed_stats["mean_ret_pct"] is not None:
        diff_mean = round(kept_strong_stats["mean_ret_pct"] - removed_stats["mean_ret_pct"], 4)
    if kept_strong_stats["median_ret_pct"] is not None and removed_stats["median_ret_pct"] is not None:
        diff_med = round(kept_strong_stats["median_ret_pct"] - removed_stats["median_ret_pct"], 4)
    ready = bool(elapsed >= MIN_TRADING_DAYS
                 and kept_strong_stats["settled_n"] >= MIN_SETTLED_KEPT
                 and removed_stats["settled_n"] >= MIN_SETTLED_REMOVED
                 and len(exits) >= MIN_EXIT_DAYS)
    summary = {
        "schema": SCHEMA, "version": VERSION, "updated_at": _now(),
        "start_date": START_DATE, "as_of": as_of,
        "rule": "strong zone (comp>=60): remove main signals with pct_ret60_in_board<0.4 or "
                "pct_ret20_in_board<0.4; baseline keeps all; launch relax & mkt guard unchanged",
        "thresholds": {"strong_comp_min": STRONG_COMP_MIN,
                       "weak_ret60_min": WEAK60_MIN, "weak_ret20_min": WEAK20_MIN},
        "fee_buy": FEE_BUY, "fee_sell": FEE_SELL,
        "production_change_authorized": False,
        "freeze": {"start_date_prohibits_backfill": True, "thresholds_frozen": True},
        "sample": {
            "signals_n": len(es),
            "strong_zone_signals_n": len(strong),
            "kept_signals_n": len(kept),
            "removed_signals_n": len(removed),
            "kept_strong_signals_n": len(kept_strong),
            "kept_non_strong_signals_n": len(kept_non_strong),
            "kept_settled_n": kept_stats["settled_n"],
            "kept_strong_settled_n": kept_strong_stats["settled_n"],
            "kept_non_strong_settled_n": kept_non_strong_stats["settled_n"],
            "removed_settled_n": removed_stats["settled_n"],
            "pending_or_open_n": len(es) - kept_stats["settled_n"] - removed_stats["settled_n"],
            "distinct_exit_days_n": len(exits),
            "forward_trading_days": elapsed,
            "records_days_n": records_days,
        },
        "progress": {
            "min_trading_days": MIN_TRADING_DAYS,
            "min_settled_kept": MIN_SETTLED_KEPT,
            "min_settled_removed": MIN_SETTLED_REMOVED,
            "min_exit_days": MIN_EXIT_DAYS,
            "ready_for_review": ready,
        },
        "arms": {"all_baseline_signals": all_stats, "strong_zone_all": strong_stats,
                 "kept_strong": kept_strong_stats, "kept_non_strong": kept_non_strong_stats,
                 "kept_all": kept_stats, "removed_by_strong_weak40": removed_stats},
        "filter_effect": {
            "primary": "strong_zone: kept_strong - removed_by_strong_weak40",
            "kept_strong_minus_removed_mean_pp": diff_mean,
            "kept_strong_minus_removed_median_pp": diff_med,
        },
        "exit_dates": exits,
        "open_or_pending": [{"key": e["key"], "code": e["code"], "group": e.get("group"),
                             "status": e.get("status")}
                            for e in es if e.get("status") != "settled"],
        "issues": [e for e in es if str(e.get("status") or "").startswith("issue")],
    }
    return summary


def record_day(as_of, root=ROOT):
    """EOD 只读影子：读生产 scan_latest 主策略信号，跟踪 kept vs removed 前向事件收益。"""
    root = Path(root)
    day = str(as_of or "")[:10]
    days = trading_days(root)
    if not days or day not in days:
        return {"status": "no_action", "reason": "not_trading_day", "as_of": day, "version": VERSION}
    if day < START_DATE:
        return {"status": "not_started", "reason": "before_start_date",
                "as_of": day, "start_date": START_DATE, "version": VERSION}
    scan, src = _load_scan(root, day)
    if scan is None:
        return {"status": "no_action", "reason": src, "as_of": day, "version": VERSION}
    odir = out_dir(root)
    book_fp = odir / "book.json"; summary_fp = odir / "summary.json"
    records_dir = odir / "records"
    book = _read_json(book_fp, {}) or {}
    entries = dict(book.get("entries") or {})
    names = _load_names(root)
    sigs, comp, strong = _extract_signals(scan, day, names)
    new_keys = []
    for s in sigs:
        if s["key"] not in entries:
            entries[s["key"]] = s
            new_keys.append(s["key"])
    updated = {}
    for k, e0 in entries.items():
        updated[k] = _evaluate_entry(e0, root, days, day)
    entries = updated
    _atomic_write(book_fp, {"schema": SCHEMA, "version": VERSION, "start_date": START_DATE,
                            "updated_at": _now(), "entries": entries})
    records = {}
    if records_dir.is_dir():
        for fp in sorted(records_dir.glob("*.json")):
            rec = _read_json(fp, {}) or {}
            if isinstance(rec, dict) and rec.get("as_of"):
                records[str(rec["as_of"])[:10]] = rec
    ih = _input_hash(root)
    recorded_days = len({d for d in records if d >= START_DATE} | {day})
    summary = _summary(entries, root, day, days, recorded_days)
    summary["input_hash"] = ih
    summary["scan_source"] = src
    summary["scan_comp"] = comp
    _atomic_write(summary_fp, summary)
    rec_path = records_dir / f"{day}.json"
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
        "comp": comp, "strong_zone": strong, "scan_source": src,
        "new_signal_keys": new_keys,
        "signals_today": [entries[k] for k in new_keys],
        "summary_snapshot": {
            "sample": summary["sample"],
            "arms": summary["arms"],
            "filter_effect": summary["filter_effect"],
            "progress": summary["progress"],
        },
        "entries": list(entries.values()),
        "production_change_authorized": False,
        "written": True,
    }
    _atomic_write(rec_path, record)
    return {"status": "ok", "as_of": day, "version": VERSION, "written": True,
            "new_signals": len(new_keys), "signals_n": summary["sample"]["signals_n"],
            "removed_signals_n": summary["sample"]["removed_signals_n"],
            "kept_settled_n": summary["sample"]["kept_settled_n"],
            "removed_settled_n": summary["sample"]["removed_settled_n"],
            "summary_path": str(summary_fp)}


if __name__ == "__main__":
    import sys
    d = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y-%m-%d")
    print(json.dumps(record_day(d), ensure_ascii=False, indent=1))
