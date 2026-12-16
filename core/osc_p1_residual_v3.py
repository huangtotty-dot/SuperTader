# -*- coding: utf-8 -*-
"""OSC 卖侧 V3：纯 P1 底座、非 pop 残差 R2/R3、独立分批权重。

纯研究，不读取交易网关、不生成订单、不修改真实持仓。
预注册：doc/research/2026-12-16_OSC高点捕捉引擎_V3_P1残差与分批预注册.md
"""
from __future__ import annotations

from core import osc_highpoint_engine as V0

VERSION = "osc-p1-residual-v3.1"
PARTIAL_VERSION = "osc-p1-partial50-v3.1"
VERSIONS = {
    "full": VERSION,
    "r2_only": "osc-p1-residual-v3.1-r2-only",
    "r3_only": "osc-p1-residual-v3.1-r3-only",
}
RULES = {
    "full": {"EXIT_TREND_BREAK", "EXIT_SECTOR_BREAK"},
    "r2_only": {"EXIT_TREND_BREAK"},
    "r3_only": {"EXIT_SECTOR_BREAK"},
}
PARTIAL_TARGET_WEIGHT = 0.5
BASE_CONFIG = dict(V0.DEFAULT_CONFIG)


def config_for(mode):
    if mode not in VERSIONS:
        raise ValueError("unknown V3 residual mode: %s" % mode)
    return {
        "version": VERSIONS[mode], "parent_version": V0.VERSION,
        "default_baseline": "candidate_37_P1", "mode": mode,
        "early_pop_window": "held_trading_day==1 and signal_hhmm<10:00",
        "residual_rules": sorted(RULES[mode]),
        "r1_independent_exit": False, "r4_replaced_by_p1": True,
        "same_bar_priority": ["previous_signal_next_open", "p1_limit", "new_residual_close"],
        "base_config": dict(BASE_CONFIG),
    }


def partial_config():
    return {
        "version": PARTIAL_VERSION, "default_baseline": "candidate_37_P1",
        "target_weight": PARTIAL_TARGET_WEIGHT, "original_weight": 1.0 - PARTIAL_TARGET_WEIGHT,
        "residual_rules": [], "share_rounding": False,
        "minimum_commission_modeled": False,
    }


def evaluate_residual_bar(row, prev_row, state, sector, entry_price, target_pct,
                          held_trading_day, signal_hhmm, mode="full"):
    if mode not in VERSIONS:
        raise ValueError("unknown V3 residual mode: %s" % mode)
    result = V0.evaluate_bar(row, prev_row, state, sector, entry_price, target_pct)
    original_rules = list(result["rules"])
    early_window = int(held_trading_day) == 1 and str(signal_hhmm) < "10:00"
    allowed = set() if early_window else RULES[mode]
    rules = [rule for rule in original_rules if rule in allowed]
    result["v0_rules"] = "|".join(original_rules)
    result["rules"] = rules
    result["signal"] = rules[0] if rules else "HOLD"
    result["early_pop_window"] = early_window
    result["residual_filter_applied"] = len(rules) != len(original_rules)
    result["subengine"] = "p1_only_pop_window" if early_window else "p1_residual"
    result["challenger_mode"] = mode
    result["challenger_version"] = VERSIONS[mode]
    return result


def partial_exit_price(p1_price, original_price, target_weight=PARTIAL_TARGET_WEIGHT):
    """两腿研究权重；只能用于 P1 已触目标的情形。"""
    weight = float(target_weight)
    if not 0 < weight < 1:
        raise ValueError("target_weight must be between 0 and 1")
    return weight * float(p1_price) + (1.0 - weight) * float(original_price)


def next_bar_sell_feasible(signal_bar, next_bar):
    return V0.next_bar_sell_feasible(signal_bar, next_bar)
