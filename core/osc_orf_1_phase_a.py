# -*- coding: utf-8 -*-
"""OSC ORF-1 阶段 A 纯函数：标签、同期对照切片、统计与冻结闸门。

只做事件后 30 分钟路径标签和同期非 ORF 对照统计；不读取退出收益，不计算费用、
MDD、真实持仓配对或阶段 B 结果。
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict

from core import osc_orf_1 as STAGE0

VERSION = "osc-orf-1-phase-a-v1"
SCHEMA = "osc-orf-1-phase-a.v1"

STAGE0_DIR_REL = "t_io/validation/osc_orf_1_data_audit_20261218"
OVERLAY_REL = "t_io/validation/osc_entry_quality_repair_20261218"
HIST_RUN_REL = "t_io/validation/osc_hist_replay1/hist1_20261218_005"
OUT_REL = "t_io/validation/osc_orf_1_phase_a_20261218"
STAGE0_DIGEST = "3d785c191f6916abb85bea6a98bf02ad3c657605f5c4ea2fec266e80bf9d22f8"
OVERLAY_MANIFEST_SHA = "0bbf474c49580383a4341b1dba409121c6b529878939ef2dca72c7fcc172416c"
POOL_MANIFEST_SHA = "44f80e363714293b299ec799df9de26e9f2543640f9e81ecfb42699f7b4f4828"
SIMULATION_TIME = "2026-12-17 23:59:59"

CLOCK_SEQUENCE = tuple(STAGE0.ALL_DAY_CLOCKS)  # 09:35..11:30, 13:05..14:50 (46)
CLOCK_INDEX = {c: i for i, c in enumerate(CLOCK_SEQUENCE)}
LABEL_STEPS = 6

MAIN_LABEL = "forward_close_return_30m"
AUX_LABELS = (
    "forward_high_return_30m",
    "forward_low_return_30m",
    "forward_close_reclaim_or_low_30m",
)
LABEL_STATUSES = (
    "label_complete",
    "label_insufficient_same_day",
    "label_invalid_bar",
    "label_after_simulation_time",
)
LOW_MFE_THRESHOLD = 0.02
PRE1000_POP_THRESHOLD = 0.02
BIG_CONSUMER_BOARD = "大消费"

TRAIN_BLOCK = "E1"
VALIDATION_BLOCKS = ("E2", "E3")
BLOCK_RANGES = {
    "E1": ("2026-10-19", "2026-11-13"),
    "E2": ("2026-11-16", "2026-11-27"),
    "E3": ("2026-11-30", "2026-12-17"),
}
BLOCK_ROLES = {
    "E1": "TRAIN",
    "E2": "VALIDATION-E2",
    "E3": "VALIDATION-E3",
}
LABEL_COVERAGE_MINIMUMS = {
    "all_complete_events": 40,
    "all_complete_entry_dates": 12,
    "E1_complete_events": 12,
    "E1_complete_entry_dates": 5,
    "VALIDATION_complete_events": 12,
    "VALIDATION_complete_entry_dates": 5,
    "E2_complete_entry_dates": 3,
    "E3_complete_entry_dates": 3,
    "low_mfe_complete_events": 20,
    "low_mfe_complete_entry_dates": 8,
}
CONTROL_COVERAGE_MIN_COVERAGE = 0.80
CONTROL_COVERAGE_MIN_EVENTS = {"E1": 12, "E2": 5, "E3": 5}
CONTROL_COVERAGE_MIN_ENTRY_DATES = {"E1": 5, "E2": 3, "E3": 3}
FDR_M = 1
FDR_Q = 0.10


def block_for_date(date: str):
    for name, (start, end) in BLOCK_RANGES.items():
        if start <= str(date) <= end:
            return name
    return None


def next_label_clocks(clock: str, steps: int = LABEL_STEPS) -> list[str]:
    if clock not in CLOCK_INDEX:
        return []
    i = CLOCK_INDEX[clock]
    if i + steps >= len(CLOCK_SEQUENCE):
        return []
    return list(CLOCK_SEQUENCE[i + 1: i + 1 + steps])


def label_window_end_time(event_date: str, event_clock: str):
    clocks = next_label_clocks(event_clock, LABEL_STEPS)
    if len(clocks) != LABEL_STEPS:
        return None
    return f"{event_date} {clocks[-1]}:00"


def compute_event_label(event: dict, by_key, simulation_time: str = SIMULATION_TIME) -> dict:
    """事件主标签与辅助标签；严格只用同一 event_date 的 t+1..t+6。"""
    event_date = str(event.get("event_date") or "")
    event_clock = str(event.get("event_clock") or "")
    event_time = f"{event_date} {event_clock}:00"
    or_low = float(event.get("OR_LOW"))
    base = {
        "entry_date": str(event.get("entry_date")),
        "code": str(event.get("code")),
        "block": event.get("block") or block_for_date(event.get("entry_date")),
        "event_date": event_date,
        "event_clock": event_clock,
        "event_time": event_time,
        "label_status": "label_invalid_bar",
        "label_reason": "",
        "current_close": None,
        MAIN_LABEL: None,
        AUX_LABELS[0]: None,
        AUX_LABELS[1]: None,
        AUX_LABELS[2]: None,
        "label_end_time": None,
    }
    if event_time > str(simulation_time):
        base["label_status"] = "label_after_simulation_time"
        base["label_reason"] = f"event_time>{simulation_time}"
        return base
    current, err, detail = STAGE0.unique_valid_bar(by_key, event_date, event_clock)
    if err:
        base["label_status"] = "label_invalid_bar"
        base["label_reason"] = f"current_{err}:{detail}"
        return base
    clocks = next_label_clocks(event_clock, LABEL_STEPS)
    if len(clocks) != LABEL_STEPS:
        base["label_status"] = "label_insufficient_same_day"
        base["label_reason"] = "no_six_same_day_completed_bars_after_t"
        return base
    end_time = f"{event_date} {clocks[-1]}:00"
    base["label_end_time"] = end_time
    if end_time > str(simulation_time):
        base["label_status"] = "label_after_simulation_time"
        base["label_reason"] = f"label_end_time>{simulation_time}"
        return base
    bars = []
    for clock in clocks:
        bar, err, detail = STAGE0.unique_valid_bar(by_key, event_date, clock)
        if err:
            base["label_status"] = "label_invalid_bar"
            base["label_reason"] = f"future_{clock}_{err}:{detail}"
            return base
        bars.append(bar)
    close0 = float(current["close"])
    if close0 <= 0:
        base["label_status"] = "label_invalid_bar"
        base["label_reason"] = "current_close_not_positive"
        return base
    main = float(bars[-1]["close"]) / close0 - 1.0
    high_ret = max(float(b["high"]) for b in bars) / close0 - 1.0
    low_ret = min(float(b["low"]) for b in bars) / close0 - 1.0
    reclaim = max(float(b["close"]) for b in bars) >= or_low
    base.update({
        "label_status": "label_complete",
        "label_reason": "",
        "current_close": close0,
        MAIN_LABEL: main,
        AUX_LABELS[0]: high_ret,
        AUX_LABELS[1]: low_ret,
        AUX_LABELS[2]: bool(reclaim),
    })
    return base


def pre1000_pop_feature(candidate: dict, by_key, calendar_dates) -> tuple:
    """pre1000_pop = max(high[D+1 09:35..10:00]) / entry_ref - 1 >= 0.02。"""
    entry_date = str(candidate.get("entry_date"))
    entry_ref = candidate.get("entry_ref")
    try:
        entry_ref = float(entry_ref)
    except (TypeError, ValueError):
        return None, "invalid_entry_ref"
    if not math.isfinite(entry_ref) or entry_ref <= 0:
        return None, "invalid_entry_ref"
    dates = list(calendar_dates or [])
    if entry_date not in dates:
        return None, "entry_date_not_in_calendar"
    idx = dates.index(entry_date)
    if idx + 1 >= len(dates):
        return None, "d1_not_formed"
    d1 = dates[idx + 1]
    highs = []
    for clock in STAGE0.OPENING_CLOCKS:
        bar, err, detail = STAGE0.unique_valid_bar(by_key, d1, clock)
        if err:
            return None, f"d1_pre1000_{err}:{detail}"
        highs.append(float(bar["high"]))
    if not highs:
        return None, "d1_pre1000_empty"
    return (max(highs) / entry_ref - 1.0 >= PRE1000_POP_THRESHOLD), None


def mfe_to_time_feature(candidate: dict, by_key, calendar_dates,
                        target_date: str, target_clock: str) -> tuple:
    """MFE_to_t = max(high[D+1 09:35..t]) / entry_ref - 1，使用阶段 0 同一观察路径。"""
    entry_date = str(candidate.get("entry_date"))
    entry_ref = candidate.get("entry_ref")
    try:
        entry_ref = float(entry_ref)
    except (TypeError, ValueError):
        return None, "invalid_entry_ref"
    if not math.isfinite(entry_ref) or entry_ref <= 0:
        return None, "invalid_entry_ref"
    dates = list(calendar_dates or [])
    if entry_date not in dates or str(target_date) not in dates:
        return None, "target_date_not_in_calendar"
    i0 = dates.index(entry_date)
    it = dates.index(str(target_date))
    if it <= i0 or it - i0 > STAGE0.HORIZON_DAYS:
        return None, "target_date_outside_d1_d5"
    days = dates[i0 + 1: it + 1]
    highs = []
    # D+1 09:35..10:00 pre segment
    d1 = days[0]
    for clock in STAGE0.OPENING_CLOCKS:
        bar, err, detail = STAGE0.unique_valid_bar(by_key, d1, clock)
        if err:
            return None, f"mfe_d1_pre_{err}:{detail}"
        highs.append(float(bar["high"]))
    target_clock = str(target_clock)
    for di, day in enumerate(days, start=1):
        clocks = STAGE0.D1_STATE_CLOCKS if di == 1 else STAGE0.D2_D5_STATE_CLOCKS
        for clock in clocks:
            if day == str(target_date) and clock > target_clock:
                break
            bar, err, detail = STAGE0.unique_valid_bar(by_key, day, clock)
            if err:
                return None, f"mfe_path_{err}:{detail}"
            highs.append(float(bar["high"]))
        if day == str(target_date):
            break
    if not highs:
        return None, "empty_mfe_path"
    return max(highs) / entry_ref - 1.0, None



def control_orf_free_as_of_t(candidate_event_time, t_time: str) -> bool:
    """对照在时点 t 尚未发生首次 ORF：event_time is None or > t。"""
    return candidate_event_time is None or str(candidate_event_time) > str(t_time)


def sample_std(values) -> float | None:
    xs = sorted(float(x) for x in values)
    if len(xs) < 2:
        return None
    m = math.fsum(xs) / len(xs)
    var = math.fsum((x - m) ** 2 for x in xs) / (len(xs) - 1)
    return math.sqrt(max(0.0, var))


def student_t_cdf(t_value, df) -> float | None:
    if t_value is None or df is None or df < 1:
        return None
    try:
        from scipy.stats import t as _tdist
        val = float(_tdist.cdf(float(t_value), int(df)))
        return val if math.isfinite(val) else None
    except Exception:
        return None


def bh_fdr_single(p_raw, q: float = FDR_Q) -> dict:
    """唯一主检验族 m=1：BH adjusted p == raw p，阈值 q=0.10。"""
    if p_raw is None or not math.isfinite(float(p_raw)):
        return {"m": FDR_M, "q": q, "p_raw": None, "p_adjusted": None,
                "pass": False}
    p = float(p_raw)
    adjusted = min(1.0, p * 1.0 / float(FDR_M))
    return {"m": FDR_M, "q": q, "p_raw": p, "p_adjusted": adjusted,
            "pass": bool(adjusted <= q)}


def summarize_pairs(pairs) -> dict:
    """按 entry_date 聚簇与 pooled 统计；pairs 为 (entry_date, value)。"""
    clean = []
    for date, value in pairs or []:
        try:
            v = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(v) and date:
            clean.append((str(date), v))
    by_day = defaultdict(list)
    for date, value in sorted(clean, key=lambda kv: (kv[0], kv[1])):
        by_day[date].append(value)
    day_means = {d: math.fsum(sorted(vs)) / len(vs) for d, vs in sorted(by_day.items())}
    days = sorted(day_means)
    vals = [day_means[d] for d in days]
    D = len(days)
    pooled = (math.fsum(sorted(v for _, v in clean)) / len(clean)) if clean else None
    cluster = (math.fsum(vals) / D) if D else None
    sd = sample_std(vals) if D >= 2 else None
    if D >= 2 and sd is not None and sd > 0:
        t_val = cluster / (sd / math.sqrt(D))
        p_neg = student_t_cdf(t_val, D - 1)
        sig_status = "ESTIMABLE"
    else:
        t_val = None
        p_neg = None
        sig_status = "SIGNIFICANCE_NOT_ESTIMABLE"
    if days:
        median_day = sorted(vals)[len(vals) // 2] if D % 2 == 1 else \
            (sorted(vals)[D // 2 - 1] + sorted(vals)[D // 2]) / 2.0
    else:
        median_day = None
    neg_ratio = (sum(1 for v in vals if v < 0) / D) if D else None
    # 最有利日：对负向假设为该估计量日均值最负的 entry_date；平手取日期升序首个
    if days:
        most_fav_day = min(days, key=lambda d: (day_means[d], d))
        remaining = [day_means[d] for d in days if d != most_fav_day]
        leave_mean = (math.fsum(sorted(remaining)) / len(remaining)) if remaining else None
    else:
        most_fav_day = None
        leave_mean = None
    return {
        "events_n": len(clean),
        "entry_dates_n": D,
        "pooled_mean": pooled,
        "entry_date_cluster_mean": cluster,
        "day_means": day_means,
        "day_means_median": median_day,
        "negative_day_ratio": neg_ratio,
        "day_means_std": sd,
        "min_day_mean": min(vals) if vals else None,
        "max_day_mean": max(vals) if vals else None,
        "df": D - 1 if D >= 1 else None,
        "cluster_t": t_val,
        "p_negative": p_neg,
        "significance_status": sig_status,
        "most_favorable_entry_date": most_fav_day,
        "leave_most_favorable_entry_date_mean": leave_mean,
        "fdr_single": bh_fdr_single(p_neg, FDR_Q),
    }


def _lt0(x) -> bool:
    return x is not None and math.isfinite(float(x)) and float(x) < 0


def evaluate_train_gates(raw_stats, diff_stats, low_raw_stats, low_diff_stats,
                         data_integrity_ok: bool, label_coverage_ok: bool,
                         control_coverage_ok: bool, determinism_ok: bool = True) -> dict:
    gates = {
        "data_integrity": bool(data_integrity_ok),
        "label_coverage": bool(label_coverage_ok),
        "control_coverage": bool(control_coverage_ok),
        "raw_pooled_mean_lt_0": _lt0(raw_stats.get("pooled_mean")),
        "raw_entry_date_cluster_mean_lt_0": _lt0(raw_stats.get("entry_date_cluster_mean")),
        "raw_pooled_and_cluster_same_sign_negative":
            _lt0(raw_stats.get("pooled_mean")) and _lt0(raw_stats.get("entry_date_cluster_mean")),
        "raw_p_negative_le_0_10_fdr_m1_q0_10":
            bool(raw_stats.get("p_negative") is not None and
                 raw_stats["p_negative"] <= FDR_Q and
                 raw_stats.get("fdr_single", {}).get("pass") is True),
        "diff_pooled_mean_lt_0": _lt0(diff_stats.get("pooled_mean")),
        "diff_entry_date_cluster_mean_lt_0": _lt0(diff_stats.get("entry_date_cluster_mean")),
        "diff_pooled_and_cluster_same_sign_negative":
            _lt0(diff_stats.get("pooled_mean")) and _lt0(diff_stats.get("entry_date_cluster_mean")),
        "raw_leave_most_favorable_negative":
            _lt0(raw_stats.get("leave_most_favorable_entry_date_mean")),
        "diff_leave_most_favorable_negative":
            _lt0(diff_stats.get("leave_most_favorable_entry_date_mean")),
        "low_mfe_raw_cluster_mean_lt_0":
            _lt0(low_raw_stats.get("entry_date_cluster_mean")),
        "low_mfe_diff_cluster_mean_lt_0":
            _lt0(low_diff_stats.get("entry_date_cluster_mean")),
        "determinism_ok": bool(determinism_ok),
    }
    if not data_integrity_ok:
        status = "BLOCKED_DATA"
    elif not label_coverage_ok:
        status = "INSUFFICIENT_LABEL_COVERAGE"
    elif not control_coverage_ok:
        status = "INSUFFICIENT_MATCHED_CONTROL"
    elif all(gates.values()):
        status = "TRAIN_NOMINATED"
    else:
        status = "TRAIN_DISCOVERY_NEGATIVE"
    return {"gates": gates, "all_pass": all(gates.values()), "train_status": status}


def evaluate_validation_gates(block_stats: dict, coverage_ok: bool,
                              freeze_ok: bool, determinism_ok: bool = True) -> dict:
    """E2/E3/合计确认闸门；低 MFE 失败不能由非低 MFE 或合并显著救场。"""
    def st(block, key, field):
        return (block_stats.get(block, {}).get(key, {}) or {}).get(field)

    def both_neg(block, key):
        return _lt0(st(block, key, "pooled_mean")) and \
            _lt0(st(block, key, "entry_date_cluster_mean"))

    gates = {
        "coverage_and_freeze_ok": bool(coverage_ok and freeze_ok),
        "e2_raw_pooled_and_cluster_negative": both_neg("E2", "raw"),
        "e3_raw_pooled_and_cluster_negative": both_neg("E3", "raw"),
        "e2_diff_pooled_and_cluster_negative": both_neg("E2", "diff"),
        "e3_diff_pooled_and_cluster_negative": both_neg("E3", "diff"),
        "validation_raw_cluster_negative":
            _lt0(st("VALIDATION", "raw", "entry_date_cluster_mean")),
        "validation_raw_p_negative_le_0_10_fdr_m1_q0_10":
            bool(st("VALIDATION", "raw", "p_negative") is not None and
                 st("VALIDATION", "raw", "p_negative") <= FDR_Q),
        "validation_diff_cluster_negative":
            _lt0(st("VALIDATION", "diff", "entry_date_cluster_mean")),
        "validation_raw_leave_most_favorable_negative":
            _lt0(st("VALIDATION", "raw", "leave_most_favorable_entry_date_mean")),
        "validation_diff_leave_most_favorable_negative":
            _lt0(st("VALIDATION", "diff", "leave_most_favorable_entry_date_mean")),
        "e2_low_mfe_raw_cluster_negative":
            _lt0(st("E2", "low_mfe_raw", "entry_date_cluster_mean")),
        "e2_low_mfe_diff_cluster_negative":
            _lt0(st("E2", "low_mfe_diff", "entry_date_cluster_mean")),
        "e3_low_mfe_raw_cluster_negative":
            _lt0(st("E3", "low_mfe_raw", "entry_date_cluster_mean")),
        "e3_low_mfe_diff_cluster_negative":
            _lt0(st("E3", "low_mfe_diff", "entry_date_cluster_mean")),
        "determinism_ok": bool(determinism_ok),
    }
    confirmed = all(gates.values())
    return {
        "gates": gates,
        "all_pass": confirmed,
        "validation_status": "VALIDATION_MECHANISM_CONFIRMED" if confirmed
        else "VALIDATION_NOT_CONFIRMED",
        "a_stage_status": "PHASE_A_NOMINATED_FOR_PHASE_B_REVIEW" if confirmed
        else "VALIDATION_NOT_CONFIRMED",
    }


def freeze_payload_hash(payload: dict) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate_train_freeze(freeze: dict, expected: dict) -> dict:
    """校验 TRAIN freeze 的配置/输入/事件/代码哈希与提名状态；任一篡改拒绝。"""
    errors = []
    if not isinstance(freeze, dict):
        return {"ok": False, "errors": ["freeze_not_mapping"]}
    if freeze.get("train_status") != "TRAIN_NOMINATED":
        errors.append("train_status_not_nominated")
    recorded = freeze.get("freeze_hash")
    body = {k: v for k, v in freeze.items() if k != "freeze_hash"}
    if not recorded or freeze_payload_hash(body) != recorded:
        errors.append("freeze_hash_mismatch_or_missing")
    for key in ("stage0_digest", "minute_overlay_manifest_sha256",
                "qualified_pool_manifest_sha256", "config_sha256",
                "input_manifest_sha256", "event_input_sha256",
                "code_sha256"):
        if freeze.get(key) != expected.get(key):
            errors.append(f"freeze_{key}_mismatch")
    return {"ok": not errors, "errors": sorted(set(errors))}
