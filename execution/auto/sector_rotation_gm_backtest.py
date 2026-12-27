# -*- coding: utf-8 -*-
"""板块轮动策略 · 掘金 MODE_BACKTEST 回测入口（2026-12-27）。

用途：把 `strategies/sector_rotation_ma5.py` 的同一套口径（Top3 s_breakout2 +
首次站上5日线 + 弱转强精选 + 破MA5离场 + 5槽×每槽≤总资金20%）放进掘金量化
MODE_BACKTEST 跑长周期，由掘金引擎负责撮合、费用与账户权益。

信号日历（PIT，2018-06~2026-12 概念主板块，gm ADJUST_PREV 日线）由
`scripts/experiment/sector_rotation_gm_backtest_prepare_20261227.py` 预生成，
本宿主只做：
  · 每日 09:30 读日历：先卖（持仓收盘破MA5的票）后买（信号按槽位规则 + 限价保护价 sizing）；
  · 每日 15:05 记录账户权益/持仓（daily_equity.jsonl）；
  · on_order_status 记录成交/拒单（fills.jsonl / rejects.jsonl）；
  · on_backtest_finished 写 finish_summary.json。
隔离：
  · 仅 MODE_BACKTEST；out_dir 必须在 run 目录内；
  · 不读/写生产账本/事件桥/持仓/通知，不碰 live 策略状态目录；
  · 只读 schedule/config，写 out_dir 下的事件、权益、账本。
"""
from __future__ import print_function, absolute_import, division

from gm.api import *

import json
import math
import os
import sys
from datetime import datetime
from pathlib import Path

_ROOT = os.environ.get("SUPERTRADER_ROOT") or r"E:\superTrader"
if _ROOT not in sys.path:
    sys.path.append(_ROOT)
from strategies.sector_rotation_ma5 import plan_slot_orders  # noqa: E402

_SESSION = None
MAX_SLOTS = 5
SLOT_PCT = 0.20
LOT = 100
FEE_BUY = 0.0000954
PRICE_PROTECT_PCT = 0.02


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _field(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _code_to_gm(code):
    c = str(code).split("_")[0].zfill(6)
    return ("SHSE." if c[:1] in "569" else "SZSE.") + c


def _gm_to_code(sym):
    s = str(sym or "")
    return s.split(".")[-1].zfill(6) if s else ""


def _acct_obj(context):
    a = getattr(context, "account", None)
    if callable(a):
        try:
            a = a()
        except Exception:
            pass
    return a


def _cash_dict(context):
    try:
        acct = _acct_obj(context)
        c = _field(acct, "cash", None)
        c = c() if callable(c) else c
        if isinstance(c, dict):
            return dict(c)
        return {"available": _num(c)}
    except Exception:
        return {}


def _positions_map(context):
    try:
        acct = _acct_obj(context)
        pos = _field(acct, "positions", None)
        pos = pos() if callable(pos) else pos
        out = {}
        if isinstance(pos, dict):
            iterable = []
            for k, v in pos.items():
                if isinstance(v, dict):
                    d = dict(v); d.setdefault("symbol", k)
                else:
                    d = {"symbol": k, "volume": _field(v, "volume", 0),
                         "available": _field(v, "available", 0)}
                iterable.append(d)
        else:
            iterable = list(pos or [])
        for p in iterable:
            sym = _field(p, "symbol")
            if not sym:
                continue
            qty = int(_num(_field(p, "volume", 0)) or 0)
            if qty <= 0:
                continue
            code = _gm_to_code(sym)
            out[code] = {
                "qty": qty,
                "available": int(_num(_field(p, "available", qty)) or 0),
                "vwap": _num(_field(p, "vwap")) or 0.0,
                "symbol": str(sym),
            }
        return out
    except Exception:
        return {}


class _BacktestSession(object):
    def __init__(self, cfg_path):
        self.cfg_path = str(cfg_path)
        self.cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
        self.out_dir = Path(self.cfg["out_dir"])
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.schedule = json.loads(Path(self.cfg["schedule_path"]).read_text(encoding="utf-8"))
        self.ledger_fp = self.out_dir / "slot_ledger.json"
        self.ledger = self._load_ledger()
        self.daily_rows = []
        self.n_orders = 0
        self.n_fills = 0
        self.n_rejects = 0
        self.n_signals_seen = 0
        self.n_buys_planned = 0
        self.n_sells_sent = 0

    def _load_ledger(self):
        try:
            return json.loads(self.ledger_fp.read_text(encoding="utf-8"))
        except Exception:
            return {"entries": []}

    def _save_ledger(self):
        import time
        tmp = self.ledger_fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.ledger, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        last = None
        for i in range(8):
            try:
                os.replace(tmp, self.ledger_fp)
                return
            except PermissionError as e:
                last = e
                time.sleep(0.05 * (i + 1))
        raise last

    def _log(self, rec):
        rec = dict(rec)
        rec.setdefault("ts", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        try:
            with open(self.out_dir / "events.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass
        try:
            print("[SROT-BT]", json.dumps(rec, ensure_ascii=False, default=str), flush=True)
        except Exception:
            pass

    def _append(self, name, rec):
        try:
            with open(self.out_dir / name, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass

    def _place(self, context, code, side, qty, now, reason="", limit_price=None):
        sym = _code_to_gm(code)
        kw = dict(symbol=sym, volume=int(qty),
                  side=OrderSide_Buy if side == "BUY" else OrderSide_Sell,
                  position_effect=PositionEffect_Open if side == "BUY" else PositionEffect_Close,
                  order_type=OrderType_Market)
        self.n_orders += 1
        try:
            raw = order_volume(**kw)
            self._log({"event": "order", "date": str(now)[:10], "time": str(now),
                       "code": code, "symbol": sym, "side": side, "qty": int(qty),
                       "reason": reason, "raw_id": (_field((raw or [None])[0], "order_id", "") if isinstance(raw, list) else _field(raw, "order_id", ""))})
            return True, raw
        except Exception as e:
            self._log({"event": "order_error", "date": str(now)[:10], "code": code,
                       "side": side, "qty": int(qty), "error": "%s:%s" % (type(e).__name__, str(e)[:200])})
            return False, None

    def _used_slots(self, held):
        used = {}
        for e in (self.ledger.get("entries") or []):
            c = str(e.get("code", ""))
            if c in held and e.get("slot"):
                used[c] = int(e["slot"])
        return used

    def _next_date(self, today):
        dates = self.schedule.get("dates") or []
        try:
            i = dates.index(today)
        except ValueError:
            i = -1
        return dates[i + 1] if 0 <= i < len(dates) - 1 else None

    def _sched_open_common(self, context, next_date, today):
        now = getattr(context, "now", None) or datetime.now()
        if getattr(context, "mode", None) != MODE_BACKTEST:
            raise RuntimeError("REFUSE_NON_BACKTEST")
        if not next_date:
            return
        cash = _cash_dict(context)
        positions = _positions_map(context)
        avail = _num(cash.get("available")) or 0.0
        mv = _num(cash.get("market_value")) or 0.0
        total_cap = avail + mv
        self._log({"event": "order_window", "date": today, "exec_date": next_date,
                   "available": round(avail, 2), "market_value": round(mv, 2),
                   "total_capital": round(total_cap, 2),
                   "positions": {k: v["qty"] for k, v in positions.items()}})
        # 1) 卖出：今日收盘破 MA5 → 次日开盘卖
        exits = set(self.schedule.get("exit_by_date", {}).get(next_date) or [])
        sold = []
        proceeds = 0.0
        exit_px = (self.schedule.get("exit_open_by_date") or {}).get(next_date) or {}
        use_proceeds = os.environ.get("SECTOR_ROTATION_BT_USE_SALE_PROCEEDS") == "1"
        for code, p in list(positions.items()):
            if code not in exits:
                continue
            qty = int(p.get("available") or p.get("qty") or 0)
            if qty <= 0:
                continue
            if use_proceeds:
                epx = _num(exit_px.get(code)) or _num(p.get("vwap")) or 0.0
                proceeds += qty * epx * (1.0 - 0.0007)
            ok, _ = self._place(context, code, "SELL", qty, now, reason="break_ma5_next_open")
            if ok:
                sold.append(code); self.n_sells_sent += 1
                try:
                    del positions[code]
                except Exception:
                    pass
        # 2) 买入：次日信号；槽位以卖后持仓计
        #    默认只用当前可用现金（不预支卖出款，防 GM 提交即拒）；
        #    开启 SECTOR_ROTATION_BT_USE_SALE_PROCEEDS=1 时，把同日卖出预计回款计入可用现金。
        buys = self.schedule.get("buy_by_date", {}).get(next_date) or []
        if buys:
            self.n_signals_seen += len(buys)
            held_codes = list(positions.keys())
            plan_prices = {}
            for sig in buys:
                c = str(sig.get("code", "")).split("_")[0]
                px = _num(sig.get("exec_open"))
                if px and px > 0:
                    plan_prices[c] = px * (1.0 + PRICE_PROTECT_PCT)
            used_slots = self._used_slots(set(held_codes))
            mslots = int(self.cfg.get("max_slots", MAX_SLOTS))
            spct = float(self.cfg.get("slot_pct", SLOT_PCT))
            avail_for_plan = avail + (proceeds if use_proceeds else 0.0)
            plan = plan_slot_orders(
                buys, total_capital=total_cap, available_cash=avail_for_plan,
                held_codes=held_codes, prices=plan_prices,
                max_slots=mslots, slot_pct=spct, lot_size=LOT,
                fee_buy=FEE_BUY, used_slots=used_slots,
            )
            planned = {o["code"] for o in plan}
            skipped = [str(sig.get("code")) for sig in buys if str(sig.get("code")) not in planned]
            self.n_buys_planned += len(plan)
            self._log({"event": "open_plan", "date": today, "exec_date": next_date,
                       "n_buys": len(buys), "n_plan": len(plan), "n_skipped": len(skipped),
                       "sold": sold, "total_capital": round(total_cap, 2),
                       "available": round(avail, 2), "sale_proceeds": round(proceeds, 2),
                       "avail_for_plan": round(avail_for_plan, 2),
                       "plan": [{"code": o["code"], "slot": o["slot"], "qty": o["qty"],
                                 "price": o["price"], "pct": o["pct_of_total"]} for o in plan],
                       "skipped": skipped[:20]})
            for o in plan:
                ok, _ = self._place(context, o["code"], "BUY", o["qty"], now,
                                    reason="slot=%d exec=%s" % (o["slot"], next_date))
                if ok:
                    self.ledger.setdefault("entries", []).append({
                        "date": next_date, "order_date": today, "code": o["code"],
                        "slot": o["slot"], "qty": o["qty"], "plan_price": o["price"],
                        "amount": o["amount"], "fee": o["fee"],
                        "total_cost": o["total_cost"], "total_capital": round(total_cap, 2),
                        "budget_cap_20pct": round(total_cap * float(self.cfg.get("slot_pct", SLOT_PCT)), 2),
                        "budget_cap": round(total_cap * float(self.cfg.get("slot_pct", SLOT_PCT)), 2),
                        "pct_of_total": o["pct_of_total"],
                    })
            if plan:
                self._save_ledger()

    def sched_open(self, context):
        """15:05（收盘后）按今日收盘信号挂次日开盘单（GM 下一根日线开盘撮合）。"""
        now = getattr(context, "now", None) or datetime.now()
        today = str(now)[:10]
        next_date = self._next_date(today)
        return self._sched_open_common(context, next_date, today)

    def sched_open_at_open(self, context):
        """次日 09:31 按当日执行信号下单（GM 当日开盘/当前价撮合，避免跨日涨停价校验误拒）。"""
        now = getattr(context, "now", None) or datetime.now()
        today = str(now)[:10]
        return self._sched_open_common(context, today, today)

    def sched_close(self, context):
        now = getattr(context, "now", None) or datetime.now()
        today = str(now)[:10]
        cash = _cash_dict(context)
        positions = _positions_map(context)
        avail = _num(cash.get("available")) or 0.0
        mv = _num(cash.get("market_value")) or 0.0
        frozen = _num(cash.get("frozen")) or 0.0
        equity = avail + mv
        row = {
            "date": today, "sim_time": str(now),
            "available": round(avail, 2), "market_value": round(mv, 2),
            "frozen": round(frozen, 2), "equity": round(equity, 2),
            "cash_nav": _num(cash.get("nav")), "balance": _num(cash.get("balance")),
            "positions": {k: {"qty": v["qty"], "available": v["available"], "vwap": v["vwap"]}
                          for k, v in positions.items()},
            "positions_n": len(positions),
        }
        self.daily_rows.append(row)
        self._append("daily_equity.jsonl", row)
        self._log({"event": "close_equity", "date": today, "equity": row["equity"],
                   "available": row["available"], "market_value": row["market_value"],
                   "positions_n": row["positions_n"]})

    def on_order_status(self, context, order):
        try:
            sym = _field(order, "symbol")
            code = _gm_to_code(sym)
            status = int(_num(_field(order, "status")) or 0)
            side = _field(order, "side")
            side_s = "BUY" if side == 1 else ("SELL" if side == 2 else str(side))
            vol = int(_num(_field(order, "volume")) or 0)
            fvol = int(_num(_field(order, "filled_volume")) or 0)
            vwap = _num(_field(order, "filled_vwap")) or 0.0
            fee = _num(_field(order, "filled_commission")) or 0.0
            rec = {"date": str(getattr(context, "now", ""))[:10],
                   "sim_time": str(getattr(context, "now", "")), "code": code, "side": side_s,
                   "status": status, "volume": vol, "filled_volume": fvol,
                   "filled_vwap": vwap, "filled_commission": fee,
                   "reject": _field(order, "ord_rej_reason_detail", "") or ""}
            if status == 3:
                self.n_fills += 1
                self._append("fills.jsonl", rec)
                self._log({"event": "fill", **rec})
            elif status in (4, 5, 8, 12):
                self.n_rejects += 1
                self._append("rejects.jsonl", rec)
                self._log({"event": "reject", **rec})
        except Exception as e:
            self._log({"event": "order_status_error", "error": str(e)[:160]})

    def finalize(self, context, indicator):
        cash = _cash_dict(context)
        positions = _positions_map(context)
        try:
            if self.daily_rows:
                import csv
                with open(self.out_dir / "daily_equity.csv", "w", encoding="utf-8-sig", newline="") as f:
                    w = csv.writer(f)
                    w.writerow(["date", "sim_time", "available", "market_value", "frozen",
                                "equity", "cash_nav", "balance", "positions_n"])
                    for r in self.daily_rows:
                        w.writerow([r["date"], r["sim_time"], r["available"], r["market_value"],
                                    r["frozen"], r["equity"], r["cash_nav"], r["balance"],
                                    r["positions_n"]])
        except Exception as e:
            self._log({"event": "csv_error", "error": str(e)[:160]})
        payload = {
            "schema": "sector-rotation-gm-backtest-result.v1",
            "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "config": self.cfg,
            "schedule_meta": self.schedule.get("meta"),
            "indicator": indicator,
            "final_cash": cash,
            "final_positions": positions,
            "stats": {
                "orders": self.n_orders, "fills": self.n_fills, "rejects": self.n_rejects,
                "signals_seen": self.n_signals_seen, "buys_planned": self.n_buys_planned,
                "sells_sent": self.n_sells_sent,
                "daily_rows": len(self.daily_rows),
                "first_equity": self.daily_rows[0]["equity"] if self.daily_rows else None,
                "last_equity": self.daily_rows[-1]["equity"] if self.daily_rows else None,
                "ledger_entries": len(self.ledger.get("entries") or []),
            },
        }
        tmp = self.out_dir / "finish_summary.json.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        os.replace(tmp, self.out_dir / "finish_summary.json")
        self._log({"event": "finished", "stats": payload["stats"],
                   "indicator": indicator})


def _session():
    global _SESSION
    if _SESSION is None:
        cfg = os.environ.get("SECTOR_ROTATION_BT_CONFIG")
        if not cfg:
            raise RuntimeError("SECTOR_ROTATION_BT_CONFIG missing")
        _SESSION = _BacktestSession(cfg)
    return _SESSION


def init(context):
    s = _session()
    if getattr(context, "mode", None) != MODE_BACKTEST:
        raise RuntimeError("REFUSE_NON_BACKTEST_INIT mode=%r" % (getattr(context, "mode", None),))
    s._log({"event": "init", "config": s.cfg, "schedule_meta": s.schedule.get("meta")})
    # 15:04 先记当日收盘权益（未受 15:05 次日挂单的记账时间戳影响），15:05 再挂次日开盘单
    schedule(schedule_func=s.sched_close, date_rule="1d", time_rule="15:04:00")
    if os.environ.get("SECTOR_ROTATION_BT_AT_OPEN") == "1":
        schedule(schedule_func=s.sched_open_at_open, date_rule="1d", time_rule="09:31:00")
        s._log({"event": "scheduled", "times": ["09:31:00", "15:04:00"], "fill_rule": "same_day_open_at_0931"})
    else:
        schedule(schedule_func=s.sched_open, date_rule="1d", time_rule="15:05:00")
    # 不订阅指数（GM 终端对指数历史数据有 180 天权限限制；schedule 足以驱动回测时间轴）
    if os.environ.get("SECTOR_ROTATION_BT_AT_OPEN") != "1":
        s._log({"event": "scheduled", "times": ["15:04:00", "15:05:00"], "fill_rule": "next_day_open"})


def on_bar(context, bars):
    return None


def on_order_status(context, order):
    _session().on_order_status(context, order)


def on_backtest_finished(context, indicator):
    _session().finalize(context, indicator)
