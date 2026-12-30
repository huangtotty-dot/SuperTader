# -*- coding: utf-8 -*-
"""gm_main_main_wave.py — 主升浪趋势策略的掘金入口（新 ID 专用，模拟盘）。

部署壳：C:\\Users\\Lenovo\\.gszq\\projects\\f07270e0-0286-11f2-8941-98fa9b8df5e7\\main.py
        → importlib 加载本文件（业务核心在 E:\\superTrader\\strategies\\main_wave.py）。

流程（仅 MODE_LIVE 模拟盘；不下真实单）：
  T 日收盘（15:35/16:05/16:35/17:05 重试，直到本地日线缓存更新到当日）:
    · strategies.main_wave.run_scan(T) 更新备选池 / 每日后续股 / 买点信号；
    · 写 t_io/state/main_wave/followup/{T}.json + index.json + latest.json；
    · 买点信号按 comp_gate_ok 放入 pending.buy（2026-12-29 起前向验证期间
      COMP_GATE_ENABLED=False：情绪打分卡点临时去掉，comp<45 也正常开仓/不因情绪清仓）；
    · 持仓收盘跌破 MA10，或（闸门开启时）comp<45 → 加入次日开盘卖出队列。
  T+1 开盘（09:30~09:45 首根 60s bar）:
    · 先卖后买；最多 5 槽，每槽投入（含费）≤ 当日总资金 20%；
    · 买点按 pending.buy 顺序（粘合紧→距触发近→代码），限价=现价×1.02，100 股整手；
    · 已持有代码不重复买；槽满/现金不足/涨停未成交自然跳过。
  盘中只做心跳/状态；不做盘中卖出（离场统一收盘确认→次日开盘）。
  状态/审计只写 t_io/state/main_wave/；不读写 OSC 或板块轮动账本。
"""
from __future__ import print_function, absolute_import, division

from gm.api import *

import concurrent.futures as _cfmod
import json
import math
import os
import sys
import threading
import time as _time
from datetime import datetime, time as dtime
from functools import partial as _partial
from pathlib import Path

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.environ.get("SUPERTRADER_ROOT") or os.path.dirname(os.path.dirname(PROJECT_DIR))
if _ROOT_DIR not in sys.path:
    sys.path.append(_ROOT_DIR)

from strategies.main_wave import (  # noqa: E402
    VERSION, MAX_SLOTS, SLOT_PCT, COMP_ENTRY_MIN, COMP_GATE_ENABLED, DAILY_DIR_DEFAULT,
    run_scan, should_exit_ma10,
)

STRATEGY_ID = "f07270e0-0286-11f2-8941-98fa9b8df5e7"
DEFAULT_ROOT = Path(os.environ.get("SUPERTRADER_ROOT", r"E:\superTrader"))
STATE_REL = Path("t_io") / "state" / "main_wave"
BENCH_SYMBOL = "SHSE.000001"
SCAN_SLOTS = ((15, 35), (16, 5), (16, 35), (17, 5))
BUY_WINDOW = (dtime(9, 30), dtime(9, 45))
PRICE_PROTECT_PCT = 0.02
FEE_BUY = 0.0000954
HEARTBEAT_SEC = 60
_HB_LOCK = threading.Lock()
_HB_STOP = None
_HB_THREAD = None
_SDK_TIMEOUT = 15.0
_SDK_POOL = _cfmod.ThreadPoolExecutor(max_workers=1, thread_name_prefix="mw-gm-sdk")


def _log(msg):
    try:
        print(msg, flush=True)
    except Exception:
        try:
            print(str(msg).encode("ascii", "replace").decode("ascii"), flush=True)
        except Exception:
            pass


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _sdk_call(desc, fn, *a, **k):
    global _SDK_POOL
    fut = _SDK_POOL.submit(fn, *a, **k)
    try:
        return fut.result(timeout=_SDK_TIMEOUT)
    except _cfmod.TimeoutError:
        try:
            _SDK_POOL.shutdown(wait=False)
        except Exception:
            pass
        _SDK_POOL = _cfmod.ThreadPoolExecutor(max_workers=1, thread_name_prefix="mw-gm-sdk")
        raise TimeoutError("gm SDK %s timeout>%ss" % (desc, _SDK_TIMEOUT))


def _state_dir(root=None) -> Path:
    return Path(root or DEFAULT_ROOT) / STATE_REL


def _read_json(fp, default=None):
    try:
        return json.loads(Path(fp).read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(fp, payload):
    fp = Path(fp)
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_name(".%s.%s.tmp" % (fp.name, os.getpid()))
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    last = None
    for i in range(8):
        try:
            os.replace(tmp, fp)
            return
        except PermissionError as e:
            last = e
            _time.sleep(0.05 * (i + 1))
    raise last


def _append_event(rec, root=None):
    try:
        p = _state_dir(root) / "events.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = dict(rec)
        rec.setdefault("ts", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass


def _code_to_gm(code: str) -> str:
    c = str(code).split("_")[0].zfill(6)
    return ("SHSE." if c[:1] in "569" else "SZSE.") + c


def _gm_to_code(symbol: str) -> str:
    s = str(symbol or "")
    return s.split(".")[-1].zfill(6) if s else ""


def _field(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def parse_positions(raw) -> dict:
    out = {}
    if not raw:
        return out
    for p in (raw if isinstance(raw, (list, tuple)) else [raw]):
        sym = _field(p, "symbol")
        if not sym:
            continue
        qty = int(_num(_field(p, "volume", 0)) or 0)
        if qty <= 0:
            continue
        code = _gm_to_code(sym)
        out[code] = {
            "qty": qty,
            "available": int(_num(_field(p, "available", 0)) or 0),
            "vwap": _num(_field(p, "vwap")) or 0.0,
            "symbol": str(sym),
        }
    return out


CAPITAL_OK = "ok"
CAPITAL_ZERO = "zero"
CAPITAL_UNKNOWN = "unknown"
CAPITAL_ERROR = "error"


def parse_cash(raw) -> dict:
    """解析账户现金/净资产；**不把未识别 schema 静默转成 0**。

    返回 {available, nav, schema_ok, reason}：
      · 数字（含 0）或 dict 中 available/available_cash/cash 为数值且 >=0 → schema_ok=True；
      · dict 缺上述字段 / 值不可解析 / 对象 schema 未识别 → available=None, schema_ok=False；
      · nav/account_nav 仅接受 >0，否则 None（不把 nav=0 当有效净资产）。
    """
    if raw is None:
        return {"available": None, "nav": None, "schema_ok": False, "reason": "cash_none"}
    if not isinstance(raw, dict):
        v = _num(raw)
        if v is not None and v >= 0:
            return {"available": v, "nav": None, "schema_ok": True, "reason": "ok"}
        return {"available": None, "nav": None, "schema_ok": False,
                "reason": "cash_unrecognized"}
    avail = None
    reason = "available_missing"
    for k in ("available", "available_cash", "cash"):
        if k in raw:
            v = _num(raw.get(k))
            if v is not None and v >= 0:
                avail = v
                reason = "ok"
                break
            reason = "available_invalid"
    nav = None
    for k in ("nav", "account_nav"):
        if k in raw:
            v = _num(raw.get(k))
            if v is not None and v > 0:
                nav = v
                break
    return {"available": avail, "nav": nav,
            "schema_ok": bool(avail is not None),
            "reason": reason if avail is None else "ok"}


def compute_total_capital(cash: dict, positions: dict, prices: dict):
    """总资金 = 有效 nav；否则 可用现金 + 持仓市值。

    ⚠️ 2026-12-29：cash.available 缺失/未识别时返回 None（未知），**不再用 `or 0.0`
    静默造出真实 0**；调用方必须区分 None 与 0.0。
    """
    nav = _num(cash.get("nav"))
    if nav and nav > 0:
        return float(nav)
    avail = _num(cash.get("available"))
    if avail is None:
        return None
    mv = 0.0
    for code, p in (positions or {}).items():
        px = _num((prices or {}).get(code)) or _num(p.get("vwap")) or 0.0
        mv += px * int(p.get("qty", 0) or 0)
    return float(avail + mv)


def _capital_status_of(cash, positions, prices, total):
    """返回 (capital_status, capital_reason)。

    语义四态：ok（字段可解析且总资金>0）/ zero（真实零资金）/ unknown（schema 未知）/
    error（由调用方处理查询异常）。持仓无法估值时按 unknown，不误判成 zero。
    """
    avail = _num((cash or {}).get("available"))
    if not (cash or {}).get("schema_ok") or avail is None:
        return CAPITAL_UNKNOWN, str((cash or {}).get("reason") or "cash_schema_unrecognized")
    if total is not None and total > 0:
        return CAPITAL_OK, "ok"
    if positions:
        return CAPITAL_UNKNOWN, "positions_unvalued"
    if total == 0 and avail == 0:
        return CAPITAL_ZERO, "total_capital_zero"
    return CAPITAL_UNKNOWN, "total_capital_unavailable"


def _account_snapshot(context):
    try:
        acct = _sdk_call("account", context.account)
        raw_cash = _field(acct, "cash")
        raw_cash = raw_cash() if callable(raw_cash) else raw_cash
        cash = parse_cash(raw_cash)
        raw_pos = _field(acct, "positions")
        raw_pos = raw_pos() if callable(raw_pos) else raw_pos
        positions = parse_positions(raw_pos)
        prices = {}
        if positions:
            try:
                prices = _get_prices([p["symbol"] for p in positions.values()])
            except Exception:
                prices = {}
        total_raw = compute_total_capital(cash, positions, prices)
        status, reason = _capital_status_of(cash, positions, prices, total_raw)
        total = total_raw if status in (CAPITAL_OK, CAPITAL_ZERO) else None
        return {"ok": True, "cash": cash, "positions": positions, "prices": prices,
                "total_capital": total,
                "capital_status": status, "capital_reason": reason,
                "capital_ok": bool(status == CAPITAL_OK)}
    except Exception as e:
        err = "%s:%s" % (type(e).__name__, str(e)[:160])
        _log("[mw] account snapshot failed: %s" % err)
        return {"ok": False, "error": err, "cash": {"available": None, "nav": None},
                "positions": {}, "prices": {}, "total_capital": None,
                "capital_status": CAPITAL_ERROR, "capital_reason": err,
                "capital_ok": False}


def _account_status_fields(snap):
    """live_status 的账户/资金字段：区分真实零、未知、查询失败，绝不把未知写 0。"""
    if snap.get("ok"):
        total = _num(snap.get("total_capital"))
        return {
            "account_ok": True,
            "capital_status": snap.get("capital_status") or CAPITAL_UNKNOWN,
            "capital_reason": snap.get("capital_reason") or "",
            "capital_ok": bool(snap.get("capital_ok")),
            "total_capital": round(float(total), 2) if total is not None else None,
            "cash": snap.get("cash"),
            "positions": {c: {"qty": p.get("qty"), "available": p.get("available")}
                          for c, p in (snap.get("positions") or {}).items()},
        }
    return {
        "account_ok": False,
        "capital_status": snap.get("capital_status") or CAPITAL_ERROR,
        "capital_reason": snap.get("capital_reason") or snap.get("error") or "account_snapshot_failed",
        "capital_ok": False,
        "total_capital": None,
        "cash": {"available": None, "nav": None},
        "positions": {},
    }


def _get_prices(symbols):
    syms = []
    for s in symbols or []:
        s = str(s)
        if s:
            syms.append(s if "." in s else _code_to_gm(s))
    if not syms:
        return {}
    raw = _sdk_call("current", _partial(current, symbols=syms))
    out = {}
    rows = raw if isinstance(raw, (list, tuple)) else ([raw] if raw else [])
    for r in rows:
        sym = str(_field(r, "symbol") or "")
        code = _gm_to_code(sym)
        px = _num(_field(r, "price"))
        if px is None:
            px = _num(_field(r, "last"))
        if code and px and px > 0:
            out[code] = px
    return out


def _place_order(context, code: str, side: str, qty: int, now, reason: str = "", limit_price=None):
    if int(qty) <= 0:
        return False, None, "qty<=0"
    sym = _code_to_gm(code)
    if side == "BUY" and limit_price is not None and _num(limit_price):
        otype, extra = "LIMIT", {"order_type": OrderType_Limit, "price": round(float(limit_price), 2)}
    else:
        otype, extra = "MARKET", {"order_type": OrderType_Market}
    kwargs = dict(symbol=sym, volume=int(qty),
                  side=OrderSide_Buy if side == "BUY" else OrderSide_Sell,
                  position_effect=PositionEffect_Open if side == "BUY" else PositionEffect_Close,
                  **extra)
    try:
        raw = _sdk_call("order_volume", _partial(order_volume, **kwargs))
        _append_event({"event": "order", "strategy_id": STRATEGY_ID, "code": code,
                       "symbol": sym, "side": side, "qty": int(qty),
                       "order_type": otype, "limit_price": limit_price, "reason": reason,
                       "now": str(now), "raw": raw})
        _log("[mw] ORDER %s %s qty=%s (%s) raw=%s" % (side, code, qty, reason, str(raw)[:200]))
        return True, raw, ""
    except Exception as e:
        err = "%s:%s" % (type(e).__name__, str(e)[:160])
        _append_event({"event": "order_error", "strategy_id": STRATEGY_ID, "code": code,
                       "side": side, "qty": int(qty), "error": err, "now": str(now)})
        _log("[mw] ORDER ERROR %s %s qty=%s: %s" % (side, code, qty, err))
        return False, None, err


def _subscribe_codes(codes):
    syms = [_code_to_gm(c) for c in (codes or []) if c]
    if not syms:
        return
    try:
        subscribe(symbols=syms, frequency="60s", count=1,
                  fields="symbol,eob,open,high,low,close,volume,amount")
    except Exception as e:
        _log("[mw] subscribe failed %s: %s" % (syms, str(e)[:120]))


def _closes_through(code, today):
    fp = Path(DAILY_DIR_DEFAULT) / ("%s.json" % str(code).zfill(6))
    try:
        rows = (json.loads(fp.read_text(encoding="utf-8")).get("rows") or [])
    except Exception:
        return None
    out = []
    for r in rows:
        dt = str(r.get("date", ""))[:10]
        if dt and dt <= str(today)[:10]:
            c = _num(r.get("close"))
            if c is not None:
                out.append(c)
    return out or None


def _update_followup_store(payload: dict):
    sdir = _state_dir()
    fdir = sdir / "followup"
    fdir.mkdir(parents=True, exist_ok=True)
    date = str(payload.get("date") or "")[:10]
    if not date:
        return
    _write_json(fdir / f"{date}.json", payload)
    _write_json(fdir / "latest.json", payload)
    idx = _read_json(fdir / "index.json", None)
    if isinstance(idx, dict):
        dates = [str(x) for x in (idx.get("dates") or [])]
    elif isinstance(idx, list):
        dates = [str(x) for x in idx]
    else:
        dates = []
    if date not in dates:
        dates.append(date)
    dates = sorted(set(dates))
    _write_json(fdir / "index.json", {
        "schema": "main-wave-followup-index.v1",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "dates": dates,
        "latest": dates[-1] if dates else None,
    })


def execute_open_orders(context, now):
    today = str(now)[:10]
    sdir = _state_dir()
    pfp = sdir / "pending.json"
    pending = _read_json(pfp) or {}
    if not pending:
        _append_event({"event": "open_no_pending", "date": today})
        return {"ok": True, "skipped": "no_pending"}
    if pending.get("consumed_on") == today:
        return {"ok": True, "skipped": "already_consumed"}
    try:
        gen = str(pending.get("generated_on") or "")[:10]
        if gen and gen > today:
            _append_event({"event": "open_skip_future_pending", "date": today, "generated_on": gen})
            return {"ok": True, "skipped": "future_pending"}
        if gen:
            d0 = datetime.strptime(gen, "%Y-%m-%d")
            d1 = datetime.strptime(today, "%Y-%m-%d")
            if (d1 - d0).days > 10:
                pending["consumed_on"] = today
                pending["skip_reason"] = "pending_expired"
                _write_json(pfp, pending)
                _append_event({"event": "open_skip_expired", "date": today, "generated_on": gen})
                return {"ok": True, "skipped": "expired"}
    except Exception:
        pass

    snap = _account_snapshot(context)
    if not snap.get("ok"):
        cap_reason = snap.get("capital_reason") or snap.get("error") or "account_snapshot_failed"
        _append_event({"event": "open_abort_account", "date": today,
                       "error": snap.get("error"),
                       "capital_status": snap.get("capital_status", CAPITAL_ERROR),
                       "capital_reason": cap_reason})
        if pending.get("buy"):
            _append_event({"event": "buy_abort_capital", "date": today,
                           "total_capital": None, "cash_available": None,
                           "capital_status": CAPITAL_ERROR, "capital_reason": cap_reason,
                           "codes": [str(s.get("code", "")).split("_")[0]
                                     for s in (pending.get("buy") or [])],
                           "sold": []})
        return {"ok": False, "error": "account_snapshot_failed",
                "capital_status": CAPITAL_ERROR, "capital_reason": cap_reason,
                "buy_aborted": bool(pending.get("buy"))}
    positions = dict(snap["positions"])
    cash = snap["cash"]
    avail = _num(cash.get("available"))
    cap_status = snap.get("capital_status") or CAPITAL_UNKNOWN
    cap_reason = snap.get("capital_reason") or ""
    cap_ok = bool(snap.get("capital_ok"))

    # 先卖后买：纯卖/卖腿不受买入资金状态影响（2026-12-29 修复：原实现在
    # avail is None 时提前 return，连卖出都跳过）。
    sold_codes = set()
    for code in [str(x).split("_")[0] for x in (pending.get("sell") or [])]:
        pos = positions.get(code)
        if not pos or int(pos.get("available", 0)) <= 0:
            _append_event({"event": "sell_skip_no_available", "date": today, "code": code,
                           "held": bool(pos)})
            continue
        ok, raw, err = _place_order(context, code, "SELL", int(pos["available"]), now, reason="pending_sell")
        if ok:
            sold_codes.add(code)

    result = {"ok": True, "sold": sorted(sold_codes), "bought": [], "skipped": [],
              "capital_status": cap_status, "capital_reason": cap_reason,
              "capital_ok": cap_ok}
    buys = pending.get("buy") or []
    held_after_sell = {c: p for c, p in positions.items() if c not in sold_codes}

    if buys:
        # 资金不可交易（真实零 / schema 未知 / 查询失败）→ 禁止买入、不消费 pending 买项、
        # 不写虚假的 open_executed。纯卖腿已在上面处理；若卖腿已成交，只从 pending.sell
        # 移除已卖代码，pending.buy 原样保留等待资金恢复后重试。
        if not cap_ok or cap_status != CAPITAL_OK:
            codes = [str(s.get("code", "")).split("_")[0] for s in buys]
            result["ok"] = False
            result["error"] = "capital_" + str(cap_status or CAPITAL_UNKNOWN)
            result["buy_aborted"] = True
            result["skipped"].append("buy_abort_capital:" + str(cap_status or CAPITAL_UNKNOWN))
            _append_event({"event": "buy_abort_capital", "date": today,
                           "total_capital": snap.get("total_capital"),
                           "cash_available": avail,
                           "capital_status": cap_status,
                           "capital_reason": cap_reason,
                           "codes": codes, "sold": sorted(sold_codes)})
            if sold_codes:
                pending["sell"] = [c for c in (pending.get("sell") or [])
                                   if str(c).split("_")[0] not in sold_codes]
                _write_json(pfp, pending)
            return result

        prices = {}
        if len(held_after_sell) < MAX_SLOTS:
            codes = [str(s.get("code", "")).split("_")[0] for s in buys]
            prices = _get_prices(codes)
            total_cap = snap.get("total_capital")
            if total_cap is None or total_cap <= 0:
                # 理论上 cap_ok=True 已保证 >0；兜底仍走中止语义，不消费买队列。
                result["ok"] = False
                result["error"] = "capital_zero"
                result["buy_aborted"] = True
                result["skipped"].append("buy_abort_capital:zero")
                _append_event({"event": "buy_abort_capital", "date": today,
                               "total_capital": snap.get("total_capital"),
                               "cash_available": avail,
                               "capital_status": CAPITAL_ZERO,
                               "capital_reason": "total_capital_unavailable",
                               "codes": codes, "sold": sorted(sold_codes)})
                if sold_codes:
                    pending["sell"] = [c for c in (pending.get("sell") or [])
                                       if str(c).split("_")[0] not in sold_codes]
                    _write_json(pfp, pending)
                return result
            ledger = _read_json(sdir / "slot_ledger.json") or {"entries": []}
            used_slots = {}
            for ent in (ledger.get("entries") or []):
                c = str(ent.get("code", "")).split("_")[0]
                if c in held_after_sell and ent.get("slot"):
                    used_slots[c] = int(ent["slot"])
            free_slots = [s for s in range(1, MAX_SLOTS + 1)
                          if s not in set(used_slots.values())]
            placed = set(held_after_sell.keys())
            budget_cap = total_cap * float(SLOT_PCT)
            for s in buys:
                if not free_slots:
                    break
                code = str(s.get("code", "")).split("_")[0]
                if not code or code in placed:
                    result["skipped"].append(code)
                    continue
                px = _num(prices.get(code))
                if not px or px <= 0:
                    result["skipped"].append(code)
                    continue
                slot = free_slots[0]
                limit_price = round(px * (1.0 + PRICE_PROTECT_PCT), 2)
                budget = min(budget_cap, avail if avail is not None else budget_cap)
                qty = int(math.floor(budget / (limit_price * (1.0 + FEE_BUY)) / 100.0)) * 100
                if qty <= 0:
                    result["skipped"].append(code)
                    continue
                amount = qty * limit_price
                fee = amount * FEE_BUY
                total_cost = amount + fee
                while qty >= 100 and total_cost > budget_cap + 0.01:
                    qty -= 100
                    amount = qty * limit_price
                    fee = amount * FEE_BUY
                    total_cost = amount + fee
                if qty <= 0:
                    result["skipped"].append(code)
                    continue
                ok, raw, err = _place_order(
                    context, code, "BUY", qty, now,
                    reason="slot=%d spread=%s dd=%s" % (slot, s.get("pre_spread_min5_pct"), s.get("dd_from_peak_pct")),
                    limit_price=limit_price)
                if not ok:
                    result["skipped"].append(code)
                    continue
                free_slots.pop(0)
                placed.add(code)
                result["bought"].append({"code": code, "slot": slot, "qty": qty, "price": limit_price,
                                         "amount": round(amount, 2), "fee": round(fee, 2),
                                         "total_cost": round(total_cost, 2),
                                         "pct_of_total": round(total_cost / total_cap * 100.0, 2)})
                _subscribe_codes([code])
                ledger.setdefault("entries", []).append({
                    "date": today, "code": code, "slot": slot, "board": s.get("board", ""),
                    "name": s.get("name", ""), "qty": qty, "price": limit_price,
                    "amount": round(amount, 2), "fee": round(fee, 2),
                    "total_cost": round(total_cost, 2), "total_capital": round(total_cap, 2),
                    "budget_cap_20pct": round(budget_cap, 2),
                    "pct_of_total": round(total_cost / total_cap * 100.0, 2),
                    "strategy": "main", "strategy_id": STRATEGY_ID,
                })
                if avail is not None:
                    avail -= total_cost
            _write_json(sdir / "slot_ledger.json", ledger)

    # 纯卖队列（或买腿已走完/卖腿+有效资金）→ 按既有语义消费 pending 并写 open_executed。
    pending["consumed_on"] = today
    pending["executed_at"] = str(now)
    pending["execution"] = {
        "sold": result["sold"],
        "bought": [{"code": o["code"], "slot": o["slot"], "qty": o["qty"],
                    "amount": o["amount"], "pct_of_total": o["pct_of_total"]} for o in result["bought"]],
        "skipped": result["skipped"],
    }
    _write_json(pfp, pending)
    _append_event({"event": "open_executed", "date": today, "result": pending["execution"]})
    _log("[mw] open executed: sold=%s bought=%s skipped=%s" % (
        result["sold"], [(o["code"], o["slot"], o["qty"]) for o in result["bought"]], result["skipped"]))
    return result

def _last_closed_scan_date(today: str) -> str:
    """取最近一个已收盘交易日（优先 scan_latest.as_of，其次 pending.generated_on）。"""
    sdir = _state_dir()
    scan = _read_json(sdir / "scan_latest.json") or {}
    pending = _read_json(sdir / "pending.json") or {}
    for d in (str(scan.get("as_of") or "")[:10], str(pending.get("generated_on") or "")[:10]):
        if d and d < str(today)[:10]:
            return d
    return ""


def _repair_pending_for_open(context, now):
    """2026-12-30 owner：重启策略时若处于开盘前/买入窗口内且昨日 pending 尚未消费，
    按当前代码重新扫描上一收盘日并重建 pending（避免新代码改动不生效、沿旧口径空队列开盘）。"""
    today = str(now)[:10]
    try:
        if now.weekday() >= 5:
            return {"ok": False, "reason": "weekend"}
        if now.time() > BUY_WINDOW[1]:
            return {"ok": False, "reason": "after_buy_window"}
    except Exception:
        return {"ok": False, "reason": "bad_now"}
    sdir = _state_dir()
    pending = _read_json(sdir / "pending.json") or {}
    if pending.get("consumed_on"):
        return {"ok": False, "reason": "already_consumed"}
    last = _last_closed_scan_date(today)
    if not last:
        return {"ok": False, "reason": "no_prev_scan"}
    prev_dt = datetime.strptime(last, "%Y-%m-%d").replace(hour=15, minute=35, second=0, microsecond=0)
    _log("[mw] 启动修复：按当前代码重扫 %s 收盘并重建 pending（旧队列 %s buy=%d）" % (
        last, pending.get("generated_on"), len(pending.get("buy") or [])))
    r = run_daily_scan(context, prev_dt)
    _append_event({"event": "startup_pending_repair", "date": today, "scan_as_of": last,
                   "ok": bool(r.get("ok")), "reason": r.get("reason"),
                   "old_pending_on": pending.get("generated_on"),
                   "old_buy_n": len(pending.get("buy") or [])})
    return r


def run_daily_scan(context, now):
    today = str(now)[:10]
    sdir = _state_dir()
    try:
        res = run_scan(today, daily_dir=DAILY_DIR_DEFAULT)
    except Exception as e:
        _append_event({"event": "scan_error", "date": today, "error": "%s:%s" % (type(e).__name__, str(e)[:160])})
        _log("[mw] scan error: %s" % e)
        return {"ok": False, "reason": "scan_error"}
    used = str(res.get("as_of") or "")
    if used != today:
        _append_event({"event": "scan_stale", "date": today, "cache_as_of": used,
                       "diagnostics": res.get("diagnostics")})
        _log("[mw] scan stale: cache_as_of=%s != today=%s" % (used, today))
        return {"ok": False, "reason": "cache_stale", "cache_as_of": used}
    _update_followup_store(res.get("followup") or {})
    comp = _num(res.get("comp"))
    comp_ok = bool(res.get("comp_ok"))
    gate_enabled = bool(res.get("comp_gate_enabled", COMP_GATE_ENABLED))
    sell_codes = []
    sell_reasons = {}
    try:
        snap = _account_snapshot(context)
        if snap.get("ok"):
            for code, pos in (snap.get("positions") or {}).items():
                if int(pos.get("qty", 0)) <= 0:
                    continue
                if gate_enabled and comp is not None and comp < float(COMP_ENTRY_MIN):
                    sell_codes.append(code); sell_reasons[code] = "comp_below_45"
                    continue
                closes = _closes_through(code, today)
                if closes and should_exit_ma10(closes):
                    sell_codes.append(code); sell_reasons[code] = "break_ma10"
    except Exception:
        pass
    pending = {
        "generated_on": today,
        "generated_at": str(now),
        "consumed_on": None,
        "buy": res.get("signals") or [],
        "sell": sell_codes,
        "sell_reasons": sell_reasons,
        "comp": comp,
        "comp_ok": comp_ok,
        "comp_gate_enabled": gate_enabled,
        "gate": res.get("gate"),
        "diagnostics": res.get("diagnostics") or {},
        "strategy_version": res.get("version") or VERSION,
    }
    _write_json(sdir / "pending.json", pending)
    scan_latest = {k: v for k, v in res.items() if k != "followup"}
    scan_latest["followup_summary"] = {k: (res.get("followup") or {}).get(k) for k in (
        "date", "pool_stocks", "signal_n", "comp", "comp_ok", "comp_gate_enabled",
        "gate", "universe_n", "trigger_n_today")}
    scan_latest["strategy_id"] = STRATEGY_ID
    _write_json(sdir / "scan_latest.json", scan_latest)
    # 2026-12-29 owner：买点满足第一时间推飞书（闸门关闭期间按可买推送；开启时 comp<45 也推送并标注）
    try:
        from core.main_wave_alert import push_buy_signals
        _push = push_buy_signals(
            (res.get("followup") or {}).get("stocks") or [],
            date=today, comp=comp, comp_ok=comp_ok, gate=res.get("gate"),
            pending_codes=[str(x.get("code") or "") for x in (pending.get("buy") or [])],
            generated_at=str(res.get("generated_at") or ""), gate_enabled=gate_enabled)
        if _push.get("sent"):
            _append_event({"event": "feishu_buy_pushed", "date": today,
                           "codes": _push.get("new_codes") or _push.get("codes")})
        elif _push.get("reason") not in ("no_buy_signal", "already_pushed", None):
            _append_event({"event": "feishu_buy_push_error", "date": today,
                           "codes": _push.get("new_codes") or [],
                           "error": str(_push.get("error") or _push.get("reason") or "")[:200]})
    except Exception as _fe:
        try:
            _append_event({"event": "feishu_buy_push_error", "date": today,
                           "error": "%s:%s" % (type(_fe).__name__, str(_fe)[:160])})
        except Exception:
            pass
    _append_event({"event": "scan_ok", "date": today, "signals": [s.get("code") for s in pending["buy"]],
                   "pending_sell": sell_codes, "sell_reasons": sell_reasons,
                   "comp": comp, "comp_ok": comp_ok, "diagnostics": pending["diagnostics"]})
    _log("[mw] scan ok %s: signals=%s pending_sell=%s comp=%s gate=%s diag=%s" % (
        today, [s.get("code") for s in pending["buy"]], sell_codes, comp, pending["gate"],
        pending["diagnostics"]))
    return {"ok": True, "signals": len(pending["buy"]), "pending_sell": sell_codes}


def _phase_label(now) -> str:
    try:
        wd = now.weekday(); t = now.time()
    except Exception:
        return "unknown"
    if wd >= 5:
        return "周末/非交易日"
    if t < dtime(9, 30):
        return "盘前等待开盘"
    if dtime(9, 30) <= t <= dtime(9, 45):
        return "开盘执行窗口(先卖后买)"
    if dtime(9, 45) < t < dtime(15, 35):
        return "盘中持有/等待收盘确认"
    if dtime(15, 35) <= t <= dtime(17, 5):
        return "收盘扫描窗口"
    return "已收盘(等待下一交易日)"


def _state_brief():
    sdir = _state_dir()
    pending = _read_json(sdir / "pending.json") or {}
    scan = _read_json(sdir / "scan_latest.json") or {}
    live = _read_json(sdir / "live_status.json") or {}
    return {
        "pending_buy": len(pending.get("buy") or []),
        "pending_sell": len(pending.get("sell") or []),
        "last_scan_as_of": scan.get("as_of"),
        "positions_n": len(live.get("positions") or {}),
        "total_capital": live.get("total_capital"),
    }


def _heartbeat_loop(stop_event, context):
    while not stop_event.wait(float(HEARTBEAT_SEC)):
        try:
            now = datetime.now()
            b = _state_brief()
            _write_json(_state_dir() / "heartbeat.json", {
                "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                "phase": _phase_label(now), "version": VERSION,
                "strategy_id": STRATEGY_ID, "running": True,
                "pending_buy": b["pending_buy"], "pending_sell": b["pending_sell"],
                "last_scan_as_of": b["last_scan_as_of"],
            })
            _log("[mw] HB %s 运行中 | 阶段=%s | 待买=%d 待卖=%d | last_scan=%s | 持仓=%s | 资金=%s" % (
                now.strftime("%H:%M:%S"), _phase_label(now), b["pending_buy"], b["pending_sell"],
                b["last_scan_as_of"] or "-", b["positions_n"], b["total_capital"] if b["total_capital"] is not None else "-"))
        except Exception as e:
            try:
                _log("[mw] HB 异常: %s" % str(e)[:80])
            except Exception:
                pass


def _start_heartbeat(context):
    global _HB_STOP, _HB_THREAD
    with _HB_LOCK:
        if _HB_STOP is not None:
            try:
                _HB_STOP.set()
            except Exception:
                pass
        stop = threading.Event()
        th = threading.Thread(target=_heartbeat_loop, args=(stop, context),
                              name="mw-heartbeat", daemon=True)
        th.start()
        _HB_STOP, _HB_THREAD = stop, th


def _sched_scan(context):
    try:
        if getattr(context, "_mw_disabled", False):
            return
        now = getattr(context, "now", None) or datetime.now()
        today = str(now)[:10]
        if getattr(context, "_mw_scan_done_today", None) == today:
            return
        _log("[mw] SCHED_SCAN 触发 %s（主升浪全市场扫描，约 50s）" % now.strftime("%H:%M:%S"))
        r = run_daily_scan(context, now)
        if r.get("ok"):
            context._mw_scan_done_today = today
    except Exception as e:
        _append_event({"event": "sched_scan_error", "error": "%s:%s" % (type(e).__name__, str(e)[:160])})
        _log("[mw] SCHED_SCAN 异常: %s" % str(e)[:160])


def init(context):
    _log("[mw] init %s strategy_id=%s root=%s" % (VERSION, STRATEGY_ID, str(DEFAULT_ROOT)))
    context._mw_date = None
    context._mw_executed_today = None
    context._mw_scan_done_today = None
    context._mw_scan_tried = set()
    context._mw_disabled = False
    context._mw_last_status = None
    try:
        if getattr(context, "mode", None) == MODE_BACKTEST:
            context._mw_disabled = True
            _log("[mw] backtest mode detected -> disabled (研究回测走离线脚本)")
            _append_event({"event": "init_disabled_backtest"})
            return
    except Exception:
        pass
    try:
        os.makedirs(_state_dir(), exist_ok=True)
    except Exception:
        pass
    _log("[mw] 配置: 主升浪V0.8式放量突破→缩量回踩→站上MA5/10 + 质量(粘合<=6%%,回撤-8~-25%%) + comp闸门=%s | 5槽x20%% | 买 09:30-09:45 | 收盘扫描 15:35/16:05/16:35/17:05 | 卖: 收盘破MA10%s次日开盘" % (
        "开启(comp>=45)" if COMP_GATE_ENABLED else "临时关闭(前向验证)",
        " 或 comp<45" if COMP_GATE_ENABLED else ""))
    try:
        subscribe(symbols=[BENCH_SYMBOL], frequency="60s", count=1,
                  fields="symbol,eob,open,high,low,close,volume,amount")
    except Exception as e:
        _log("[mw] 订阅基准失败: %s" % e)
    try:
        snap = _account_snapshot(context)
        pos = snap.get("positions") or {}
        if snap.get("ok") and pos:
            _subscribe_codes(list(pos.keys()))
        _init_now = getattr(context, "now", None) or datetime.now()
        _af = _account_status_fields(snap)
        _write_json(_state_dir() / "live_status.json", {
            "ts": str(_init_now), "date": str(_init_now)[:10], "version": VERSION,
            "strategy_id": STRATEGY_ID, "phase": _phase_label(_init_now),
            **_af,
            "scan_done": None, "executed_today": None,
        })
        if snap.get("ok"):
            _av = _num((snap.get("cash") or {}).get("available"))
            _log("[mw] 账户就绪: 总资金=%s 可用现金=%s 持仓=%d只 %s 资金状态=%s(%s)" % (
                _af.get("total_capital") if _af.get("total_capital") is not None else "未知",
                _av if _av is not None else "未知",
                len(pos), list(pos.keys()),
                _af.get("capital_status"), _af.get("capital_reason")))
        else:
            _log("[mw] 账户读取失败(%s) - 开盘执行时会重试；期间不会下单" % snap.get("error"))
    except Exception as e:
        _log("[mw] 账户初始化异常: %s" % str(e)[:160])
    _append_event({"event": "init", "version": VERSION, "strategy_id": STRATEGY_ID})
    try:
        for hh, mm in SCAN_SLOTS:
            schedule(schedule_func=_sched_scan, date_rule="1d", time_rule="%02d:%02d:00" % (hh, mm))
    except Exception as e:
        _append_event({"event": "schedule_error", "error": str(e)[:160]})
        _log("[mw] 注册定时扫描失败(on_bar 收盘兜底): %s" % str(e)[:160])
    # 2026-12-30 owner：重启时处于开盘前/买入窗口内 → 用当前代码重扫上一收盘日重建 pending
    try:
        _now_rep = getattr(context, "now", None) or datetime.now()
        if hasattr(_now_rep, "time") and dtime(15, 35) > _now_rep.time():
            _repair_pending_for_open(context, _now_rep)
    except Exception as e:
        _log("[mw] startup pending repair skipped: %s" % str(e)[:160])
    try:
        _now = getattr(context, "now", None) or datetime.now()
        if hasattr(_now, "time") and _now.time() >= dtime(15, 35) and _now.weekday() < 5:
            _log("[mw] 启动时间在收盘后，立即补扫当日数据 ...")
            r = run_daily_scan(context, _now)
            if r.get("ok"):
                context._mw_scan_done_today = str(_now)[:10]
    except Exception as e:
        _log("[mw] init scan skipped: %s" % e)
    _start_heartbeat(context)
    try:
        _hb_now = datetime.now()
        _write_json(_state_dir() / "heartbeat.json", {
            "ts": _hb_now.strftime("%Y-%m-%d %H:%M:%S"),
            "phase": _phase_label(_hb_now), "version": VERSION,
            "strategy_id": STRATEGY_ID, "running": True,
        })
    except Exception:
        pass
    _log("[mw] 启动完成: 主升浪策略运行中（阶段=%s）" % _phase_label(datetime.now()))


def on_bar(context, bars):
    if getattr(context, "_mw_disabled", False):
        return
    try:
        now = getattr(context, "now", None) or datetime.now()
        today = str(now)[:10]
        t = now.time()
        if getattr(context, "_mw_date", None) != today:
            context._mw_date = today
            context._mw_executed_today = None
            context._mw_scan_done_today = None
            context._mw_scan_tried = set()
            _append_event({"event": "date_reset", "date": today})
        if t < dtime(9, 30):
            return
        if BUY_WINDOW[0] <= t <= BUY_WINDOW[1] and context._mw_executed_today != today:
            # 进入执行前先标记，防异常/重入重复下单；仅当 execute_open_orders 明确返回
            # 「未发起买入的安全中止」时复位，让同一买入窗口后续 bar 资金恢复后可重试。
            context._mw_executed_today = today
            try:
                _r = execute_open_orders(context, now)
                if isinstance(_r, dict) and (
                        _r.get("buy_aborted") is True
                        or _r.get("error") == "account_snapshot_failed"):
                    context._mw_executed_today = None
                    _append_event({"event": "open_retry_allowed", "date": today,
                                   "reason": _r.get("error") or "buy_aborted",
                                   "capital_status": _r.get("capital_status"),
                                   "capital_reason": _r.get("capital_reason"),
                                   "now": str(now)})
            except Exception as e:
                # 未知异常可能已部分下单：保持 _mw_executed_today=today（保守中止，不盲目复位）
                _append_event({"event": "open_exec_error", "date": today, "error": str(e)[:200]})
                _log("[mw] open exec error: %s" % e)
        if context._mw_scan_done_today != today and t >= dtime(15, 5):
            for hh, mm in SCAN_SLOTS:
                slot = "%02d:%02d" % (hh, mm)
                if t < dtime(hh, mm) or slot in context._mw_scan_tried:
                    continue
                context._mw_scan_tried.add(slot)
                try:
                    r = run_daily_scan(context, now)
                    if r.get("ok"):
                        context._mw_scan_done_today = today
                    break
                except Exception as e:
                    _append_event({"event": "scan_slot_error", "date": today, "slot": slot,
                                   "error": str(e)[:200]})
        try:
            last = getattr(context, "_mw_last_status", None)
            if last is None or (now - last).total_seconds() >= 60:
                context._mw_last_status = now
                snap = _account_snapshot(context)
                _af = _account_status_fields(snap)
                status = {
                    "ts": str(now), "date": today, "version": VERSION,
                    "strategy_id": STRATEGY_ID, "phase": _phase_label(now),
                    **_af,
                    "scan_done": context._mw_scan_done_today,
                    "executed_today": context._mw_executed_today,
                }
                _write_json(_state_dir() / "live_status.json", status)
                b = _state_brief()
                _av = _num((status.get("cash") or {}).get("available"))
                _log("[mw] RUN %s 运行中 | 阶段=%s | 总资金=%s 可用=%s 资金=%s(%s) 持仓=%d/%d %s | scan_today=%s exec_today=%s | 待买=%d 待卖=%d" % (
                    now.strftime("%H:%M:%S"), status["phase"],
                    status["total_capital"] if status["total_capital"] is not None else "-",
                    _av if _av is not None else "-",
                    status.get("capital_status"), status.get("capital_reason"),
                    len(status["positions"]), MAX_SLOTS, list(status["positions"].keys()),
                    status["scan_done"] or "-", status["executed_today"] or "-",
                    b["pending_buy"], b["pending_sell"]))
        except Exception:
            pass
    except Exception as e:
        _log("[mw] on_bar error: %s: %s" % (type(e).__name__, str(e)[:160]))


def on_order_status(context, order):
    try:
        sym = _field(order, "symbol")
        code = _gm_to_code(sym)
        status = _field(order, "status")
        side = _field(order, "side")
        vol = _field(order, "volume")
        price = _field(order, "filled_vwap") or _field(order, "vwap") or 0
        side_s = "BUY" if side == 1 else ("SELL" if side == 2 else str(side))
        _append_event({"event": "order_status", "code": code, "symbol": sym, "side": side_s,
                       "status": status, "volume": vol, "price": price,
                       "order_id": _field(order, "id") or _field(order, "order_id")})
        _log("[mw] ORDER_STATUS %s %s status=%s vol=%s px=%s" % (code, side_s, status, vol, price))
    except Exception as e:
        _log("[mw] on_order_status error: %s" % e)


def on_backtest_finished(context, indicator):
    _append_event({"event": "backtest_finished", "indicator": indicator})
    _log("[mw] backtest finished")


__all__ = ["init", "on_bar", "on_order_status", "on_backtest_finished",
           "execute_open_orders", "run_daily_scan",
           "parse_positions", "parse_cash", "compute_total_capital",
           "STRATEGY_ID", "MAX_SLOTS", "SLOT_PCT", "VERSION"]
