# -*- coding: utf-8 -*-
"""OSC 完整生产逻辑 · 掘金 MODE_BACKTEST 隔离宿主（2026-12-19）。

用途：把最新 `execution/auto/oversold_gap_confirm` 生产逻辑原样放进掘金量化
MODE_BACKTEST 做长期离线回测。宿主只做四件事：
  1. 注入生产 `GmServices` / `Runtime`（下单/查账/归属/参数全部复用生产代码）；
  2. 为离线回测提供 PIT 行情适配：所有 GM `history/history_n` 注入
     `end_time <= context.now` 与 `adjust_end_time = 模拟当日`（避免未来数据/
     未来复权）；`current()` 用当日截至当前的 60s 棒合成快照；
  3. 复用生产 gm_main 的盘前/盘中 regime 刷新逻辑（`_gm/analysis/index_regime`），
     喂给 OSC 的分板买闸；
  4. 在 `on_order_status` 回调中调用生产 `fillbackfill.apply_fill/apply_reject`，
     镜像 gm_main 的成交事件驱动回填。

硬隔离：
  · 仅允许 MODE_BACKTEST；任何回调/下单入口发现非回测模式直接抛错；
  · 所有账本/留痕/影子/门控样本只落 `OSC_FULL_BT_CONFIG.sandbox_root` 下；
  · 不写生产事件桥、不推飞书、不做实盘持仓回写。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import importlib
import importlib.util
import json
import math
import os
import sys
import time as _time
from collections import defaultdict
from functools import partial
from pathlib import Path

import pandas as pd

_SESSION = None


class _SimDateTime(_dt.datetime):
    """让生产模块里的 `datetime.now()` 走模拟时钟（仅离线回测时间戳/覆盖闸用）。"""

    _clock = None

    @classmethod
    def now(cls, tz=None):
        cur = cls._clock() if callable(cls._clock) else _dt.datetime.now()
        if tz is not None:
            cur = cur.replace(tzinfo=tz)
        return cls(cur.year, cur.month, cur.day, cur.hour, cur.minute,
                   cur.second, cur.microsecond, tzinfo=cur.tzinfo)


def _get(obj, *names, default=None):
    if obj is None:
        return default
    for name in names:
        try:
            if isinstance(obj, dict):
                val = obj.get(name)
            else:
                val = getattr(obj, name, None)
        except Exception:
            val = None
        if val is not None and val != "":
            return val
    return default


def _naive_dt(value):
    if isinstance(value, str):
        s = value.strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return _dt.datetime.strptime(s, fmt)
            except ValueError:
                continue
        try:
            value = _dt.datetime.fromisoformat(s)
        except Exception:
            return None
    if not isinstance(value, _dt.datetime):
        return None
    if value.tzinfo is not None:
        value = value.replace(tzinfo=None)
    return value


def _json_safe(obj):
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (_dt.datetime, _dt.date)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(x) for x in obj]
    try:
        if hasattr(obj, "item"):
            return _json_safe(obj.item())
        if hasattr(obj, "tolist"):
            return _json_safe(obj.tolist())
    except Exception:
        pass
    return str(obj)


def _atomic_json(path, payload):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_json_safe(payload), f, ensure_ascii=False, indent=2, allow_nan=False)
    os.replace(tmp, str(path))


def _append_jsonl(path, payload):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(_json_safe(payload), ensure_ascii=False, allow_nan=False) + "\n")


class _BacktestContext(object):
    """只给 OSC/网关看的 context 视图；额外字段落在本对象上，不污染 SDK context。"""

    def __init__(self, raw_context, now, mode):
        object.__setattr__(self, "_raw", raw_context)
        self.now = now
        self.mode = mode
        self.cur_date = None
        self.last_index_regime = "range"
        self.last_index_score = 0.0
        self.last_index_regime_ctx = {}
        self.board_regime = {}
        self.board_regime_ctx = {}
        self._board_gm_symbols = []
        self._pending_recon = {}
        self._fills_done = set()
        self._terminal_done = set()
        self._terminal_osc_done = set()
        self.rejected_order_count = 0

    def account(self):
        raw = object.__getattribute__(self, "_raw")
        acct = getattr(raw, "account", None)
        return acct() if callable(acct) else acct

    def __getattr__(self, name):
        raw = object.__getattribute__(self, "_raw")
        return getattr(raw, name)


class _SandboxBookOwner(object):
    id = "osc"

    def __init__(self, session):
        self._session = session

    def _open(self):
        try:
            return dict((self._session.executor.load_book(self._session.book_dir).get("open") or {}))
        except Exception:
            return {}

    def owns(self, code):
        return str(code) in self._open()

    def owned_codes(self):
        return sorted(self._open())


class _PitProvider(object):
    """prescreen.default_provider() 的离线 PIT 替身。"""

    def __init__(self, session):
        self._s = session

    def daily_many(self, codes, days=250):
        return self._s.pit_daily_many(codes, days=days)


class _Session(object):
    def __init__(self, config_path):
        with open(config_path, encoding="utf-8") as f:
            self.config = json.load(f)
        self.out_dir = str(self.config["run_dir"])
        self.sandbox_root = str(self.config["sandbox_root"])
        self.book_dir = str(self.config["book_dir"])
        self.repo_root = str(self.config["repo_root"])
        self.strategy_id = str(self.config.get("strategy_id") or "")
        self.now_naive = _naive_dt(self.config.get("start") or "2026-06-22 09:25:00")
        self.now_naive = self.now_naive or _dt.datetime.now()
        self.today_str = self.now_naive.strftime("%Y-%m-%d")
        self.now = self.now_naive
        self._log_count = 0
        self._history_calls = 0
        self._history_errors = []
        self._sdk_calls = defaultdict(int)
        self._prev_close_cache = {}
        self._temp_cache = {}
        self._panel_frames = {}
        self._panel_dates = {}
        self._panel_closes = {}
        self._last_ir_date = None
        self._daily_equity = {}
        self._order_callbacks = []
        self._order_seen = {}
        self._callback_seq = 0
        self._subscribed = ["SHSE.600000"]
        self.err = None
        self.bootstrapped = False

    # ── logging / output ──────────────────────────────────────
    def log(self, *args, **kwargs):
        msg = " ".join(str(a) for a in args)
        self._log_count += 1
        try:
            with open(os.path.join(self.out_dir, "run.log"), "a", encoding="utf-8") as f:
                f.write("[%s] %s\n" % (self.now_naive.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except Exception:
            pass
        try:
            print(msg, flush=True)
        except UnicodeEncodeError:
            try:
                enc = getattr(sys.stdout, "encoding", None) or "gbk"
                print(msg.encode(enc, "replace").decode(enc, "replace"), flush=True)
            except Exception:
                pass
        except Exception:
            pass

    def audit(self, record):
        rec = dict(record or {})
        rec.setdefault("_bt_sim_time", self.now_naive.strftime("%Y-%m-%d %H:%M:%S"))
        _append_jsonl(os.path.join(self.out_dir, "audit.jsonl"), rec)

    def risk(self, now, kind, detail, code=""):
        _append_jsonl(os.path.join(self.out_dir, "risk.jsonl"), {
            "time": str(now), "kind": str(kind), "detail": str(detail),
            "code": str(code or ""), "_bt_sim_time": self.now_naive.strftime("%Y-%m-%d %H:%M:%S")})

    def write_order(self, t, code, side, qty, px, order_type=""):
        _append_jsonl(os.path.join(self.out_dir, "order_events.jsonl"), {
            "event": "order", "time": str(t), "code": str(code), "side": str(side),
            "qty": int(qty or 0), "px": float(px or 0), "order_type": str(order_type)})

    def write_order_ack(self, t, code, side, qty, px, order_id="", order_type=""):
        _append_jsonl(os.path.join(self.out_dir, "order_events.jsonl"), {
            "event": "order_ack", "time": str(t), "code": str(code), "side": str(side),
            "qty": int(qty or 0), "px": float(px or 0), "order_id": str(order_id or ""),
            "order_type": str(order_type)})

    def mark_pending_recon(self, context, code, sym, side, qty, px, orders,
                           order_price_kind="market_protection"):
        try:
            _ids = []
            for _o in (orders if isinstance(orders, list) else [orders]):
                _i = _get(_o, "id", "order_id", "cl_ord_id")
                if _i:
                    _ids.append(str(_i))
            rec = getattr(context, "_pending_recon", None)
            if rec is None:
                context._pending_recon = {}
                rec = context._pending_recon
            rec[str(sym)] = {"code": code, "sym": sym, "side": side, "qty": int(qty or 0),
                             "px": float(px or 0), "order_price_kind": str(order_price_kind or ""),
                             "ts_dt": self.now_naive, "order_ids": _ids, "closed": False}
        except Exception:
            pass

    # ── helpers ───────────────────────────────────────────────
    def raw_code(self, symbol):
        return str(symbol or "").replace("SHSE.", "").replace("SZSE.", "").replace("BJ.", "")

    def code_to_gm(self, code):
        c = str(code or "")
        return ("SHSE." if c[:1] in "569" else "SZSE.") + c

    def sdk_call(self, desc, fn, *a, **k):
        self._sdk_calls[str(desc)] += 1
        return fn(*a, **k)

    def noop_sleep(self, seconds):
        return None

    def kill_switch(self):
        return False

    def latest_sent_ma(self):
        """PIT 温度：取 composite_temp 中严格早于模拟当日的最后一根（T-1 口径）。"""
        today = self.today_str
        if today in self._temp_cache:
            return self._temp_cache[today]
        val = None
        try:
            fp = os.path.join(self.sandbox_root, "t_io", "index_regime", "composite_temp.json")
            if not os.path.exists(fp):
                fp = os.path.join(self.repo_root, "t_io", "index_regime", "composite_temp.json")
            with open(fp, encoding="utf-8") as f:
                raw = json.load(f) or {}
            keys = sorted(k for k in raw.keys() if str(k)[:10] < today)
            if keys:
                v = raw[keys[-1]].get("sent_ma")
                val = float(v) if v is not None else None
        except Exception:
            val = None
        self._temp_cache[today] = val
        return val

    def _now_str(self):
        return self.now_naive.strftime("%Y-%m-%d %H:%M:%S")

    def _clamp_end_time(self, value):
        """把 GM 查询的 end_time 截断到模拟当前时刻；缺省也用模拟当前时刻。"""
        now = self.now_naive
        if value is None:
            return now
        parsed = _naive_dt(value)
        if parsed is None:
            return value
        return min(parsed, now)

    def _normalize_history_kwargs(self, kwargs, fn_name):
        kw = dict(kwargs)
        api = self.api
        # end_time
        if fn_name == "history":
            end = kw.get("end_time")
            if end is None:
                kw["end_time"] = self._now_str()
            else:
                clamped = self._clamp_end_time(end)
                kw["end_time"] = clamped.strftime("%Y-%m-%d %H:%M:%S") if isinstance(clamped, _dt.datetime) else clamped
        else:  # history_n
            end = kw.get("end_time")
            clamped = self._clamp_end_time(end)
            if isinstance(clamped, _dt.datetime):
                kw["end_time"] = clamped.strftime("%Y-%m-%d %H:%M:%S")
        # PIT 复权：ADJUST_PREV 不传 adjust_end_time 会用最新复权因子改历史价
        adjust = kw.get("adjust")
        if adjust == getattr(api, "ADJUST_PREV", None) and not kw.get("adjust_end_time"):
            kw["adjust_end_time"] = self.today_str
        return kw

    def call_history(self, fn_name, *args, **kwargs):
        self._history_calls += 1
        kw = self._normalize_history_kwargs(kwargs, fn_name)
        fn = getattr(self.api, fn_name)
        try:
            return fn(*args, **kw)
        except Exception as exc:
            self._history_errors.append({"fn": fn_name, "time": self._now_str(),
                                         "error": "%s:%s" % (type(exc).__name__, str(exc)[:200])})
            raise

    def history(self, *args, **kwargs):
        return self.call_history("history", *args, **kwargs)

    def history_n(self, *args, **kwargs):
        return self.call_history("history_n", *args, **kwargs)

    def _plain(self, obj):
        try:
            if isinstance(obj, dict):
                return {str(k): self._plain(v) for k, v in obj.items()}
            if isinstance(obj, (list, tuple)):
                return [self._plain(x) for x in obj]
        except Exception:
            pass
        return obj

    def get_orders(self, *args, **kwargs):
        self._sdk_calls["get_orders"] += 1
        rows = self.api.get_orders(*args, **kwargs)
        return [self._plain(r) for r in (rows or [])]

    def order_volume(self, **kwargs):
        # 硬闸：任何下单原语只允许 MODE_BACKTEST。
        raw_ctx = self.context._raw if self.context is not None else None
        mode = getattr(raw_ctx, "mode", None) if raw_ctx is not None else None
        if mode != getattr(self.api, "MODE_BACKTEST", 2):
            raise RuntimeError("OSC_FULL_BT_REFUSE_NON_BACKTEST_ORDER mode=%r" % (mode,))
        self._sdk_calls["order_volume"] += 1
        _append_jsonl(os.path.join(self.out_dir, "order_events.jsonl"), {
            "event": "sdk_order_volume", "time": self._now_str(),
            "symbol": kwargs.get("symbol"), "volume": kwargs.get("volume"),
            "side": kwargs.get("side"), "order_type": kwargs.get("order_type"),
            "price": kwargs.get("price"), "position_effect": kwargs.get("position_effect")})
        rows = self.api.order_volume(**kwargs)
        if isinstance(rows, list):
            plain = [self._plain(r) for r in rows]
        else:
            plain = self._plain(rows)
        _append_jsonl(os.path.join(self.out_dir, "order_events.jsonl"), {
            "event": "sdk_order_volume_response", "time": self._now_str(), "response": plain})
        return rows

    def order_cancel(self, *args, **kwargs):
        self._sdk_calls["order_cancel"] += 1
        fn = getattr(self.api, "order_cancel", None)
        if fn is None:
            raise AttributeError("order_cancel_unavailable")
        return fn(*args, **kwargs)

    # ── PIT current snapshot ──────────────────────────────────
    def _prev_close(self, symbol):
        sym = str(symbol)
        key = (self.today_str, sym)
        if key in self._prev_close_cache:
            return self._prev_close_cache[key]
        val = None
        try:
            rows = self.call_history(
                "history_n", symbol=sym, frequency="1d", count=6,
                end_time=self.today_str + " 09:25:00",
                fields="symbol,eob,close", adjust=self.api.ADJUST_PREV,
                adjust_end_time=self.today_str, df=False)
            best_date, best_close = "", None
            for row in (rows or []):
                raw_eob = _get(row, "eob")
                eob = _naive_dt(raw_eob)
                d = eob.strftime("%Y-%m-%d") if eob is not None else str(raw_eob)[:10]
                c = float(_get(row, "close") or 0)
                if d < self.today_str and c > 0 and d >= best_date:
                    best_date, best_close = d, c
            val = best_close
        except Exception:
            val = None
        self._prev_close_cache[key] = val
        return val

    def snapshot_current(self, symbols):
        raw_syms = symbols
        if isinstance(raw_syms, str):
            syms = [raw_syms]
        else:
            syms = [str(s) for s in (raw_syms or []) if s]
        if not syms:
            return []
        bars_by_sym = defaultdict(list)
        df = None
        try:
            df = self.call_history(
                "history", symbol=syms, frequency="60s",
                start_time=self.today_str + " 09:25:00", end_time=self._now_str(),
                fields="symbol,eob,open,high,low,close,volume,amount",
                adjust=self.api.ADJUST_PREV, adjust_end_time=self.today_str, df=True)
        except Exception as exc:
            self.log("[BT] current snapshot history failed: %s:%s" % (type(exc).__name__, str(exc)[:120]))
        if df is not None and len(df):
            try:
                rows = df.to_dict("records")
            except Exception:
                rows = []
            for row in rows:
                sym = str(row.get("symbol") or "")
                eob = _naive_dt(row.get("eob"))
                if not sym or eob is None or eob.strftime("%Y-%m-%d") != self.today_str:
                    continue
                bars_by_sym[sym].append(row)
        out = []
        for sym in syms:
            rows = bars_by_sym.get(sym) or []
            price = op = hi = lo = None
            cuma = cumv = 0.0
            if rows:
                rows.sort(key=lambda r: str(r.get("eob") or ""))
                first, last = rows[0], rows[-1]
                price = float(last.get("close") or 0) or None
                op = float(first.get("open") or 0) or price
                hi = max(float(r.get("high") or 0) for r in rows) or price
                lo_candidates = [float(r.get("low") or 0) for r in rows if float(r.get("low") or 0) > 0]
                lo = min(lo_candidates) if lo_candidates else price
                cuma = sum(float(r.get("amount") or 0) for r in rows)
                cumv = sum(float(r.get("volume") or 0) for r in rows)
            if not price or price <= 0:
                # 兜底：原始 current（可能只有 price）
                try:
                    raw = self.api.current(symbols=[sym])
                    r0 = raw[0] if isinstance(raw, (list, tuple)) and raw else raw
                    price = float(_get(r0, "price") or 0) or None
                    op = float(_get(r0, "open") or 0) or price
                    hi = float(_get(r0, "high") or 0) or price
                    lo = float(_get(r0, "low") or 0) or price
                    cuma = float(_get(r0, "cum_amount") or 0)
                    cumv = float(_get(r0, "cum_volume") or 0)
                except Exception:
                    price = None
            if not price or price <= 0:
                continue
            code = self.raw_code(sym)
            is_index = sym in getattr(self, "board_symbols", set())
            ask_v = 1000000000
            if not is_index:
                pc = self._prev_close(sym)
                if pc and pc > 0:
                    try:
                        lu = self.backfill.limit_up_price(pc, code)
                    except Exception:
                        lu = None
                    if lu and price >= lu - 1e-6:
                        ask_v = 0
            out.append({
                "symbol": sym, "price": price, "open": op or price,
                "high": hi or price, "low": lo or price,
                "cum_volume": cumv, "cum_amount": cuma,
                "volume": cumv, "amount": cuma,
                "quotes": [{"ask_v": ask_v, "bid_v": 1000, "ask_p": price, "bid_p": price}],
            })
        return out

    def current(self, symbols=None, fields="", include_call_auction=False):
        return self.snapshot_current(symbols)

    # ── PIT prescreen provider ────────────────────────────────
    def _load_daily_panel(self):
        """一次批量预取全市场日线（末复权基期 = 回测末日），后续按日只用 < today 的行。

        ⚠️ 价格绝对水平是「末日复权基期」；同票窗口内所有 < today 的日期同乘一个常数，
        因此板块涨幅/超跌(prev_close<MA20)判定与 PIT 当日基期完全一致。真正进入决策的
        prev_close/ma20 会在 rescale_candidates 里用当日 PIT 因子换回当日复权基期。
        """
        t0 = _time.time()
        try:
            full = True
            bmap = self.prescreen.universe_board_map(full_market=full)
            codes = self.prescreen._codes_with_board(bmap)
        except Exception as exc:
            self.log("[BT] panel universe failed: %s:%s" % (type(exc).__name__, str(exc)[:160]))
            return 0
        if not codes:
            return 0
        start_dt = _naive_dt(self.config.get("start")) or self.now_naive
        end_dt = _naive_dt(self.config.get("end")) or self.now_naive
        start_str = (start_dt - _dt.timedelta(days=70)).strftime("%Y-%m-%d 00:00:00")
        end_date = end_dt.strftime("%Y-%m-%d")
        end_str = end_dt.strftime("%Y-%m-%d 15:30:00")
        frames, dates_map, closes_map = {}, {}, {}
        total_rows = 0
        chunk_size = 900
        for i in range(0, len(codes), chunk_size):
            chunk = codes[i:i + chunk_size]
            syms = [self.code_to_gm(c) for c in chunk]
            sym_to_code = {s: c for s, c in zip(syms, chunk)}
            try:
                df = self.api.history(
                    symbol=syms, frequency="1d", start_time=start_str, end_time=end_str,
                    fields="symbol,eob,close", adjust=self.api.ADJUST_PREV,
                    adjust_end_time=end_date, df=True)
            except Exception as exc:
                self.log("[BT] panel preload chunk=%d failed: %s:%s" % (
                    i // chunk_size, type(exc).__name__, str(exc)[:180]))
                continue
            if df is None or len(df) == 0:
                continue
            try:
                rows = df.to_dict("records")
            except Exception:
                rows = []
            tmp = defaultdict(dict)
            for row in rows:
                sym = str(row.get("symbol") or "")
                code = sym_to_code.get(sym)
                if not code:
                    continue
                eob = _naive_dt(row.get("eob"))
                if eob is None:
                    continue
                d = eob.strftime("%Y-%m-%d")
                try:
                    close = float(row.get("close") or 0)
                except Exception:
                    continue
                if close > 0:
                    tmp[code][d] = close
            for code, dv in tmp.items():
                ds = sorted(dv)
                vals = [dv[d] for d in ds]
                frames[code] = pd.DataFrame({"date": ds, "close": vals})
                dates_map[code] = ds
                closes_map[code] = vals
                total_rows += len(ds)
            self.log("[BT] panel preload %d/%d codes rows=%d elapsed=%.1fs" % (
                min(i + chunk_size, len(codes)), len(codes), total_rows, _time.time() - t0))
        self._panel_frames = frames
        self._panel_dates = dates_map
        self._panel_closes = closes_map
        self.log("[BT] panel preload done codes=%d rows=%d sec=%.1f base_end=%s" % (
            len(frames), total_rows, _time.time() - t0, end_date))
        return len(frames)

    def _panel_close_on(self, code, date_str):
        ds = (self._panel_dates or {}).get(str(code)) or []
        if not ds:
            return None
        import bisect
        j = bisect.bisect_left(ds, str(date_str))
        if j < len(ds) and ds[j] == str(date_str):
            return self._panel_closes[str(code)][j]
        return None

    def rescale_candidates(self, cand, today_str):
        """把 premarket_candidates 的 prev_close/ma20 从末日复权基期换回当日 PIT 基期。"""
        if not cand:
            return cand
        D = str(today_str)[:10]
        codes = sorted(str(c) for c in cand.keys())
        syms = [self.code_to_gm(c) for c in codes]
        sym_to_code = {s: c for s, c in zip(syms, codes)}
        start = (_dt.datetime.strptime(D, "%Y-%m-%d") - _dt.timedelta(days=20)).strftime("%Y-%m-%d 00:00:00")
        try:
            df = self.call_history(
                "history", symbol=syms, frequency="1d", start_time=start,
                end_time=D + " 09:25:00", fields="symbol,eob,close",
                adjust=self.api.ADJUST_PREV, adjust_end_time=D, df=True)
        except Exception as exc:
            self.log("[BT] rescale candidates query failed: %s:%s" % (
                type(exc).__name__, str(exc)[:160]))
            return {}
        last = {}
        if df is not None and len(df):
            try:
                rows = df.to_dict("records")
            except Exception:
                rows = []
            for row in rows:
                sym = str(row.get("symbol") or "")
                code = sym_to_code.get(sym)
                if not code:
                    continue
                eob = _naive_dt(row.get("eob"))
                if eob is None:
                    continue
                d = eob.strftime("%Y-%m-%d")
                if d >= D:
                    continue
                try:
                    close = float(row.get("close") or 0)
                except Exception:
                    continue
                if close > 0 and (code not in last or d >= last[code][0]):
                    last[code] = (d, close)
        out = {}
        dropped = []
        for code in codes:
            v = cand.get(code)
            if not isinstance(v, dict):
                continue
            hit = last.get(code)
            if not hit:
                dropped.append(code)
                continue
            d, pit_close = hit
            panel_px = self._panel_close_on(code, d)
            if not panel_px or panel_px <= 0:
                dropped.append(code)
                continue
            factor = float(pit_close) / float(panel_px)
            if not math.isfinite(factor) or factor <= 0:
                dropped.append(code)
                continue
            nv = dict(v)
            try:
                nv["prev_close"] = float(v["prev_close"]) * factor
                nv["ma20"] = float(v["ma20"]) * factor
            except Exception:
                dropped.append(code)
                continue
            out[code] = nv
        if dropped:
            self.log("[BT] rescale dropped %d/%d candidates (missing PIT factor)" % (
                len(dropped), len(codes)))
        return out

    def pit_daily_many(self, codes, days=250):
        codes = [str(c) for c in (codes or []) if c]
        out = {}
        if not codes:
            return out
        if getattr(self, "_panel_frames", None):
            import bisect
            D = self.today_str
            dates_map = self._panel_dates
            closes_map = self._panel_closes
            try:
                days_i = max(40, int(days or 40))
            except Exception:
                days_i = 40
            keep = days_i + 5
            for c in codes:
                ds = dates_map.get(c)
                if not ds:
                    continue
                n = bisect.bisect_left(ds, D)
                if n < 2:
                    continue
                lo = max(0, n - keep)
                out[c] = pd.DataFrame({"date": ds[lo:n], "close": closes_map[c][lo:n]})
            return out
        # fallback: 未预加载时按较短窗口批量取 PIT 日线
        try:
            days_i = max(int(days or 40), 40)
        except Exception:
            days_i = 40
        start = (self.now_naive - _dt.timedelta(days=days_i * 2 + 10)).strftime("%Y-%m-%d 00:00:00")
        for i in range(0, len(codes), 800):
            chunk = codes[i:i + 800]
            syms = [self.code_to_gm(c) for c in chunk]
            sym_to_code = {s: c for s, c in zip(syms, chunk)}
            try:
                df = self.call_history(
                    "history", symbol=syms, frequency="1d",
                    start_time=start, end_time=self._now_str(),
                    fields="symbol,eob,close", adjust=self.api.ADJUST_PREV,
                    adjust_end_time=self.today_str, df=True)
            except Exception as exc:
                self.log("[BT] pit_daily_many failed chunk=%d: %s:%s" % (
                    i // 800, type(exc).__name__, str(exc)[:160]))
                continue
            if df is None or len(df) == 0:
                continue
            try:
                rows = df.to_dict("records")
            except Exception:
                rows = []
            tmp = defaultdict(list)
            for row in rows:
                sym = str(row.get("symbol") or "")
                code = sym_to_code.get(sym)
                if not code:
                    continue
                eob = _naive_dt(row.get("eob"))
                if eob is None:
                    continue
                d = eob.strftime("%Y-%m-%d")
                if d >= self.today_str:
                    continue
                try:
                    close = float(row.get("close") or 0)
                except Exception:
                    continue
                if close > 0:
                    tmp[code].append((d, close))
            for code, vals in tmp.items():
                vals.sort()
                dedup = {}
                for d, c in vals:
                    dedup[d] = c
                dates = sorted(dedup)
                if dates:
                    out[code] = pd.DataFrame({"date": dates, "close": [dedup[d] for d in dates]})
        return out

    # ── regime (mirror gm_main live path) ─────────────────────
    def _ir_expected_effective_date(self, target, mode):
        target = str(target)[:10]
        if mode in ("eod", "tail"):
            return target
        if mode not in ("morning", "live"):
            return None
        ts = pd.Timestamp(target) - pd.Timedelta(days=1)
        while ts.weekday() >= 5:
            ts -= pd.Timedelta(days=1)
        return ts.strftime("%Y-%m-%d")

    def _ir_degraded_context(self, target, mode, symbol, reason, error=None):
        ctx = {"requested_date": str(target)[:10], "input_last_date": None,
               "effective_date": None,
               "expected_effective_date": self._ir_expected_effective_date(target, mode),
               "forming_bar_removed": False, "input_version": None,
               "input_rows": 0, "effective_rows": 0, "data_source": None,
               "mode": mode, "index_symbol": symbol, "date": str(target)[:10],
               "regime": None, "score": 0.0, "degraded": [str(reason)],
               "gate_advice": "normal_t"}
        if error:
            ctx["error"] = str(error)[:200]
        return ctx

    def _ir_validate_regime_context(self, ctx, target, mode, symbol):
        out = dict(ctx or {})
        out["requested_date"] = str(out.get("requested_date") or str(target)[:10])
        out["mode"] = str(out.get("mode") or mode)
        out["index_symbol"] = str(out.get("index_symbol") or symbol)
        expected = self._ir_expected_effective_date(target, mode)
        out["expected_effective_date"] = expected
        degraded_raw = out.get("degraded") or []
        degraded = [degraded_raw] if isinstance(degraded_raw, str) else list(degraded_raw)
        effective = str(out.get("effective_date") or "")
        input_last = str(out.get("input_last_date") or "")
        if str(out.get("requested_date")) != str(target)[:10] or out.get("index_symbol") != symbol:
            degraded.append("wrong_round_context")
        if not expected or effective != expected:
            degraded.append("stale_input")
        if mode in ("morning", "live"):
            if input_last not in (str(target)[:10], expected):
                degraded.append("stale_input")
            if input_last == str(target)[:10] and not bool(out.get("forming_bar_removed")):
                degraded.append("forming_bar_not_removed")
        elif mode in ("eod", "tail"):
            if input_last != str(target)[:10]:
                degraded.append("stale_input")
        if not str(out.get("input_version") or "").startswith("sha256:"):
            degraded.append("input_version_missing")
        out["degraded"] = list(dict.fromkeys(str(x) for x in degraded if x))
        return out

    def _index_daily_df(self, gm_symbol):
        try:
            idx_data = self.call_history(
                "history_n", symbol=gm_symbol, frequency="1d", count=900,
                fields="eob,open,high,low,close,volume", fill_missing="Previous")
        except Exception:
            return None
        if idx_data is None or len(idx_data) <= 10:
            return None
        rows = []
        for bar in idx_data:
            eob = _get(bar, "eob")
            d = _naive_dt(eob)
            dtxt = d.strftime("%Y-%m-%d") if d is not None else str(eob)[:10]
            rows.append({
                "date": dtxt,
                "open": float(_get(bar, "open") or 0),
                "high": float(_get(bar, "high") or 0),
                "low": float(_get(bar, "low") or 0),
                "close": float(_get(bar, "close") or 0),
                "volume": float(_get(bar, "volume") or 0),
            })
        return pd.DataFrame(rows).sort_values("date").reset_index(drop=True)

    def _append_index_forming(self, df, gm_symbol):
        now = self.now_naive
        today = self.today_str
        if df is None or df.empty or (len(df) and str(df["date"].iloc[-1]) >= today):
            return df
        if now.weekday() >= 5 or not ("09:15" <= now.strftime("%H:%M") <= "16:00"):
            return df
        try:
            rows = self.snapshot_current([gm_symbol])
            if not rows:
                return df
            r = rows[0]
            px = float(r.get("price") or 0)
            if px <= 0:
                return df
            fb = pd.DataFrame([{
                "date": today,
                "open": float(r.get("open") or px),
                "high": float(r.get("high") or px),
                "low": float(r.get("low") or px),
                "close": px,
                "volume": float(r.get("cum_volume") or 0) / 100.0,
            }])
            return pd.concat([df, fb], ignore_index=True)
        except Exception:
            return df

    def refresh_regime(self, now, today, t):
        if self._last_ir_date == str(today):
            return
        self._last_ir_date = str(today)
        ctx = self.context
        ir = self.ir
        mode = "morning" if t < _dt.time(15, 5) else "eod"  # 模拟实时链路（工作时段=早盘口径）
        ctx.last_index_regime = "range"
        ctx.last_index_score = 0.0
        ctx.last_index_regime_ctx = self._ir_degraded_context(
            str(today), mode, "SHSE.000001", "regime_refresh_pending")
        ctx.board_regime = {}
        ctx.board_regime_ctx = {}
        errors = {}
        for sym in self.board_symbols:
            try:
                df_idx = self._index_daily_df(sym)
                if df_idx is None or getattr(df_idx, "empty", False):
                    raise ValueError("index_refresh_empty")
                df_idx = self._append_index_forming(df_idx, sym)
                if df_idx is None or getattr(df_idx, "empty", False):
                    raise ValueError("index_refresh_empty")
                ir.GM_INDEX_CACHE[sym] = df_idx
            except Exception as exc:
                ir.GM_INDEX_CACHE.pop(sym, None)
                reason = "index_refresh_empty" if str(exc) == "index_refresh_empty" else "index_refresh_failed"
                errors[sym] = self._ir_degraded_context(str(today), mode, sym, reason, exc)
        ir.GM_DATA_READY = bool(ir.GM_INDEX_CACHE.get("SHSE.000001") is not None
                                and not ir.GM_INDEX_CACHE["SHSE.000001"].empty)
        if not ir.GM_DATA_READY:
            ir_ctx = self._ir_degraded_context(
                str(today), mode, "SHSE.000001", "gm_data_not_ready")
            ctx.last_index_regime_ctx = ir_ctx
            ctx.board_regime_ctx = {"SHSE.000001": ir_ctx}
            self.log("[BT][ir] %s gm_data_not_ready" % today)
            return
        for sym in self.board_symbols:
            if sym in errors:
                c = errors[sym]
                score = 0.0
            else:
                try:
                    _r, score, c = ir.detect_index_regime(
                        as_of=str(today), force=True, mode=mode, index_symbol=sym)
                    c = self._ir_validate_regime_context(c, str(today), mode, sym)
                except Exception as exc:
                    c = self._ir_degraded_context(str(today), mode, sym, "detect_exception", exc)
                    score = 0.0
            if sym == "SHSE.000001":
                ctx.last_index_regime = str(c.get("regime") or "range")
                ctx.last_index_score = float(score or 0.0)
                ctx.last_index_regime_ctx = c
            ctx.board_regime_ctx[sym] = c
            if not c.get("degraded") and c.get("regime") in ("range", "uni_up", "uni_down"):
                ctx.board_regime[sym] = c.get("regime")
        self.log("[BT][ir] %s regime=%s score=%.1f board=%s degraded=%s" % (
            today, ctx.last_index_regime, ctx.last_index_score,
            {k: v for k, v in sorted(ctx.board_regime.items())},
            {k: v.get("degraded") for k, v in sorted(ctx.board_regime_ctx.items())}))

    # ── account snapshot / equity ─────────────────────────────
    def account_snapshot(self):
        out = {"ok": False, "available": None, "nav": None, "balance": None,
               "market_value": None, "frozen": None, "equity": None, "error": ""}
        try:
            acct = self.context.account()
            c = getattr(acct, "cash", None)
            c = c() if callable(c) else c
            if c is None:
                raise ValueError("cash_missing")
            if not isinstance(c, dict):
                c = {"available": c}
            for k_src, k_dst in (("available", "available"), ("nav", "nav"),
                                 ("balance", "balance"), ("market_value", "market_value"),
                                 ("frozen", "frozen")):
                try:
                    v = c.get(k_src)
                    out[k_dst] = float(v) if v is not None else None
                except Exception:
                    out[k_dst] = None
            if out["available"] is not None and out["market_value"] is not None:
                out["equity"] = out["available"] + out["market_value"]
            out["ok"] = out["available"] is not None
        except Exception as exc:
            out["error"] = "%s:%s" % (type(exc).__name__, str(exc)[:160])
        return out

    def record_daily_equity(self, today):
        snap = self.account_snapshot()
        try:
            book = self.executor.load_book(self.book_dir)
            open_n = len(book.get("open") or {})
            closed_n = len(book.get("closed") or {})
        except Exception:
            open_n = closed_n = None
        self._daily_equity[str(today)] = {
            "date": str(today), "sim_time": self._now_str(),
            "account": snap, "book_open": open_n, "book_closed": closed_n,
        }

    # ── bootstrap / callbacks ─────────────────────────────────
    def bootstrap(self, raw_context):
        cfg = self.config
        repo = self.repo_root
        auto_dir = os.path.join(repo, "execution", "auto")
        gm_dir = os.path.join(auto_dir, "_gm")
        for p in (repo, auto_dir, gm_dir):
            while p in sys.path:
                sys.path.remove(p)
        sys.path.insert(0, repo)
        sys.path.insert(0, auto_dir)
        sys.path.insert(0, gm_dir)
        os.environ["SUPERTRADER_ROOT"] = self.sandbox_root

        self.api = importlib.import_module("gm.api")
        self.osc = importlib.import_module("oversold_gap_confirm")
        self.executor = importlib.import_module("oversold_gap_confirm.executor")
        self.hooks = importlib.import_module("oversold_gap_confirm.hooks")
        self.prescreen = importlib.import_module("oversold_gap_confirm.prescreen")
        self.fillbackfill = importlib.import_module("oversold_gap_confirm.fillbackfill")
        self.backfill = importlib.import_module("oversold_gap_confirm.backfill")
        self.account_coverage = importlib.import_module("oversold_gap_confirm.account_coverage")
        self.preplace_probe = importlib.import_module("oversold_gap_confirm.preplace_probe")
        self.order_intents = importlib.import_module("oversold_gap_confirm.order_intents")
        self.ir = importlib.import_module("analysis.index_regime")
        if "_gm" not in os.path.abspath(self.ir.__file__):
            raise RuntimeError("analysis.index_regime 未命中 _gm 副本: %s" % self.ir.__file__)
        from framework.services import GmServices
        from framework.ownership import Ownership
        from config.params import PARAMS
        self.GmServices = GmServices
        self.PARAMS = dict(PARAMS)
        self.params_hash = hashlib.sha256(
            json.dumps({k: self.PARAMS.get(k) for k in sorted(self.PARAMS) if k.startswith("osc_")},
                       ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        # auto_pool -> board indices exactly as gm_main
        ap_path = os.path.join(repo, "config", "auto_pool.py")
        spec = importlib.util.spec_from_file_location("auto_pool_bt", ap_path)
        ap_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ap_mod)
        self.auto_pool = dict(ap_mod.AUTO_POOL)
        sys.path.insert(0, repo)
        from core import board_index as _bi
        self.board_index = _bi
        board_syms = {"SHSE.000001"}
        for code in self.auto_pool.keys():
            try:
                ic, _nm = _bi.resolve_index(code)
                board_syms.add(_bi.index_gm_symbol(ic))
            except Exception:
                pass
        self.board_symbols = sorted(board_syms)
        self.context._board_gm_symbols = list(self.board_symbols)

        # PIT patches
        self.prescreen.default_provider = lambda: _PitProvider(self)
        _orig_premarket = self.prescreen.premarket_candidates

        def _bt_premarket(top_n, date=None, provider=None, full_market=True, stats=None):
            cand = _orig_premarket(top_n, date, provider=provider or _PitProvider(self),
                                   full_market=full_market, stats=stats)
            if getattr(self, "_panel_frames", None):
                return self.rescale_candidates(cand, str(date or self.today_str)[:10])
            return cand

        self.prescreen.premarket_candidates = _bt_premarket
        self.executor._latest_sent_ma = self.latest_sent_ma
        # 生产模块用 wall-clock datetime.now() 写 fill_confirmed_at/started_at 等；
        # 覆盖闸会拿它们与模拟 context.now 快照比对（wall > sim ⇒ unverified_snapshot）。
        # 离线回测统一替换为模拟时钟，保证覆盖闸/时间戳与模拟日期一致。
        _SimDateTime._clock = lambda: self.now_naive
        for _mod in (self.executor, self.fillbackfill, self.order_intents):
            if hasattr(_mod, "datetime"):
                _mod.datetime = _SimDateTime
        # 回测事件只在本 bar 结束后派发，等待类 sleep 无意义；改无操作以节省实时耗时
        _orig_buy = self.executor.run_buy_exec
        _orig_sell = self.executor.run_sell_exec
        _orig_morn = self.executor.run_morning_sell_exec

        def _bt_buy(*a, **kw):
            kw["sleep_fn"] = self.noop_sleep
            kw["log"] = self.log
            return _orig_buy(*a, **kw)

        def _bt_sell(*a, **kw):
            kw["sleep_fn"] = self.noop_sleep
            kw["log"] = self.log
            return _orig_sell(*a, **kw)

        def _bt_morn(*a, **kw):
            kw["sleep_fn"] = self.noop_sleep
            kw["log"] = self.log
            return _orig_morn(*a, **kw)

        self.executor.run_buy_exec = _bt_buy
        self.executor.run_sell_exec = _bt_sell
        self.executor.run_morning_sell_exec = _bt_morn
        _orig_runbf = self.backfill.run_backfill_exec
        _orig_resume = self.backfill.resume_cash_release_exec

        def _bt_runbf(*a, **kw):
            kw["sleep_fn"] = self.noop_sleep
            kw["log"] = self.log
            return _orig_runbf(*a, **kw)

        def _bt_resume(*a, **kw):
            kw["sleep_fn"] = self.noop_sleep
            kw["log"] = self.log
            return _orig_resume(*a, **kw)

        self.backfill.run_backfill_exec = _bt_runbf
        self.backfill.resume_cash_release_exec = _bt_resume

        owner = _SandboxBookOwner(self)
        self.ownership = Ownership(
            strategies=[owner],
            override_path=os.path.join(self.sandbox_root, "t_io", "state", "auto_ownership.json"),
            log=self.log)

        class _GM(object):
            pass
        gm_ns = _GM()
        gm_ns.history = self.history
        gm_ns.history_n = self.history_n
        gm_ns.current = self.current
        gm_ns.order_volume = self.order_volume
        gm_ns.get_orders = self.get_orders
        gm_ns.order_cancel = self.order_cancel
        gm_ns.OrderSide_Buy = self.api.OrderSide_Buy
        gm_ns.OrderSide_Sell = self.api.OrderSide_Sell
        gm_ns.OrderType_Market = self.api.OrderType_Market
        gm_ns.OrderType_Limit = self.api.OrderType_Limit
        gm_ns.PositionEffect_Open = self.api.PositionEffect_Open
        gm_ns.PositionEffect_Close = self.api.PositionEffect_Close
        gm_ns.ADJUST_PREV = self.api.ADJUST_PREV
        self.gm_ns = gm_ns
        self.services = GmServices(
            gm=gm_ns, sdk_call=self.sdk_call,
            write_order=self.write_order, write_order_ack=self.write_order_ack,
            mark_pending_recon=self.mark_pending_recon,
            code_to_gm=self.code_to_gm, raw_code=self.raw_code,
            param=lambda k, d=None: self.PARAMS.get(k, d),
            clock=lambda ctx: getattr(ctx, "now", None) or self.now_naive,
            reject_statuses=(4, 5, 6, 8, 12),
            ownership=self.ownership, risk=self.risk, audit=self.audit,
            kill_switch=self.kill_switch)
        self.rt = self.osc.Runtime(services=self.services, book_dir=self.book_dir,
                                   is_live=lambda ctx: True, log=self.log)
        self.bootstrapped = True

    def init(self, raw_context):
        self.raw_context = raw_context
        for _stream in (sys.stdout, sys.stderr):
            try:
                if hasattr(_stream, "reconfigure"):
                    _stream.reconfigure(errors="replace")
            except Exception:
                pass
        api_probe = importlib.import_module("gm.api")
        mode = getattr(raw_context, "mode", None)
        if mode != getattr(api_probe, "MODE_BACKTEST", 2):
            raise RuntimeError("OSC_FULL_BT_REFUSE_NON_BACKTEST_INIT mode=%r" % (mode,))
        self.context = _BacktestContext(raw_context, self.now_naive, mode)
        self.bootstrap(raw_context)
        if mode != getattr(self.api, "MODE_BACKTEST", 2):
            raise RuntimeError("OSC_FULL_BT_REFUSE_NON_BACKTEST_INIT mode=%r" % (mode,))
        self.log("[BT] init strategy_id=%s start=%s end=%s cash=%s comm=%s slip=%s match=%s adjust=%s" % (
            self.strategy_id, self.config.get("start"), self.config.get("end"),
            self.config.get("initial_cash"), self.config.get("commission_ratio"),
            self.config.get("slippage_ratio"), self.config.get("match_mode"),
            self.config.get("adjust")))
        self.log("[BT] book_dir=%s sandbox=%s" % (self.book_dir, self.sandbox_root))
        os.makedirs(self.book_dir, exist_ok=True)
        # 初始 regime 缓存（init 阶段可用则预取；不可用由首根 bar 刷新）
        self.ir.GM_INDEX_CACHE.clear()
        self.ir.GM_DATA_READY = False
        try:
            self._last_ir_date = None
            self.refresh_regime(self.now_naive, self.now_naive.date(), _dt.time(9, 31))
            self._last_ir_date = None  # 首根 bar 再刷新一次，确保当日最新
        except Exception as exc:
            self.log("[BT] init regime prefetch failed: %s:%s" % (type(exc).__name__, str(exc)[:160]))
        # 盘前预筛主路径（init 前移）；GM init 阶段若不允许 history，失败由 09:31 钩子兜底
        try:
            os.makedirs(self.book_dir, exist_ok=True)
            self.hooks._STATE["date"] = None
            self._load_daily_panel()
            self.osc.prescreen_init(self.rt, self.now_naive.strftime("%Y-%m-%d"))
        except Exception as exc:
            self.log("[BT] init prescreen failed (09:31 hook will retry): %s:%s" % (
                type(exc).__name__, str(exc)[:160]))
        # 订阅节拍源
        try:
            self.api.subscribe(symbols=self._subscribed, frequency="60s", count=0,
                               fields="symbol,eob,open,high,low,close,volume,amount")
        except Exception as exc:
            self.log("[BT] subscribe failed: %s:%s" % (type(exc).__name__, str(exc)[:160]))
        _append_jsonl(os.path.join(self.out_dir, "lifecycle.jsonl"), {
            "event": "init", "sim_time": self._now_str(), "strategy_id": self.strategy_id,
            "subscribed": self._subscribed, "board_symbols": self.board_symbols,
            "params_hash": self.params_hash})

    def on_bar(self, raw_context, bars):
        if getattr(raw_context, "mode", None) != getattr(self.api, "MODE_BACKTEST", 2):
            raise RuntimeError("OSC_FULL_BT_REFUSE_NON_BACKTEST_BAR mode=%r" % (
                getattr(raw_context, "mode", None),))
        now = _naive_dt(getattr(raw_context, "now", None)) or self.now_naive
        self.now_naive = now
        self.now = now
        self.today_str = now.strftime("%Y-%m-%d")
        self.context.now = now
        t = now.time()
        today = now.date()
        if self.context.cur_date is None or self.context.cur_date != today:
            first = self.context.cur_date is None
            self.context.cur_date = today
            self.osc.reset_day(today, preserve_prescreen=first)
            _append_jsonl(os.path.join(self.out_dir, "lifecycle.jsonl"), {
                "event": "date_reset", "date": str(today), "first": first,
                "sim_time": self._now_str()})
        if t < _dt.time(9, 30) or (_dt.time(11, 30) < t < _dt.time(13, 0)) or t > _dt.time(15, 0):
            return
        try:
            self.refresh_regime(now, today, t)
        except Exception as exc:
            self.log("[BT][ir] refresh failed: %s:%s" % (type(exc).__name__, str(exc)[:200]))
        try:
            self.osc.on_bar(self.rt, self.context, now, today, t)
        except Exception as exc:
            self.log("[BT] osc.on_bar exception: %s:%s" % (type(exc).__name__, str(exc)[:240]))
            _append_jsonl(os.path.join(self.out_dir, "lifecycle.jsonl"), {
                "event": "on_bar_exception", "sim_time": self._now_str(),
                "error": "%s:%s" % (type(exc).__name__, str(exc)[:200])})
        if t >= _dt.time(14, 50):
            try:
                self.record_daily_equity(today)
            except Exception as exc:
                self.log("[BT] record equity failed: %s" % exc)

    def handle_order_status(self, raw_context, order):
        if getattr(raw_context, "mode", None) != getattr(self.api, "MODE_BACKTEST", 2):
            raise RuntimeError("OSC_FULL_BT_REFUSE_NON_BACKTEST_ORDER_STATUS")
        od = self._plain(order)
        self._callback_seq += 1
        sym = str(_get(od, "symbol") or "")
        code = self.raw_code(sym)
        status = int(_get(od, "status") or 0)
        side = int(_get(od, "side") or 0)
        oid = str(_get(od, "order_id", "id", "cl_ord_id") or "")
        volume = int(_get(od, "volume") or 0)
        filled_volume = int(_get(od, "filled_volume") or 0)
        filled_vwap = _get(od, "filled_vwap", "vwap")
        filled_fee = _get(od, "filled_commission")
        sim_time = self._now_str()
        ev = {"seq": self._callback_seq, "sim_time": sim_time, "symbol": sym, "code": code,
              "side": side, "status": status, "volume": volume, "order_id": oid,
              "cl_ord_id": _get(od, "cl_ord_id"), "filled_volume": filled_volume,
              "filled_vwap": filled_vwap, "filled_commission": filled_fee,
              "price": _get(od, "price"), "rej_detail": _get(od, "ord_rej_reason_detail") or ""}
        _append_jsonl(os.path.join(self.out_dir, "order_callbacks.jsonl"), ev)
        self._order_callbacks.append(ev)
        key = (sym, oid, status, volume, filled_volume)
        if key in self._order_seen:
            return
        self._order_seen[key] = True
        _append_jsonl(os.path.join(self.out_dir, "lifecycle.jsonl"), {
            "event": "order_status", "sim_time": sim_time, "symbol": sym,
            "side": side, "status": status, "order_id": oid,
            "filled_volume": filled_volume, "filled_vwap": filled_vwap})
        if status in (10, 1, 6):
            return
        side_name = "BUY" if side == 1 else ("SELL" if side == 2 else "")
        if not side_name:
            return
        if status == 3:
            qty = filled_volume or volume
            try:
                price = float(filled_vwap or 0)
            except Exception:
                price = 0.0
            if qty > 0 and price > 0:
                try:
                    res = self.fillbackfill.apply_fill(
                        self.book_dir,
                        {"time": sim_time, "code": code, "side": side_name,
                         "qty": int(qty), "price": price, "fill_vwap": price,
                         "order_id": oid, "fee": filled_fee}, log=self.log)
                    self.log("[BT][FB] %s %s %s@%.4f id=%s -> %s" % (
                        code, side_name, qty, price, oid,
                        (res or {}).get("action") if isinstance(res, dict) else res))
                except Exception as exc:
                    self.log("[BT][FB] apply_fill error %s %s: %s:%s" % (
                        code, side_name, type(exc).__name__, str(exc)[:200]))
        elif status in (4, 5, 8, 12):
            try:
                res = self.fillbackfill.apply_reject(
                    self.book_dir,
                    {"time": sim_time, "code": code, "side": side_name,
                     "qty": int(volume or 0), "order_id": oid,
                     "filled_qty": int(filled_volume or 0),
                     "filled_vwap": filled_vwap, "fee": filled_fee,
                     "status": int(status),
                     "rej_detail": str(_get(od, "ord_rej_reason_detail") or "")},
                    log=self.log)
                self.log("[BT][FB] terminal %s %s status=%s id=%s -> %s" % (
                    code, side_name, status, oid,
                    (res or {}).get("action") if isinstance(res, dict) else res))
            except Exception as exc:
                self.log("[BT][FB] apply_reject error %s %s: %s:%s" % (
                    code, side_name, type(exc).__name__, str(exc)[:200]))

    def finalize(self, raw_context, indicator):
        try:
            self.record_daily_equity(self.today_str)
        except Exception:
            pass
        account = self.account_snapshot()
        native_orders = []
        try:
            native_orders = self.get_orders()
        except Exception as exc:
            self.log("[BT] finalize get_orders failed: %s" % exc)
        native_positions = []
        try:
            acct = raw_context.account() if callable(getattr(raw_context, "account", None)) else getattr(raw_context, "account", None)
            native_positions = self._plain(acct.positions() if acct is not None else [])
        except Exception:
            pass
        payload = {
            "strategy_id": self.strategy_id, "sim_time": self._now_str(),
            "indicator": _json_safe(indicator), "account": account,
            "native_orders_count": len(native_orders or []),
            "native_orders": native_orders,
            "native_positions": native_positions,
            "history_calls": self._history_calls,
            "history_errors": self._history_errors[-20:],
            "sdk_calls": dict(self._sdk_calls),
            "order_callbacks": len(self._order_callbacks),
            "daily_equity": [self._daily_equity[k] for k in sorted(self._daily_equity)],
        }
        _atomic_json(os.path.join(self.out_dir, "finish_summary.json"), payload)
        # daily equity jsonl/csv
        eq_rows = [self._daily_equity[k] for k in sorted(self._daily_equity)]
        with open(os.path.join(self.out_dir, "daily_equity.jsonl"), "w", encoding="utf-8") as f:
            for r in eq_rows:
                f.write(json.dumps(_json_safe(r), ensure_ascii=False) + "\n")
        try:
            flat = []
            for r in eq_rows:
                a = r.get("account") or {}
                flat.append({"date": r.get("date"), "sim_time": r.get("sim_time"),
                             "available": a.get("available"), "nav": a.get("nav"),
                             "balance": a.get("balance"), "market_value": a.get("market_value"),
                             "equity": a.get("equity"), "frozen": a.get("frozen"),
                             "book_open": r.get("book_open"), "book_closed": r.get("book_closed")})
            if flat:
                pd.DataFrame(flat).to_csv(os.path.join(self.out_dir, "daily_equity.csv"),
                                          index=False, encoding="utf-8-sig")
        except Exception:
            pass
        _append_jsonl(os.path.join(self.out_dir, "lifecycle.jsonl"), {
            "event": "finished", "sim_time": self._now_str(),
            "indicator_pnl_ratio": _get(indicator, "pnl_ratio") if isinstance(indicator, dict) else None})
        self.log("[BT] finished indicator=%s account=%s" % (
            json.dumps(_json_safe(indicator), ensure_ascii=False), json.dumps(_json_safe(account), ensure_ascii=False)))


def _session():
    global _SESSION
    if _SESSION is None:
        cfg = os.environ.get("OSC_FULL_BT_CONFIG")
        if not cfg:
            raise RuntimeError("OSC_FULL_BT_CONFIG missing")
        _SESSION = _Session(cfg)
    return _SESSION


def init(context):
    _session().init(context)


def on_bar(context, bars):
    _session().on_bar(context, bars)


def on_order_status(context, order):
    _session().handle_order_status(context, order)


def on_backtest_finished(context, indicator):
    _session().finalize(context, indicator)
