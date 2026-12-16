# -*- coding: utf-8 -*-
"""OSC V6：冻结 V5 H2 Age-only 热度先验与纯 P1 的持仓级配对。

纯研究，不读取交易网关、不产生订单、不修改真实持仓或生产参数。
"""
from __future__ import annotations

import numpy as np

from core import osc_highpoint_engine as V0

VERSION = "osc-heat-age-p1-v6.1"
PARENT_VERSION = "candidate_37_P1"
MODEL_VERSION = "osc-heat-survival-v5.1"
RULE = "EXIT_HEAT_AGE_H2"
TEST_START = "2026-10-30"
THRESHOLD = 0.50


def config(model):
    return {
        "version": VERSION, "parent_version": PARENT_VERSION, "model_version": MODEL_VERSION,
        "default_baseline": PARENT_VERSION, "residual_rules": [RULE],
        "horizon": 2, "probability_threshold_strictly_below": THRESHOLD,
        "model_test_start": TEST_START, "main_entry_start": TEST_START,
        "early_pop_window": "held_trading_day==1 and signal_hhmm<10:00",
        "p1_target_priority": True, "next_bar_open_only": True,
        "left_censored_age_can_trigger": False, "missing_age_can_trigger": False,
        "individual_stock_confirmation_added": False,
        "r1_r2_r3_enabled": False, "parameter_search": False,
        "frozen_age_model": model,
        "production_change_authorized": False,
    }


def frozen_age_model(models_json):
    """只取 V5 H2 Age-only，禁止误用 Core 或未来标签。"""
    model = models_json["H2"]["Age-only"]
    if model.get("type") != "logistic" or model.get("features") != ["age_cap3"]:
        raise ValueError("V6只能使用V5 H2 Age-only")
    if not model.get("converged"):
        raise ValueError("V5 Age-only未收敛")
    return {
        "type": "logistic", "features": ["age_cap3"],
        "train_mean": [float(model["train_mean"][0])],
        "train_std_ddof0": [float(model["train_std_ddof0"][0])],
        "intercept_and_coefficients": [float(x) for x in model["intercept_and_coefficients"]],
        "l2": float(model["l2"]), "intercept_penalized": False,
    }


def age_probability(age, model):
    age_cap3 = min(max(int(age), 1), 3)
    mean = float(model["train_mean"][0])
    scale = float(model["train_std_ddof0"][0])
    intercept, coefficient = [float(x) for x in model["intercept_and_coefficients"]]
    logit = intercept + coefficient * ((age_cap3 - mean) / scale)
    return float(1.0 / (1.0 + np.exp(-np.clip(logit, -40, 40))))


def frozen_mapping(model):
    return {str(age): age_probability(age, model) for age in (1, 2, 3)}


def _bool(value):
    return str(value).strip().lower() == "true"


def safe_age_map(feature_rows):
    """显式白名单：未来留存标签、热度变化和排名变化不得进入信号映射。"""
    output = {}
    for row in feature_rows:
        if int(row["k"]) != 5:
            continue
        output[(str(row["day"]), str(row["board"]))] = {
            "age": int(float(row["age"])), "age_cap3": int(float(row["age_cap3"])),
            "left_censored": _bool(row["left_censored"]),
        }
    return output


def previous_eod_age(day, board, calendar, age_map, test_start=TEST_START):
    idx = calendar.index(day)
    if idx < 1:
        return {"status": "insufficient_eod", "sector_eod_date": None,
                "sector_age": None, "left_censored": None}
    eod_date = calendar[idx - 1]
    base = {"sector_eod_date": eod_date, "sector_age": None, "left_censored": None}
    if eod_date < test_start:
        return {**base, "status": "before_model_test_start"}
    item = age_map.get((eod_date, board))
    if item is None:
        return {**base, "status": "age_unavailable"}
    if item["left_censored"]:
        return {**base, "status": "left_censored", "sector_age": item["age"],
                "left_censored": True}
    return {**base, "status": "ok", "sector_age": item["age"], "left_censored": False}


def evaluate_age_signal(day, signal_hhmm, held_trading_day, board, calendar, age_map, model,
                        entry_date=None, threshold=THRESHOLD, test_start=TEST_START):
    """EOD先验在棒收盘已知；调用方只能在下一棒open执行。"""
    early = int(held_trading_day) == 1 and str(signal_hhmm) < "10:00"
    if early:
        return {"signal": "HOLD", "rules": [], "status": "early_pop_window",
                "early_pop_window": True, "sector_eod_date": None,
                "sector_age": None, "sector_h2_probability": None}
    if entry_date is not None and str(entry_date) < test_start:
        return {"signal": "HOLD", "rules": [], "status": "entry_before_model_test_start",
                "early_pop_window": False, "sector_eod_date": None,
                "sector_age": None, "sector_h2_probability": None}
    info = previous_eod_age(day, board, calendar, age_map, test_start)
    probability = age_probability(info["sector_age"], model) if info["status"] == "ok" else None
    triggered = probability is not None and probability < threshold
    return {
        "signal": RULE if triggered else "HOLD", "rules": [RULE] if triggered else [],
        "status": info["status"], "early_pop_window": False,
        "sector_eod_date": info["sector_eod_date"], "sector_age": info["sector_age"],
        "sector_age_left_censored": info["left_censored"],
        "sector_h2_probability": probability, "age_threshold": threshold,
    }


def main_sample_eligible(row, test_start=TEST_START):
    return row.get("freshness") == "fresh" and str(row.get("entry_date")) >= test_start


def next_bar_sell_feasible(signal_bar, next_bar):
    return V0.next_bar_sell_feasible(signal_bar, next_bar)
