# -*- coding: utf-8 -*-
"""OSC HIST-REPLAY-1：历史归档重建回测纯函数与只读数据访问。

边界：
  · 只读本地历史留痕/缓存，不读写生产 positions/orders/fills/cash，不调用 GM/实盘接口；
  · 所有历史数据访问都带 simulation_time 硬过滤，retrieved_at/saved_at 与 event_time 分离；
  · 排序/预算/退出复用既有冻结函数：w50.select_arms/allocate_entries、osc_gap_pit1_close。
"""
from __future__ import annotations

import importlib.util
import json
import math
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from core import osc_gap_pit1_close as C

SCHEMA = "osc-hist-replay1.v1"
VERSION = "osc-hist-replay-1"
MAIN_START = "2026-10-19"
MAIN_END = "2026-12-17"
TOP_N = 4
STARTING_CASH = 400000.0
DAILY_BUDGET = 400000.0
SINGLE_BUDGET = 100000.0
CASH_HEADROOM = 0.95
TEMP = 40.0
MIN_GAP = 0.0
IMPACT_SCENARIOS = (0.0, 0.001, 0.002)  # 0 / 10bp / 20bp 每侧
PRICE_SOURCE_REL_TOL = 0.001   # 跨源 10:00 close 一致性预定义容差：0.10%
PRICE_SOURCE_ABS_TOL = 0.01     # 或 1 分钱
CORPORATE_ACTION_RATIO_TOL = 0.005  # 复权因子日间跳变阈值 0.5%
SENSITIVITY_TEMPS = (40.0, 50.0, 70.0)
SENSITIVITY_MIN_GAPS = (0.0, 0.001, 0.002)
BLOCKS = (
    ("S1", "2026-10-19", "2026-11-13"),
    ("S2", "2026-11-16", "2026-11-27"),
    ("S3", "2026-11-30", "2026-12-17"),
)
EXPECTED_MINUTE_CLOCKS = tuple(C.DAY_CLOCKS)
ENTRY_BAR_CLOCKS = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")

_BASE = Path(__file__).resolve().parents[1]
_W50_PATH = _BASE / "scripts" / "experiment" / "gap_range_ordering_w50.py"
_W50 = None


def _w50():
    global _W50
    if _W50 is None:
        spec = importlib.util.spec_from_file_location("gap_range_ordering_w50_hist", _W50_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _W50 = mod
    return _W50


def parse_dt(value):
    if isinstance(value, datetime):
        return value
    if value is None:
        return None
    text = str(value).strip().replace("T", " ")
    if text.endswith("Z"):
        text = text[:-1]
    if "+" in text[10:]:
        text = text[:10] + text[10:].split("+")[0]
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:26], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _num(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _minute_code_suffix(code: str) -> str:
    return "SH" if str(code).startswith(("5", "6", "9")) else "SZ"


class HistoricalDataAccess:
    """只读历史数据访问；所有读取都硬过滤 event_time <= simulation_time。"""

    def __init__(self, root, simulation_time):
        self.root = Path(root).resolve()
        self.simulation_time = parse_dt(simulation_time)
        if self.simulation_time is None:
            raise ValueError("invalid_simulation_time")
        self.retrospective_history = True
        self.records = {}
        self._minute_raw = {}
        self._daily_raw = {}

    def _ok_time(self, value) -> bool:
        dt = parse_dt(value)
        return dt is not None and dt <= self.simulation_time

    def load_prescreen(self, date: str):
        return _load_json(self.root / "t_io" / "state" / "weak_strong_book" / f"prescreen_{date}.json")

    def load_decision(self, date: str):
        return _load_json(self.root / "t_io" / "state" / "weak_strong_book" / f"decision_{date}.json")

    def load_day_state(self, date: str):
        return _load_json(self.root / "t_io" / "state" / "weak_strong_book" / f"day_state_{date}.json")

    def load_minute(self, code: str, date: str | None = None):
        code = str(code)
        if code not in self._minute_raw:
            path = (self.root / "t_io" / "cache" / "tushare_mins" /
                    f"{code}.{_minute_code_suffix(code)}_5min.json")
            self._minute_raw[code] = (path, _load_json(path) if path.exists() else {})
        path, payload = self._minute_raw[code]
        rows = payload.get("rows") if isinstance(payload, dict) else []
        rows = rows if isinstance(rows, list) else []
        filtered = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            stamp = str(row.get("time") or "")
            if date is not None and not stamp.startswith(str(date)):
                continue
            if not self._ok_time(stamp):
                continue
            filtered.append(dict(row))
        return {
            "exists": bool(payload),
            "path": str(path),
            "retrieved_at": payload.get("saved_at") if isinstance(payload, dict) else None,
            "file_date": payload.get("date") if isinstance(payload, dict) else None,
            "retrospective_history": True,
            "simulation_time": self.simulation_time.strftime("%Y-%m-%d %H:%M:%S"),
            "rows": filtered,
        }

    def load_daily(self, code: str):
        code = str(code)
        if code not in self._daily_raw:
            path = self.root / "t_io" / "cache" / "daily_kline" / f"{code}.json"
            self._daily_raw[code] = (path, _load_json(path) if path.exists() else {})
        path, payload = self._daily_raw[code]
        rows = payload.get("rows") if isinstance(payload, dict) else []
        rows = rows if isinstance(rows, list) else []
        cutoff = self.simulation_time.strftime("%Y-%m-%d")
        filtered = [dict(r) for r in rows
                    if isinstance(r, dict) and str(r.get("date") or "")[:10] <= cutoff]
        return {
            "exists": bool(payload),
            "path": str(path),
            "retrieved_at": payload.get("saved_at") if isinstance(payload, dict) else None,
            "retrospective_history": True,
            "simulation_time": self.simulation_time.strftime("%Y-%m-%d %H:%M:%S"),
            "forming": list(payload.get("forming") or []) if isinstance(payload, dict) else [],
            "rows": filtered,
        }

    def trading_days(self):
        payload = self.load_daily("index_sh000001")
        return sorted({str(r.get("date"))[:10] for r in payload.get("rows") or []
                       if str(r.get("date") or "")[:10] <= self.simulation_time.strftime("%Y-%m-%d")})


def load_board_filter_events(log_path):
    """解析历史 auto_backtrace 里 board_regime_filter 留痕（只读、按日期分组）。"""
    by_date = defaultdict(list)
    path = Path(log_path)
    if not path.exists():
        return by_date
    with path.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            if '"osc_board_regime_filter"' not in line:
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if isinstance(ev, dict) and ev.get("event") == "osc_board_regime_filter":
                date = str(ev.get("time") or "")[:10]
                if date:
                    by_date[date].append(ev)
    return by_date


def _reconcile_board_filter(date, prescreen_codes, decision_codes, events):
    extras = set(prescreen_codes) - set(decision_codes)
    if not extras:
        return {"ok": True, "mode": "sets_equal", "event": None,
                "reasons": [], "excluded": []}
    if not events:
        return {"ok": False, "mode": "event_missing", "event": None,
                "reasons": ["prescreen_decision_set_unreconciled:no_board_filter_event"],
                "excluded": []}
    candidates = []
    for ev in events:
        allowed = {str(c) for c in (ev.get("allowed") or [])}
        blocked_rows = ev.get("blocked") or []
        unavailable_rows = ev.get("unavailable") or []
        blocked = {str(x.get("code")) for x in blocked_rows if isinstance(x, dict)}
        unavailable = {str(x.get("code")) for x in unavailable_rows if isinstance(x, dict)}
        excluded = blocked | unavailable
        if allowed == set(decision_codes) and allowed | excluded == set(prescreen_codes) \
                and not (allowed & excluded) and not (blocked & unavailable) \
                and len(blocked_rows) == len(blocked) and len(unavailable_rows) == len(unavailable):
            candidates.append(ev)
            break
    if not candidates:
        return {"ok": False, "mode": "event_mismatch", "event": None,
                "reasons": ["prescreen_decision_set_unreconciled:board_filter_event_mismatch"],
                "excluded": sorted(extras)}
    ev = candidates[0]
    excluded_rows = []
    for kind in ("blocked", "unavailable"):
        for row in ev.get(kind) or []:
            if isinstance(row, dict):
                excluded_rows.append({"code": str(row.get("code")),
                                      "kind": kind,
                                      "reason": row.get("reason") or "",
                                      "index_symbol": row.get("index_symbol") or ""})
    return {"ok": True, "mode": "board_filter_event_reconciled", "event": {
        "stage": ev.get("stage"), "time": ev.get("time"),
        "allowed_n": len(ev.get("allowed") or []),
        "blocked_n": len(ev.get("blocked") or []),
        "unavailable_n": len(ev.get("unavailable") or []),
    }, "reasons": [], "excluded": excluded_rows}


def _bar_consistency(stock, pre):
    problems = []
    for field in ("prev_close", "ma20"):
        if field in stock and stock.get(field) is not None:
            a, b = _num(stock.get(field)), _num(pre.get(field))
            if a is None or b is None or not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9):
                problems.append(f"decision_prescreen_{field}_mismatch")
    if stock.get("board") and pre.get("board") and str(stock["board"]) != str(pre["board"]):
        problems.append("decision_prescreen_board_mismatch")
    close, pc, gap = _num(stock.get("close")), _num(pre.get("prev_close")), _num(stock.get("gap"))
    if close is not None and pc and pc > 0 and gap is not None:
        if not math.isclose(close / pc - 1.0, gap, rel_tol=1e-7, abs_tol=1e-7):
            problems.append("decision_close_gap_mismatch")
    return problems


def audit_archive_day(date: str, decision: dict, prescreen: dict, day_state: dict,
                       board_events=None) -> dict:
    """主通道日级数据闸门：重建完整 reason=ok 池并核对漏斗/集合/元数据。"""
    problems = []
    if not decision:
        return {"date": date, "status": "archive_decision_missing",
                "reasons": ["archive_decision_missing"], "qualified_pool": [],
                "excluded": [], "funnel_reconciled": False}
    if not prescreen:
        return {"date": date, "status": "insufficient_data",
                "reasons": ["prescreen_missing"], "qualified_pool": [],
                "excluded": [], "funnel_reconciled": False}
    # 时间与来源
    d_dt = parse_dt(decision.get("generated_at"))
    p_dt = parse_dt(prescreen.get("generated_at"))
    if str(decision.get("date") or "") != str(date):
        problems.append("decision_date_mismatch")
    if str(prescreen.get("date") or "") != str(date):
        problems.append("prescreen_date_mismatch")
    if d_dt is None or d_dt.strftime("%Y-%m-%d") != str(date) or \
            not (datetime.strptime(str(date) + " 10:00:00", "%Y-%m-%d %H:%M:%S") <= d_dt
                 <= datetime.strptime(str(date) + " 10:30:00", "%Y-%m-%d %H:%M:%S")):
        problems.append("decision_generated_at_not_10am")
    if p_dt is None or p_dt.strftime("%Y-%m-%d") != str(date) or \
            p_dt >= datetime.strptime(str(date) + " 10:00:00", "%Y-%m-%d %H:%M:%S"):
        problems.append("prescreen_not_premarket")
    if str(prescreen.get("universe") or "") != "full_market":
        problems.append("prescreen_universe_not_full_market")
    if prescreen.get("ok") is False:
        problems.append("prescreen_not_ok")
    pre_cands = prescreen.get("candidates") if isinstance(prescreen.get("candidates"), dict) else {}
    if prescreen.get("candidates_n") != len(pre_cands):
        problems.append("prescreen_candidates_n_mismatch")
    pre_meta = decision.get("premarket") or {}
    if pre_meta.get("universe") not in (None, "full_market"):
        problems.append("decision_premarket_not_full_market")
    if str(decision.get("strategy") or "oversold_gap_confirm") != "oversold_gap_confirm":
        problems.append("decision_strategy_mismatch")

    stocks = decision.get("stocks") if isinstance(decision.get("stocks"), list) else []
    codes = [str(x.get("code") or "") for x in stocks if isinstance(x, dict)]
    if len(codes) != len(set(codes)) or any(not c for c in codes):
        problems.append("decision_stock_codes_not_unique")
    dec_codes = set(codes)
    pre_codes = set(pre_cands)
    if dec_codes - pre_codes:
        problems.append("decision_codes_not_in_prescreen")
    board_rec = _reconcile_board_filter(date, pre_codes, dec_codes, board_events or [])
    if not board_rec["ok"]:
        problems.extend(board_rec["reasons"])

    # 漏斗/逐只原因/门槛计数勾稽
    ok_rows = [x for x in stocks if x.get("reason") == "ok"]
    gc_rows = [x for x in stocks if x.get("reason") == "gap_capped"]
    bm_rows = [x for x in stocks if x.get("reason") == "bar_missing"]
    fun = decision.get("funnel") or {}
    if fun.get("n_tradable") != len(ok_rows):
        problems.append(f"funnel.n_tradable_mismatch:{fun.get('n_tradable')}!={len(ok_rows)}")
    if fun.get("n_failures") != len(stocks) - len(ok_rows) - len(gc_rows):
        problems.append("funnel.n_failures_mismatch")
    if fun.get("pool_n") != len(stocks) - len(bm_rows):
        problems.append("funnel.pool_n_mismatch")
    gate_counts = Counter()
    for x in stocks:
        reason = x.get("reason")
        if reason in ("ok", "gap_capped"):
            for k in ("weak", "g1", "g2", "g3", "all"):
                gate_counts[k] += 1
        elif reason == "bar_missing":
            continue
        else:
            gt = x.get("gates") or {}
            for k in ("weak", "g1", "g2", "g3"):
                gate_counts[k] += int(bool(gt.get(k)))
            if gt.get("weak") and gt.get("g1") and gt.get("g2") and gt.get("g3"):
                gate_counts["all"] += 1
    for k in ("weak", "g1", "g2", "g3", "all"):
        if fun.get(k) != gate_counts[k]:
            problems.append(f"funnel.{k}_mismatch:{fun.get(k)}!={gate_counts[k]}")
    expected_rc = Counter(x.get("reason") for x in stocks
                          if x.get("reason") not in ("ok", "gap_capped", "bar_missing"))
    if dict(expected_rc) != (decision.get("reason_counts") or {}):
        problems.append("reason_counts_mismatch")
    gc_codes = sorted(str(r.get("code")) for r in gc_rows)
    dec_gc_codes = sorted(str(r.get("code")) for r in (decision.get("gap_capped") or [])
                          if isinstance(r, dict))
    if gc_codes != dec_gc_codes:
        problems.append("gap_capped_list_mismatch")

    qualified = []
    exclusions = []
    for x in stocks:
        code = str(x.get("code") or "")
        pre = pre_cands.get(code) or {}
        if not pre:
            continue
        pc, ma = _num(pre.get("prev_close")), _num(pre.get("ma20"))
        board = str(x.get("board") or pre.get("board") or "")
        name = str(x.get("name") or pre.get("name") or "")
        if not code or not board or pc is None or pc <= 0 or ma is None or ma <= 0:
            if x.get("reason") == "ok":
                problems.append("ok_candidate_metadata_invalid:" + code)
            continue
        for why in _bar_consistency(x, pre):
            if why.startswith("decision_prescreen") or why == "decision_close_gap_mismatch":
                problems.append(why + ":" + code)
                break
        if x.get("reason") != "ok":
            continue
        gap = _num(x.get("gap"))
        if gap is None or not math.isfinite(gap):
            problems.append("ok_candidate_gap_invalid:" + code)
            continue
        price = _num(x.get("price"))
        source = "decision_price"
        if price is None or price <= 0:
            price = pc * (1.0 + gap)
            source = "decision_gap_x_prescreen_prev_close"
        if price is None or not math.isfinite(price) or price <= 0:
            problems.append("ok_candidate_price_invalid:" + code)
            continue
        implied = pc * (1.0 + gap)
        if not math.isclose(price, implied, rel_tol=1e-5, abs_tol=1e-4):
            problems.append("ok_candidate_price_gap_mismatch:" + code)
            continue
        qualified.append({
            "code": code, "name": name, "board": board, "reason": "ok",
            "gap": gap, "entry_price": float(price), "prev_close": pc, "ma20": ma,
            "dev20": pc / ma - 1.0, "entry_price_source": source,
            "entry_date": str(date),
        })
    # 排除日志（数据质量而非收益选择）
    for x in stocks:
        if x.get("reason") == "ok":
            continue
        exclusions.append({"date": str(date), "code": str(x.get("code") or ""),
                           "reason": str(x.get("reason") or ""),
                           "stage": "decision_not_qualified"})
    excluded_codes = {r.get("code") for r in board_rec.get("excluded") or []}
    for code in sorted(pre_codes - dec_codes):
        if code in excluded_codes:
            row = next((r for r in board_rec["excluded"] if r.get("code") == code), {})
            exclusions.append({"date": str(date), "code": code,
                               "reason": row.get("reason") or "board_filtered",
                               "stage": "board_filter"})
        else:
            exclusions.append({"date": str(date), "code": code,
                               "reason": "prescreen_not_evaluated",
                               "stage": "prescreen_reconcile"})
    status = "insufficient_data" if problems else "eligible_pending_outcomes"
    return {
        "date": str(date), "status": status, "reasons": sorted(set(problems)),
        "qualified_pool": sorted(qualified, key=lambda r: r["code"]),
        "excluded": exclusions,
        "funnel_reconciled": not any(p.startswith("funnel.") or p == "reason_counts_mismatch"
                                     for p in problems),
        "board_reconciliation": board_rec,
        "decision_generated_at": decision.get("generated_at"),
        "prescreen_generated_at": prescreen.get("generated_at"),
        "n_decision_stocks": len(stocks),
        "n_ok": len(ok_rows),
        "n_gap_capped": len(gc_rows),
        "n_bar_missing": len(bm_rows),
    }


def audit_minute_historical(rows, date: str, clocks, simulation_time) -> dict:
    """历史分钟棒时点审计：event_time<=simulation_time；历史缺失为 not_run/insufficient。"""
    sim = parse_dt(simulation_time)
    expected = [f"{date} {clock}:00" for clock in clocks]
    out = {"status": "complete", "date": str(date), "required_times": expected,
           "bars": [], "bar": None, "reasons": []}
    if not expected:
        out.update(status="not_run/insufficient_data", reasons=["empty_required_bar_set"])
        return out
    last_required = parse_dt(expected[-1])
    if sim is None:
        out.update(status="not_run/insufficient_data", reasons=["invalid_simulation_time"])
        return out
    if sim < last_required:
        out.update(status="open_censored",
                   reasons=["required_time_after_simulation_time:" + expected[-1]])
        return out
    by_time = {}
    duplicates = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        stamp = str(row.get("time") or "")
        if stamp not in expected:
            continue
        if parse_dt(stamp) is None or parse_dt(stamp) > sim:
            continue
        if stamp in by_time:
            duplicates.append(stamp)
        else:
            by_time[stamp] = row
    if duplicates:
        out.update(status="not_run/insufficient_data",
                   reasons=["duplicate_required_bars:" + "|".join(sorted(duplicates))])
        return out
    problems = []
    bars = []
    for stamp in expected:
        row = by_time.get(stamp)
        problem = C.bar_problem(row)
        if problem:
            problems.append(stamp + ":" + problem)
        else:
            bars.append(row)
    if problems:
        out.update(status="not_run/insufficient_data", reasons=problems)
        return out
    out["bars"] = bars
    out["bar"] = {
        "time": expected[-1],
        "open": float(bars[0]["open"]),
        "high": max(float(r["high"]) for r in bars),
        "low": min(float(r["low"]) for r in bars),
        "close": float(bars[-1]["close"]),
        "volume": sum(float(r["volume"]) for r in bars),
    }
    return out


def aggregate_entry_bar(minute_access: HistoricalDataAccess, code: str, date: str,
                        expected_price: float | None = None) -> dict:
    rows = minute_access.load_minute(code, date).get("rows") or []
    audit = audit_minute_historical(rows, date, ENTRY_BAR_CLOCKS, minute_access.simulation_time)
    if audit["status"] != "complete":
        return {"status": audit["status"], "reasons": audit["reasons"] or [],
                "bar": None, "code": str(code), "date": str(date)}
    bar = dict(audit["bar"])
    bar["time"] = f"{date} 10:00:00"
    bar["amount"] = None
    # 与决策 gap/prev_close 推导的 10:00 close 做价格口径核对
    warnings = []
    minute_diff = None
    if expected_price is not None:
        minute_diff = float(bar["close"]) - float(expected_price)
        if not math.isclose(float(bar["close"]), float(expected_price),
                            rel_tol=1e-3, abs_tol=0.01):
            warnings.append(f"entry_minute_close_source_diff:{expected_price}!={bar['close']}")
    return {"status": "complete", "reasons": [], "warnings": warnings, "bar": bar,
            "minute_close": float(bar["close"]), "entry_minute_diff": minute_diff,
            "code": str(code), "date": str(date),
            "one_price_bar": len({float(bar[k]) for k in ("open", "high", "low", "close")}) == 1}


def historical_eod_close(access: HistoricalDataAccess, code: str, date: str,
                         prev_close: float | None = None,
                         prev_trading_day: str | None = None) -> dict:
    """历史 EOD：用与 5 分钟/决策同口径的原始 15:00 5min close。

    daily_kline 可能是事后前复权序列（相对原始 5min 存在复权因子），不能直接拿
    来和原始入场/退出价拼接；因此历史 EOD 读 15:00 5min bar，并保留 retrieved_at。
    """
    sim = access.simulation_time
    required = parse_dt(f"{date} 15:00:00")
    if sim < required:
        return {"status": "open_censored", "close": None,
                "reasons": ["eod_required_after_simulation_time"], "retrospective_history": True}
    rows = access.load_minute(code, date).get("rows") or []
    m1500 = [r for r in rows if str(r.get("time") or "") == f"{date} 15:00:00"]
    if len(m1500) != 1:
        return {"status": "not_run/insufficient_data", "close": None,
                "reasons": ["historical_eod_1500_bar_missing_or_duplicate"],
                "retrospective_history": True}
    row = m1500[0]
    try:
        o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
        vol = float(row.get("volume") or 0.0)
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"status": "not_run/insufficient_data", "close": None,
                "reasons": ["historical_eod_bar_invalid"], "retrospective_history": True}
    if min(o, h, l, c) <= 0 or h < l or not (l <= o <= h and l <= c <= h):
        return {"status": "not_run/insufficient_data", "close": None,
                "reasons": ["historical_eod_ohlc_invalid"], "retrospective_history": True}
    if vol <= 0:
        return {"status": "not_run/insufficient_data", "close": None,
                "reasons": ["historical_eod_volume_not_positive"], "retrospective_history": True}
    return {"status": "complete", "close": float(c),
            "retrieved_at": access.load_minute(code, date).get("retrieved_at"),
            "retrospective_history": True,
            "eod_source": "historical_5min_1500_close", "reasons": []}


def _historical_trade_days(entry_date: str, trading_days, simulation_time):
    sim = parse_dt(simulation_time)
    cutoff = sim.strftime("%Y-%m-%d")
    cal = sorted({str(d)[:10] for d in (trading_days or [])})
    dates = [d for d in cal if str(entry_date) <= d <= cutoff]
    return cal, dates


def audit_entry_price_source(row: dict, access: HistoricalDataAccess) -> dict:
    """P0-2：落盘 archived decision 入场价与 Tushare 10:00 close 的跨源差异。"""
    date = str(row.get("entry_date") or row.get("date") or "")
    code = str(row.get("code") or "")
    decision_price = _num(row.get("decision_entry_price", row.get("entry_price")))
    payload = access.load_minute(code, date)
    rows = payload.get("rows") or []
    m1000 = [r for r in rows if str(r.get("time") or "") == f"{date} 10:00:00"]
    bar = m1000[0] if len(m1000) == 1 else None
    tclose = _num(bar.get("close")) if bar else None
    bar_time = str(bar.get("time")) if bar else None
    abs_diff = rel_diff = None
    if decision_price is not None and tclose is not None:
        abs_diff = abs(decision_price - tclose)
        rel_diff = abs_diff / abs(decision_price) if decision_price else None
    tol = max(PRICE_SOURCE_ABS_TOL, PRICE_SOURCE_REL_TOL * abs(decision_price or 0.0))
    within = (tclose is not None and abs_diff is not None and abs_diff <= tol)
    status = "unavailable" if tclose is None else ("within_tolerance" if within else "source_conflict")
    return {
        "date": date, "code": code,
        "decision_entry_price": decision_price,
        "decision_price_source": row.get("entry_price_source"),
        "tushare_1000_close": tclose,
        "tushare_bar_time": bar_time,
        "tushare_minute_file_exists": bool(payload.get("exists")),
        "tushare_saved_at": payload.get("retrieved_at"),
        "abs_diff": abs_diff, "rel_diff": rel_diff,
        "rel_diff_pct": (rel_diff * 100.0) if rel_diff is not None else None,
        "within_tolerance": within,
        "source_conflict": bool(tclose is not None and not within),
        "status": status,
        "tolerance_rel": PRICE_SOURCE_REL_TOL, "tolerance_abs": PRICE_SOURCE_ABS_TOL,
    }


def replay_trade_historical(entry: dict, access: HistoricalDataAccess,
                            trading_days, temp=TEMP, impact_rate: float = 0.0) -> dict:
    """历史单票退出重放；只读 event_time<=simulation_time 的分钟/日线。"""
    code = str(entry.get("code"))
    entry_date = str(entry.get("entry_date"))
    qty = int(entry.get("qty") or 0)
    entry_price = _num(entry.get("entry_price"))
    buy_notional = _num(entry.get("buy_notional"))
    entry_fee = _num(entry.get("entry_fee")) or 0.0
    out = dict(entry)
    out.update({
        "round_trip_status": "open_censored", "exit_date": None, "exit_reason": None,
        "exit_price": None, "sell_notional": None, "sell_fee": None,
        "cash_proceeds": None, "net_pnl": None, "net_return_pct": None,
        "observations": [], "reasons": [], "retrospective_history": True,
        "impact_rate": impact_rate,
        "corporate_action_status": "not_checked", "corporate_action_checked_days": 0,
        "corporate_action_total_days": 0, "corporate_action_missing_dates": [],
        "corporate_action_jumps": [],
    })
    ca_ratios = []
    ca_missing = []
    ca_jumps = []

    def _ca_fields():
        if ca_jumps:
            status = "inconsistent"
        elif not ca_ratios:
            status = "unavailable"
        elif ca_missing:
            status = "partial_unavailable"
        else:
            status = "verified"
        out["corporate_action_status"] = status
        out["corporate_action_checked_days"] = len(ca_ratios)
        out["corporate_action_total_days"] = len(ca_ratios) + len(ca_missing)
        out["corporate_action_missing_dates"] = list(ca_missing)
        out["corporate_action_jumps"] = list(ca_jumps)
        return status

    def _check_corporate_day(day):
        """检查 daily_kline 事后复权价 / 原始 15:00 close 的复权因子链。"""
        rows = access.load_minute(code, day).get("rows") or []
        m1500 = [r for r in rows if str(r.get("time") or "") == f"{day} 15:00:00"]
        raw_close = _num(m1500[0].get("close")) if len(m1500) == 1 else None
        daily = access.load_daily(code)
        drows = [r for r in (daily.get("rows") or []) if str(r.get("date") or "")[:10] == str(day)]
        dclose = _num(drows[0].get("close")) if len(drows) == 1 else None
        if raw_close is None or raw_close <= 0 or dclose is None or dclose <= 0:
            ca_missing.append(str(day))
            return True
        ratio = dclose / raw_close
        if ca_ratios:
            prev_day, prev_ratio = ca_ratios[-1]
            if prev_ratio > 0 and abs(ratio / prev_ratio - 1.0) > CORPORATE_ACTION_RATIO_TOL:
                ca_jumps.append({"from": prev_day, "to": str(day),
                                 "prev_ratio": prev_ratio, "ratio": ratio})
                _ca_fields()
                return False
        ca_ratios.append((str(day), ratio))
        _ca_fields()
        return True
    if qty <= 0 or entry_price is None or entry_price <= 0 or buy_notional is None or buy_notional <= 0:
        out.update(round_trip_status="not_applicable/no_fill",
                   reasons=["entry_not_filled_or_invalid"])
        return out
    sim = access.simulation_time
    cal, dates = _historical_trade_days(entry_date, trading_days, sim)
    if entry_date not in cal:
        out.update(round_trip_status="not_run/insufficient_data",
                   reasons=["entry_date_missing_from_trading_calendar"])
        return out
    prev_day = None
    if entry_date in cal:
        idx = cal.index(entry_date)
        prev_day = cal[idx - 1] if idx > 0 else None
    def _exit_at(day, reason, price, extra_visible):
        notional, fee, proceeds = C._exit_values(qty, price)
        impact_extra_sell = notional * float(impact_rate or 0.0)
        cash_proceeds = proceeds - impact_extra_sell
        entry_extra = buy_notional * float(impact_rate or 0.0)
        total_cost = buy_notional + entry_fee + entry_extra
        net_pnl = cash_proceeds - total_cost
        out.update({
            "round_trip_status": "closed_data_complete", "exit_date": day,
            "exit_reason": reason, "exit_price": float(price),
            "sell_notional": notional, "sell_fee": fee,
            "cash_proceeds": cash_proceeds, "entry_extra_fee": entry_extra,
            "sell_extra_fee": impact_extra_sell, "net_pnl": net_pnl,
            "net_return_pct": (net_pnl / total_cost * 100.0) if total_cost else None,
        })
        out["observations"].append({
            "date": day, "status": "complete", "action": "exit",
            "exit_reason": reason, "exit_price": float(price),
            "cash_proceeds": cash_proceeds, "eod_close": None,
            "required_data": extra_visible.get("required_data", []), **extra_visible,
        })
        _ca_fields()
        return out

    for day in dates:
        days_held = sum(1 for d in cal if entry_date < d <= day)
        if not _check_corporate_day(day):
            jump = ca_jumps[-1] if ca_jumps else {}
            out.update(round_trip_status="not_run/insufficient_data",
                       reasons=["corporate_action_or_adjustment_factor_jump:"
                                f"{jump.get('from')}->{jump.get('to')}"])
            out["observations"].append({
                "date": day, "status": "not_run/insufficient_data", "action": "unknown",
                "eod_close": None, "reasons": list(out["reasons"])})
            return out
        if day == entry_date:
            eod = historical_eod_close(access, code, day, entry.get("prev_close"), prev_day)
            if eod["status"] != "complete":
                out.update(round_trip_status=eod["status"], reasons=eod["reasons"])
                out["observations"].append({"date": day, "status": eod["status"],
                                            "action": "unknown", "eod_close": None,
                                            "reasons": eod["reasons"]})
                return out
            out["observations"].append({
                "date": day, "status": "complete", "action": "hold",
                "days_held": 0, "eod_close": eod["close"],
                "cash_proceeds": 0.0, "exit_reason": None, "required_data": ["eod"]})
            continue
        if days_held == 1:
            rows = access.load_minute(code, day).get("rows") or []
            e1 = audit_minute_historical(rows, day, C.E1_CLOCKS, sim)
            if e1["status"] != "complete":
                out.update(round_trip_status=e1["status"], reasons=e1["reasons"])
                out["observations"].append({"date": day, "status": e1["status"],
                                            "action": "unknown", "eod_close": None,
                                            "reasons": e1["reasons"]})
                return out
            pop = C.d1_pop_decision(entry_price, e1["bar"], temp)
            if pop["reason"] == "pop_sell":
                return _exit_at(day, "pop_sell", pop["exit_price"], {
                    "required_data": ["d1_e1_5min"], "trigger_high": pop.get("trigger_high"),
                    "pop_target": pop.get("pop_target"),
                })
        rows = access.load_minute(code, day).get("rows") or []
        full = audit_minute_historical(rows, day, C.DAY_CLOCKS, sim)
        if full["status"] != "complete":
            out.update(round_trip_status=full["status"], reasons=full["reasons"])
            out["observations"].append({"date": day, "status": full["status"],
                                        "action": "unknown", "eod_close": None,
                                        "reasons": full["reasons"]})
            return out
        price_1450 = full["bar"]["close"]
        decision = C.close_exit_decision(
            entry_date, day, entry_price, price_1450, days_held, entry.get("dev20"), temp)
        if decision["reason"] not in ("hold", "t1_same_day", "no_price"):
            return _exit_at(day, decision["reason"], decision["exit_price"], {
                "required_data": ["full_day_5min_0950"],
                "price_1450": price_1450, "days_held": days_held,
            })
        eod = historical_eod_close(access, code, day, entry.get("prev_close"), prev_day)
        if eod["status"] != "complete":
            out.update(round_trip_status=eod["status"], reasons=eod["reasons"])
            out["observations"].append({"date": day, "status": eod["status"],
                                        "action": "unknown", "eod_close": None,
                                        "reasons": eod["reasons"]})
            return out
        out["observations"].append({
            "date": day, "status": "complete", "action": "hold",
            "days_held": days_held, "eod_close": eod["close"],
            "cash_proceeds": 0.0, "exit_reason": None,
            "required_data": ["full_day_5min_0950", "eod"],
            "price_1450": price_1450,
        })
    _ca_fields()
    sim_date = sim.strftime("%Y-%m-%d")
    if cal and sim_date > cal[-1]:
        out.update(round_trip_status="not_run/insufficient_data",
                   reasons=["trading_calendar_ends_before_simulation_time"])
    else:
        out.update(round_trip_status="open_censored",
                   reasons=["no_exit_observed_by_simulation_time"])
    return out


def build_cohort_equity(entry_date: str, arm: str, starting_cash: float,
                        entries: list[dict], trades: list[dict],
                        trading_days, simulation_time) -> list[dict]:
    """cohort 逐日权益：现金变化 + 已退出回款 + 仍持仓×历史 EOD close。"""
    sim = parse_dt(simulation_time)
    cal, dates = _historical_trade_days(entry_date, trading_days, sim)
    filled = [r for r in entries if int(r.get("qty") or 0) > 0
              and r.get("entry_status") == "filled"]
    if not filled:
        # 无成交/全不可执行：现金不变；到入场日为止
        return [{"entry_date": str(entry_date), "arm": arm, "date": str(entry_date),
                 "h": 0, "status": "complete", "cash": float(starting_cash),
                 "market_value": 0.0, "total_equity": float(starting_cash),
                 "open_positions": 0, "reasons": []}]
    by_code = {str(r.get("code")): r for r in filled}
    trade_by_code = {str(t.get("code")): t for t in trades}
    exit_dates = [str(t.get("exit_date")) for t in trades
                  if t.get("round_trip_status") == "closed_data_complete" and t.get("exit_date")]
    all_closed = all(t.get("round_trip_status") == "closed_data_complete" for t in trades) \
        if trades else True
    if all_closed and exit_dates:
        end_date = max(exit_dates)
        path_dates = [d for d in dates if str(entry_date) <= d <= end_date]
    else:
        # 开放/缺数：到最后一个 observation 日期（或 sim 日）
        obs_dates = [str(o.get("date")) for t in trades for o in (t.get("observations") or [])]
        end_date = max(obs_dates) if obs_dates else str(entry_date)
        if end_date < str(entry_date):
            end_date = str(entry_date)
        path_dates = [d for d in dates if str(entry_date) <= d <= end_date]
    cash = Decimal(str(starting_cash))
    for code, row in by_code.items():
        cash -= Decimal(str(row.get("buy_notional") or 0)) + Decimal(str(row.get("entry_fee") or 0))
    rows = []
    for h, day in enumerate(path_dates):
        status = "complete"
        reasons = []
        market_value = Decimal(0)
        open_pos = 0
        held_today = 0
        for code, entry in by_code.items():
            trade = trade_by_code.get(code) or {}
            ex_date = trade.get("exit_date")
            if trade.get("round_trip_status") == "closed_data_complete" and ex_date \
                    and str(ex_date) <= day:
                if str(ex_date) == day:
                    proceeds = _num(trade.get("cash_proceeds"))
                    if proceeds is None:
                        status = "not_run/insufficient_data"
                        reasons.append(code + ":missing_exit_proceeds")
                    else:
                        cash += Decimal(str(proceeds))
                continue
            held_today += 1
            if trade.get("round_trip_status") == "not_run/insufficient_data":
                status = "not_run/insufficient_data"
                reasons.extend(code + ":" + str(r) for r in (trade.get("reasons") or []))
                continue
            if trade.get("round_trip_status") == "open_censored":
                # 未来时点/未退出：已知历史日仍可估值，末日后置 null
                if day > str(sim.strftime("%Y-%m-%d")):
                    status = "open_censored"
                    continue
            obs = next((o for o in (trade.get("observations") or []) if str(o.get("date")) == day), None)
            if obs is None:
                status = "not_run/insufficient_data"
                reasons.append(code + ":missing_observation")
                continue
            if obs.get("status") != "complete":
                status = "open_censored" if obs.get("status") == "open_censored" else "not_run/insufficient_data"
                reasons.extend(code + ":" + str(r) for r in (obs.get("reasons") or []))
                continue
            close = _num(obs.get("eod_close"))
            if close is None or close <= 0:
                status = "not_run/insufficient_data"
                reasons.append(code + ":missing_or_invalid_eod_close")
                continue
            open_pos += 1
            market_value += Decimal(int(entry.get("qty") or 0)) * Decimal(str(close))
        if status == "not_run/insufficient_data":
            cash_out = market_out = total = None
        elif status == "open_censored":
            cash_out, market_out, total = float(cash), None, None
        else:
            cash_out, market_out = float(cash), float(market_value)
            total = float(cash + market_value)
        rows.append({
            "entry_date": str(entry_date), "arm": arm, "date": day, "h": h,
            "status": status, "cash": cash_out, "market_value": market_out,
            "total_equity": total, "open_positions": open_pos,
            "reasons": reasons,
        })
    return rows


def cohort_final_return(equity_rows: list[dict], starting_cash: float):
    if not equity_rows:
        return None
    row = equity_rows[-1]
    if row.get("status") != "complete" or row.get("total_equity") is None:
        return None
    return float(row["total_equity"]) / float(starting_cash) - 1.0


def _mean(values):
    vals = [float(v) for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def _median(values):
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return None
    n = len(vals)
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0


def _paired_t(values):
    vals = [float(v) for v in values if v is not None]
    if len(vals) < 2:
        return None
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)
    if var <= 0:
        return None if mean == 0 else (999.0 if mean > 0 else -999.0)
    return mean / math.sqrt(var / len(vals))


def _max_drawdown(equity_values, starting_cash=None):
    vals = [float(v) for v in equity_values if v is not None]
    if starting_cash is not None:
        vals = [float(starting_cash)] + vals
    if not vals:
        return None
    peak = vals[0]
    mdd = 0.0
    for v in vals:
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, (peak - v) / peak)
    return mdd


def _carry_forward(rows, dates):
    by_date = {str(r.get("date")): r for r in rows or []}
    out = []
    last = None
    for d in dates:
        if d in by_date:
            last = by_date[d]
            out.append(last)
        elif last is not None:
            copy = dict(last)
            copy["date"] = d
            copy["carried_forward"] = True
            out.append(copy)
        else:
            out.append(None)
    return out


def compute_metrics(day_results: list[dict], starting_cash=STARTING_CASH,
                    blocks=BLOCKS, cost_scenarios=IMPACT_SCENARIOS) -> dict:
    """输入每个合格日的两臂结果；输出配对 cohort 指标/时间块/成本/尾部。"""
    eligible_days = [d for d in day_results
                     if d.get("status") == "eligible" and d.get("arms")
                     and all(d["arms"].get(a, {}).get("closed") for a in ("gap_ascending", "gap_descending"))]
    paired = []
    all_day_deltas = []
    trades_by_arm = {"gap_ascending": [], "gap_descending": []}
    cohort_mdds = {"gap_ascending": [], "gap_descending": []}
    for day in eligible_days:
        date = str(day["date"])
        row = {"date": date}
        r_arm = {}
        eq_by_arm = {}
        for arm in ("gap_ascending", "gap_descending"):
            arm_res = day["arms"][arm]
            eq_rows = arm_res.get("equity") or []
            r = cohort_final_return(eq_rows, starting_cash)
            r_arm[arm] = r
            eq_by_arm[arm] = eq_rows
            row[arm + "_return"] = r
            row[arm + "_closed_trades"] = sum(
                1 for t in arm_res.get("trades") or []
                if t.get("round_trip_status") == "closed_data_complete")
            trades_by_arm[arm].extend([t for t in arm_res.get("trades") or []
                                       if t.get("round_trip_status") == "closed_data_complete"])
            mdd = _max_drawdown([r0.get("total_equity") for r0 in eq_rows
                                 if r0.get("total_equity") is not None], starting_cash)
            cohort_mdds[arm].append({"date": date, "mdd": mdd})
            row[arm + "_mdd"] = mdd
        if r_arm["gap_ascending"] is None or r_arm["gap_descending"] is None:
            continue
        row["delta_final"] = r_arm["gap_ascending"] - r_arm["gap_descending"]
        # 逐日权益按交易日期对齐；提前平仓一侧按最终现金 carry-forward
        dates = sorted(set([str(r0.get("date")) for r0 in eq_by_arm["gap_ascending"]] + \
                           [str(r0.get("date")) for r0 in eq_by_arm["gap_descending"]]))
        asc_cf = _carry_forward(eq_by_arm["gap_ascending"], dates)
        desc_cf = _carry_forward(eq_by_arm["gap_descending"], dates)
        day_deltas = []
        for i, d in enumerate(dates):
            ar, dr = asc_cf[i], desc_cf[i]
            if not ar or not dr or ar.get("total_equity") is None or dr.get("total_equity") is None:
                continue
            ra = float(ar["total_equity"]) / float(starting_cash) - 1.0
            rd = float(dr["total_equity"]) / float(starting_cash) - 1.0
            dd = ra - rd
            day_deltas.append({"date": d, "h": i, "asc_return": ra, "desc_return": rd,
                               "delta_day": dd})
            all_day_deltas.append({"entry_date": date, "date": d, "h": i, "delta_day": dd})
        row["day_deltas"] = day_deltas
        paired.append(row)

    deltas = [r["delta_final"] for r in paired]
    n = len(paired)
    mean_delta = _mean(deltas)
    median_delta = _median(deltas)
    t_stat = _paired_t(deltas)
    asc_returns = [r["gap_ascending_return"] for r in paired]
    desc_returns = [r["gap_descending_return"] for r in paired]
    cost_deltas = {}
    for cost in cost_scenarios:
        ds = []
        for r in paired:
            # 20bp/10bp 每侧费：买名义+卖名义；从收益中扣 extra cost / starting_cash
            eqs = {}
            day = next(d for d in eligible_days if str(d["date"]) == r["date"])
            for arm in ("gap_ascending", "gap_descending"):
                trades = [t for t in (day["arms"][arm].get("trades") or [])
                          if t.get("round_trip_status") == "closed_data_complete"]
                extra_notional = sum(float(t.get("buy_notional") or 0)
                                     + float(t.get("sell_notional") or 0) for t in trades)
                extra_fee = extra_notional * float(cost)
                e = float(day["arms"][arm].get("equity")[-1].get("total_equity")
                          if day["arms"][arm].get("equity") else starting_cash)
                eqs[arm] = (e - extra_fee) / float(starting_cash) - 1.0
            ds.append(eqs["gap_ascending"] - eqs["gap_descending"])
        cost_deltas[cost] = {"mean_delta": _mean(ds), "n": len(ds)}
    # 去掉最大正贡献日
    after_remove_max = None
    if deltas:
        if len(deltas) > 1:
            after_remove_max = _mean(sorted(deltas)[:-1])
        else:
            after_remove_max = 0.0
    # 交易率统计
    trade_stats = {}
    for arm in ("gap_ascending", "gap_descending"):
        ts = trades_by_arm[arm]
        closed = [t for t in ts if t.get("round_trip_status") == "closed_data_complete"]
        wins = [t for t in closed if (_num(t.get("net_return_pct")) or 0) > 0]
        trade_stats[arm] = {
            "closed_round_trips": len(closed),
            "win_rate": (len(wins) / len(closed)) if closed else None,
            "pop_rate": sum(1 for t in closed if t.get("exit_reason") == "pop_sell") / len(closed) if closed else None,
            "expiry_rate": sum(1 for t in closed if t.get("exit_reason") == "horizon_expired") / len(closed) if closed else None,
            "stop_rate": sum(1 for t in closed if t.get("exit_reason") == "sl5_deep") / len(closed) if closed else None,
            "avg_trade_return_pct": _mean([t.get("net_return_pct") for t in closed]),
        }
    # missed gain / avoided loss（asc 相对 desc 非重叠交易；以单票净收益百分比计）
    asc_codes = {}
    desc_codes = {}
    for t in trades_by_arm["gap_ascending"]:
        if t.get("entry_date") and t.get("code"):
            asc_codes.setdefault((t["entry_date"], str(t["code"])), t)
    for t in trades_by_arm["gap_descending"]:
        if t.get("entry_date") and t.get("code"):
            desc_codes.setdefault((t["entry_date"], str(t["code"])), t)
    desc_only = [t for k, t in desc_codes.items() if k not in asc_codes]
    asc_only = [t for k, t in asc_codes.items() if k not in desc_codes]
    def _opp(only):
        gains = [float(t.get("net_return_pct") or 0) for t in only if (float(t.get("net_return_pct") or 0) > 0)]
        losses = [-float(t.get("net_return_pct") or 0) for t in only if (float(t.get("net_return_pct") or 0) < 0)]
        return {"n": len(only), "missed_gain_pp_sum": sum(gains),
                "avoided_loss_pp_sum": sum(losses),
                "signed_net_opportunity_cost_pp": sum(gains) - sum(losses)}
    opportunity = {"asc_vs_desc_only": _opp(desc_only), "desc_vs_asc_only": _opp(asc_only)}
    worst_daily = min((d["delta_day"] for d in all_day_deltas), default=None)
    asc_mdd = max([m["mdd"] for m in cohort_mdds["gap_ascending"] if m["mdd"] is not None], default=None)
    desc_mdd = max([m["mdd"] for m in cohort_mdds["gap_descending"] if m["mdd"] is not None], default=None)
    slices = {}
    for name, start, end in blocks:
        sub = [r["delta_final"] for r in paired if start <= r["date"] <= end]
        slices[name] = {
            "start": start, "end": end, "n_days": len(sub),
            "mean_delta": _mean(sub), "median_delta": _median(sub),
            "t_stat": _paired_t(sub),
            "asc_mean_return": _mean([r["gap_ascending_return"] for r in paired if start <= r["date"] <= end]),
            "desc_mean_return": _mean([r["gap_descending_return"] for r in paired if start <= r["date"] <= end]),
            "closed_trades_asc": sum(r["gap_ascending_closed_trades"] for r in paired if start <= r["date"] <= end),
            "closed_trades_desc": sum(r["gap_descending_closed_trades"] for r in paired if start <= r["date"] <= end),
        }
    return {
        "n_paired_days": n,
        "n_eligible_audit_days": len(day_results),
        "delta_final": deltas,
        "mean_delta_final": mean_delta,
        "median_delta_final": median_delta,
        "paired_t": t_stat,
        "asc_mean_return": _mean(asc_returns),
        "desc_mean_return": _mean(desc_returns),
        "asc_win_cohort_rate": (sum(1 for v in asc_returns if v > 0) / len(asc_returns)) if asc_returns else None,
        "desc_win_cohort_rate": (sum(1 for v in desc_returns if v > 0) / len(desc_returns)) if desc_returns else None,
        "trade_stats": trade_stats,
        "cost_scenarios": {str(k): v for k, v in cost_deltas.items()},
        "mean_delta_after_remove_max": after_remove_max,
        "worst_daily_delta": worst_daily,
        "asc_max_cohort_mdd": asc_mdd,
        "desc_max_cohort_mdd": desc_mdd,
        "time_slices": slices,
        "opportunity_cost": opportunity,
        "paired": paired,
        "all_day_deltas": all_day_deltas,
        "closed_round_trips_asc": trade_stats["gap_ascending"]["closed_round_trips"],
        "closed_round_trips_desc": trade_stats["gap_descending"]["closed_round_trips"],
    }


def decide_verdict(metrics: dict, audit_problems=None, implementation_problems=None,
                   gm_unexplained: int | None = 0, sensitivity=None,
                   gm_crosscheck: dict | None = None,
                   corporate_action: dict | None = None,
                   price_source_review: dict | None = None) -> dict:
    """按预注册 G1/G2/G3/G4 给出唯一状态（不改阈值）。"""
    if implementation_problems:
        return {"verdict": "FAIL_IMPLEMENTATION", "reasons": list(implementation_problems)}
    if audit_problems and metrics.get("n_eligible_audit_days", 0) == 0:
        return {"verdict": "BLOCKED_DATA", "reasons": list(audit_problems)}
    n = int(metrics.get("n_paired_days") or 0)
    closed_asc = int(metrics.get("closed_round_trips_asc") or 0)
    closed_desc = int(metrics.get("closed_round_trips_desc") or 0)
    full = n >= 20 and closed_asc >= 40 and closed_desc >= 40
    prelim = n >= 10 and closed_asc >= 30 and closed_desc >= 30
    reasons = []
    if not full:
        if not prelim:
            return {"verdict": "INCONCLUSIVE_EXTEND_HISTORY", "reasons": ["sample_below_preliminary_gate"]}
        # 达到初步样本只能标 preliminary；继续检查经济方向仅用于报告
        if (metrics.get("mean_delta_final") or 0) <= 0:
            return {"verdict": "INCONCLUSIVE_EXTEND_HISTORY",
                    "preliminary_direction": "negative",
                    "reasons": ["preliminary_sample_only", "historical_mean_delta<=0_not_final_but_disclose"]}
    if not full:
        # 初步样本且方向为正：不能通过，最多继续扩展历史
        return {"verdict": "INCONCLUSIVE_EXTEND_HISTORY",
                "preliminary_direction": "positive" if (metrics.get("mean_delta_final") or 0) > 0 else "negative",
                "reasons": ["preliminary_sample_only"]}
    # G2 历史快速否决
    mean_d = metrics.get("mean_delta_final")
    med_d = metrics.get("median_delta_final")
    asc_mean = metrics.get("asc_mean_return")
    cost20 = None
    for k, v in (metrics.get("cost_scenarios") or {}).items():
        if abs(float(k) - 0.002) < 1e-12:
            cost20 = v.get("mean_delta")
    worst = metrics.get("worst_daily_delta")
    asc_mdd = metrics.get("asc_max_cohort_mdd")
    desc_mdd = metrics.get("desc_max_cohort_mdd")
    after_rm = metrics.get("mean_delta_after_remove_max")
    g2_fail = []
    if mean_d is None or mean_d <= 0:
        g2_fail.append("mean_delta_final<=0")
    if med_d is None or med_d < 0:
        g2_fail.append("median_delta_final<0")
    if asc_mean is None or asc_mean <= 0:
        g2_fail.append("asc_absolute_mean<=0")
    if cost20 is None or cost20 <= 0:
        g2_fail.append("mean_delta_20bp<=0")
    if worst is not None and worst < -0.02:
        g2_fail.append("worst_daily_delta<-2.00pp")
    if asc_mdd is not None and desc_mdd is not None and asc_mdd > desc_mdd + 0.005:
        g2_fail.append("asc_mdd>desc_mdd+0.50pp")
    if after_rm is None or after_rm <= 0:
        g2_fail.append("mean_delta_after_remove_max<=0")
    if g2_fail:
        return {"verdict": "REJECT_HISTORICAL", "reasons": g2_fail}
    # G3 历史通过至受控 paper
    g3_fail = []
    tstat = metrics.get("paired_t")
    if tstat is None or tstat < 2:
        g3_fail.append("paired_t<2")
    slices = metrics.get("time_slices") or {}
    positive_blocks = [name for name, v in slices.items() if (v.get("mean_delta") or 0) > 0]
    if len(positive_blocks) < 2:
        g3_fail.append("positive_time_blocks<2")
    if gm_unexplained:
        g3_fail.append("gm_crosscheck_unexplained>0")
    if gm_crosscheck is None:
        g3_fail.append("gm_crosscheck_missing")
    else:
        if gm_crosscheck.get("status") != "compared":
            g3_fail.append("gm_crosscheck_not_compared:" + str(gm_crosscheck.get("status")))
        if int(gm_crosscheck.get("explained_false_count") or 0) > 0:
            g3_fail.append("gm_crosscheck_explained_false>0")
        if int(gm_crosscheck.get("unexplained_count") or 0) > 0:
            g3_fail.append("gm_crosscheck_unexplained>0")
        if int(gm_crosscheck.get("gm_runs_noncomplete") or 0) > 0:
            g3_fail.append("gm_runs_noncomplete>0")
    # P0：公司行动未接入 G3 的缺口必须堵住；闭合交易任一非 verified 阻断 G3
    if corporate_action is None:
        g3_fail.append("corporate_action_audit_missing")
    else:
        closed_bad = sum(int(corporate_action.get(k) or 0) for k in (
            "closed_partial_or_unavailable", "closed_unavailable",
            "closed_inconsistent", "closed_not_checked"))
        if closed_bad > 0:
            g3_fail.append("corporate_action_closed_not_verified>0")
        if int(corporate_action.get("inconsistent_trades") or 0) > 0:
            g3_fail.append("corporate_action_inconsistent>0")
        # 兼容未提供闭合细分字段但聚合 not_checked 存在的调用方
        if ("closed_not_checked" not in corporate_action
                and int(corporate_action.get("not_checked_trades") or 0) > 0):
            g3_fail.append("corporate_action_not_checked>0")
    # P0：价格源复核状态必须进入 verdict；未确认统一口径前不得进 G3/paper
    if price_source_review is None:
        g3_fail.append("price_source_review_missing")
    elif not bool(price_source_review.get("source_confirmed")):
        g3_fail.append("price_source_source_not_confirmed")
    if sensitivity:
        # 敏感性由调用方完整披露；如果主结论仅依赖单一辅助参数且反例，记失败
        if sensitivity.get("contradictory"):
            g3_fail.append("auxiliary_sensitivity_contradicts")
    if g3_fail:
        return {"verdict": "INCONCLUSIVE_EXTEND_HISTORY", "reasons": g3_fail,
                "positive_time_blocks": positive_blocks}
    return {"verdict": "HISTORICAL_PASS_TO_PAPER", "reasons": [],
            "positive_time_blocks": positive_blocks}
