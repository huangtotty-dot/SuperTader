# -*- coding: utf-8 -*-
"""OSC 卖侧 V4：R3 单因子复现与事后误杀审计。

决策完整继承 V3 r3_only；本模块新增的未来路径标签绝不参与退出决策。
纯研究，不读取交易网关、不生成订单、不修改真实持仓。
"""
from __future__ import annotations

from core import osc_p1_residual_v3 as V3

VERSION = "osc-sector-residual-v4.1"
PARENT_VERSION = V3.VERSIONS["r3_only"]


def config():
    parent = V3.config_for("r3_only")
    return {
        **parent,
        "version": VERSION,
        "parent_version": PARENT_VERSION,
        "research_goal": "r3_reproduction_and_false_positive_audit",
        "decision_rule_unchanged_from_parent": True,
        "future_labels_used_for_decision": False,
        "trigger_strata": ["dropout_top5", "deep_rank_worsening"],
        "post_exit_close_recovery": "strictly_after_execution_through_original_A_exit",
        "sector_reentry_window_eod": 2,
    }


def sector_trigger_type(signal):
    """只解释已经形成的 R3 信号，不增加或删除任何信号。"""
    if bool(signal.get("sector_dropout_top5")):
        return "dropout_top5"
    rank = signal.get("sector_rank_prev1")
    delta = signal.get("sector_rank_delta")
    if rank is not None and delta is not None and float(rank) > 10 and float(delta) < 0:
        return "deep_rank_worsening"
    return "unclassified"


def path_audit(records, execution_time, original_end, exit_price, target_price, tick=0.01):
    """执行棒之后的纯事后路径；空窗口的恢复状态必须为 None。"""
    execution_time, original_end = str(execution_time), str(original_end)
    future = sorted((r for r in records
                     if execution_time < str(r["time"]) <= original_end),
                    key=lambda r: str(r["time"]))
    if not future:
        return {
            "future_bars_n": 0,
            "post_exit_max_high_price": None,
            "post_exit_max_close_price": None,
            "post_exit_max_high_return_pp": None,
            "post_exit_max_close_return_pp": None,
            "post_exit_close_recovery": None,
            "post_exit_target_hit": False,
        }
    exit_price, target_price = float(exit_price), float(target_price)
    max_high = max(float(r["high"]) for r in future)
    max_close = max(float(r["close"]) for r in future)
    return {
        "future_bars_n": len(future),
        "post_exit_max_high_price": max_high,
        "post_exit_max_close_price": max_close,
        "post_exit_max_high_return_pp": 100.0 * (max_high / exit_price - 1.0),
        "post_exit_max_close_return_pp": 100.0 * (max_close / exit_price - 1.0),
        "post_exit_close_recovery": any(float(r["close"]) >= exit_price for r in future),
        "post_exit_target_hit": any(float(r["high"]) >= target_price + tick - 1e-9
                                      for r in future),
    }
