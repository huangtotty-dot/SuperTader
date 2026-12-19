# -*- coding: utf-8 -*-
"""OSC BE1：P1 之上唯一的浮盈后成本保本状态机。

纯研究模块，不读取交易网关、不生成订单、不修改真实持仓。
预注册：doc/research/2026-12-17_OSC_BE1_P1浮盈后成本保本退出_预注册.md
"""
from __future__ import annotations

from core import osc_highpoint_engine as V0

VERSION = "osc-p1-armed-breakeven-be1"
PARENT_VERSION = "candidate_37_P1"
RULE = "EXIT_ARMED_BREAKEVEN"
ARM_RETURN = 0.02
ROUNDTRIP_COST = 0.0006908
RESERVED_ENTRY_START = "2026-12-18"


def config():
    return {
        "version": VERSION,
        "parent_version": PARENT_VERSION,
        "default_baseline": PARENT_VERSION,
        "rule": RULE,
        "arm_high_return": ARM_RETURN,
        "breakeven_roundtrip_cost": ROUNDTRIP_COST,
        "early_pop_window": "held_trading_day==1 and signal_hhmm<=10:00",
        "same_bar_arm_and_exit": False,
        "p1_target_priority": True,
        "next_bar_open_only": True,
        "fixed_floor_after_arm": True,
        "rsi_atr_sector_heat_enabled": False,
        "forced_nonpop_time_exit": False,
        "parameter_search": False,
        "reserved_entry_start": RESERVED_ENTRY_START,
        "production_change_authorized": False,
    }


def evaluate_bar(bar, state, entry_price, held_trading_day, signal_hhmm):
    """只使用当前完成棒；调用方若收到信号，只能在下一棒 open 执行。"""
    armed = bool((state or {}).get("armed", False))
    entry = float(entry_price)
    floor = entry * (1.0 + ROUNDTRIP_COST)
    arm_price = entry * (1.0 + ARM_RETURN)
    early = int(held_trading_day) == 1 and str(signal_hhmm) <= "10:00"
    base = {"armed": armed, "breakeven_floor": floor, "arm_price": arm_price,
            "early_pop_window": early, "rules": [], "signal": "HOLD"}
    if early:
        return {**base, "status": "early_pop_window"}
    if not armed:
        if float(bar["high"]) >= arm_price:
            return {**base, "armed": True, "status": "armed_this_bar"}
        return {**base, "status": "waiting_for_arm"}
    if float(bar["close"]) <= floor:
        return {**base, "status": "breakeven_signal", "rules": [RULE], "signal": RULE}
    return {**base, "status": "armed_holding"}


def next_bar_sell_feasible(signal_bar, next_bar):
    return V0.next_bar_sell_feasible(signal_bar, next_bar)
