# -*- coding: utf-8 -*-
"""gm_main_sector_rotation.py — 板块轮动×首次站上5日线 策略的掘金入口（新 ID 专用）。

部署壳：C:\\Users\\Lenovo\\.gszq\\projects\\842bcd59-013d-11f2-a35e-98fa9b8df5e7\\main.py
        → importlib 加载本文件（业务代码唯一真源在 E:\\superTrader）。

流程（仅 MODE_LIVE 模拟盘；不下真实单）：
  T 日收盘（15:15/16:05/16:35/17:05 重试，直到本地日线缓存更新到当日）:
    · run_scan(as_of=T) 产出 Top5 板块 + 信号（10:00 之外不追）；
    · 持仓收盘跌破 MA5 的加入次日开盘卖出队列；
    · 信号与卖出队列写入 t_io/state/sector_rotation_ma5/pending.json。
  T+1 开盘（09:30~09:45 首根 60s bar）:
    · 先卖后买；主策略资金 5 个槽，每槽投入 <= 当日账户总资金的 20%（含买入费）；
    · 弱势区 comp<40：主策略停新开仓，改由防御子策略买避风港核心33（站上5日买，按涨幅排序，
      单独 20% 小预算、最多并发 1 只，v1.11 起按 20日波动率最低优先）；防御仓只在 comp>=40 次日开盘清仓，不做破5日止损；
    · 按策略信号顺序（板块排名→核心口径(pct60/20>=0.4)优先→当日涨幅→代码）依次占用空槽，
      股数按 100 股取整，剩余现金不足半槽不碎仓占位；
    · 买入用限价 = 现价×1.02，并按该限价计算股数（含费 <= 槽预算），保证每槽成本严格 <= 20% 总资金；
    · 槽位上限 5 个并发持仓，已持有代码不重复买。
  盘中（09:31~14:57，持仓 60s bar）:
    · 现价 < 前 4 日收盘均值（= 跌破 MA5 的等价阈值）→ 市价卖出可用数量（T+1 可用）；
    · 每只票当日只触发一次，卖单在途不重复发。
  收盘（15:05 后）:
    · 用本地日线缓存复核收盘破 MA5，未卖出的加入次日开盘卖出队列。

纪律：
  · 只读本地日线缓存 / watchlist；不修改 OSC 账本、事件桥、持仓、通知；
  · 状态与审计只写 t_io/state/sector_rotation_ma5/；
  · 任何数据缺失/缓存未更新/账户读取失败 → 当日不下买单（fail-closed），只记事件；
  · 不接回测模式（GM 回测会重放 bar；本策略的离线回测在 research 脚本里）。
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
# ⚠️ 不向 sys.path 前部插入 execution/auto 或 _gm（会遮蔽仓根 analysis 包，破坏同进程测试/审计）；
#    本模块只依赖仓根 strategies.*，用 append 追加仓根即可。
_ROOT_DIR = os.environ.get("SUPERTRADER_ROOT") or os.path.dirname(os.path.dirname(PROJECT_DIR))
if _ROOT_DIR not in sys.path:
    sys.path.append(_ROOT_DIR)

from strategies.sector_rotation_ma5 import (  # noqa: E402
    DEFAULT_CONFIG, DAILY_DIR_DEFAULT, WATCHLIST_DEFAULT,
    exit_on_close, intraday_exit_level, load_watchlist, plan_slot_orders, run_scan,
)

VERSION = "sector-rotation-gm-v1.13"
STRATEGY_ID = "842bcd59-013d-11f2-a35e-98fa9b8df5e7"
DEFAULT_ROOT = Path(os.environ.get("SUPERTRADER_ROOT", r"E:\superTrader"))
STATE_REL = Path("t_io") / "state" / "sector_rotation_ma5"
BENCH_SYMBOL = "SHSE.000001"
MAX_SLOTS = 5
SLOT_PCT = 0.20
SCAN_SLOTS = ((15, 15), (16, 5), (16, 35), (17, 5))
BUY_WINDOW = (dtime(9, 30), dtime(9, 45))
PRICE_PROTECT_PCT = 0.02   # 买入限价 = 现价×1.02；据此算股数，保证成交成本(含费)严格 <= 槽预算
HEARTBEAT_SEC = 60          # 非交易时段也每 60s 打印一次存活心跳
RUN_LOG_SEC = 60            # 交易时段每 60s 打印一次运行状态
_HB_LOCK = threading.Lock()
_HB_STOP = None
_HB_THREAD = None
EXIT_WINDOW = (dtime(9, 31), dtime(14, 57))
_SDK_TIMEOUT = 15.0
_SDK_POOL = _cfmod.ThreadPoolExecutor(max_workers=1, thread_name_prefix="srot-gm-sdk")


# ══════════════════════════════════════════════════════════════════════
# 基础工具
# ══════════════════════════════════════════════════════════════════════
def _log(msg):
    """GBK 安全 print（避免控制台编码异常打断策略回调）。"""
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
    """GM SDK 调用硬超时包装（与 gm_main 同型；超时弃池重建）。"""
    global _SDK_POOL
    fut = _SDK_POOL.submit(fn, *a, **k)
    try:
        return fut.result(timeout=_SDK_TIMEOUT)
    except _cfmod.TimeoutError:
        try:
            _SDK_POOL.shutdown(wait=False)
        except Exception:
            pass
        _SDK_POOL = _cfmod.ThreadPoolExecutor(max_workers=1, thread_name_prefix="srot-gm-sdk")
        raise TimeoutError("gm SDK %s timeout>%ss" % (desc, _SDK_TIMEOUT))


def _state_dir(root=None) -> Path:
    return Path(root or DEFAULT_ROOT) / STATE_REL


def _read_json(fp, default=None):
    try:
        return json.loads(Path(fp).read_text(encoding="utf-8"))
    except Exception:
        return default


def _ledger_strategy_by_code(sdir=None) -> dict:
    """从 slot_ledger 读取每个代码**最近一次买入**的策略标签（main / defense_weak）。

    防御子策略持仓需要：① 破5日不卖（ignore_ma5_exit）② comp>=40 次日开盘清仓；
    因此必须把策略归属写进账本并按代码最近一条记录识别。旧账本无 strategy 字段 → 默认 main。
    """
    sd = Path(sdir) if sdir is not None else _state_dir()
    ledger = _read_json(sd / "slot_ledger.json") or {"entries": []}
    out = {}
    for ent in (ledger.get("entries") or []):
        if not isinstance(ent, dict):
            continue
        c = str(ent.get("code", "")).split("_")[0]
        if c:
            out[c] = str(ent.get("strategy") or "main")
    return out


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


def _update_history_store(date: str, scan_payload: dict, pending_payload: dict, saved_at: str):
    """2026-12-29：把当日收盘扫描结果按日期归档，供 UI 选择日期复盘。
    写 t_io/state/sector_rotation_ma5/history/{YYYY-MM-DD}.json + index.json；
    同一天重新扫描覆盖当日档（幂等）。失败只记日志，不影响扫描/下单主流程。"""
    sdir = _state_dir()
    hdir = sdir / "history"
    hdir.mkdir(parents=True, exist_ok=True)
    date = str(date or "")[:10]
    if not date:
        return
    _write_json(hdir / f"{date}.json", {
        "schema": "sector-rotation-history.v1",
        "date": date,
        "saved_at": saved_at,
        "scan": scan_payload,
        "pending": pending_payload,
    })
    idx = _read_json(hdir / "index.json", None)
    dates = []
    if isinstance(idx, dict):
        dates = [str(x) for x in (idx.get("dates") or [])]
    elif isinstance(idx, list):
        dates = [str(x) for x in idx]
    if date not in dates:
        dates.append(date)
    dates = sorted(set(dates))
    _write_json(hdir / "index.json", {
        "schema": "sector-rotation-history-index.v1",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "dates": dates,
        "latest": dates[-1] if dates else None,
    })


def _append_event(rec, root=None):
    try:
        p = _state_dir(root) / "events.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = dict(rec)
        rec.setdefault("ts", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception as e:
        # 事件写失败不得触发订单或改变扫描业务结果；只用非递归日志留痕
        try:
            _log("[srot] event_append_error: %s: %s" % (type(e).__name__, str(e)[:120]))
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


# ══════════════════════════════════════════════════════════════════════
# 账户 / 行情解析（纯函数部分可离线单测）
# ══════════════════════════════════════════════════════════════════════
def parse_positions(raw) -> dict:
    """GM positions() → {code: {qty, available, vwap}}。"""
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


def parse_cash(raw) -> dict:
    """GM account.cash() → {available, nav}。"""
    if raw is None:
        return {"available": None, "nav": None}
    if not isinstance(raw, dict):
        v = _num(raw)
        return {"available": v, "nav": None}
    avail = None
    for k in ("available", "available_cash", "cash"):
        v = _num(raw.get(k))
        if v is not None:
            avail = v
            break
    nav = None
    for k in ("nav", "account_nav"):
        v = _num(raw.get(k))
        if v is not None and v > 0:
            nav = v
            break
    return {"available": avail, "nav": nav}


def compute_total_capital(cash: dict, positions: dict, prices: dict) -> float:
    """总资金 = 账户 NAV（优先）；无 NAV 时 = 可用现金 + 持仓市值（现价优先，缺价用成本价）。"""
    avail = _num(cash.get("available")) or 0.0
    nav = _num(cash.get("nav"))
    if nav and nav > 0:
        return float(nav)
    mv = 0.0
    for code, p in (positions or {}).items():
        px = _num((prices or {}).get(code)) or _num(p.get("vwap")) or 0.0
        mv += px * int(p.get("qty", 0) or 0)
    return float(avail + mv)


def _account_snapshot(context):
    """读账户现金+持仓+现价；失败返回 None（调用方 fail-closed）。"""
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
        total = compute_total_capital(cash, positions, prices)
        return {"ok": True, "cash": cash, "positions": positions, "prices": prices,
                "total_capital": total}
    except Exception as e:
        _log("[srot] account snapshot failed: %s: %s" % (type(e).__name__, str(e)[:160]))
        return {"ok": False, "error": "%s:%s" % (type(e).__name__, str(e)[:160])}


def _get_prices(symbols):
    """GM current() → {code: price}。symbols 可传 gm symbol 或 6 位码。"""
    syms = []
    for s in symbols or []:
        s = str(s)
        if not s:
            continue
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


def _recent_closes_before(code, today: str, n: int = 4, daily_dir=None):
    """本地日线缓存中严格早于 today 的最近 n 个收盘价；不足返回 None。"""
    fp = Path(daily_dir or DAILY_DIR_DEFAULT) / ("%s.json" % str(code).zfill(6))
    try:
        rows = (json.loads(fp.read_text(encoding="utf-8")).get("rows") or [])
    except Exception:
        return None
    closes = []
    for r in rows:
        dt = str(r.get("date", ""))[:10]
        if dt and dt < str(today)[:10]:
            c = _num(r.get("close"))
            if c is not None:
                closes.append(c)
    if len(closes) < n:
        return None
    return closes[-n:]


def _closes_through(code, today: str, daily_dir=None):
    fp = Path(daily_dir or DAILY_DIR_DEFAULT) / ("%s.json" % str(code).zfill(6))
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
                out.append((dt, c))
    return out or None


# ══════════════════════════════════════════════════════════════════════
# 下单
# ══════════════════════════════════════════════════════════════════════
def _place_order(context, code: str, side: str, qty: int, now, reason: str = "",
                 limit_price=None):
    """下单：BUY 用限价（limit_price 给定，否则市价）；SELL 市价。

    返回 (ok, order_raw, err)。
    """
    if int(qty) <= 0:
        return False, None, "qty<=0"
    sym = _code_to_gm(code)
    if side == "BUY" and limit_price is not None and _num(limit_price):
        otype, extra = "LIMIT", {"order_type": OrderType_Limit,
                                 "price": round(float(limit_price), 2)}
    else:
        otype, extra = "MARKET", {"order_type": OrderType_Market}
    kwargs = dict(
        symbol=sym, volume=int(qty),
        side=OrderSide_Buy if side == "BUY" else OrderSide_Sell,
        position_effect=PositionEffect_Open if side == "BUY" else PositionEffect_Close,
        **extra,
    )
    try:
        raw = _sdk_call("order_volume", _partial(order_volume, **kwargs))
        try:
            from core import order_ledger as _OL
            _oid = _OL.extract_order_id(raw)
        except Exception:
            _oid = ""
        _append_event({"event": "order", "order_id": _oid, "strategy_id": STRATEGY_ID, "code": code,
                       "symbol": sym, "side": side, "qty": int(qty),
                       "order_type": otype, "limit_price": limit_price, "reason": reason,
                       "now": str(now), "raw": raw})
        _log("[srot] ORDER %s %s qty=%s (%s) raw=%s" % (side, code, qty, reason, str(raw)[:200]))
        return True, raw, ""
    except Exception as e:
        err = "%s:%s" % (type(e).__name__, str(e)[:160])
        _append_event({"event": "order_error", "strategy_id": STRATEGY_ID, "code": code,
                       "side": side, "qty": int(qty), "error": err, "now": str(now)})
        _log("[srot] ORDER ERROR %s %s qty=%s: %s" % (side, code, qty, err))
        return False, None, err


def _subscribe_codes(codes):
    syms = [_code_to_gm(c) for c in codes or [] if c]
    if not syms:
        return
    try:
        subscribe(symbols=syms, frequency="60s", count=1,
                  fields="symbol,eob,open,high,low,close,volume,amount")
    except Exception as e:
        _log("[srot] subscribe failed %s: %s" % (syms, str(e)[:120]))


def _board_map_for_orders(sdir, ledger=None, buys=None):
    """构建代码→板块映射（单板块占槽上限用）：watchlist 兜底 + 账本/候选覆盖。"""
    bmap = {}
    try:
        wl_map, _ = load_watchlist(WATCHLIST_DEFAULT)
        bmap.update(wl_map or {})
    except Exception:
        pass
    lp = ledger if isinstance(ledger, dict) else (_read_json(Path(sdir) / "slot_ledger.json") or {})
    for ent in (lp.get("entries") or []):
        if not isinstance(ent, dict):
            continue
        c = str(ent.get("code") or "").split("_")[0]
        b = str(ent.get("board") or "")
        if c and b:
            bmap[c] = b
    for x in (buys or []):
        if not isinstance(x, dict):
            continue
        c = str(x.get("code") or "").split("_")[0]
        b = str(x.get("board") or "")
        if c and b:
            bmap[c] = b
    return bmap


# ══════════════════════════════════════════════════════════════════════
# 槽位分配预测（2026-12-29：UI 标注“多只满足时哪几只占 5 槽、为什么没占上”）
# ══════════════════════════════════════════════════════════════════════
def _last_close_for_plan(code, today):
    """读本地日线缓存 ≤ today 的最后一根收盘价（只读，仅槽位预测取价用）。"""
    try:
        rows = (json.loads((Path(DAILY_DIR_DEFAULT) / f"{code}.json").read_text(encoding="utf-8"))
                .get("rows") or [])
    except Exception:
        return None
    for r in reversed(rows):
        if str(r.get("date", ""))[:10] <= str(today)[:10]:
            px = _num(r.get("close"))
            if px is not None and px > 0:
                return float(px)
    return None


def _core_sort_key(sig):
    """主策略候选排序键：板块名次 → 核心口径(pct60/20>=0.4)优先 → 当日涨幅降序 → 代码。"""
    p60 = _num(sig.get("pct_ret60_in_board"))
    p20 = _num(sig.get("pct_ret20_in_board"))
    core = bool(p60 is not None and p20 is not None and p60 >= 0.4 and p20 >= 0.4)
    return (int(sig.get("board_rank") or 99), 0 if core else 1,
            -float(sig.get("ret1") or 0.0), str(sig.get("code") or ""))


def _slot_plan_preview(sdir, snap, pending, today, buys=None, scope="actual"):
    """预测 T+1 开盘 5 槽分配（只读、不改状态、不下单；仅供 UI 标注）。

    用当前账户快照（持仓/现金）+ slot_ledger 槽位 + T 日收盘价×(1+2%) 代理次日限价，
    走与 execute_open_orders 完全相同的 plan_slot_orders（含 max_per_board=4、
    每槽<=20%、剩余现金不足半槽不碎仓），并由 audit 给出每只候选的占槽/未占槽原因。
    """
    sc = str(scope or "actual")
    base = {"scope": sc, "available": False, "audit": {}, "orders": [],
            "slots_max": MAX_SLOTS, "slot_pct": SLOT_PCT,
            "price_basis": "T日收盘价×1.02 代理次日限价；按当前账户快照/持仓预测，"
                           "次日开盘以实际价格与账户为准"}
    if not isinstance(snap, dict) or not snap.get("ok"):
        base["reason"] = "账户快照不可用，无法预测槽位分配"
        return base
    positions = dict(snap.get("positions") or {})
    cash = snap.get("cash") or {}
    avail = _num(cash.get("available"))
    sell_codes = {str(x).split("_")[0] for x in (pending.get("sell") or [])}
    held_after = {c: p for c, p in positions.items() if c not in sell_codes}
    buy_list = list(buys if buys is not None else (pending.get("buy") or []))
    prices = {}
    codes = set(list(held_after.keys()) + [str(s.get("code") or "") for s in buy_list])
    for c in codes:
        if not c:
            continue
        px = _last_close_for_plan(c, today)
        if px:
            prices[c] = px
    for s in buy_list:
        c = str(s.get("code") or "")
        if c and c not in prices:
            px = _num(s.get("close"))
            if px is not None and px > 0:
                prices[c] = float(px)
    for c, p in held_after.items():
        if c not in prices:
            px = _num((p or {}).get("vwap"))
            if px is not None and px > 0:
                prices[c] = float(px)
    total_cap = compute_total_capital(cash, held_after, prices)
    audit = {}
    all_orders = []
    if avail is None or total_cap <= 0:
        reason = ("账户可用现金未知，无法预测槽位分配" if avail is None
                  else "总资金计算<=0（%.0f），无法分配槽位" % total_cap)
        for s in buy_list:
            c = str(s.get("code") or "")
            if c:
                audit[c] = {"selected": False, "slot": None, "status": "no_account",
                            "reason": reason}
    else:
        ledger = _read_json(sdir / "slot_ledger.json") or {"entries": []}
        used_slots = {}
        for ent in (ledger.get("entries") or []):
            c = str(ent.get("code", ""))
            if c in held_after and ent.get("slot"):
                try:
                    used_slots[c] = int(ent["slot"])
                except Exception:
                    pass
        strat_map = _ledger_strategy_by_code(sdir)
        board_map = _board_map_for_orders(sdir, ledger, buy_list)
        plan_prices = {c: px * (1.0 + PRICE_PROTECT_PCT) for c, px in prices.items()}
        def_buys = [s for s in buy_list if str(s.get("strategy") or "") == "defense_weak"]
        weak_buys = [s for s in buy_list if str(s.get("strategy") or "") == "weak_offense"]
        main_buys = [s for s in buy_list if str(s.get("strategy") or "") not in ("defense_weak", "weak_offense")]
        if main_buys:
            all_orders += plan_slot_orders(
                main_buys, total_capital=total_cap, available_cash=float(avail),
                held_codes=list(held_after.keys()), prices=plan_prices,
                max_slots=MAX_SLOTS, slot_pct=SLOT_PCT, used_slots=used_slots,
                max_per_board=int(getattr(DEFAULT_CONFIG, "max_per_board", 4)),
                board_map=board_map, audit=audit)
        if def_buys and bool(DEFAULT_CONFIG.weak_defense_enabled):
            held_def = [c for c in held_after.keys() if strat_map.get(c) == "defense_weak"]
            all_orders += plan_slot_orders(
                def_buys, total_capital=total_cap, available_cash=float(avail),
                held_codes=held_def, prices=plan_prices,
                max_slots=max(1, int(DEFAULT_CONFIG.weak_defense_max_positions)),
                slot_pct=float(DEFAULT_CONFIG.weak_defense_slot_pct),
                audit=audit)
        if weak_buys and bool(DEFAULT_CONFIG.weak_offense_enabled):
            held_weak = [c for c in held_after.keys() if strat_map.get(c) == "weak_offense"]
            all_orders += plan_slot_orders(
                weak_buys, total_capital=total_cap, available_cash=float(avail),
                held_codes=held_weak, prices=plan_prices,
                max_slots=max(1, int(DEFAULT_CONFIG.weak_offense_max_positions)),
                slot_pct=float(DEFAULT_CONFIG.weak_offense_slot_pct),
                audit=audit)
    out = dict(base)
    out.update({
        "available": True, "audit": audit,
        "orders": [{"code": o["code"], "slot": o["slot"], "qty": o["qty"],
                    "price": o["price"], "total_cost": o["total_cost"]} for o in all_orders],
        "total_capital": round(total_cap, 2),
        "available_cash": round(float(avail), 2) if avail is not None else None,
        "held_after_sell": sorted(held_after.keys()),
    })
    return out


def _annotate_defense_candidates(cands, audit):
    """给防御候选全集叠加槽位预测：区分 未进 TopN / TopN 但槽满 / 预计可执行。"""
    audit = audit if isinstance(audit, dict) else {}
    out = []
    try:
        max_pos = max(1, int(DEFAULT_CONFIG.weak_defense_max_positions))
    except Exception:
        max_pos = 1
    for c in cands or []:
        if not isinstance(c, dict):
            continue
        item = dict(c)
        code = str(item.get("code") or "").split("_")[0]
        a = audit.get(code) if isinstance(audit.get(code), dict) else None
        top_sel = bool(item.get("selected"))
        if a is not None:
            slot_status = str(a.get("status") or "unknown")
            slot_reason = str(a.get("reason") or "")
            executable = bool(a.get("selected"))
            if executable:
                cat = "executable"
                item["not_selected_reason"] = None
            elif top_sel:
                cat = "top_signal_slot_blocked"
                item["not_selected_reason"] = ("Top%d 正式信号但槽位未占（%s）：%s"
                                               % (max_pos, slot_status, slot_reason))
            else:
                cat = ("not_in_top_max_positions" if slot_status == "not_in_top_max_positions"
                       else slot_status)
        else:
            slot_status = "not_in_top_max_positions" if not top_sel else "slot_plan_unavailable"
            slot_reason = (("未进 Top%d（防御候选排序第 %s；低波优先）"
                            % (max_pos, item.get("rank") or "?"))
                           if not top_sel else "槽位预测不可用")
            executable = False
            cat = slot_status
            if top_sel and not item.get("not_selected_reason"):
                item["not_selected_reason"] = slot_reason
        item["selection_status"] = "selected_signal" if top_sel else "reference_not_selected"
        item["slot_status"] = slot_status
        item["slot_reason"] = slot_reason
        item["slot_selected"] = executable
        item["executable"] = executable
        item["reason_category"] = cat
        out.append(item)
    return out


def _annotate_slot_plan(signals, audit, scope="actual", note=None):
    """给候选列表写 slot_selected / slot_no / slot_reason / slot_plan_scope（供 UI 标签）。"""
    for s in signals or []:
        if not isinstance(s, dict):
            continue
        c = str(s.get("code") or "").split("_")[0]
        a = (audit or {}).get(c)
        if isinstance(a, dict):
            s["slot_selected"] = bool(a.get("selected"))
            s["slot_no"] = a.get("slot")
            s["slot_reason"] = str(a.get("reason") or "")
        else:
            s["slot_selected"] = False
            s["slot_no"] = None
            s["slot_reason"] = note or "未进入槽位分配（未入选待买队列）"
        s["slot_plan_scope"] = scope


# ══════════════════════════════════════════════════════════════════════
# 成交通知（飞书）
# ══════════════════════════════════════════════════════════════════════
def _alert_meta(code, sdir=None, pending=None):
    """取成交通知所需的名称/板块/策略/槽位（pending → ledger → watchlist 兜底）。"""
    code = str(code)
    board_map, names = load_watchlist(WATCHLIST_DEFAULT)
    name = names.get(code, "")
    board = board_map.get(code, "")
    strategy, slot = "", None
    for x in (pending or {}).get("buy") or []:
        if str(x.get("code") or "") == code:
            name = x.get("name") or name
            board = x.get("board") or board
            strategy = x.get("strategy") or strategy
            if slot is None and x.get("slot_no") is not None:
                slot = x.get("slot_no")
            break
    if sdir is not None:
        try:
            ledger = _read_json(Path(sdir) / "slot_ledger.json") or {}
            for ent in reversed(ledger.get("entries") or []):
                if str(ent.get("code") or "") == code:
                    name = name or str(ent.get("name") or "")
                    board = board or str(ent.get("board") or "")
                    strategy = strategy or str(ent.get("strategy") or "")
                    if slot is None and ent.get("slot") is not None:
                        slot = ent.get("slot")
                    break
        except Exception:
            pass
    return name, board, strategy, slot


def _notify_trade_alert(rows, *, date, executed_at="", source="开盘执行", dry_run=False):
    """推送板块轮动成交通知（失败只记事件，不影响交易主流程）。"""
    if not rows:
        return {"sent": False, "reason": "no_trade"}
    try:
        from core.sector_rotation_alert import push_trades
        r = push_trades(rows, date=date, executed_at=executed_at, source=source,
                        root=DEFAULT_ROOT, dry_run=dry_run)
        if r.get("sent"):
            _append_event({"event": "trade_alert_pushed", "date": date,
                           "source": source, "keys": r.get("new_keys")})
        elif r.get("reason") not in ("no_trade", "already_pushed", "dry_run", None):
            _append_event({"event": "trade_alert_error", "date": date, "source": source,
                           "keys": r.get("new_keys") or [],
                           "error": str(r.get("error") or r.get("reason") or "")[:200]})
        return r
    except Exception as e:
        _append_event({"event": "trade_alert_error", "date": date, "source": source,
                       "error": "%s:%s" % (type(e).__name__, str(e)[:160])})
        _log("[srot] trade alert error: %s" % str(e)[:160])
        return {"sent": False, "error": str(e)}


def _trade_alert_row_for_order(context, order, side_s, code, status, vol, price):
    """成交回调（status=3）时构造单行飞书通知（实际成交量/成交价）。"""
    today = str(getattr(context, "now", None) or datetime.now())[:10]
    sdir = _state_dir()
    pending = _read_json(sdir / "pending.json") or {}
    name, board, strat, slot = _alert_meta(code, sdir, pending)
    q = _num(vol)
    px = _num(price)
    reason = ""
    if side_s == "BUY":
        reason = "开盘买入"
    else:
        reasons = pending.get("sell_reasons") or {}
        if code in [str(x).split("_")[0] for x in (pending.get("sell") or [])]:
            reason = reasons.get(code) or "开盘卖出"
        else:
            reason = reasons.get(code) or "盘中破MA5离场"
    return {"side": side_s, "code": code, "name": name, "board": board,
            "slot": slot, "strategy": strat, "qty": vol, "price": px,
            "amount": (q * px) if (q is not None and px is not None) else None,
            "reason": reason}, today


# ══════════════════════════════════════════════════════════════════════
# 开盘执行（先卖后买 + 5 槽 × 20%）
# ══════════════════════════════════════════════════════════════════════
def execute_open_orders(context, now):
    """执行 pending.json 里的卖出队列与买入信号。幂等：同一交易日只执行一次。"""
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
        # 过期（>10 天）不执行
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
        _append_event({"event": "open_abort_account", "date": today, "error": snap.get("error")})
        return {"ok": False, "error": "account_snapshot_failed"}
    positions = dict(snap["positions"])
    cash = snap["cash"]
    avail = _num(cash.get("available"))
    if avail is None:
        _append_event({"event": "open_abort_cash", "date": today})
        return {"ok": False, "error": "cash_unavailable"}

    from core import order_ledger as _OL
    ts_str = str(now)
    ledger = _read_json(sdir / "slot_ledger.json") or {"entries": []}
    strat_map = _ledger_strategy_by_code(sdir)
    ledger_changed = False
    sold_order_ids = []

    # ── 1) 卖出队列 ──
    sold_codes = set()
    for code in [str(x).split("_")[0] for x in (pending.get("sell") or [])]:
        pos = positions.get(code)
        if not pos or int(pos.get("available", 0)) <= 0:
            _append_event({"event": "sell_skip_no_available", "date": today, "code": code,
                           "held": bool(pos)})
            continue
        qty_sell = int(pos["available"])
        ok, raw, err = _place_order(context, code, "SELL", qty_sell, now,
                                    reason="pending_sell")
        if ok:
            sold_codes.add(code)
            oid = _OL.extract_order_id(raw)
            sold_order_ids.append(oid)
            _OL.record_order_submitted(
                ledger, order_id=oid, code=code, side="SELL", date=today,
                strategy=str(strat_map.get(code) or ""), slot=None, reason="pending_sell",
                order_limit_price=None, planned_qty=qty_sell, planned_amount=None,
                planned_fee=None, planned_total_cost=None, submitted_at=ts_str)
            ledger_changed = True

    # ── 2) 买入（主策略 5 槽 × 每槽 <= 20%；弱势区防御/保守进攻各自小预算）──
    result = {"ok": True, "sold": sorted(sold_codes), "bought": [], "skipped": [],
              "skipped_details": [], "sold_order_ids": sold_order_ids}

    def _skip(code, reason, detail="", strategy=""):
        result["skipped"].append(code)
        result["skipped_details"].append({
            "code": str(code), "reason": str(reason or "not_planned"),
            "detail": str(detail or ""), "strategy": str(strategy or "")})

    buys = pending.get("buy") or []
    held_after_sell = {c: p for c, p in positions.items() if c not in sold_codes}
    prices = {}
    if buys:
        if len(held_after_sell) >= MAX_SLOTS:
            for s in buys:
                c = str(s.get("code", "")).split("_")[0]
                _skip(c, "slots_full",
                      "主策略槽位已满（%d/%d），不新增买入" % (len(held_after_sell), MAX_SLOTS),
                      str(s.get("strategy") or "main"))
        else:
            codes = [str(s.get("code", "")).split("_")[0] for s in buys]
            prices = _get_prices(codes)
            # 用真实账户 + 现价重算总资金
            total_cap = compute_total_capital(cash, held_after_sell, prices)
            if total_cap <= 0:
                _append_event({"event": "buy_abort_capital", "date": today, "total_capital": total_cap})
                result["skipped"].append("total_capital<=0")
                result["skipped_details"].append({
                    "code": "*", "reason": "no_capital",
                    "detail": "total_capital<=0", "strategy": ""})
            else:
                used_slots = {}
                for ent in (ledger.get("entries") or []):
                    c = str(ent.get("code", ""))
                    if c in held_after_sell and ent.get("slot"):
                        used_slots[c] = int(ent["slot"])
                board_map = _board_map_for_orders(sdir, ledger, buys)
                # 限价保护价 = 现价 × (1+2%)；按限价算股数 → 成交成本(含费)严格 <= 槽预算
                plan_prices = {c: px * (1.0 + PRICE_PROTECT_PCT) for c, px in (prices or {}).items()}
                def_buys = [s for s in buys if str(s.get("strategy") or "") == "defense_weak"]
                weak_buys = [s for s in buys if str(s.get("strategy") or "") == "weak_offense"]
                main_buys = [s for s in buys if str(s.get("strategy") or "") not in ("defense_weak", "weak_offense")]
                plans = []   # [(order_dict, strategy_kind)]
                exec_audit = {}
                if main_buys:
                    mplan = plan_slot_orders(
                        main_buys,
                        total_capital=total_cap,
                        available_cash=float(avail),
                        held_codes=list(held_after_sell.keys()),
                        prices=plan_prices,
                        max_slots=MAX_SLOTS,
                        slot_pct=SLOT_PCT,
                        used_slots=used_slots,
                        max_per_board=int(getattr(DEFAULT_CONFIG, "max_per_board", 4)),
                        board_map=board_map,
                        audit=exec_audit,
                    )
                    plans += [(o, "main") for o in mplan]
                if def_buys and bool(DEFAULT_CONFIG.weak_defense_enabled):
                    held_def = [c for c in held_after_sell.keys()
                                if strat_map.get(c) == "defense_weak"]
                    dplan = plan_slot_orders(
                        def_buys,
                        total_capital=total_cap,
                        available_cash=float(avail),
                        held_codes=held_def,
                        prices=plan_prices,
                        max_slots=max(1, int(DEFAULT_CONFIG.weak_defense_max_positions)),
                        slot_pct=float(DEFAULT_CONFIG.weak_defense_slot_pct),
                        audit=exec_audit,
                    )
                    plans += [(o, "defense_weak") for o in dplan]
                if weak_buys and bool(DEFAULT_CONFIG.weak_offense_enabled):
                    held_weak = [c for c in held_after_sell.keys()
                                 if strat_map.get(c) == "weak_offense"]
                    wplan = plan_slot_orders(
                        weak_buys,
                        total_capital=total_cap,
                        available_cash=float(avail),
                        held_codes=held_weak,
                        prices=plan_prices,
                        max_slots=max(1, int(DEFAULT_CONFIG.weak_offense_max_positions)),
                        slot_pct=float(DEFAULT_CONFIG.weak_offense_slot_pct),
                        audit=exec_audit,
                    )
                    plans += [(o, "weak_offense") for o in wplan]
                planned_codes = {o["code"] for o, _kind in plans}
                for s in buys:
                    c = str(s.get("code", ""))
                    if c not in planned_codes:
                        a = exec_audit.get(c) or {}
                        _skip(c, a.get("status") or "not_planned",
                              a.get("reason") or "未进入执行计划",
                              str(s.get("strategy") or "main"))
                placed_codes = set(held_after_sell.keys())
                for o, kind in plans:
                    if o["code"] in placed_codes:
                        _skip(o["code"], "already_held", "已持有该股，不重复买入", kind)
                        continue
                    ok, raw, err = _place_order(
                        context, o["code"], "BUY", int(o["qty"]), now,
                        reason="slot=%d %s rank_board=%s ret1=%s" % (
                            o["slot"], kind,
                            (next((x.get("board_rank") for x in buys
                                   if str(x.get("code")) == o["code"]), "")),
                            (next((x.get("ret1") for x in buys
                                   if str(x.get("code")) == o["code"]), ""))),
                        limit_price=o["price"])
                    if not ok:
                        _skip(o["code"], "order_failed", err, kind)
                        continue
                    oid = _OL.extract_order_id(raw)
                    o["order_id"] = oid
                    o["strategy"] = kind
                    placed_codes.add(o["code"])
                    result["bought"].append(o)
                    _subscribe_codes([o["code"]])
                    board_name = (next((str(x.get("board") or "") for x in buys
                                        if str(x.get("code") or "") == o["code"]), "")
                                  or board_map.get(o["code"], ""))
                    cap_pct = (float(DEFAULT_CONFIG.weak_offense_slot_pct) if kind == "weak_offense"
                               else (float(DEFAULT_CONFIG.weak_defense_slot_pct) if kind == "defense_weak"
                                     else SLOT_PCT))
                    limit_round = round(float(o["price"]), 2)
                    entry = {
                        "date": today, "code": o["code"], "slot": o["slot"], "board": board_name,
                        "qty": o["qty"], "price": o["price"], "amount": o["amount"],
                        "fee": o["fee"], "total_cost": o["total_cost"],
                        "total_capital": round(total_cap, 2),
                        "budget_cap_20pct": round(total_cap * cap_pct, 2),
                        "pct_of_total": o["pct_of_total"],
                        "strategy": kind,
                        "strategy_id": STRATEGY_ID,
                    }
                    entry.update(_OL.planned_fields(
                        order_id=oid, order_limit_price=limit_round, planned_qty=o["qty"],
                        planned_amount=o["amount"], planned_fee=o["fee"],
                        planned_total_cost=o["total_cost"], submitted_at=ts_str))
                    ledger.setdefault("entries", []).append(entry)
                    _OL.record_order_submitted(
                        ledger, order_id=oid, code=o["code"], side="BUY", date=today,
                        strategy=kind, slot=o["slot"],
                        reason="slot=%d rank_board=%s ret1=%s" % (
                            o["slot"],
                            next((x.get("board_rank") for x in buys
                                  if str(x.get("code")) == o["code"]), ""),
                            next((x.get("ret1") for x in buys
                                  if str(x.get("code")) == o["code"]), "")),
                        order_limit_price=limit_round, planned_qty=o["qty"],
                        planned_amount=o["amount"], planned_fee=o["fee"],
                        planned_total_cost=o["total_cost"], submitted_at=ts_str)
                    ledger_changed = True
    if ledger_changed:
        _write_json(sdir / "slot_ledger.json", ledger)

    pending["consumed_on"] = today
    pending["executed_at"] = str(now)
    result["execution"] = {
        "sold": result["sold"],
        "sold_order_ids": sold_order_ids,
        "bought": [{"code": o["code"], "slot": o["slot"], "qty": o["qty"],
                    "amount": o["amount"], "pct_of_total": o["pct_of_total"],
                    "order_id": o.get("order_id", ""), "strategy": o.get("strategy", ""),
                    "order_limit_price": round(float(o["price"]), 2),
                    "fill_status": "submitted"} for o in result["bought"]],
        "skipped": result["skipped"],
        "skipped_details": result["skipped_details"],
        "total_capital": round(compute_total_capital(cash, held_after_sell, prices), 2) if buys else None,
    }
    pending["execution"] = result["execution"]
    _write_json(pfp, pending)
    _append_event({"event": "open_executed", "date": today, "result": result["execution"]})
    _log("[srot] open executed: sold=%s bought=%s skipped=%s details=%s" % (
        result["sold"], [(o["code"], o["slot"], o["qty"]) for o in result["bought"]],
        result["skipped"], result["skipped_details"]))
    return result


# ══════════════════════════════════════════════════════════════════════
# 收盘扫描 / 排队
# ══════════════════════════════════════════════════════════════════════
def _last_closed_scan_date(today: str) -> str:
    sdir = _state_dir()
    scan = _read_json(sdir / "scan_latest.json") or {}
    pending = _read_json(sdir / "pending.json") or {}
    for d in (str(scan.get("as_of") or "")[:10], str(pending.get("generated_on") or "")[:10]):
        if d and d < str(today)[:10]:
            return d
    return ""


def _repair_pending_for_open(context, now):
    """2026-12-30 owner：重启策略时若处于开盘前/买入窗口内且昨日 pending 尚未消费，
    按当前代码重新扫描上一收盘日并重建 pending，保证重跑策略后新逻辑立即生效。"""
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
    prev_dt = datetime.strptime(last, "%Y-%m-%d").replace(hour=15, minute=15, second=0, microsecond=0)
    _log("[srot] 启动修复：按当前代码重扫 %s 收盘并重建 pending（旧队列 %s buy=%d）" % (
        last, pending.get("generated_on"), len(pending.get("buy") or [])))
    r = run_daily_scan(context, prev_dt)
    _append_event({"event": "startup_pending_repair", "date": today, "scan_as_of": last,
                   "ok": bool(r.get("ok")), "reason": r.get("reason"),
                   "old_pending_on": pending.get("generated_on"),
                   "old_buy_n": len(pending.get("buy") or [])})
    return r


def run_daily_scan(context, now):
    """收盘后扫描（只在本地缓存 as_of==today 且输入稳定时有效），写 pending.json。"""
    today = str(now)[:10]
    sdir = _state_dir()
    # F5/D5：扫描开始前确认写入依赖（今日行修复/breadth EOD）不在运行且可取得输入指纹
    from core.scan_stability_gate import begin_scan_gate, end_scan_gate
    gate0 = begin_scan_gate(today, root=DEFAULT_ROOT)
    if not gate0.get("ok"):
        _append_event({"event": "scan_input_not_ready", "date": today,
                       "reason": gate0.get("reason"), "waiting": gate0.get("waiting"),
                       "error": gate0.get("error"), "stage": "begin"})
        _log("[srot] scan input not ready(begin): reason=%s waiting=%s err=%s" % (
            gate0.get("reason"), gate0.get("waiting"), gate0.get("error")))
        return {"ok": False, "reason": gate0.get("reason") or "input_not_ready",
                "input_not_ready": True, "waiting": gate0.get("waiting"),
                "error": gate0.get("error")}
    # 2026-12-30：策略进程内嵌只读数据质量门禁（等价 fix_daily_volume_units.py --dry）
    try:
        from core.data_quality import scan_data_quality_gate
        dq = scan_data_quality_gate(today, root=DEFAULT_ROOT)
    except Exception as e:
        dq = {"ok": False, "reason": "data_quality_gate_error",
              "issues": [{"code": "data_quality_gate_error",
                          "error": "%s:%s" % (type(e).__name__, str(e)[:160])}],
              "repair": None, "audit": None}
    if not dq.get("ok"):
        _append_event({"event": "scan_data_quality_fail", "date": today,
                       "reason": dq.get("reason"), "issues": dq.get("issues"),
                       "repair": dq.get("repair"), "audit": dq.get("audit")})
        _log("[srot] scan data quality not clean: reason=%s issues=%s" % (
            dq.get("reason"), str(dq.get("issues"))[:300]))
        return {"ok": False, "reason": dq.get("reason") or "data_quality_not_clean",
                "data_quality": dq}
    try:
        res = run_scan(today, daily_dir=DAILY_DIR_DEFAULT, watchlist_path=WATCHLIST_DEFAULT)
    except Exception as e:
        _append_event({"event": "scan_error", "date": today, "reason": "scan_error",
                       "cache_as_of": None, "diagnostics": None,
                       "error_type": type(e).__name__,
                       "error": "%s:%s" % (type(e).__name__, str(e)[:160])})
        _log("[srot] scan error: %s" % e)
        return {"ok": False, "reason": "scan_error"}
    # F5/D5：扫描结束后确认依赖不在运行且输入指纹与开始前一致
    gate1 = end_scan_gate(today, gate0, root=DEFAULT_ROOT)
    if not gate1.get("ok"):
        _append_event({"event": "scan_input_not_ready", "date": today,
                       "reason": gate1.get("reason"), "waiting": gate1.get("waiting"),
                       "error": gate1.get("error"), "stage": "end",
                       "begin_sha256": gate0.get("sha256"),
                       "end_sha256": gate1.get("end_sha256")})
        _log("[srot] scan input changed/unstable(end): reason=%s begin=%s end=%s" % (
            gate1.get("reason"), str(gate0.get("sha256") or "")[:12],
            str(gate1.get("end_sha256") or "")[:12]))
        return {"ok": False, "reason": gate1.get("reason") or "inputs_changed_during_scan",
                "input_not_ready": True, "waiting": gate1.get("waiting"),
                "error": gate1.get("error")}
    if res.get("input_ready") is False:
        reason = str(res.get("input_status") or "not_ready_forming")
        fc = list(res.get("forming_codes") or [])
        _append_event({"event": "scan_input_not_ready", "date": today,
                       "reason": reason, "forming_codes": fc, "stage": "forming"})
        _log("[srot] scan input not ready(forming): %s codes=%s" % (reason, fc[:10]))
        return {"ok": False, "reason": reason, "input_not_ready": True,
                "forming_codes": fc, "cache_as_of": str(res.get("as_of") or "")}
    used = str(res.get("as_of") or "")
    if used != today:
        _append_event({"event": "scan_stale", "date": today, "reason": "cache_stale",
                       "cache_as_of": used, "diagnostics": res.get("diagnostics")})
        _log("[srot] scan stale: cache_as_of=%s != today=%s" % (used, today))
        return {"ok": False, "reason": "cache_stale", "cache_as_of": used}
    # 持仓卖出队列：
    #   · 主策略持仓：收盘破 MA5 → 次日开盘卖（盘中未卖出的兜底）；
    #   · 防御子策略持仓：默认忽略破5日止损；仅当 comp>=40（情绪恢复）→ 次日开盘清仓。
    sell_codes = []
    sell_reasons = {}
    sent = res.get("sentiment") or {}
    comp_now = _num(sent.get("comp"))
    defense_recover = bool(
        DEFAULT_CONFIG.weak_defense_enabled
        and DEFAULT_CONFIG.weak_defense_exit_on_comp_recovery
        and comp_now is not None and comp_now >= float(DEFAULT_CONFIG.sentiment_stable_min)
    )
    weak_offense_recover = bool(
        DEFAULT_CONFIG.weak_offense_enabled
        and DEFAULT_CONFIG.weak_offense_exit_on_comp_recovery
        and comp_now is not None and comp_now >= float(DEFAULT_CONFIG.sentiment_stable_min)
    )
    snap = {"ok": False}
    try:
        strat_map = _ledger_strategy_by_code(sdir)
        snap = _account_snapshot(context)
        if snap.get("ok"):
            for code, pos in (snap.get("positions") or {}).items():
                if int(pos.get("qty", 0)) <= 0:
                    continue
                is_def = (strat_map.get(code) == "defense_weak")
                if is_def and DEFAULT_CONFIG.weak_defense_enabled:
                    if defense_recover:
                        sell_codes.append(code); sell_reasons[code] = "defense_recover_comp_ge_40"
                        continue
                    elif not DEFAULT_CONFIG.weak_defense_ignore_ma5_exit:
                        pass  # fallthrough to MA5 exit below
                    else:
                        continue
                is_weak_off = (strat_map.get(code) == "weak_offense")
                if is_weak_off and DEFAULT_CONFIG.weak_offense_enabled and weak_offense_recover:
                    sell_codes.append(code)
                    sell_reasons[code] = "weak_offense_recover_comp_ge_40"
                    continue
                # weak_offense 否则与主策略一样走收盘破 MA5 → 次日开盘卖
                try:
                    rows = (json.loads((Path(DAILY_DIR_DEFAULT) / f"{code}.json").read_text(encoding="utf-8"))
                            .get("rows") or [])
                    closes = [(_num(r.get("close"))) for r in rows
                              if str(r.get("date", ""))[:10] <= today]
                    closes = [c for c in closes if c is not None]
                    if len(closes) >= 5 and exit_on_close(closes):
                        sell_codes.append(code); sell_reasons.setdefault(code, "break_ma5")
                except Exception:
                    continue
    except Exception:
        pass
    pending = {
        "generated_on": today,
        "generated_at": str(now),
        "consumed_on": None,
        "buy": res.get("signals") or [],
        "sell": sell_codes,
        "top_boards": res.get("top_boards") or [],
        "diagnostics": res.get("diagnostics") or {},
        "sentiment": res.get("sentiment") or {},
        "sell_reasons": sell_reasons,
        "weak_defense": {
            "enabled": bool(DEFAULT_CONFIG.weak_defense_enabled),
            "active": bool((res.get("sentiment") or {}).get("weak_defense_active")),
            "max_positions": int(DEFAULT_CONFIG.weak_defense_max_positions),
            "slot_pct": float(DEFAULT_CONFIG.weak_defense_slot_pct),
            "ignore_ma5_exit": bool(DEFAULT_CONFIG.weak_defense_ignore_ma5_exit),
        },
        "weak_offense": {
            "enabled": bool(DEFAULT_CONFIG.weak_offense_enabled),
            "active": bool((res.get("sentiment") or {}).get("weak_offense_active")
                           or res.get("weak_offense_signals")),
            "relaxed_only": bool(DEFAULT_CONFIG.weak_offense_relaxed_only),
            "max_positions": int(DEFAULT_CONFIG.weak_offense_max_positions),
            "slot_pct": float(DEFAULT_CONFIG.weak_offense_slot_pct),
            "exit_on_comp_recovery": bool(DEFAULT_CONFIG.weak_offense_exit_on_comp_recovery),
        },
        "strategy_version": res.get("version"),
    }
    # 2026-12-29：槽位分配预测（UI 标注“多只满足时哪几只占 5 槽、其余为什么没占上”）；
    # 仅只读预测（不改下单），失败不得影响扫描/写盘主流程。
    slot_plan = None
    slot_plan_hyp = None
    try:
        slot_plan = _slot_plan_preview(sdir, snap, pending, today, scope="actual")
        _annotate_slot_plan(res.get("signals") or [], slot_plan.get("audit"), scope="actual")
        _annotate_slot_plan(res.get("offensive_signals") or [], slot_plan.get("audit"), scope="actual",
                            note="未进入槽位分配（未入选待买队列）")
        _annotate_slot_plan(res.get("launch_signals") or [], slot_plan.get("audit"), scope="actual",
                            note="未进入槽位分配（未入选待买队列）")
        blocked = res.get("sentiment_blocked_signals") or []
        if blocked:
            sort_key = lambda x: _core_sort_key(x)  # noqa: E731
            hyp_buys = sorted(blocked, key=sort_key)
            slot_plan_hyp = _slot_plan_preview(sdir, snap, {"sell": sell_codes}, today,
                                               buys=hyp_buys, scope="hypothetical_comp_ok")
            _annotate_slot_plan(blocked, slot_plan_hyp.get("audit"),
                                scope="hypothetical_comp_ok",
                                note="若 comp≥40 本应入选，但无法预测槽位")
        res["weak_defense_candidate_list"] = _annotate_defense_candidates(
            res.get("weak_defense_candidate_list") or [],
            (slot_plan or {}).get("audit") or {})
        pending["slot_plan"] = slot_plan
    except Exception as e:
        _log("[srot] slot plan preview error: %s" % e)
        res["weak_defense_candidate_list"] = _annotate_defense_candidates(
            res.get("weak_defense_candidate_list") or [], {})
    # 2026-12-30（任务书 B2）：明确分层 pending.buy 信号候选 vs 预计可执行 vs 槽满/受阻。
    try:
        sp = slot_plan or {}
        sp_available = bool(sp.get("available"))
        sp_orders = sp.get("orders") or []
        sp_audit = sp.get("audit") or {}
        order_by_code = {str(o.get("code") or "").split("_")[0]: o for o in sp_orders
                         if isinstance(o, dict)}
        executable_buy = []
        blocked_buy = []
        for s0 in pending.get("buy") or []:
            if not isinstance(s0, dict):
                continue
            code = str(s0.get("code") or "").split("_")[0]
            a = sp_audit.get(code) if isinstance(sp_audit.get(code), dict) else {}
            if code in order_by_code:
                o = order_by_code[code]
                executable_buy.append({
                    "code": code, "name": s0.get("name") or "",
                    "strategy": s0.get("strategy") or "", "slot": o.get("slot"),
                    "slot_reason": a.get("reason") or "",
                    "order_qty": o.get("qty"), "order_price": o.get("price"),
                    "order_cost": o.get("total_cost"),
                })
            else:
                reason = (a.get("status") if a else
                          ("slot_plan_unavailable" if not sp_available else "not_planned"))
                detail = (a.get("reason") if a else
                          ("槽位预测不可用" if not sp_available else "未进入槽位预测"))
                blocked_buy.append({
                    "code": code, "name": s0.get("name") or "",
                    "strategy": s0.get("strategy") or "",
                    "slot_selected": False,
                    "reason": str(reason or "not_planned"),
                    "reason_text": str(detail or ""),
                })
        pending["buy_signal_n"] = len(pending.get("buy") or [])
        pending["executable_buy"] = executable_buy
        pending["executable_buy_n"] = len(executable_buy)
        pending["blocked_buy"] = blocked_buy
        pending["blocked_buy_n"] = len(blocked_buy)
    except Exception as e:
        _log("[srot] executable/blocked buy classify error: %s" % str(e)[:160])
    _write_json(sdir / "pending.json", pending)
    scan_payload = {k: v for k, v in res.items() if k != "config"}
    if slot_plan is not None:
        scan_payload["slot_plan"] = slot_plan
    if slot_plan_hyp is not None:
        scan_payload["slot_plan_hypothetical"] = slot_plan_hyp
    _write_json(sdir / "scan_latest.json", scan_payload)
    try:
        _update_history_store(today, scan_payload, pending, str(now))
    except Exception as e:
        _log("[srot] history store error: %s" % e)
    _append_event({"event": "scan_ok", "date": today, "reason": "ok",
                   "cache_as_of": used,
                   "top_boards": [b["board"] for b in pending["top_boards"]],
                   "signals": [s["code"] for s in pending["buy"]],
                   "executable_buy": [o["code"] for o in (pending.get("executable_buy") or [])],
                   "blocked_buy_n": len(pending.get("blocked_buy") or []),
                   "pending_sell": sell_codes,
                   "sell_reasons": sell_reasons,
                   "sentiment": pending["sentiment"],
                   "diagnostics": pending["diagnostics"]})
    _log("[srot] scan ok %s: top5=%s signals=%s pending_sell=%s sentiment=%s diag=%s" % (
        today, [b["board"] for b in pending["top_boards"]],
        [s["code"] for s in pending["buy"]], sell_codes,
        pending["sentiment"], pending["diagnostics"]))
    return {"ok": True, "signals": len(pending["buy"]), "pending_sell": sell_codes}


# ══════════════════════════════════════════════════════════════════════
# 盘中：破 MA5 离场
# ══════════════════════════════════════════════════════════════════════
def check_intraday_exits(context, bars, now):
    """持仓 60s bar：现价 < 前4日收盘均值（=破MA5等价阈值）→ 卖出可用数量。"""
    today = str(now)[:10]
    t = now.time()
    if not (EXIT_WINDOW[0] <= t <= EXIT_WINDOW[1]):
        return []
    sold_today = getattr(context, "_srot_sold_today", set())
    pending_sell = getattr(context, "_srot_intraday_pending", set())
    # 取账户持仓（小账户，5 只以内）
    snap = _account_snapshot(context)
    if not snap.get("ok"):
        return []
    positions = snap.get("positions") or {}
    if not positions:
        return []
    strat_map = _ledger_strategy_by_code(_state_dir())
    # 现价：优先本根 bar，缺则 current()
    bar_px = {}
    for b in (bars or []):
        sym = _field(b, "symbol")
        px = _num(_field(b, "close"))
        code = _gm_to_code(sym)
        if code and px and px > 0:
            bar_px[code] = px
    missing = [c for c in positions if c not in bar_px]
    if missing:
        try:
            bar_px.update(_get_prices(missing))
        except Exception:
            pass
    acted = []
    for code, pos in positions.items():
        if code in sold_today or code in pending_sell:
            continue
        if (DEFAULT_CONFIG.weak_defense_enabled
                and DEFAULT_CONFIG.weak_defense_ignore_ma5_exit
                and strat_map.get(code) == "defense_weak"):
            continue          # 防御子策略不做破5日止损（等 comp>=40 次日开盘清仓）
        avail = int(pos.get("available", 0) or 0)
        if avail <= 0:
            continue
        px = _num(bar_px.get(code))
        if px is None or px <= 0:
            continue
        prev4 = _recent_closes_before(code, today, n=4)
        if not prev4:
            continue
        level = intraday_exit_level(prev4)
        if level is None:
            continue
        if px < level:
            ok, raw, err = _place_order(
                context, code, "SELL", avail, now,
                reason="intraday_break_ma5 px=%.3f<th=%.3f" % (px, level))
            pending_sell.add(code)
            if ok:
                sold_today.add(code)
                acted.append(code)
                try:
                    from core import order_ledger as _OL
                    _sdir = _state_dir()
                    _ledger = _read_json(_sdir / "slot_ledger.json") or {"entries": []}
                    _OL.record_order_submitted(
                        _ledger, order_id=_OL.extract_order_id(raw), code=code, side="SELL",
                        date=today, strategy=str(strat_map.get(code) or ""), slot=None,
                        reason="intraday_break_ma5 px=%.3f<th=%.3f" % (px, level),
                        order_limit_price=None, planned_qty=avail, planned_amount=None,
                        planned_fee=None, planned_total_cost=None, submitted_at=str(now))
                    _write_json(_sdir / "slot_ledger.json", _ledger)
                except Exception as _le:
                    _log("[srot] intraday ledger record error: %s" % str(_le)[:120])
                _append_event({"event": "intraday_exit", "date": today, "time": str(now)[11:19],
                               "code": code, "price": px, "threshold": round(level, 4),
                               "qty": avail})
                _log("[srot] INTRADAY EXIT %s px=%.3f < th=%.3f qty=%s" % (code, px, level, avail))
            else:
                pending_sell.discard(code)
    context._srot_sold_today = sold_today
    context._srot_intraday_pending = pending_sell
    return acted


# ══════════════════════════════════════════════════════════════════════
# 运行提示 / 心跳（证明策略在跑）
# ══════════════════════════════════════════════════════════════════════
def _phase_label(now) -> str:
    try:
        wd = now.weekday()
        t = now.time()
    except Exception:
        return "unknown"
    if wd >= 5:
        return "周末/非交易日"
    if t < dtime(9, 30):
        return "盘前等待开盘"
    if dtime(9, 30) <= t <= dtime(9, 45):
        return "开盘执行窗口(先卖后买)"
    if dtime(9, 31) <= t <= dtime(11, 30) or dtime(13, 0) <= t <= dtime(14, 57):
        return "盘中监控(破MA5离场)"
    if dtime(11, 30) < t < dtime(13, 0):
        return "午间休市"
    if dtime(14, 57) < t < dtime(15, 15):
        return "收盘确认/等待15:15扫描"
    if dtime(15, 15) <= t <= dtime(17, 5):
        return "收盘扫描窗口"
    return "已收盘(等待下一交易日)"


def _state_brief() -> dict:
    sdir = _state_dir()
    pending = _read_json(sdir / "pending.json") or {}
    scan = _read_json(sdir / "scan_latest.json") or {}
    try:
        live = _read_json(sdir / "live_status.json") or {}
    except Exception:
        live = {}
    if "executable_buy" in pending:
        _pb_exec = len(pending.get("executable_buy") or [])
    else:
        _pb_exec = len(pending.get("buy") or [])
    return {
        "pending_buy": _pb_exec,
        "pending_buy_signals": len(pending.get("buy") or []),
        "pending_buy_blocked": len(pending.get("blocked_buy") or []),
        "pending_sell": len(pending.get("sell") or []),
        "pending_generated_on": pending.get("generated_on"),
        "pending_consumed_on": pending.get("consumed_on"),
        "last_scan_as_of": scan.get("as_of"),
        "last_scan_signals": len(scan.get("signals") or []),
        "last_scan_top": [b.get("board") for b in (scan.get("top_boards") or [])],
        "total_capital": live.get("total_capital"),
        "positions_n": len(live.get("positions") or {}),
    }


def _heartbeat_loop(stop_event, context):
    try:
        while not stop_event.wait(float(HEARTBEAT_SEC)):
            try:
                now = datetime.now()
                b = _state_brief()
                nxt = "15:15 收盘扫描" if now.weekday() < 5 else "下一交易日"
                try:
                    _write_json(_state_dir() / "heartbeat.json", {
                        "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                        "phase": _phase_label(now), "version": VERSION,
                        "strategy_id": STRATEGY_ID, "running": True,
                        "pending_buy": b["pending_buy"], "pending_sell": b["pending_sell"],
                        "pending_buy_signals": b.get("pending_buy_signals"),
                        "pending_buy_blocked": b.get("pending_buy_blocked"),
                        "last_scan_as_of": b["last_scan_as_of"],
                    })
                except Exception:
                    pass
                _log("[srot] HB %s 运行中 | 阶段=%s | 待买可执行=%d 信号候选=%d 受阻=%d 待卖=%d | last_scan=%s | 持仓=%s | 资金=%s | 下次动作=%s" % (
                    now.strftime("%H:%M:%S"), _phase_label(now),
                    b["pending_buy"], b.get("pending_buy_signals", b["pending_buy"]),
                    b.get("pending_buy_blocked", 0), b["pending_sell"], b["last_scan_as_of"] or "-",
                    b["positions_n"], b["total_capital"] if b["total_capital"] is not None else "-", nxt))
            except Exception as e:
                try:
                    _log("[srot] HB 运行中 (状态读取异常: %s)" % str(e)[:80])
                except Exception:
                    pass
    finally:
        if stop_event.is_set():
            _append_event({"event": "heartbeat_exit", "reason": "stop_event"})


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
                              name="srot-heartbeat", daemon=True)
        th.start()
        _HB_STOP, _HB_THREAD = stop, th
    _log("[srot] 心跳线程已启动（每 %ds 打印一次存活心跳，非交易时段也打印）" % HEARTBEAT_SEC)


def _run_scan_slot(context, now, slot, source="schedule"):
    """执行一个收盘扫描槽：统一 enter/skip/finish/error 留痕 + 同槽去重（schedule 与 on_bar 共用）。"""
    t0 = _time.monotonic()
    today = str(now)[:10]
    ctx_now = getattr(context, "now", None)
    local_now = datetime.now()
    _append_event({"event": "sched_scan_enter", "local_now": local_now.strftime("%Y-%m-%d %H:%M:%S"),
                   "context_now": str(ctx_now) if ctx_now is not None else None,
                   "today": today, "slot": slot, "source": source})
    try:
        if getattr(context, "_srot_disabled", False):
            _append_event({"event": "sched_scan_skip", "reason": "disabled",
                           "today": today, "slot": slot, "source": source})
            return {"ok": False, "reason": "disabled"}
        if getattr(context, "_srot_scan_done_today", None) == today:
            _append_event({"event": "sched_scan_skip", "reason": "already_done",
                           "today": today, "slot": slot, "source": source})
            return {"ok": False, "reason": "already_done"}
        tried = getattr(context, "_srot_scan_tried", None)
        if tried is None:
            tried = set()
            context._srot_scan_tried = tried
        if slot in tried:
            _append_event({"event": "sched_scan_skip", "reason": "slot_already_tried",
                           "today": today, "slot": slot, "source": source})
            return {"ok": False, "reason": "slot_already_tried"}
        tried.add(slot)
        _log("[srot] SCHED_SCAN 触发 %s slot=%s source=%s（当日缓存扫描，可能耗时约 25s）" % (
            now.strftime("%H:%M:%S"), slot, source))
        r = run_daily_scan(context, now)
        ok = bool(r.get("ok"))
        if ok:
            context._srot_scan_done_today = today
        _append_event({"event": "sched_scan_finish", "ok": ok,
                       "reason": r.get("reason") or ("ok" if ok else "unknown"),
                       "cache_as_of": r.get("cache_as_of") or (today if ok else None),
                       "signals": r.get("signals"), "pending_sell": r.get("pending_sell"),
                       "today": today, "slot": slot, "source": source,
                       "elapsed_ms": int(round((_time.monotonic() - t0) * 1000))})
        return r
    except Exception as e:
        _append_event({"event": "sched_scan_error", "today": today, "slot": slot, "source": source,
                       "error_type": type(e).__name__,
                       "error": "%s:%s" % (type(e).__name__, str(e)[:160]),
                       "elapsed_ms": int(round((_time.monotonic() - t0) * 1000))})
        _log("[srot] SCHED_SCAN 异常: %s" % str(e)[:160])
        return {"ok": False, "reason": "scan_exception", "error": str(e)[:160]}


def _sched_scan(context):
    """定时任务：收盘后 15:15/16:05/16:35/17:05 尝试扫描；直到缓存更新到当日。"""
    ctx_now = getattr(context, "now", None)
    now = ctx_now or datetime.now()
    slot = now.strftime("%H:%M")
    return _run_scan_slot(context, now, slot, source="schedule")


# ══════════════════════════════════════════════════════════════════════
# GM 回调
# ══════════════════════════════════════════════════════════════════════
def init(context):
    _log("[srot] init %s strategy_id=%s root=%s" % (VERSION, STRATEGY_ID, str(DEFAULT_ROOT)))
    context._srot_date = None
    context._srot_executed_today = None
    context._srot_scan_done_today = None
    context._srot_scan_tried = set()
    context._srot_sold_today = set()
    context._srot_intraday_pending = set()
    context._srot_disabled = False
    context._srot_last_status = None
    context._srot_first_bar_date = None
    context._srot_last_run_log = None
    try:
        mode = getattr(context, "mode", None)
        if mode == MODE_BACKTEST:
            context._srot_disabled = True
            _log("[srot] backtest mode detected -> disabled (offline backtest only)")
            _append_event({"event": "init_disabled_backtest"})
            return
    except Exception:
        pass
    try:
        os.makedirs(_state_dir(), exist_ok=True)
    except Exception:
        pass
    _log("[srot] 配置: Top5板块(s_breakout2) x 首次站上5日线 x 弱转强(非龙头/60&20日弱>=0.4; 不回避大额) + 综合情绪分区放宽v1.13(comp>=40: launch>=2日/dd<=-10%; 平稳弱>=0.2/0.2; 强势恢复R2弱>=0.4/0.4; 板块仍要求绝对b_ret1>=2%; 放宽信号需全市场mkt>0; 板块内核心pct>=0.4优先占槽; 单板块最多占4/5槽) | 弱势comp<40: 主策略停新开仓, 防御子策略买避风港核心33(站上5日买, 20日波动最低优先, 20%小预算/最多1只, 仅comp>=40次日开盘清仓, 不做破5日止损) + 进攻保守仓: 仅情绪未过(relaxed_only+mkt_up)信号每日1只, 5%小预算/最多1只, 破MA5或comp>=40次日清仓 | 资金 5 槽 x 每槽<=总资金20% | 买入 09:30-09:45 | 盘中破MA5离场(防御除外) 09:31-14:57 | 收盘扫描 15:15/16:05/16:35/17:05")
    # 订阅基准指数 60s：即使空仓也有每分钟节拍驱动 on_bar
    try:
        subscribe(symbols=[BENCH_SYMBOL], frequency="60s", count=1,
                  fields="symbol,eob,open,high,low,close,volume,amount")
        _log("[srot] 已订阅基准 %s 60s bar（交易时段每分钟驱动 on_bar）" % BENCH_SYMBOL)
    except Exception as e:
        _log("[srot] 订阅基准失败: %s" % e)
    try:
        snap = _account_snapshot(context)
        if snap.get("ok"):
            pos = snap.get("positions") or {}
            if pos:
                _subscribe_codes(list(pos.keys()))
            _log("[srot] 账户就绪: 总资金=%s 可用现金=%s 持仓=%d只 %s" % (
                round(float(snap.get("total_capital") or 0), 2),
                round(float((snap.get("cash") or {}).get("available") or 0), 2),
                len(pos), list(pos.keys())))
            try:
                _init_now = getattr(context, "now", None) or datetime.now()
                _write_json(_state_dir() / "live_status.json", {
                    "ts": str(_init_now), "date": str(_init_now)[:10], "version": VERSION,
                    "strategy_id": STRATEGY_ID, "phase": _phase_label(_init_now),
                    "account_ok": True,
                    "total_capital": round(float(snap.get("total_capital") or 0), 2),
                    "cash": snap.get("cash"),
                    "positions": {c: {"qty": p.get("qty"), "available": p.get("available")}
                                  for c, p in pos.items()},
                    "scan_done": None, "executed_today": None,
                })
            except Exception:
                pass
        else:
            _log("[srot] 账户读取失败(%s) - 开盘执行时会重试；期间不会下单" % snap.get("error"))
    except Exception as e:
        _log("[srot] 账户初始化异常: %s" % str(e)[:160])
    _append_event({"event": "init", "version": VERSION, "strategy_id": STRATEGY_ID})
    # 注册收盘后定时扫描任务（不依赖 60s bar，收盘后仍会按时触发）
    registered_slots = []
    failed_slots = []
    for hh, mm in SCAN_SLOTS:
        slot = "%02d:%02d" % (hh, mm)
        time_rule = "%02d:%02d:00" % (hh, mm)
        try:
            schedule(schedule_func=_sched_scan, date_rule="1d", time_rule=time_rule)
            registered_slots.append(slot)
            _append_event({"event": "schedule_registered", "strategy_id": STRATEGY_ID,
                           "slot": slot, "time_rule": time_rule})
        except Exception as e:
            failed_slots.append(slot)
            _append_event({"event": "schedule_error", "strategy_id": STRATEGY_ID,
                           "slot": slot, "time_rule": time_rule,
                           "error_type": type(e).__name__,
                           "error": str(e)[:160]})
    if registered_slots:
        _log("[srot] 已注册收盘定时扫描: %s" % ", ".join(registered_slots))
    if failed_slots:
        _log("[srot] 注册定时扫描失败(on_bar 收盘兜底): failed=%s registered=%s" % (
            ", ".join(failed_slots), ", ".join(registered_slots)))
    # 当前状态摘要
    try:
        b = _state_brief()
        _log("[srot] 当前状态: 待买=%d 待卖=%d | last_scan=%s | 上次扫描Top5=%s" % (
            b["pending_buy"], b["pending_sell"], b["last_scan_as_of"] or "-",
            ",".join(b["last_scan_top"]) or "-"))
    except Exception:
        pass
    # 2026-12-30 owner：重启时处于开盘前/买入窗口内 → 用当前代码重扫上一收盘日重建 pending
    try:
        _now_rep = getattr(context, "now", None) or datetime.now()
        if hasattr(_now_rep, "time") and dtime(15, 15) > _now_rep.time():
            _repair_pending_for_open(context, _now_rep)
    except Exception as e:
        _log("[srot] startup pending repair skipped: %s" % str(e)[:160])
    # 若在收盘数据就绪后启动，立即补做一次当日扫描（给次日开盘用；失败则等下一交易日）
    try:
        _now = getattr(context, "now", None) or datetime.now()
        if hasattr(_now, "time") and _now.time() >= dtime(15, 15) and _now.weekday() < 5:
            _log("[srot] 启动时间在收盘后，立即补扫当日数据 ...")
            r = run_daily_scan(context, _now)
            if r.get("ok"):
                context._srot_scan_done_today = str(_now)[:10]
    except Exception as e:
        _log("[srot] init scan skipped: %s" % e)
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
    _log("[srot] 启动完成: 策略运行中（阶段=%s；交易时段每分钟打印 RUN，非交易时段每%ds打印 HB）" % (
        _phase_label(datetime.now()), HEARTBEAT_SEC))


def on_bar(context, bars):
    if getattr(context, "_srot_disabled", False):
        return
    try:
        now = getattr(context, "now", None) or datetime.now()
        today = str(now)[:10]
        t = now.time()
        if getattr(context, "_srot_date", None) != today:
            context._srot_date = today
            context._srot_executed_today = None
            context._srot_scan_done_today = None
            context._srot_scan_tried = set()
            context._srot_sold_today = set()
            context._srot_intraday_pending = set()
            context._srot_first_bar_date = None
            _append_event({"event": "date_reset", "date": today})
        if getattr(context, "_srot_first_bar_date", None) != today and bars:
            context._srot_first_bar_date = today
            syms = [_field(b, "symbol") for b in bars][:3]
            _log("[srot] FIRST_BAR %s 收到 bar=%d 条 (%s...) 阶段=%s" % (
                now.strftime("%H:%M:%S"), len(bars), ",".join(str(x) for x in syms),
                _phase_label(now)))
        if t < dtime(9, 30):
            return
        # 1) 开盘执行 pending（09:30~09:45，每日一次）
        if BUY_WINDOW[0] <= t <= BUY_WINDOW[1] and context._srot_executed_today != today:
            context._srot_executed_today = today
            try:
                execute_open_orders(context, now)
            except Exception as e:
                _append_event({"event": "open_exec_error", "date": today, "error": str(e)[:200]})
                _log("[srot] open exec error: %s" % e)
        # 2) 盘中破 MA5 离场
        if EXIT_WINDOW[0] <= t <= EXIT_WINDOW[1]:
            try:
                check_intraday_exits(context, bars, now)
            except Exception as e:
                _append_event({"event": "intraday_exit_error", "date": today, "error": str(e)[:200]})
        # 3) 收盘后扫描（多时点重试，直到缓存更新到 today；同槽已由 schedule 执行则跳过）
        if context._srot_scan_done_today != today and t >= dtime(*SCAN_SLOTS[0]):
            for hh, mm in SCAN_SLOTS:
                slot = "%02d:%02d" % (hh, mm)
                if t < dtime(hh, mm) or slot in context._srot_scan_tried:
                    continue
                _run_scan_slot(context, now, slot, source="on_bar")
                break
        # 4) 状态心跳（最多 60s 一次）+ 运行日志（证明策略在跑）
        try:
            last = getattr(context, "_srot_last_status", None)
            if last is None or (now - last).total_seconds() >= 60:
                context._srot_last_status = now
                snap = _account_snapshot(context)
                status = {
                    "ts": str(now), "date": today, "version": VERSION,
                    "strategy_id": STRATEGY_ID,
                    "phase": _phase_label(now),
                    "account_ok": snap.get("ok"),
                    "total_capital": round(snap.get("total_capital", 0.0), 2) if snap.get("ok") else None,
                    "cash": snap.get("cash") if snap.get("ok") else None,
                    "positions": {c: {"qty": p.get("qty"), "available": p.get("available")}
                                  for c, p in (snap.get("positions") or {}).items()},
                    "scan_done": context._srot_scan_done_today,
                    "executed_today": context._srot_executed_today,
                }
                _write_json(_state_dir() / "live_status.json", status)
                pb = _state_brief()
                _log("[srot] RUN %s 运行中 | 阶段=%s | 总资金=%s 可用=%s 持仓=%d/%d %s | scan_today=%s exec_today=%s | 待买=%d 待卖=%d" % (
                    now.strftime("%H:%M:%S"), status["phase"],
                    status["total_capital"] if status["total_capital"] is not None else "-",
                    round(float((status["cash"] or {}).get("available") or 0), 2) if status["cash"] else "-",
                    len(status["positions"]), MAX_SLOTS, list(status["positions"].keys()),
                    status["scan_done"] or "-", status["executed_today"] or "-",
                    pb["pending_buy"], pb["pending_sell"]))
        except Exception:
            pass
    except Exception as e:
        _log("[srot] on_bar error: %s: %s" % (type(e).__name__, str(e)[:160]))


def _sync_pending_execution_fill(sdir, rec):
    """把实际成交字段回写 pending.execution.bought 对应 order_id（仅未来自然回报）。"""
    if not isinstance(rec, dict) or not rec.get("order_id"):
        return
    fp = Path(sdir) / "pending.json"
    pending = _read_json(fp) or {}
    bought = (pending.get("execution") or {}).get("bought") or []
    changed = False
    for item in bought:
        if not isinstance(item, dict):
            continue
        if str(item.get("order_id") or "") == str(rec.get("order_id")):
            for k in ("fill_status", "last_order_status", "actual_fill_qty",
                      "actual_fill_price", "actual_fill_vwap", "actual_gross_amount",
                      "actual_amount", "actual_fee", "fee_basis", "actual_total_cost"):
                if k in rec:
                    item[k] = rec.get(k)
            changed = True
    if changed:
        _write_json(fp, pending)


def on_order_status(context, order):
    try:
        sym = _field(order, "symbol")
        code = _gm_to_code(sym)
        status = _field(order, "status")
        side = _field(order, "side")
        vol = _field(order, "volume")
        price = _field(order, "filled_vwap") or _field(order, "vwap") or 0
        side_s = "BUY" if side == 1 else ("SELL" if side == 2 else str(side))
        _now = getattr(context, "now", None) or datetime.now()
        ts_str = str(_now)
        order_id = _field(order, "id") or _field(order, "order_id") or ""
        rec = None
        try:
            from core import order_ledger as _OL
            sdir = _state_dir()
            ledger = _read_json(sdir / "slot_ledger.json") or {"entries": []}
            order_id = order_id or _OL.extract_order_id(order)
            rec = _OL.apply_order_status(ledger, order, code=code, side=side_s, now_str=ts_str)
            if rec is not None:
                _write_json(sdir / "slot_ledger.json", ledger)
                _sync_pending_execution_fill(sdir, rec)
        except Exception as _le:
            _log("[srot] order ledger update error: %s" % str(_le)[:160])
        ev = {"event": "order_status", "code": code, "symbol": sym,
              "side": side_s, "status": status, "volume": vol,
              "price": price, "order_id": order_id, "ts": ts_str}
        if isinstance(rec, dict):
            ev.update({"fill_status": rec.get("fill_status"),
                       "actual_fill_qty": rec.get("actual_fill_qty"),
                       "actual_fill_price": rec.get("actual_fill_price"),
                       "actual_fee": rec.get("actual_fee"),
                       "actual_total_cost": rec.get("actual_total_cost")})
        _append_event(ev)
        # 2026-12-30 owner：实际成交（status=3）立即推飞书成交通知（含实际成交量/成交价）
        if status == 3 and side_s in ("BUY", "SELL") and code:
            try:
                row, _today = _trade_alert_row_for_order(context, order, side_s, code, status, vol, price)
                _notify_trade_alert([row], date=_today,
                                    executed_at=(_now.strftime("%H:%M:%S") if hasattr(_now, "strftime") else str(_now)[11:19]),
                                    source="订单成交")
            except Exception as e:
                _log("[srot] order status alert error: %s" % str(e)[:160])
        if side_s == "SELL" and status in (3, 4, 5, 8, 12):
            try:
                context._srot_intraday_pending.discard(code)
            except Exception:
                pass
        _log("[srot] ORDER_STATUS %s %s status=%s vol=%s px=%s fill_status=%s actual_qty=%s fee=%s" % (
            code, side_s, status, vol, price,
            (rec or {}).get("fill_status") if isinstance(rec, dict) else None,
            (rec or {}).get("actual_fill_qty") if isinstance(rec, dict) else None,
            (rec or {}).get("actual_fee") if isinstance(rec, dict) else None))
    except Exception as e:
        _log("[srot] on_order_status error: %s" % e)


def on_backtest_finished(context, indicator):
    _append_event({"event": "backtest_finished", "indicator": indicator})
    _log("[srot] backtest finished")


__all__ = ["init", "on_bar", "on_order_status", "on_backtest_finished",
           "execute_open_orders", "run_daily_scan", "check_intraday_exits",
           "parse_positions", "parse_cash", "compute_total_capital",
           "STRATEGY_ID", "MAX_SLOTS", "SLOT_PCT", "VERSION"]
