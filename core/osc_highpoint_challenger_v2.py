# -*- coding: utf-8 -*-
"""OSC 卖侧 V2：D+1 原 pop 完全优先，非 pop 期 R1/R3 独立消融。

纯研究信号，不读取交易网关、不生成订单、不修改真实持仓。
预注册：doc/research/2026-12-16_OSC高点捕捉引擎_V2预注册.md
"""
from __future__ import annotations

from core import osc_highpoint_engine as V0

VERSION = "osc-highpoint-v2.1"
VERSIONS = {
    "full": VERSION,
    "no_r1": "osc-highpoint-v2.1-no-r1",
    "no_r3": "osc-highpoint-v2.1-no-r3",
}
RULES = {
    "full": {"EXIT_CLIMAX_REVERSAL", "EXIT_TREND_BREAK",
             "EXIT_SECTOR_BREAK", "EXIT_TARGET_STALL"},
    "no_r1": {"EXIT_TREND_BREAK", "EXIT_SECTOR_BREAK", "EXIT_TARGET_STALL"},
    "no_r3": {"EXIT_CLIMAX_REVERSAL", "EXIT_TREND_BREAK", "EXIT_TARGET_STALL"},
}
BASE_CONFIG = dict(V0.DEFAULT_CONFIG)


def config_for(mode):
    if mode not in VERSIONS:
        raise ValueError("unknown V2 mode: %s" % mode)
    return {
        "version": VERSIONS[mode], "parent_version": V0.VERSION, "mode": mode,
        "early_pop_window": "held_trading_day==1 and signal_hhmm<10:00",
        "early_allowed_rules": [],
        "nonpop_allowed_rules": sorted(RULES[mode]),
        "trend_continuation_veto": False,
        "base_config": dict(BASE_CONFIG),
    }


def evaluate_bar(row, prev_row, state, sector, entry_price, target_pct,
                 held_trading_day, signal_hhmm, mode="full"):
    if mode not in VERSIONS:
        raise ValueError("unknown V2 mode: %s" % mode)
    result = V0.evaluate_bar(row, prev_row, state, sector, entry_price, target_pct)
    original_rules = list(result["rules"])
    early_window = int(held_trading_day) == 1 and str(signal_hhmm) < "10:00"
    allowed = set() if early_window else RULES[mode]
    rules = [rule for rule in original_rules if rule in allowed]

    result["v0_rules"] = "|".join(original_rules)
    result["rules"] = rules
    result["signal"] = rules[0] if rules else "HOLD"
    result["early_pop_window"] = early_window
    result["early_filter_applied"] = early_window and len(rules) != len(original_rules)
    result["ablation_filter_applied"] = (not early_window and len(rules) != len(original_rules))
    result["subengine"] = "original_pop_priority" if early_window else "nonpop_highpoint"
    result["challenger_mode"] = mode
    result["challenger_version"] = VERSIONS[mode]
    return result


def next_bar_sell_feasible(signal_bar, next_bar):
    return V0.next_bar_sell_feasible(signal_bar, next_bar)
