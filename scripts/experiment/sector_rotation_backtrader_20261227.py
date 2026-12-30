# -*- coding: utf-8 -*-
"""板块轮动策略 v1.9 · Backtrader 独立回测（2026-12-27）。

输入：
  · 信号日历 `schedule.json`（v1.9 口径：Top5 板块 + 情绪分区 + 核心优先）
  · 本地扩展面板 `ext_panel.npz`（2018-06-01~2026-12-22，xsection GM 前复权 OHLCV；与 schedule 同源）
  · 可选本地日线缓存 `t_io/cache/daily_kline/{code}.json` 补齐面板末尾之后（如 12-23~12-25）的日期

执行口径（与 GM 回测宿主一致）：
  · T 日收盘后按 schedule 的下一交易日挂单：先卖（收盘破 MA5 → 次日开盘卖），后买（候选按 schedule 顺序）；
  · 5 槽 × 每槽 ≤ 总资金 20%；plan_slot_orders 用次日开盘价×1.02 估算，含买费向上取 100 股；
  · 剩余现金不足半槽不碎仓；可用现金不计同日卖出回款（与 GM 回测一致）；
  · Backtrader 市价单默认在下一根 bar 开盘撮合；佣金 0.0005954、滑点 0.0001（可按参数覆盖）。

用法：
  python scripts/experiment/sector_rotation_backtrader_20261227.py \
      --start 2026-11-01 --end 2026-12-25 --out-dir .agent_tmp/bt_nov01_dec25
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import backtrader as bt

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EXT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
DAILY_DIR = ROOT / "t_io" / "cache" / "daily_kline"
SCHEDULE_DEFAULT = ROOT / "t_io" / "validation" / "sector_rotation_gm_backtest_20261227" / "schedule.json"

from strategies.sector_rotation_ma5 import plan_slot_orders  # noqa: E402


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _load_local_rows(code: str) -> dict[str, dict]:
    fp = DAILY_DIR / f"{code}.json"
    if not fp.exists():
        return {}
    try:
        rows = json.loads(fp.read_text(encoding="utf-8")).get("rows") or []
    except Exception:
        return {}
    return {str(r.get("date", ""))[:10]: r for r in rows if r.get("date")}


class _SectorRotationStrategy(bt.Strategy):
    params = dict(
        schedule=None,
        max_slots=5,
        slot_pct=0.20,
        fee_buy=0.0000954,
        price_protect=0.02,
        min_fill_ratio=0.5,
        verbose=False,
        comp_map=None,          # 2026-12-27 研究：{YYYY-MM-DD: comp}
        recover_exit=False,     # True: comp>=40 时清仓全部防御持仓（次日开盘卖）
        defense_max_pos=0,      # >0: 防御子策略单独预算/最多并行只数（与主策略分离）
        defense_slot_pct=0.0,   # >0: 防御单票预算占比（默认沿用 slot_pct）
        weak_offense_max_pos=0,    # 2026-12-30 研究：弱势区进攻侧保守仓位单独预算/最多并行只数
        weak_offense_slot_pct=0.0, # 2026-12-30 研究：弱势区进攻单票预算占比
        use_sale_proceeds=False,
        ignore_defense_ma5_exit=False,
        main_take_profit_pct=0.0,   # >0: 主策略持仓收盘浮盈达到该% → 次日开盘卖（研究用）
        weak_candle_exit=False,     # True: 持仓日出现「高开冲高回落/长上影阴线」→ 次日开盘卖（研究用）
        weak_gap_min=0.3, weak_close_pos_max=0.30,
        weak_upper_ratio_min=0.25, weak_upper_body_min=0.5,
        weak_upper_pct_min=0.5, weak_range_pct_min=1.0,
        intraday_ma5_exit=False,   # True: 盘中价<前4日收盘均值→当日卖出（Stop 近似实盘）
        max_per_board=0,           # >0: 主策略单板块最多持仓只数（研究用；0=不限）
    )

    def __init__(self):
        self.sched = self.p.schedule or {}
        dates = list(self.sched.get("dates") or [])
        self.next_map = {dates[i]: dates[i + 1] for i in range(len(dates) - 1)}
        self.code_to_data = {str(d._name): d for d in self.datas}
        self.held: dict[str, int] = {}
        self.held_defense: set[str] = set()      # 当前防御子策略持仓代码
        self.held_weak_offense: set[str] = set() # 弱势区进攻保守仓位持仓代码
        self.held_board: dict[str, str] = {}     # 主策略持仓代码→板块（单板块持仓上限用）
        self.entry_cost: dict[str, float] = {}   # 主策略持仓成本（研究止盈用）
        self.order_meta: dict[int, dict] = {}
        self.comp_map = self.p.comp_map or {}
        self.pending_buy: set[str] = set()
        self.pending_sell: set[str] = set()
        self.stop_orders: dict[str, object] = {}   # 盘中 MA5 止损单（每日重挂）
        self._canceled_stops: set[int] = set()
        self.daily: list[dict] = []
        self.fills: list[dict] = []
        self.rejects: list[dict] = []
        self.closed_trades: list[dict] = []
        self.order_log: list[dict] = []
        # 2026-12-29：被 --max-per-board 单板块上限挡下的主策略候选（研究“是否错失其它板块大牛股”）
        self.board_blocked: list[dict] = []

    def _is_weak_candle(self, data):
        """高开 + 收阴 + 长上影 + 收在日内下沿（研究用走弱确认）。"""
        try:
            o = float(data.open[0]); h = float(data.high[0])
            l = float(data.low[0]); c = float(data.close[0])
            pc = float(data.close[-1])
        except Exception:
            return False
        if not all(math.isfinite(x) for x in (o, h, l, c, pc)) or pc <= 0 or h <= l:
            return False
        gap = (o / pc - 1.0) * 100.0
        rng = h - l
        body = abs(o - c)
        upper = h - max(o, c)
        if gap < float(self.p.weak_gap_min) or c >= o:
            return False
        if (c - l) / rng > float(self.p.weak_close_pos_max):
            return False
        if (rng / pc * 100.0) < float(self.p.weak_range_pct_min):
            return False
        if h <= o:
            return False
        if upper / rng < float(self.p.weak_upper_ratio_min):
            return False
        if (upper / body if body > 0 else 1e9) < float(self.p.weak_upper_body_min):
            return False
        if upper / pc * 100.0 < float(self.p.weak_upper_pct_min):
            return False
        return True

    def next(self):
        today = self.datas[0].datetime.date(0).isoformat()
        if self.p.intraday_ma5_exit and self.stop_orders:
            for code, ordr in list(self.stop_orders.items()):
                try:
                    alive = bool(ordr.alive())
                except Exception:
                    alive = False
                if alive:
                    self._canceled_stops.add(int(ordr.ref))
                    self.cancel(ordr)
                    self.pending_sell.discard(code)
                self.stop_orders.pop(code, None)
        equity = float(self.broker.getvalue())
        cash = float(self.broker.getcash())
        positions = {}
        for code, qty in list(self.held.items()):
            if qty <= 0:
                continue
            data = self.code_to_data.get(code)
            px = float(data.close[0]) if data is not None else None
            positions[code] = {"qty": int(qty), "close": px}
        self.daily.append({"date": today, "equity": equity, "cash": cash,
                           "positions": positions, "n_pos": len(positions),
                           "n_def_pos": len(self.held_defense),
                           "n_weak_offense_pos": len(self.held_weak_offense)})

        next_date = self.next_map.get(today)
        if not next_date:
            return
        exits = set(str(c) for c in (self.sched.get("exit_by_date", {}).get(next_date) or []))
        buys = self.sched.get("buy_by_date", {}).get(next_date) or []

        # 2026-12-27 研究：情绪恢复 comp>=40 → 次日开盘清仓全部防御子策略持仓
        comp_today = self.comp_map.get(today)
        if (self.p.ignore_defense_ma5_exit and self.held_defense):
            # 防御子策略只按“情绪恢复/其它显式规则”退出，忽略日历里的破MA5止损
            exits -= set(self.held_defense)
        if (self.p.recover_exit and comp_today is not None
                and float(comp_today) >= 40.0 and (self.held_defense or self.held_weak_offense)):
            exits |= set(self.held_defense) | set(self.held_weak_offense)
        # 2026-12-27 研究：主策略收盘止盈
        tp = float(self.p.main_take_profit_pct or 0.0)
        if tp > 0:
            for code in list(self.held.keys()):
                if code in self.held_defense:
                    continue
                data = self.code_to_data.get(code)
                cost = self.entry_cost.get(code)
                if data is not None and cost and cost > 0:
                    try:
                        if (float(data.close[0]) / float(cost) - 1.0) * 100.0 >= tp:
                            exits.add(code)
                    except Exception:
                        pass

        weak_codes = set()
        if self.p.weak_candle_exit:
            for code in list(self.held.keys()):
                if code in self.held_defense:
                    continue
                data = self.code_to_data.get(code)
                if data is not None and self._is_weak_candle(data):
                    exits.add(code)
                    weak_codes.add(code)

        # 1) 卖出（T 日收盘破 MA5 / 情绪恢复 / 走弱K线 → 次日开盘卖）
        held_after_sell = set(self.held.keys()) - exits
        held_def_after = {c for c in held_after_sell if c in self.held_defense}
        held_weak_after = {c for c in held_after_sell if c in self.held_weak_offense}
        held_main_after = held_after_sell - held_def_after - held_weak_after
        proceeds_est = 0.0
        exit_open_map = (self.sched.get("exit_open_by_date") or {}).get(next_date) or {}
        for code in sorted(exits):
            if code not in self.held or code in self.pending_sell:
                continue
            data = self.code_to_data.get(code)
            qty = int(self.held.get(code, 0))
            if data is None or qty <= 0:
                continue
            # 预估回款（仅 --use-sale-proceeds 时计入买单可用现金）
            epx = _num(exit_open_map.get(code))
            if not epx:
                try:
                    epx = float(data.close[0]) * 0.98
                except Exception:
                    epx = 0.0
            proceeds_est += max(0.0, float(epx) * qty * (1.0 - 0.0007))
            self.sell(data=data, size=qty)
            self.pending_sell.add(code)
            is_recover = bool(self.p.recover_exit and comp_today is not None
                              and float(comp_today) >= 40.0
                              and (code in self.held_defense or code in self.held_weak_offense))
            if is_recover:
                reason = "recover_comp40"
            elif code in weak_codes:
                reason = "weak_candle"
            else:
                reason = "break_ma5"
            self.order_log.append({"signal_date": today, "exec_date": next_date, "code": code,
                                   "side": "SELL", "qty": qty, "reason": reason})

        # 2) 买入（与 GM 宿主一致：总资金取信号日收盘权益；默认可用现金不预支卖出回款；
        #    --use-sale-proceeds 时把当日卖出预收回款计入，便于研究情绪恢复日卖防御→买主策略）
        if buys:
            total_capital = equity
            use_proc = bool(getattr(self.p, "use_sale_proceeds", False))
            available_cash = cash + (proceeds_est if use_proc else 0.0)
            plan_prices = {}
            for sig in buys:
                c = str(sig.get("code", "")).split("_")[0]
                px = _num(sig.get("exec_open"))
                if px and px > 0:
                    plan_prices[c] = px * (1.0 + float(self.p.price_protect))
            weak_sep_enabled = bool(int(self.p.weak_offense_max_pos) > 0 or float(self.p.weak_offense_slot_pct) > 0)
            def_buys = [x for x in buys if x.get("strategy") == "defense_weak"]
            if weak_sep_enabled:
                weak_buys = [x for x in buys if x.get("strategy") == "weak_offense"]
                main_buys = [x for x in buys if x.get("strategy") not in ("defense_weak", "weak_offense")]
            else:
                weak_buys = []
                main_buys = [x for x in buys if x.get("strategy") != "defense_weak"]
            if int(self.p.max_per_board or 0) > 0 and main_buys:
                cap_b = int(self.p.max_per_board)
                from collections import Counter
                bc = Counter(self.held_board.get(c, "") for c in held_main_after
                             if c in self.held_board)
                filtered = []
                for sig in main_buys:
                    b = str(sig.get("board") or "")
                    if bc.get(b, 0) >= cap_b:
                        self.board_blocked.append({
                            "signal_date": today, "exec_date": next_date,
                            "code": str(sig.get("code", "")).split("_")[0],
                            "board": b,
                            "board_rank": sig.get("board_rank"),
                            "board_score": sig.get("board_score"),
                            "ret1": sig.get("ret1"),
                            "rank_ret1_in_board": sig.get("rank_ret1_in_board"),
                            "pct_ret60_in_board": sig.get("pct_ret60_in_board"),
                            "pct_ret20_in_board": sig.get("pct_ret20_in_board"),
                            "dd60": sig.get("dd60"), "close": sig.get("close"),
                            "exec_open": sig.get("exec_open"),
                            "core": sig.get("core"), "relaxed_only": sig.get("relaxed_only"),
                            "reason": "max_per_board",
                            "cap": cap_b, "board_count_at_skip": int(bc.get(b, 0)),
                        })
                        continue
                    filtered.append(sig)
                    bc[b] = bc.get(b, 0) + 1
                main_buys = filtered
            plans = []   # [(order_plan, is_def, is_weak)]
            sep_def = bool(def_buys and (int(self.p.defense_max_pos) > 0 or float(self.p.defense_slot_pct) > 0))
            sep_weak = bool(weak_buys and weak_sep_enabled)
            if sep_def or sep_weak:
                if sep_def:
                    # 防御子策略单独小预算：只按防御自身持仓占用/槽数，且与主策略槽位隔离
                    held_def = [c for c in self.held.keys() if c in self.held_defense]
                    dmax = int(self.p.defense_max_pos) if int(self.p.defense_max_pos) > 0 else int(self.p.max_slots)
                    dspct = float(self.p.defense_slot_pct) if float(self.p.defense_slot_pct) > 0 else float(self.p.slot_pct)
                    dplan = plan_slot_orders(
                        def_buys, total_capital=total_capital, available_cash=available_cash,
                        held_codes=held_def, prices=plan_prices, max_slots=dmax, slot_pct=dspct,
                        lot_size=100, fee_buy=float(self.p.fee_buy),
                        min_fill_ratio=float(self.p.min_fill_ratio),
                    )
                    plans += [(o, True, False) for o in dplan]
                if sep_weak:
                    # 2026-12-30：弱势区进攻保守仓位单独小预算，与主策略/防御隔离
                    wmax = int(self.p.weak_offense_max_pos) if int(self.p.weak_offense_max_pos) > 0 else 1
                    wspct = float(self.p.weak_offense_slot_pct) if float(self.p.weak_offense_slot_pct) > 0 else 0.10
                    wplan = plan_slot_orders(
                        weak_buys, total_capital=total_capital, available_cash=available_cash,
                        held_codes=sorted(held_weak_after), prices=plan_prices, max_slots=wmax,
                        slot_pct=wspct, lot_size=100, fee_buy=float(self.p.fee_buy),
                        min_fill_ratio=float(self.p.min_fill_ratio),
                    )
                    plans += [(o, False, True) for o in wplan]
                if main_buys:
                    mplan = plan_slot_orders(
                        main_buys, total_capital=total_capital, available_cash=available_cash,
                        # v1.11 主/防御预算隔离：防御持仓不占主策略 5 槽
                        held_codes=sorted(held_main_after), prices=plan_prices,
                        max_slots=int(self.p.max_slots), slot_pct=float(self.p.slot_pct),
                        lot_size=100, fee_buy=float(self.p.fee_buy),
                        min_fill_ratio=float(self.p.min_fill_ratio),
                    )
                    plans += [(o, False, False) for o in mplan]
            else:
                plan = plan_slot_orders(
                    main_buys + def_buys + weak_buys, total_capital=total_capital, available_cash=available_cash,
                    held_codes=sorted(held_main_after), prices=plan_prices,
                    max_slots=int(self.p.max_slots), slot_pct=float(self.p.slot_pct),
                    lot_size=100, fee_buy=float(self.p.fee_buy),
                    min_fill_ratio=float(self.p.min_fill_ratio),
                )
                def_code_set = {str(x.get("code", "")).split("_")[0] for x in def_buys}
                weak_code_set = {str(x.get("code", "")).split("_")[0] for x in weak_buys}
                # 无隔离分支时主策略同样仅按主策略持仓占槽
                plans += [(o, str(o.get("code", "")) in def_code_set, str(o.get("code", "")) in weak_code_set) for o in plan]
            for o, is_def, is_weak in plans:
                code = str(o.get("code", ""))
                data = self.code_to_data.get(code)
                if data is None or code in held_after_sell or code in self.pending_buy or code in self.pending_sell:
                    continue
                qty = int(o.get("qty", 0))
                if qty <= 0:
                    continue
                ordr = self.buy(data=data, size=qty)
                board_name = next((str(x.get("board") or "") for x in buys
                                   if str(x.get("code", "")).split("_")[0] == code), "")
                self.order_meta[int(ordr.ref)] = {"defense": bool(is_def), "weak_offense": bool(is_weak),
                                                   "strategy": ("defense_weak" if is_def else
                                                                ("weak_offense" if is_weak else "main")),
                                                   "board": board_name}
                self.pending_buy.add(code)
                self.order_log.append({"signal_date": today, "exec_date": next_date, "code": code,
                                       "side": "BUY", "qty": qty, "defense": bool(is_def),
                                       "weak_offense": bool(is_weak),
                                       "slot": o.get("slot"), "plan_price": o.get("price")})

        # 3) 盘中破 MA5（现价 < 前4日收盘均值）→ 当日止损失效前挂 Stop 单，次日重挂
        if self.p.intraday_ma5_exit:
            for code in list(self.held.keys()):
                if code in self.held_defense or code in self.pending_sell or code in self.pending_buy:
                    continue
                if code in exits:
                    continue  # 已按收盘破MA5挂次日开盘卖
                data = self.code_to_data.get(code)
                if data is None:
                    continue
                try:
                    if len(data) < 4:
                        continue
                    cs = [float(data.close[-i]) for i in range(4)]
                    if not all(math.isfinite(x) for x in cs):
                        continue
                    level = sum(cs) / 4.0
                    if level <= 0:
                        continue
                    ordr = self.sell(data=data, size=int(self.held[code]),
                                     exectype=bt.Order.Stop, price=level)
                    self.order_meta[int(ordr.ref)] = {
                        "stop_intraday": True, "signal_date": today, "threshold": level}
                    self.stop_orders[code] = ordr
                    self.pending_sell.add(code)
                except Exception:
                    continue

    def notify_order(self, order):
        code = str(order.data._name)
        if order.status == order.Completed:
            dt = bt.num2date(order.executed.dt).date().isoformat()
            size = int(abs(order.executed.size))
            price = float(order.executed.price)
            comm = float(order.executed.comm)
            meta = self.order_meta.pop(int(order.ref), {}) or {}
            if order.isbuy():
                self.held[code] = self.held.get(code, 0) + size
                self.entry_cost[code] = price
                if meta.get("defense"):
                    self.held_defense.add(code)
                elif meta.get("weak_offense"):
                    self.held_weak_offense.add(code)
                else:
                    if meta.get("board"):
                        self.held_board[code] = str(meta.get("board"))
                self.pending_buy.discard(code)
                side = "BUY"
            else:
                self.held[code] = self.held.get(code, 0) - size
                if self.held[code] <= 0:
                    self.held.pop(code, None)
                    self.held_defense.discard(code)
                    self.held_weak_offense.discard(code)
                    self.held_board.pop(code, None)
                    self.entry_cost.pop(code, None)
                if self.stop_orders.get(code) is order:
                    self.stop_orders.pop(code, None)
                self.pending_sell.discard(code)
                side = "SELL"
                if meta.get("stop_intraday"):
                    self.order_log.append({
                        "signal_date": meta.get("signal_date") or dt,
                        "exec_date": dt, "code": code, "side": "SELL", "qty": size,
                        "reason": "intraday_ma5"})
            self.fills.append({"date": dt, "code": code, "side": side, "qty": size,
                               "price": round(price, 4), "commission": round(comm, 2),
                               "is_defense": bool(meta.get("defense")) if side == "BUY" else code in self.held_defense,
                               "is_weak_offense": bool(meta.get("weak_offense")) if side == "BUY" else code in self.held_weak_offense})
        elif order.status in (order.Canceled, order.Margin, order.Rejected, order.Expired):
            meta = self.order_meta.pop(int(order.ref), {}) or {}
            if order.isbuy():
                self.pending_buy.discard(code)
            else:
                if self.stop_orders.get(code) is order:
                    self.stop_orders.pop(code, None)
                if int(order.ref) not in self._canceled_stops:
                    self.pending_sell.discard(code)
            if int(order.ref) in self._canceled_stops:
                self._canceled_stops.discard(int(order.ref))
                return
            self.rejects.append({"code": code, "status": str(order.getstatusname()),
                                 "ref": int(order.ref or 0)})

    def notify_trade(self, trade):
        if trade.isclosed:
            self.closed_trades.append({
                "code": str(trade.data._name),
                "pnl": round(float(trade.pnl), 2),
                "pnlcomm": round(float(trade.pnlcomm), 2),
                "bars": int(trade.barlen),
            })


def _build_calendar_and_bars(needed_codes, start_date: str, end_date: str):
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    p_dates = [str(x) for x in z["dates"]]
    p_codes = [str(x) for x in z["codes"]]
    Z_OPEN = np.asarray(z["open"], dtype=float)
    Z_HIGH = np.asarray(z["high"], dtype=float)
    Z_LOW = np.asarray(z["low"], dtype=float)
    Z_CLOSE = np.asarray(z["close"], dtype=float)
    Z_VOL = np.asarray(z["volume"], dtype=float)
    close = Z_CLOSE
    valid = np.isfinite(close).sum(axis=0)
    last_valid = max(i for i, n in enumerate(valid) if n >= 10)
    p_dates = p_dates[: last_valid + 1]
    # 面板有效日期 + 本地缓存末尾补充日期（如 2026-12-23~25）
    cal = [d for d in p_dates if start_date <= d <= end_date]
    panel_end = p_dates[-1]
    ext_dates: list[str] = []
    if end_date > panel_end:
        # 以活跃票 002997 的本地日期补尾部交易日
        ref = _load_local_rows("002997")
        ext_dates = sorted(d for d in ref if panel_end < d <= end_date)
        cal = cal + ext_dates
    if not cal:
        raise SystemExit("空日期区间: %s ~ %s" % (start_date, end_date))
    cal_set = set(cal)
    p_idx = {d: i for i, d in enumerate(p_dates)}
    c_idx = {c: i for i, c in enumerate(p_codes)}
    bars = {}
    for code in needed_codes:
        row = c_idx.get(code)
        if row is None:
            continue
        o = Z_OPEN[row, : len(p_dates)].copy()
        h = Z_HIGH[row, : len(p_dates)].copy()
        l = Z_LOW[row, : len(p_dates)].copy()
        c = Z_CLOSE[row, : len(p_dates)].copy()
        v = Z_VOL[row, : len(p_dates)].copy()
        local = {}
        if ext_dates or not np.isfinite(c[list(p_idx.values())]).any():
            local = _load_local_rows(code)
        recs = {"open": [], "high": [], "low": [], "close": [], "volume": []}
        for d in cal:
            pi = p_idx.get(d)
            if pi is not None and d <= panel_end:
                vals = {"open": o[pi], "high": h[pi], "low": l[pi],
                        "close": c[pi], "volume": v[pi]}
            else:
                vals = {"open": np.nan, "high": np.nan, "low": np.nan,
                        "close": np.nan, "volume": np.nan}
            # 面板缺/尾部用本地缓存补
            if not np.isfinite(vals["close"]) or not np.isfinite(vals["open"]):
                lr = local.get(d) or {}
                for k_src, k_dst in (("open", "open"), ("high", "high"), ("low", "low"),
                                     ("close", "close"), ("volume", "volume")):
                    val = _num(lr.get(k_src))
                    if val is not None:
                        vals[k_dst] = val
            for k in recs:
                recs[k].append(vals[k])
        df = pd.DataFrame(recs, index=pd.to_datetime(cal))
        # 非交易日/停牌缺口：前向填充价格；无有效数据跳过
        if not np.isfinite(df["close"].to_numpy(dtype=float)).any():
            continue
        for col in ("open", "high", "low", "close"):
            df[col] = pd.to_numeric(df[col], errors="coerce").ffill().bfill()
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0).clip(lower=0.0)
        bars[code] = df
    return cal, bars


def _metrics(daily, closed_trades, initial_cash: float, start_date: str, end_date: str):
    if not daily:
        return {}
    eq = np.array([d["equity"] for d in daily], dtype=float)
    peak = np.maximum.accumulate(eq)
    dd = eq / peak - 1.0
    rets = np.diff(eq) / np.where(eq[:-1] > 0, eq[:-1], np.nan)
    rets = rets[np.isfinite(rets)]
    years = max((pd.Timestamp(end_date) - pd.Timestamp(start_date)).days / 365.25, 1e-6)
    final_eq = float(eq[-1])
    total_ret = final_eq / initial_cash - 1.0
    cagr = (final_eq / initial_cash) ** (1.0 / years) - 1.0 if final_eq > 0 else None
    sharpe = float(np.mean(rets) / np.std(rets, ddof=1) * math.sqrt(252)) if len(rets) > 2 and np.std(rets, ddof=1) > 0 else None
    n_flat = sum(1 for d in daily if d["n_pos"] == 0)
    avg_pos = sum(d["n_pos"] for d in daily) / len(daily)
    wins = [t for t in closed_trades if t["pnlcomm"] > 0]
    losses = [t for t in closed_trades if t["pnlcomm"] <= 0]
    return {
        "start_date": daily[0]["date"], "end_date": daily[-1]["date"],
        "initial_cash": initial_cash,
        "final_equity": round(final_eq, 2),
        "total_return_pct": round(total_ret * 100, 2),
        "cagr_pct": round(cagr * 100, 2) if cagr is not None else None,
        "max_drawdown_pct": round(float(dd.min()) * 100, 2),
        "sharpe": round(sharpe, 3) if sharpe is not None else None,
        "trading_days": len(daily),
        "flat_days": int(n_flat),
        "flat_pct": round(n_flat / len(daily) * 100, 1),
        "avg_positions": round(avg_pos, 2),
        "closed_trades": len(closed_trades),
        "win_trades": len(wins),
        "win_rate_pct": round(len(wins) / len(closed_trades) * 100, 1) if closed_trades else None,
        "mean_pnlcomm": round(float(np.mean([t["pnlcomm"] for t in closed_trades])), 2) if closed_trades else None,
        "sum_pnlcomm": round(float(sum(t["pnlcomm"] for t in closed_trades)), 2) if closed_trades else None,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-11-01")
    ap.add_argument("--end", default="2026-12-25")
    ap.add_argument("--initial-cash", type=float, default=500000.0)
    ap.add_argument("--schedule", default=str(SCHEDULE_DEFAULT))
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--max-slots", type=int, default=5)
    ap.add_argument("--slot-pct", type=float, default=0.20)
    ap.add_argument("--commission", type=float, default=0.0005954)
    ap.add_argument("--slippage", type=float, default=0.0001)
    ap.add_argument("--price-protect", type=float, default=0.02)
    ap.add_argument("--min-fill-ratio", type=float, default=0.5)
    ap.add_argument("--use-sale-proceeds", action="store_true",
                    help="次日买入可用现金计入同日卖出预收回款（研究恢复日卖防御→买主策略）")
    ap.add_argument("--recover-exit", action="store_true",
                    help="情绪恢复 comp>=40 时次日开盘清仓全部防御子策略持仓")
    ap.add_argument("--ignore-defense-ma5-exit", action="store_true",
                    help="防御子策略忽略日历中的破MA5卖出（只保留情绪恢复等退出）")
    ap.add_argument("--main-take-profit", type=float, default=0.0,
                    help=">0: 主策略收盘浮盈达到该%%时次日开盘卖（研究止盈）")
    ap.add_argument("--comp-file", default=str(ROOT / "t_io" / "index_regime" / "composite_temp.json"))
    ap.add_argument("--defense-max-pos", type=int, default=0,
                    help=">0: 防御子策略单独预算，最多并行只数（与主策略槽位隔离）")
    ap.add_argument("--defense-slot-pct", type=float, default=0.0,
                    help=">0: 防御单票占用的总资金比例（小预算；默认沿用 slot_pct）")
    ap.add_argument("--weak-offense-max-pos", type=int, default=0,
                    help="2026-12-30 研究：弱势区进攻侧保守仓位最多并行只数（>0 启用单独小预算）")
    ap.add_argument("--weak-offense-slot-pct", type=float, default=0.0,
                    help="2026-12-30 研究：弱势区进攻单票预算占比（如 0.10）")
    ap.add_argument("--max-per-board", type=int, default=0,
                    help="研究：主策略单板块最多持仓只数（0=不限）")
    ap.add_argument("--intraday-ma5-exit", action="store_true",
                    help="研究：盘中价<前4日收盘均值当日卖出（Stop近似实盘）")
    ap.add_argument("--weak-candle-exit", action="store_true",
                    help="研究：持仓日高开+长上影阴线+收在下沿 → 次日开盘卖")
    ap.add_argument("--weak-gap-min", type=float, default=0.3)
    ap.add_argument("--weak-close-pos-max", type=float, default=0.30)
    ap.add_argument("--weak-upper-ratio-min", type=float, default=0.25)
    ap.add_argument("--weak-upper-body-min", type=float, default=0.5)
    ap.add_argument("--weak-upper-pct-min", type=float, default=0.5)
    ap.add_argument("--weak-range-pct-min", type=float, default=1.0)
    ap.add_argument("--feed-cap", type=int, default=10,
                    help="每个信号日只保留前 N 个不同候选代码建 Backtrader feed（默认10；5槽最多同时买5只，前10足够覆盖）")
    ap.add_argument("--feed-union-caps", default="",
                    help="研究（2026-12-29 单板块上限对照）：逗号分隔 cap 列表（如 0,1,2,3,4）；"
                         "按与策略相同的板块上限过滤模拟各 cap 前5只占槽候选 + 每板块前3候选 + 全部防御候选，"
                         "取并集建 feed，保证各 cap 变体同一 feed 口径且不因 feed 截断丢槽（空串=旧 feed-cap 行为）")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)

    sched = json.loads(Path(a.schedule).read_text(encoding="utf-8"))
    start_date, end_date = str(a.start)[:10], str(a.end)[:10]
    # 区间内所有买入候选代码（含被槽位/现金跳过的候选，便于数据完整）
    needed = set()
    union_caps = [int(x) for x in str(a.feed_union_caps or "").split(",") if str(x).strip()]
    for d, arr in (sched.get("buy_by_date") or {}).items():
        if not (start_date <= str(d)[:10] <= end_date):
            continue
        if union_caps:
            mains = [x for x in arr if x.get("strategy") != "defense_weak"]
            for sig in arr:
                if sig.get("strategy") in ("defense_weak", "weak_offense"):
                    c = str(sig.get("code", "")).split("_")[0]
                    if c:
                        needed.add(c)
            # 每板块前 3 只候选（兼容持仓已占部分槽位的情况）
            bc = {}
            for sig in mains:
                c = str(sig.get("code", "")).split("_")[0]
                b = str(sig.get("board") or "")
                if c and bc.get(b, 0) < 3:
                    needed.add(c)
                    bc[b] = bc.get(b, 0) + 1
            # 与策略一致的 max_per_board 过滤下，各 cap 前 5 只占槽候选
            for cap in union_caps:
                bc2 = {}
                used = set()
                n_pick = 0
                for sig in mains:
                    b = str(sig.get("board") or "")
                    if cap > 0 and bc2.get(b, 0) >= cap:
                        continue
                    c = str(sig.get("code", "")).split("_")[0]
                    if not c or c in used:
                        continue
                    used.add(c)
                    needed.add(c)
                    n_pick += 1
                    if cap > 0:
                        bc2[b] = bc2.get(b, 0) + 1
                    if n_pick >= max(1, int(a.feed_cap)):
                        break
        else:
            seen = []
            # 2026-12-30：防御/弱势进攻保守仓位候选必须全部进 feed，不受 feed_cap 截断
            for sig in arr:
                if sig.get("strategy") in ("defense_weak", "weak_offense"):
                    c = str(sig.get("code", "")).split("_")[0]
                    if c:
                        needed.add(c)
            for sig in arr:
                c = str(sig.get("code", "")).split("_")[0]
                if c and c not in seen:
                    seen.append(c)
                if len(seen) >= max(1, int(a.feed_cap)):
                    break
            needed.update(seen)
    # 若有信号在 end 之后执行但需等；不需要。补上已持仓代码（从 schedule 买信号无法预知；start 前不建仓）
    if not needed:
        raise SystemExit("区间内没有买入信号: %s ~ %s" % (start_date, end_date))
    import time as _time
    _t0 = _time.time()
    cal, bars = _build_calendar_and_bars(sorted(needed), start_date, end_date)
    print("[bt] feeds=%d build_sec=%.1f" % (len(bars), _time.time() - _t0), flush=True)
    if not bars:
        raise SystemExit("没有可用行情数据")

    cerebro = bt.Cerebro(stdstats=False)
    cerebro.broker.setcash(float(a.initial_cash))
    cerebro.broker.setcommission(commission=float(a.commission))
    if float(a.slippage) > 0:
        cerebro.broker.set_slippage_perc(perc=float(a.slippage))
    for code in sorted(bars):
        df = bars[code]
        data = bt.feeds.PandasData(dataname=df, name=code,
                                   open="open", high="high", low="low",
                                   close="close", volume="volume", openinterest=None)
        cerebro.adddata(data, name=code)
    comp_map = {}
    try:
        _raw = json.loads(Path(a.comp_file).read_text(encoding="utf-8"))
        for _d, _v in _raw.items():
            if isinstance(_v, dict) and _v.get("comp") is not None:
                comp_map[str(_d)[:10]] = float(_v["comp"])
    except Exception:
        comp_map = {}
    cerebro.addstrategy(_SectorRotationStrategy,
                        schedule=sched,
                        max_slots=int(a.max_slots),
                        slot_pct=float(a.slot_pct),
                        price_protect=float(a.price_protect),
                        min_fill_ratio=float(a.min_fill_ratio),
                        verbose=bool(a.verbose),
                        comp_map=comp_map,
                        recover_exit=bool(a.recover_exit),
                        defense_max_pos=int(a.defense_max_pos),
                        defense_slot_pct=float(a.defense_slot_pct),
                        weak_offense_max_pos=int(a.weak_offense_max_pos),
                        weak_offense_slot_pct=float(a.weak_offense_slot_pct),
                        use_sale_proceeds=bool(a.use_sale_proceeds),
                        ignore_defense_ma5_exit=bool(a.ignore_defense_ma5_exit),
                        main_take_profit_pct=float(a.main_take_profit),
                        weak_candle_exit=bool(a.weak_candle_exit),
                        weak_gap_min=float(a.weak_gap_min),
                        weak_close_pos_max=float(a.weak_close_pos_max),
                        weak_upper_ratio_min=float(a.weak_upper_ratio_min),
                        weak_upper_body_min=float(a.weak_upper_body_min),
                        weak_upper_pct_min=float(a.weak_upper_pct_min),
                        weak_range_pct_min=float(a.weak_range_pct_min),
                        intraday_ma5_exit=bool(a.intraday_ma5_exit),
                        max_per_board=int(a.max_per_board))
    _t1 = _time.time()
    results = cerebro.run()
    print("[bt] run_sec=%.1f" % (_time.time() - _t1), flush=True)
    strat = results[0]
    metrics = _metrics(strat.daily, strat.closed_trades, float(a.initial_cash), start_date, end_date)
    metrics.update({
        "engine": "backtrader",
        "backtrader_version": getattr(bt, "__version__", ""),
        "schedule": str(Path(a.schedule)),
        "codes_feeds": len(bars),
        "commission": float(a.commission),
        "slippage": float(a.slippage),
        "price_protect": float(a.price_protect),
        "min_fill_ratio": float(a.min_fill_ratio),
        "fills": len(strat.fills),
        "rejects": len(strat.rejects),
        "recover_exit": bool(a.recover_exit),
        "defense_max_pos": int(a.defense_max_pos),
        "defense_slot_pct": float(a.defense_slot_pct),
        "weak_offense_max_pos": int(a.weak_offense_max_pos),
        "weak_offense_slot_pct": float(a.weak_offense_slot_pct),
        "use_sale_proceeds": bool(a.use_sale_proceeds),
        "ignore_defense_ma5_exit": bool(a.ignore_defense_ma5_exit),
        "main_take_profit_pct": float(a.main_take_profit),
        "weak_candle_exit": bool(a.weak_candle_exit),
        "weak_gap_min": float(a.weak_gap_min),
        "weak_close_pos_max": float(a.weak_close_pos_max),
        "weak_upper_ratio_min": float(a.weak_upper_ratio_min),
        "weak_upper_body_min": float(a.weak_upper_body_min),
        "weak_upper_pct_min": float(a.weak_upper_pct_min),
        "weak_range_pct_min": float(a.weak_range_pct_min),
        "intraday_ma5_exit": bool(a.intraday_ma5_exit),
        "max_per_board": int(a.max_per_board),
        "board_cap_blocked_n": len(strat.board_blocked),
        "feed_union_caps": str(a.feed_union_caps or ""),
    })
    out_dir = Path(a.out_dir) if a.out_dir else (ROOT / ".agent_tmp" / ("bt_sector_rotation_%s_%s" % (start_date.replace("-", ""), end_date.replace("-", ""))))
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, rows in (("fills.csv", strat.fills), ("closed_trades.csv", strat.closed_trades),
                       ("orders.csv", strat.order_log), ("rejects.csv", strat.rejects),
                       ("board_blocked.csv", strat.board_blocked)):
        pd.DataFrame(rows).to_csv(out_dir / name, index=False, encoding="utf-8-sig")
    pd.DataFrame([{"date": d["date"], "equity": d["equity"], "cash": d["cash"],
                   "n_pos": d["n_pos"], "n_def_pos": d.get("n_def_pos", 0),
                   "positions": ";".join("%s:%d" % (c, p["qty"]) for c, p in d["positions"].items())}
                  for d in strat.daily]).to_csv(out_dir / "daily_equity.csv", index=False, encoding="utf-8-sig")
    (out_dir / "result.json").write_text(json.dumps({"metrics": metrics, "closed_trades": strat.closed_trades},
                                                    ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    print("out_dir:", out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
