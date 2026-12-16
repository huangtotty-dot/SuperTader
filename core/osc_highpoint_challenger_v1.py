# -*- coding: utf-8 -*-
"""OSC 卖侧 V1 challenger：趋势延续否决 × 因果 pop 窗口。

只包装 V0 研究信号，不读取交易网关、不生成订单、不修改真实持仓。
预注册：doc/research/2026-12-16_OSC高点捕捉引擎_V1挑战者预注册.md
"""
from __future__ import annotations

import numpy as np

from core import osc_highpoint_engine as V0

VERSION = "osc-highpoint-v1.1"
VERSIONS = {
    "veto_only": "osc-highpoint-v1.1-veto-only",
    "combined": VERSION,
    "pop_window_only": "osc-highpoint-v1.1-pop-window-only",
}
BASE_CONFIG = dict(V0.DEFAULT_CONFIG)


def config_for(mode):
    if mode not in VERSIONS:
        raise ValueError("unknown challenger mode: %s" % mode)
    return {
        "version": VERSIONS[mode],
        "parent_version": V0.VERSION,
        "mode": mode,
        "trend_veto_rules": ["EXIT_TREND_BREAK", "EXIT_TARGET_STALL"],
        "trend_continuation": ["close>=ema21", "ema8>=ema21",
                               "macd_delta>=0", "not_sector_weak"],
        "pop_window": "held_trading_day==1 and signal_hhmm<10:00",
        "pop_window_allowed_rules": ["EXIT_CLIMAX_REVERSAL", "EXIT_SECTOR_BREAK"],
        "base_config": dict(BASE_CONFIG),
    }


def is_sector_weak(sector):
    sector = sector or {}
    rank, rank_delta = sector.get("rank_prev1"), sector.get("rank_delta")
    return bool(sector.get("dropout_top5")) or (
        rank is not None and rank_delta is not None
        and float(rank) > 10 and float(rank_delta) < 0)


def is_trend_continuation(row, sector):
    """四项同时成立才否决 R2/R4；全部字段在本棒收盘时已经可见。"""
    try:
        macd_delta = float(row["macd_delta"])
        return bool(float(row["close"]) >= float(row["ema21"])
                    and float(row["ema8"]) >= float(row["ema21"])
                    and np.isfinite(macd_delta) and macd_delta >= 0
                    and not is_sector_weak(sector))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def evaluate_bar(row, prev_row, state, sector, entry_price, target_pct,
                 held_trading_day, signal_hhmm, mode="combined"):
    if mode not in VERSIONS:
        raise ValueError("unknown challenger mode: %s" % mode)
    result = V0.evaluate_bar(row, prev_row, state, sector, entry_price, target_pct)
    original_rules = list(result["rules"])
    rules = list(original_rules)
    continuation = is_trend_continuation(row, sector)
    pop_window = int(held_trading_day) == 1 and str(signal_hhmm) < "10:00"

    veto_applied = False
    if mode in ("veto_only", "combined") and continuation:
        kept = [r for r in rules if r not in ("EXIT_TREND_BREAK", "EXIT_TARGET_STALL")]
        veto_applied = len(kept) != len(rules)
        rules = kept

    pop_filter_applied = False
    if mode in ("pop_window_only", "combined") and pop_window:
        allowed = {"EXIT_CLIMAX_REVERSAL", "EXIT_SECTOR_BREAK"}
        kept = [r for r in rules if r in allowed]
        pop_filter_applied = len(kept) != len(rules)
        rules = kept

    result["v0_rules"] = "|".join(original_rules)
    result["rules"] = rules
    result["signal"] = rules[0] if rules else "HOLD"
    result["trend_continuation"] = continuation
    result["trend_veto_applied"] = veto_applied
    result["pop_window"] = pop_window
    result["pop_filter_applied"] = pop_filter_applied
    result["subengine"] = "pop_window" if pop_window else "trend_following"
    result["challenger_mode"] = mode
    result["challenger_version"] = VERSIONS[mode]
    return result


def next_bar_sell_feasible(signal_bar, next_bar):
    return V0.next_bar_sell_feasible(signal_bar, next_bar)
