# -*- coding: utf-8 -*-
"""OSC GAP-PIT-1 · 掘金回测纯适配与比较辅助。

零 IO、零网络、零生产账本访问；仅提供时点、意图、费用、委托/成交归一化与
会计恒等式所需的纯函数。真实 GM SDK 入口在
`execution/auto/gap_pit1_gm_backtest.py`，本模块不 import gm。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from core import osc_gap_pit1 as G
from core import osc_gap_pit1_close as C

SCHEMA = "osc-gap-pit1-gm-adapter.v1"
ARMS = ("gap_ascending", "gap_descending")
FEE_BUY = Decimal("0.0000954")
FEE_SELL = Decimal("0.0005954")
MIN_LOT = 100
DEFAULT_RESEARCH_REL = Path("t_io") / "validation" / "gap_pit1_gm_crosscheck_20261217"
BACKTEST_MODE_NAME = "backtest"
KNOWN_MODES = ("backtest",)
REQUIRED_EXEC_PARAMS = ("top_n", "gap_cap", "single_budget", "daily_budget",
                        "cash_headroom", "temp")

ORDER_STATUS_NAMES = {
    0: "Unknown", 1: "New", 2: "PartiallyFilled", 3: "Filled",
    4: "DoneForDay", 5: "Canceled", 6: "PendingCancel", 7: "Stopped",
    8: "Rejected", 9: "Suspended", 10: "PendingNew", 11: "Calculated",
    12: "Expired", 13: "AcceptedForBidding", 14: "PendingReplace",
}
STATUS_FILLED = 3
STATUS_WORKING = {1, 2, 6, 10, 14, 13}
STATUS_NONFULL_TERMINAL = {4, 5, 7, 8, 9, 12}
STATUS_KNOWN = set(ORDER_STATUS_NAMES)

_ROOT = Path(__file__).resolve().parents[1]
_W50_PATH = _ROOT / "scripts" / "experiment" / "gap_range_ordering_w50.py"
_W50 = None


def _w50():
    global _W50
    if _W50 is None:
        spec = importlib.util.spec_from_file_location("gap_range_ordering_w50_adapter", _W50_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _W50 = mod
    return _W50


# ── 模式 / 路径硬闸 ──────────────────────────────────────────────────
def assert_mode_literal(mode: str) -> str:
    text = str(mode or "").strip().lower()
    if text not in KNOWN_MODES:
        raise ValueError("gap_pit1_gm_backtest 只允许 --mode backtest，拒绝: %r" % (mode,))
    return text


def require_backtest_mode(context_mode, backtest_mode, live_mode=None) -> None:
    """任何 GM 原生委托/交易调用的统一硬闸。"""
    if live_mode is not None and context_mode == live_mode:
        raise RuntimeError("gap_pit1_gm_backtest_refuses_MODE_LIVE")
    if context_mode != backtest_mode:
        raise RuntimeError("gap_pit1_gm_backtest_requires_MODE_BACKTEST")


def research_root(root) -> Path:
    return (Path(root).resolve() / DEFAULT_RESEARCH_REL).resolve()


def validate_output_dir(root, out_dir) -> Path:
    """研究输出只允许落在本研究目录内部，越界即拒绝。"""
    base = research_root(root)
    out = Path(out_dir).resolve()
    if out == base or not out.is_relative_to(base):
        raise ValueError("gap_pit1_output_outside_research_root:%s" % out)
    if out.name in ("", ".", ".."):
        raise ValueError("gap_pit1_output_invalid")
    return out


def prepare_new_run_dir(root, out_dir) -> Path:
    """新 run 必须用独立目录，不得覆盖历史产物。"""
    out = validate_output_dir(root, out_dir)
    if out.exists():
        if not out.is_dir() or any(out.iterdir()):
            raise FileExistsError("gap_pit1_run_dir_already_nonempty:%s" % out)
    out.mkdir(parents=True, exist_ok=True)
    return out


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path) -> dict:
    path = Path(path)
    if not path.exists():
        return {"path": str(path), "exists": False}
    raw = path.read_bytes()
    return {"path": str(path), "exists": True, "bytes": len(raw),
            "sha256": sha256_bytes(raw)}


def json_safe(value):
    """JSON allow_nan=False 友好；未知/非有限值 → None。"""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Decimal):
        f = float(value)
        return f if math.isfinite(f) else None
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]
    try:
        return json_safe(value.item())
    except Exception:
        return str(value)


def canonical_json(payload) -> str:
    return json.dumps(json_safe(payload), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


# ── 符号 / 时间 / 数值 ───────────────────────────────────────────────
def gm_symbol(code: str) -> str:
    code = str(code).strip()
    if "." in code:
        return code
    prefix = "SHSE" if code.startswith(("5", "6", "9")) else "SZSE"
    return f"{prefix}.{code}"


def code_from_symbol(symbol: str, known_codes=None) -> str:
    text = str(symbol or "").strip()
    if known_codes and text in known_codes:
        return str(known_codes[text])
    digits = re.sub(r"\D", "", text)
    return digits[-6:] if len(digits) >= 6 else text


def parse_dt(value):
    if isinstance(value, datetime):
        return value
    if value is None:
        return None
    text = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def date_str(value) -> str:
    dt = parse_dt(value)
    return dt.strftime("%Y-%m-%d") if dt else str(value or "")[:10]


def clock_str(value) -> str:
    dt = parse_dt(value)
    return dt.strftime("%H:%M") if dt else ""


def _get(obj, *names, default=None):
    if isinstance(obj, dict):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return default
    for name in names:
        if hasattr(obj, name):
            val = getattr(obj, name)
            if val is not None:
                return val
    return default


def _int_or_none(value):
    try:
        if value is None or value == "":
            return None
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _float_or_none(value):
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


# ── 冻结合同 / 参数 ──────────────────────────────────────────────────
def validate_execution_params(params) -> list[str]:
    if not isinstance(params, dict):
        return ["execution_params_not_mapping"]
    problems = []
    for key in REQUIRED_EXEC_PARAMS:
        if key not in params:
            problems.append("missing_historical_execution_params:" + key)
    if params.get("top_n") is not None:
        try:
            if int(params["top_n"]) <= 0:
                problems.append("invalid_top_n")
        except (TypeError, ValueError):
            problems.append("invalid_top_n")
    if "temp" in params and params["temp"] is not None:
        if _float_or_none(params["temp"]) is None:
            problems.append("invalid_temp")
    return problems


def params_hash(params: dict, extra: dict | None = None) -> str:
    keys = REQUIRED_EXEC_PARAMS + ("tcombo", "allowed_boards", "min_gap")
    payload = {k: (params or {}).get(k) for k in keys if k in (params or {})}
    if extra:
        payload["extra"] = extra
    return sha256_bytes(canonical_json(payload).encode("utf-8"))


def make_intent_id(entry_date: str, arm: str, code: str, action: str) -> str:
    return f"{entry_date}|{arm}|{code}|{action}"


def _pool_from_snapshot(snapshot: dict, audit: dict, temp) -> list[dict]:
    rows = []
    candidates = snapshot.get("candidates") or {}
    bars = snapshot.get("bars") or {}
    for code in audit.get("decision_replay", {}).get("qualified_codes") or []:
        rec = candidates[code]
        bar = bars[code]
        prev_close = float(rec["prev_close"])
        ma20 = float(rec["ma20"])
        rows.append({
            "code": str(code), "entry_date": str(snapshot["date"]),
            "gap": _w50().gap_at_1000(bar["close"], prev_close),
            "entry_price": float(bar["close"]), "entry_bar": dict(bar),
            "prev_close": prev_close, "ma20": ma20,
            "dev20": prev_close / ma20 - 1.0,
            "board": rec.get("board") or "", "temp": temp,
        })
    return rows


def build_intentions_from_audited(entry_date: str, arm: str, snapshot: dict,
                                  audit: dict, starting_cash: float,
                                  params: dict) -> dict:
    """决策意图层：同一审计快照、同一合格池，仅排序方向不同。"""
    if arm not in ARMS:
        return {"status": "not_run/insufficient_data", "reasons": ["invalid_arm"],
                "entry_date": str(entry_date), "arm": arm, "intentions": []}
    if not (audit or {}).get("entry_snapshot_ready"):
        return {"status": "not_run/insufficient_data",
                "reasons": list((audit or {}).get("reasons") or ["entry_not_ready"]),
                "entry_date": str(entry_date), "arm": arm, "intentions": []}
    problems = validate_execution_params(params)
    cash = _float_or_none(starting_cash)
    if cash is None or cash < 0:
        problems.append("invalid_starting_cash")
    if problems:
        return {"status": "not_run/insufficient_data", "reasons": problems,
                "entry_date": str(entry_date), "arm": arm, "intentions": []}
    if str((audit or {}).get("date") or "") != str(entry_date):
        return {"status": "not_run/insufficient_data", "reasons": ["entry_date_mismatch"],
                "entry_date": str(entry_date), "arm": arm, "intentions": []}
    try:
        pool = _pool_from_snapshot(snapshot, audit, params.get("temp"))
        selected = _w50().select_arms(pool, top_n=int(params["top_n"]))[arm]
        entries, cash_after = _w50().allocate_entries(
            selected, cash,
            single_budget=params["single_budget"],
            daily_budget=params["daily_budget"],
            cash_headroom=params["cash_headroom"],
        )
    except Exception as exc:
        return {"status": "not_run/insufficient_data",
                "reasons": ["intent_construction_exception:" + type(exc).__name__],
                "entry_date": str(entry_date), "arm": arm, "intentions": []}
    p_hash = params_hash(params)
    intentions = []
    for rank, row in enumerate(entries, 1):
        qty = int(row.get("qty") or 0)
        fee = _float_or_none(row.get("entry_fee"))
        intentions.append({
            "intent_id": make_intent_id(entry_date, arm, row["code"], "buy"),
            "date": str(entry_date), "arm": arm, "code": str(row["code"]),
            "gap": _float_or_none(row.get("gap")),
            "rank": rank,
            "selection_rank": row.get("selection_rank"),
            "reference_entry_price": _float_or_none(row.get("entry_price")),
            "reference_qty": qty,
            "reference_fee": fee if qty > 0 else 0.0,
            "reference_notional": _float_or_none(row.get("buy_notional")) if qty > 0 else 0.0,
            "reference_cash_after": _float_or_none(row.get("cash_after")),
            "entry_status": row.get("entry_status"),
            "prev_close": _float_or_none(row.get("prev_close")),
            "ma20": _float_or_none(row.get("ma20")),
            "dev20": _float_or_none(row.get("dev20")),
            "temp": params.get("temp"),
            "params_hash": p_hash,
        })
    return {
        "schema": SCHEMA, "status": "ready", "entry_date": str(entry_date),
        "arm": arm, "params_hash": p_hash, "params": json_safe(params),
        "starting_cash": float(cash), "reference_cash_after": float(cash_after),
        "qualified_codes": sorted(str(c) for c in audit["decision_replay"].get("qualified_codes") or []),
        "pool_n": len(pool), "intentions": intentions,
        "production_order": "gap_descending_unchanged",
        "research_only": True,
    }


def build_intentions_from_gm_bars(entry_date: str, arm: str, candidates_meta: dict,
                                  gm_bars: dict, starting_cash: float,
                                  params: dict, sample_role: str = "engineering_only") -> dict:
    """工程 smoke：仅用 GM 原生 1800s 10:00 棒 + 显式固定元数据构造意图。"""
    if arm not in ARMS:
        return {"status": "not_run/insufficient_data", "reasons": ["invalid_arm"],
                "entry_date": str(entry_date), "arm": arm, "intentions": []}
    problems = validate_execution_params(params)
    cash = _float_or_none(starting_cash)
    if cash is None or cash < 0:
        problems.append("invalid_starting_cash")
    if problems:
        return {"status": "not_run/insufficient_data", "reasons": problems,
                "entry_date": str(entry_date), "arm": arm, "intentions": []}
    pool = []
    reasons = []
    for code, meta in (candidates_meta or {}).items():
        bar = (gm_bars or {}).get(str(code))
        if not isinstance(bar, dict):
            reasons.append(f"{code}:missing_gm_10am_bar")
            continue
        bad = G.bar_problem(bar)
        if bad:
            reasons.append(f"{code}:{bad}")
            continue
        prev_close = _float_or_none(meta.get("prev_close"))
        ma20 = _float_or_none(meta.get("ma20"))
        if prev_close is None or prev_close <= 0 or ma20 is None or ma20 <= 0:
            reasons.append(f"{code}:invalid_meta_prev_close_or_ma20")
            continue
        pool.append({
            "code": str(code), "entry_date": str(entry_date),
            "gap": _w50().gap_at_1000(bar["close"], prev_close),
            "entry_price": float(bar["close"]), "entry_bar": dict(bar),
            "prev_close": prev_close, "ma20": ma20,
            "dev20": prev_close / ma20 - 1.0,
            "board": meta.get("board") or "",
            "temp": params.get("temp"),
        })
    # 工程 smoke 也绝不在缺棒子集上悄悄排序：任一配置票缺棒/非法则整个工程运行阻断。
    if reasons or not pool:
        return {"status": "not_run/insufficient_data",
                "reasons": reasons or ["empty_engineering_pool"],
                "entry_date": str(entry_date), "arm": arm, "intentions": [],
                "sample_role": sample_role}
    try:
        selected = _w50().select_arms(pool, top_n=int(params["top_n"]))[arm]
        entries, cash_after = _w50().allocate_entries(
            selected, cash,
            single_budget=params["single_budget"],
            daily_budget=params["daily_budget"],
            cash_headroom=params["cash_headroom"],
        )
    except Exception as exc:
        return {"status": "not_run/insufficient_data",
                "reasons": ["intent_construction_exception:" + type(exc).__name__],
                "entry_date": str(entry_date), "arm": arm, "intentions": [],
                "sample_role": sample_role}
    p_hash = params_hash(params)
    intentions = []
    for rank, row in enumerate(entries, 1):
        qty = int(row.get("qty") or 0)
        intentions.append({
            "intent_id": make_intent_id(entry_date, arm, row["code"], "buy"),
            "date": str(entry_date), "arm": arm, "code": str(row["code"]),
            "gap": _float_or_none(row.get("gap")), "rank": rank,
            "selection_rank": row.get("selection_rank"),
            "reference_entry_price": _float_or_none(row.get("entry_price")),
            "reference_qty": qty,
            "reference_fee": _float_or_none(row.get("entry_fee")) if qty > 0 else 0.0,
            "reference_notional": _float_or_none(row.get("buy_notional")) if qty > 0 else 0.0,
            "reference_cash_after": _float_or_none(row.get("cash_after")),
            "entry_status": row.get("entry_status"),
            "prev_close": _float_or_none(row.get("prev_close")),
            "ma20": _float_or_none(row.get("ma20")),
            "dev20": _float_or_none(row.get("dev20")),
            "temp": params.get("temp"), "params_hash": p_hash,
        })
    return {
        "schema": SCHEMA, "status": "ready", "entry_date": str(entry_date),
        "arm": arm, "params_hash": p_hash, "params": json_safe(params),
        "starting_cash": float(cash), "reference_cash_after": float(cash_after),
        "qualified_codes": sorted(str(row["code"]) for row in pool),
        "pool_n": len(pool), "intentions": intentions,
        "sample_role": sample_role, "research_only": False,
        "production_order": "gap_descending_unchanged",
    }


# ── GM bar / 分钟 / 退出信号 ─────────────────────────────────────────
def normalize_gm_bar(bar, known_codes=None) -> dict | None:
    """把 GM Bar(dict/对象) 归一成 {symbol, code, time, date, clock, ...}。"""
    symbol = _get(bar, "symbol", default="")
    if not symbol:
        return None
    eob = _get(bar, "eob", "bob", "time", "datetime")
    freq = _get(bar, "frequency", default="")
    row = {
        "symbol": str(symbol), "code": code_from_symbol(str(symbol), known_codes),
        "time": str(eob or ""), "frequency": str(freq or ""),
    }
    for field in ("open", "high", "low", "close", "volume", "amount"):
        row[field] = _float_or_none(_get(bar, field))
    dt = parse_dt(eob)
    row["date"] = dt.strftime("%Y-%m-%d") if dt else ""
    row["clock"] = dt.strftime("%H:%M") if dt else ""
    return row


def minute_bar_ok(bar: dict) -> str | None:
    """5min execution bar 合法性（沿用闭合审计口径）。"""
    return C.bar_problem(bar)


def minute_row_from_gm(bar: dict, date: str | None = None) -> dict:
    out = {
        "time": f"{date} {bar.get('clock')}:00" if date and bar.get("clock") else str(bar.get("time") or ""),
        "open": bar.get("open"), "high": bar.get("high"), "low": bar.get("low"),
        "close": bar.get("close"), "volume": bar.get("volume"),
    }
    return out


def collect_day_rows(rows, date: str) -> dict:
    """按日期整理 5min 行，保留所有原始行；重复时点由 C.audit_minute_cache 拒绝。"""
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if row.get("date") not in (None, "", date):
            continue
        out.append(row)
    return {"date": str(date), "rows": out}


def audit_gm_minute_rows(rows: list[dict], date: str, required_clocks, saved_at: str) -> dict:
    """把 GM 回调收集到的 5min bars 交给本地闭合时点审计纯函数。"""
    normalized = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if "time" not in row and row.get("clock"):
            row = {**row, "time": f"{date} {row['clock']}:00"}
        normalized.append(row)
    payload = {"date": str(date), "saved_at": saved_at, "rows": normalized}
    cutoff = str(saved_at)
    return C.audit_minute_cache(payload, str(date), required_clocks, cutoff)


def evaluate_e1(entry_price: float, rows: list[dict], date: str, temp,
                saved_at: str | None = None) -> dict:
    """D+1 E1：仅六根 09:35~10:00；09:55 调用也不能提前决策。"""
    cutoff = saved_at or f"{date} 10:00:00"
    if clock_str(cutoff) < "10:00":
        return {"status": "open_censored", "reason": "censored",
                "exit_price": None, "reasons": ["before_1000"]}
    audit = audit_gm_minute_rows(rows, date, C.E1_CLOCKS, cutoff)
    if audit["status"] != "complete":
        return {"status": audit["status"], "reason": "censored", "exit_price": None,
                "reasons": list(audit.get("reasons") or []), "e1_audit": audit}
    pop = C.d1_pop_decision(entry_price, audit["bar"], temp)
    return {"status": "complete", **pop, "e1_audit": audit,
            "visible_high": audit["bar"]["high"], "visible_close": audit["bar"]["close"]}


def evaluate_1450(entry_date: str, date: str, entry_price: float, rows: list[dict],
                  days_held: int, dev20, temp, saved_at: str | None = None) -> dict:
    cutoff = saved_at or f"{date} 14:50:00"
    if clock_str(cutoff) < "14:50":
        return {"status": "open_censored", "reason": "before_1450", "exit_price": None}
    audit = audit_gm_minute_rows(rows, date, C.DAY_CLOCKS, cutoff)
    if audit["status"] != "complete":
        return {"status": audit["status"], "reason": "insufficient_data",
                "exit_price": None, "reasons": list(audit.get("reasons") or []),
                "full_day_audit": audit}
    price = audit["bar"]["close"]
    decision = C.close_exit_decision(entry_date, date, entry_price, price,
                                     days_held, dev20, temp)
    return {"status": "complete", **decision, "price_1450": price,
            "full_day_audit": audit}


def days_held(entry_date: str, today: str, trading_days: list[str]) -> int:
    cal = {str(d)[:10] for d in (trading_days or [])}
    return sum(1 for d in cal if str(entry_date) < d <= str(today))


# ── 委托模式硬闸包装 ────────────────────────────────────────────────
class GuardedOrderClient:
    """所有 GM order 原语统一经此包装；非 MODE_BACKTEST 在调用前拒绝。"""

    def __init__(self, context, api, backtest_mode=None, live_mode=None):
        self.context = context
        self.api = api
        if backtest_mode is None:
            backtest_mode = _get(api, "MODE_BACKTEST")
        if live_mode is None:
            live_mode = _get(api, "MODE_LIVE")
        self.backtest_mode = backtest_mode
        self.live_mode = live_mode

    def _gate(self):
        require_backtest_mode(_get(self.context, "mode"), self.backtest_mode,
                              self.live_mode)

    def order_volume(self, **kwargs):
        self._gate()
        return self.api.order_volume(**kwargs)

    def order_value(self, **kwargs):
        self._gate()
        return self.api.order_value(**kwargs)

    def buy(self, symbol, volume, order_type, position_effect):
        self._gate()
        return self.api.order_volume(symbol=symbol, volume=int(volume),
                                     side=_get(self.api, "OrderSide_Buy", default=1),
                                     order_type=order_type,
                                     position_effect=position_effect)

    def sell(self, symbol, volume, order_type, position_effect):
        self._gate()
        return self.api.order_volume(symbol=symbol, volume=int(volume),
                                     side=_get(self.api, "OrderSide_Sell", default=2),
                                     order_type=order_type,
                                     position_effect=position_effect)


# ── 委托 / 成交状态机（纯函数/纯内存） ──────────────────────────────
def normalize_order_status(order, known_codes=None) -> dict:
    """归一 GM 回报，保留原始字段；不猜测缺失的成交价。"""
    raw = order if isinstance(order, dict) else {
        k: getattr(order, k) for k in dir(order)
        if not k.startswith("_") and not callable(getattr(order, k, None))
    } if order is not None else {}
    raw_safe = {}
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        try:
            raw_safe[str(k)] = json_safe(v)
        except Exception:
            raw_safe[str(k)] = str(v)
    status = _get(order, "status", default=None)
    status_num = _int_or_none(status)
    status_name = ORDER_STATUS_NAMES.get(status_num) if status_num is not None else None
    if status_name is None:
        status_name = str(status) if status is not None else "Unknown"
    side_val = _get(order, "side", default=None)
    side = ("BUY" if side_val in (1, "1", "BUY", "Buy", "buy") else
            "SELL" if side_val in (2, "2", "SELL", "Sell", "sell") else "UNKNOWN")
    fee = None
    for key in ("native_fee", "fee", "commission", "filled_commission"):
        val = _float_or_none(_get(order, key, default=None))
        if val is not None:
            fee = val
            break
    px = None
    for key in ("filled_vwap", "avg_price", "vwap", "price", "fill_price"):
        val = _float_or_none(_get(order, key, default=None))
        if val is not None and val > 0:
            px = val
            break
    symbol = str(_get(order, "symbol", default="") or "")
    # GM 国盛定制版：PendingNew 回调 order_id 可能为空，但 cl_ord_id 已稳定；
    # 后续终态 order_id == cl_ord_id（实测 2026-12-17）。
    oid_raw = (_get(order, "order_id", "id", default="")
               or _get(order, "cl_ord_id", default="") or "")
    return {
        "order_id": str(oid_raw),
        "symbol": symbol,
        "code": code_from_symbol(symbol, known_codes),
        "side": side,
        "volume": _int_or_none(_get(order, "volume", "order_volume", default=None)),
        "filled_volume": _int_or_none(_get(order, "filled_volume", default=0)) or 0,
        "status": status_num if status_num is not None else status,
        "status_name": status_name,
        "status_known": status_num in STATUS_KNOWN if status_num is not None else False,
        "fill_vwap": px,
        "native_fee": fee,
        "reject_reason": str(_get(order, "ord_rej_reason_detail", "reject_reason",
                                  "reject_message", "error_msg", default="") or ""),
        "created_at": str(_get(order, "created_at", "entrust_time", "insert_time",
                               default="") or ""),
        "updated_at": str(_get(order, "updated_at", "update_time", default="") or ""),
        "raw": raw_safe,
    }


class ExecutionLedger:
    """只认 GM 成交回报的纯会计账本；现金与持仓全部可逐笔勾稽。"""

    def __init__(self, entry_date: str, arm: str, starting_cash: float,
                 known_codes=None):
        self.entry_date = str(entry_date)
        self.arm = arm
        self.starting_cash = Decimal(str(starting_cash))
        self.cash = self.starting_cash
        self.known_codes = dict(known_codes or {})
        self.intents = {}
        self.orders = {}
        self.order_intent = {}
        self.order_cum = {}
        self.order_native_cum = {}
        self.order_seen = {}
        self.fills = []
        self.positions = {}
        self.position_cost = {}
        self.exit_intents = set()
        self.exit_attempted = set()
        self.execution_unknown = False
        self.reasons = []
        self.native_fee_total = Decimal(0)
        self.normalized_fee_total = Decimal(0)
        self.negative_cash = False
        self.last_date = None
        self.date_positions = []

    def add_intent(self, intent: dict):
        self.intents[str(intent.get("intent_id"))] = dict(intent)

    def register_order(self, intent_id: str, order_id: str, side: str, volume: int,
                       created_at: str = "", status="submitted"):
        oid = str(order_id or "")
        if not oid:
            self.execution_unknown = True
            self.reasons.append("order_id_missing")
            return
        self.order_intent[oid] = str(intent_id)
        self.order_cum.setdefault(oid, 0)
        self.order_native_cum.setdefault(oid, Decimal(0))
        self.orders[oid] = {
            "order_id": oid, "intent_id": str(intent_id), "side": side,
            "created_at": created_at, "volume": int(volume), "status": status,
            "reject_reason": "", "filled_volume": 0, "fill_vwap": None,
            "native_fee": None, "normalized_fee": None,
        }

    def _resolve_intent(self, event: dict, order_id: str):
        intent_id = self.order_intent.get(order_id)
        if intent_id:
            return intent_id
        # 某些回报无 id：仅在 symbol+side 唯一匹配时认领，避免误配。
        candidates = [oid for oid, row in self.orders.items()
                      if not self.order_cum.get(oid) and row["side"] == event.get("side")
                      and code_from_symbol(event.get("symbol"), self.known_codes) in
                      str(self.intents.get(row["intent_id"], {}).get("code", ""))]
        if len(candidates) == 1:
            self.order_intent[order_id] = self.order_intent[candidates[0]]
            self.orders[order_id] = dict(self.orders[candidates[0]], order_id=order_id)
            self.order_cum[order_id] = 0
            return self.order_intent[order_id]
        return None

    def apply_order_status(self, raw_order, event_time: str = "") -> dict:
        ev = normalize_order_status(raw_order, self.known_codes)
        oid = ev["order_id"]
        if not oid:
            self.execution_unknown = True
            self.reasons.append("order_status_missing_order_id")
            return {"order": ev, "intent_id": None, "fill": None,
                    "duplicate": False, "known_order": False}
        intent_id = self._resolve_intent(ev, oid)
        known_order = oid in self.orders
        if not known_order:
            self.orders[oid] = {
                "order_id": oid, "intent_id": intent_id or "", "side": ev["side"],
                "created_at": ev.get("created_at") or event_time, "volume": ev["volume"],
                "status": ev["status_name"], "reject_reason": ev["reject_reason"],
                "filled_volume": 0, "fill_vwap": None, "native_fee": None,
                "normalized_fee": None,
            }
            self.order_cum.setdefault(oid, 0)
            if intent_id is None:
                self.execution_unknown = True
                self.reasons.append("unexpected_order_status:" + oid)
        order = self.orders[oid]
        order["status"] = ev["status_name"]
        order["reject_reason"] = ev["reject_reason"] or order.get("reject_reason", "")
        if not ev["status_known"]:
            self.execution_unknown = True
            self.reasons.append("unknown_order_status:%s:%s" % (oid, ev["status"]))
        if ev["filled_volume"] < int(self.order_cum.get(oid) or 0):
            self.execution_unknown = True
            self.reasons.append("filled_volume_decreased:" + oid)
            return {"order": ev, "intent_id": intent_id, "fill": None,
                    "duplicate": True, "known_order": known_order}
        prev_cum = int(self.order_cum.get(oid) or 0)
        cum = int(ev["filled_volume"] or 0)
        seen_key = (ev["status"], cum)
        is_duplicate = self.order_seen.get(oid) == seen_key
        self.order_seen[oid] = seen_key
        delta = max(0, cum - prev_cum)
        if ev["volume"] is not None and cum > int(ev["volume"]):
            self.execution_unknown = True
            self.reasons.append("filled_volume_exceeds_order:" + oid)
        # 未成功成交但进入非正常终态：保留原始状态，不补仓/不重试。
        if ev["status"] == STATUS_FILLED and ev["volume"] is not None and cum < int(ev["volume"]):
            self.execution_unknown = True
            self.reasons.append("filled_status_without_full_volume:" + oid)
        if ev["status"] in STATUS_NONFULL_TERMINAL and cum < prev_cum:
            self.execution_unknown = True
        fill = None
        if delta > 0:
            native_delta = None
            if ev["native_fee"] is not None:
                prev_native = Decimal(str(self.order_native_cum.get(oid, 0)))
                cur_native = Decimal(str(ev["native_fee"]))
                if cur_native < prev_native - Decimal("0.000001"):
                    self.execution_unknown = True
                    self.reasons.append("native_fee_decreased:" + oid)
                else:
                    native_delta = float(cur_native - prev_native)
                    self.order_native_cum[oid] = cur_native
            if ev["fill_vwap"] is None or ev["fill_vwap"] <= 0:
                self.execution_unknown = True
                self.reasons.append("fill_price_missing:" + oid)
                fill = {"order_id": oid, "intent_id": intent_id, "fill_time": event_time,
                        "incremental_qty": delta, "cumulative_qty": cum,
                        "fill_vwap": None, "native_fee": native_delta,
                        "normalized_fee": None, "side": ev["side"],
                        "code": ev["code"], "status": ev["status_name"]}
            else:
                price = Decimal(str(ev["fill_vwap"]))
                notional = price * Decimal(delta)
                norm_fee = notional * (FEE_BUY if ev["side"] == "BUY" else FEE_SELL)
                fill = {"order_id": oid, "intent_id": intent_id,
                        "fill_time": event_time or ev.get("updated_at") or "",
                        "incremental_qty": delta, "cumulative_qty": cum,
                        "fill_vwap": float(price), "native_fee": native_delta,
                        "normalized_fee": float(norm_fee), "side": ev["side"],
                        "code": ev["code"], "status": ev["status_name"]}
                self._apply_fill(fill)
            self.fills.append(fill)
            self.order_cum[oid] = cum
            order["filled_volume"] = cum
            order["fill_vwap"] = ev["fill_vwap"]
            order["native_fee"] = (float(self.order_native_cum.get(oid, 0))
                                   if ev["native_fee"] is not None else None)
            order["normalized_fee"] = fill["normalized_fee"]
        else:
            order["filled_volume"] = cum
            # 无新增成交的重复/状态回调：幂等，不重复记账
        return {"order": ev, "intent_id": intent_id, "fill": fill,
                "duplicate": bool(is_duplicate and delta == 0),
                "known_order": known_order}

    def _apply_fill(self, fill: dict):
        side = fill["side"]
        code = fill["code"]
        qty = Decimal(int(fill["incremental_qty"]))
        price = Decimal(str(fill["fill_vwap"]))
        notional = price * qty
        norm_fee = Decimal(str(fill["normalized_fee"]))
        self.normalized_fee_total += norm_fee
        if fill.get("native_fee") is not None:
            self.native_fee_total += Decimal(str(fill["native_fee"]))
        if side == "BUY":
            self.cash -= notional + norm_fee
            self.positions[code] = int(self.positions.get(code, 0) + int(qty))
            old_qty = Decimal(int(self.positions[code]))
            old_cost = self.position_cost.get(code, Decimal(0))
            self.position_cost[code] = old_cost + notional + norm_fee
            if self.cash < Decimal("-0.000001"):
                self.negative_cash = True
                self.reasons.append("negative_cash_after_buy:" + code)
        elif side == "SELL":
            held = int(self.positions.get(code, 0))
            if held < int(qty):
                self.execution_unknown = True
                self.reasons.append("sell_exceeds_position:" + code)
                return
            self.cash += notional - norm_fee
            self.positions[code] = held - int(qty)
            if self.positions[code] <= 0:
                self.positions.pop(code, None)
                self.position_cost.pop(code, None)
            else:
                self.position_cost[code] = (self.position_cost.get(code, Decimal(0))
                                            * Decimal(self.positions[code]) /
                                            Decimal(held)) if held else Decimal(0)
        else:
            self.execution_unknown = True
            self.reasons.append("unknown_fill_side:" + str(side))

    def can_send_exit(self, code: str, reason: str) -> bool:
        key = f"{code}|{reason}"
        return key not in self.exit_attempted

    def mark_exit_attempted(self, code: str, reason: str):
        self.exit_attempted.add(f"{code}|{reason}")

    def position_qty(self, code: str) -> int:
        return int(self.positions.get(str(code), 0))

    def position_rows(self, date: str, source: str = "gm_fills") -> list[dict]:
        out = []
        for code in sorted(self.positions):
            qty = int(self.positions[code])
            if qty <= 0:
                continue
            cost = self.position_cost.get(code, Decimal(0)) / Decimal(qty)
            out.append({"date": str(date), "code": code, "qty": qty,
                        "available": 0 if str(date) == self.entry_date else qty,
                        "cost": float(cost), "source": source})
        return out


def compute_equity_row(date: str, ledger: ExecutionLedger, local_daily_by_code: dict,
                       as_of: str, gm_native_cash=None, gm_native_equity=None,
                       gm_native_equity_source="unavailable") -> dict:
    """组合权益 = 现金 + Σ(实际持仓 × 已验证 EOD)；任何未知即 NA。"""
    reasons = []
    if ledger.execution_unknown or ledger.negative_cash:
        reasons.append("execution_state_unknown_or_negative_cash")
    holds = {code: int(qty) for code, qty in ledger.positions.items() if qty > 0}
    eod_closes = {}
    eod_status = "complete"
    if holds:
        for code, qty in sorted(holds.items()):
            payload = (local_daily_by_code or {}).get(code)
            audit = C.audit_eod_cache(payload, str(date), as_of)
            if audit["status"] != "complete":
                eod_status = audit["status"]
                reasons.extend(f"{code}:{r}" for r in (audit.get("reasons") or []))
            else:
                eod_closes[code] = audit["close"]
    status = "complete"
    cash = None
    market_value = None
    total = None
    if ledger.execution_unknown or ledger.negative_cash:
        status = "not_run/insufficient_data"
        reasons.append("execution_state_unknown_or_negative_cash")
    elif not holds:
        cash = float(ledger.cash)
        market_value = 0.0
        total = cash
    elif eod_status != "complete":
        status = eod_status
        cash = float(ledger.cash)
        if status == "open_censored":
            reasons.append("eod_not_yet_available")
        else:
            status = "not_run/insufficient_data"
    else:
        cash = float(ledger.cash)
        market_value = float(sum(Decimal(qty) * Decimal(str(eod_closes[code]))
                                 for code, qty in holds.items()))
        total = float(Decimal(str(cash)) + Decimal(str(market_value)))
    return {
        "date": str(date), "entry_date": ledger.entry_date, "arm": ledger.arm,
        "status": status, "cash": cash, "market_value": market_value,
        "total_equity": total, "open_positions": len(holds),
        "normalized_fee_total": float(ledger.normalized_fee_total),
        "native_fee_total": float(ledger.native_fee_total) if ledger.native_fee_total else 0.0,
        "native_cash": _float_or_none(gm_native_cash),
        "native_equity": _float_or_none(gm_native_equity),
        "native_equity_source": gm_native_equity_source,
        "eod_source": "local_verified_eod" if holds else "not_applicable_no_position",
        "eod_closes": json_safe(eod_closes),
        "reasons": reasons,
    }


def select_exact_entry_bar(raw_rows, entry_date: str, code: str, known_codes=None) -> dict:
    """G2-03：只接受日期==entry_date、EOB 恰好 10:00 的完整 1800s 棒。

    不接受前一交易日 10:00、当日 09:30、空 eob 或字段不完整棒；不用最近较早棒替代。
    """
    rows = list(raw_rows or [])
    candidates = []
    problems = []
    for raw in rows:
        nb = normalize_gm_bar(raw, known_codes) if isinstance(raw, (dict,)) or hasattr(raw, "symbol") else None
        if not nb:
            problems.append("unparseable_native_bar")
            continue
        freq = str(nb.get("frequency") or "").lower()
        if freq and freq not in ("1800s", "30m", "30min"):
            problems.append("wrong_frequency:" + freq)
            continue
        if nb.get("date") != str(entry_date):
            problems.append("wrong_date:" + str(nb.get("date") or "empty"))
            continue
        if nb.get("clock") != "10:00":
            problems.append("wrong_eob_clock:" + str(nb.get("clock") or "empty"))
            continue
        eob = str(nb.get("time") or "")
        if parse_dt(eob) is None or parse_dt(eob).strftime("%Y-%m-%d %H:%M") != f"{entry_date} 10:00":
            problems.append("invalid_eob:" + (eob or "empty"))
            continue
        bar = {field: nb.get(field) for field in G.BAR_FIELDS}
        if any(bar.get(field) is None for field in G.BAR_FIELDS):
            problems.append("missing_required_field")
            continue
        bad = G.bar_problem(bar)
        if bad:
            problems.append("bar_problem:" + bad)
            continue
        bar = dict(bar)
        bar.update({"eob": f"{entry_date} 10:00:00", "frequency": "1800s",
                    "source": G.EXPECTED_SOURCE, "requested_fields": G.EXPECTED_FIELD_STR,
                    "code": str(code), "symbol": nb.get("symbol")})
        candidates.append(bar)
    if not candidates:
        reason = problems[0] if problems else "no_native_bars"
        return {"ok": False, "bar": None, "reason": reason,
                "rejected_reasons": problems or ["no_native_bars"], "entry_date": str(entry_date),
                "code": str(code)}
    return {"ok": True, "bar": candidates[-1], "reason": "ok",
            "rejected_reasons": problems, "entry_date": str(entry_date), "code": str(code)}


def check_qualified_entry_bars(qualified_codes, reference_bars, gm_bars) -> dict:
    """G2-02：研究模式必须核对完整 qualified_codes 集合的 10:00 输入棒。"""
    codes = sorted({str(c) for c in (qualified_codes or []) if str(c)})
    checked = []
    mismatches = []
    missing = []
    for code in codes:
        ref = (reference_bars or {}).get(code)
        gm = (gm_bars or {}).get(code)
        cmp = compare_entry_bars(ref, gm)
        row = {"code": code, "match": bool(cmp.get("match")),
               "differences": cmp.get("differences") or [],
               "local_bar": cmp.get("local_bar"), "gm_bar": cmp.get("gm_bar")}
        if ref is None:
            missing.append(code)
            row["missing_side"] = "local"
        if gm is None:
            missing.append(code)
            row["missing_side"] = "gm"
        if not row["match"]:
            mismatches.append(code)
        checked.append(row)
    return {"ok": bool(codes) and not mismatches, "qualified_n": len(codes),
            "checked_n": len(checked), "checked": checked,
            "mismatches": sorted(set(mismatches)), "missing": sorted(set(missing)),
            "reasons": (["empty_qualified_pool"] if not codes else []) +
                       [f"entry_bar_mismatch:{c}" for c in sorted(set(mismatches))]}


def compare_entry_bars(local_bar: dict | None, gm_bar: dict | None) -> dict:
    """比较本地冻结 10:00 30min 棒与 GM 原生 1800s 棒；差异需归因为 input_data_mismatch。"""
    if not isinstance(local_bar, dict) or not isinstance(gm_bar, dict):
        return {"match": False, "differences": ["missing_local_or_gm_bar"],
                "local_bar": json_safe(local_bar), "gm_bar": json_safe(gm_bar)}
    diffs = []
    details = {}
    for field in G.BAR_FIELDS:
        try:
            lv = float(local_bar[field])
            gv = float(gm_bar[field])
        except (KeyError, TypeError, ValueError, OverflowError):
            diffs.append(f"{field}:missing_or_invalid")
            details[field] = {"local": local_bar.get(field), "gm": gm_bar.get(field)}
            continue
        if not math.isfinite(lv) or not math.isfinite(gv):
            diffs.append(f"{field}:non_finite")
        # 价格用 1e-4 相对 + 1e-4 绝对容差；量额用 1e-4 相对。
        if not math.isclose(lv, gv, rel_tol=1e-4, abs_tol=1e-4):
            diffs.append(f"{field}:mismatch")
        details[field] = {"local": lv, "gm": gv,
                          "diff": (gv - lv) if math.isfinite(lv) and math.isfinite(gv) else None}
    return {"match": not diffs, "differences": diffs, "fields": details,
            "local_bar": json_safe(local_bar), "gm_bar": json_safe(gm_bar)}


def output_file_hashes(out_dir) -> dict:
    out = Path(out_dir)
    hashes = {}
    for fp in sorted(out.glob("*")):
        if fp.is_file():
            hashes[fp.name] = {"bytes": fp.stat().st_size,
                               "sha256": sha256_bytes(fp.read_bytes())}
    return hashes
