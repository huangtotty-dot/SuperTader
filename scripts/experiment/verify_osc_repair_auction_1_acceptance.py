# -*- coding: utf-8 -*-
"""Kimi 独立验收 OSC_REPAIR-AUCTION-1。

不导入被验 core/replay；直接从冻结候选、交易日历和统一 5min overlay
重建首次 repair episode、R1-R5、未来标签与 TRAIN 统计。
只写独立验收目录，不修改研究原产物或任何生产文件。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
from scipy.stats import spearmanr, ttest_1samp

CLOCKS = tuple(
    [f"09:{m:02d}" for m in range(35, 60, 5)]
    + [f"10:{m:02d}" for m in range(0, 60, 5)]
    + [f"11:{m:02d}" for m in range(0, 31, 5)]
    + [f"13:{m:02d}" for m in range(5, 60, 5)]
    + [f"14:{m:02d}" for m in range(0, 51, 5)]
)
POP_CLOCKS = CLOCKS[:6]
TRAIN_END = "2026-11-13"
FACTORS = (
    "R1_repair_ratio", "R2_up_volume_share", "R3_failed_reclaim_count",
    "R4_new_low_after_confirmation", "R5_repair_score",
)
RAW = {
    "R1_repair_ratio": "repair_ratio",
    "R2_up_volume_share": "up_volume_share",
    "R3_failed_reclaim_count": "failed_reclaim_count",
    "R4_new_low_after_confirmation": "new_low_after_confirmation",
    "R5_repair_score": "repair_score",
}
EXPECTED = {
    "R1_repair_ratio": 1, "R2_up_volume_share": 1,
    "R3_failed_reclaim_count": -1, "R4_new_low_after_confirmation": -1,
    "R5_repair_score": 1,
}
CONTROLS = (
    "old_ema_trend", "old_macd_hist", "old_rsi14", "old_atr_pct",
    "old_vwap_dev", "old_vol_ratio", "attack_F1", "attack_F2",
    "attack_F3", "attack_F4", "attack_F5", "attack_F6",
)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def num(value):
    if isinstance(value, bool):
        return float(int(value))
    try:
        answer = float(value)
        return answer if math.isfinite(answer) else None
    except (TypeError, ValueError, OverflowError):
        return None


def boolean(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text == "true":
        return True
    if text == "false":
        return False
    return None


def finite_bar(bar):
    values = [num(bar.get(k)) for k in ("open", "high", "low", "close", "volume")]
    if any(x is None for x in values):
        return False
    o, h, low, c, volume = values
    return (min(o, h, low, c) > 0 and volume > 0 and h >= low
            and low <= min(o, c) and h >= max(o, c))


def compact_hash(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def spearman(events, x_field, y_field="forward_close_return_30m"):
    pairs = [(num(e.get(x_field)), num(e.get(y_field))) for e in events]
    pairs = [(x, y) for x, y in pairs if x is not None and y is not None]
    if len(pairs) < 3:
        return None, len(pairs)
    xs, ys = zip(*pairs)
    if len(set(xs)) < 2 or len(set(ys)) < 2:
        return None, len(pairs)
    value = float(spearmanr(xs, ys).statistic)
    return (value if math.isfinite(value) else None), len(pairs)


def bh_qvalues(pvalues):
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i] if pvalues[i] is not None else 1.0)
    result = [None] * m
    previous = 1.0
    for reverse_rank, index in enumerate(reversed(order), 1):
        rank = m - reverse_rank + 1
        p = pvalues[index] if pvalues[index] is not None else 1.0
        value = min(previous, p * m / rank)
        result[index] = min(1.0, value)
        previous = value
    return result


def independent_path(entry_reference, days, bars_by_day):
    """按任务书文字重建；确认棒计方向量并初始化 reclaim。"""
    flat = []
    for day in days:
        by_clock = {str(r.get("time"))[11:16]: r for r in bars_by_day.get(day, [])}
        for day_index, clock in enumerate(CLOCKS):
            bar = by_clock.get(clock)
            if bar is not None:
                flat.append((day, day_index, bar))

    running_high = None
    armed = False
    started = False
    active = False
    confirmed = False
    anchor = provisional_low = repair_low = mid = None
    low_age = 0
    start_index = start_time = confirm_index = confirm_time = None
    end_index = end_time = end_reason = None
    full_repair = False
    failed_reclaim = 0
    previous_reclaim = None
    new_low_after = False
    up_volume = down_volume = 0.0
    previous_close = None
    events = []

    for global_index, (day, day_index, bar) in enumerate(flat):
        high, low = float(bar["high"]), float(bar["low"])
        close, volume = float(bar["close"]), float(bar["volume"])
        event_time = str(bar["time"])
        running_high = high if running_high is None else max(running_high, high)
        if not armed and running_high >= entry_reference * 1.02:
            armed = True

        if not started and armed and close <= running_high * 0.99 + 1e-15:
            started = active = True
            anchor = running_high
            provisional_low = low
            low_age = 0
            start_index, start_time = global_index, event_time
        elif active:
            if not confirmed:
                if low < provisional_low - 1e-15:
                    provisional_low, low_age = low, 0
                else:
                    low_age += 1
                if low_age >= 3:
                    confirmed = True
                    repair_low = provisional_low
                    mid = (anchor + repair_low) / 2.0
                    confirm_index, confirm_time = global_index, event_time
                    previous_reclaim = close >= mid
                    if previous_close is not None:
                        if close > previous_close + 1e-15:
                            up_volume += volume
                        elif close < previous_close - 1e-15:
                            down_volume += volume
                if close >= anchor - 1e-15:
                    active = False
                    end_index, end_time = global_index, event_time
                    end_reason = "full_repair" if confirmed else "full_repair_before_confirm"
                    full_repair = True
            else:
                if low < repair_low - 1e-15:
                    new_low_after = True
                reclaim = close >= mid
                if previous_reclaim is True and not reclaim:
                    failed_reclaim += 1
                previous_reclaim = reclaim
                if previous_close is not None:
                    if close > previous_close + 1e-15:
                        up_volume += volume
                    elif close < previous_close - 1e-15:
                        down_volume += volume
                if close >= anchor - 1e-15:
                    active = False
                    end_index, end_time = global_index, event_time
                    end_reason = "full_repair"
                    full_repair = True

        if confirmed and active and global_index - confirm_index >= 6 and day_index + 6 < len(CLOCKS):
            future = []
            future_by_index = {di: b for d, di, b in flat if d == day}
            for offset in range(1, 7):
                future.append(future_by_index.get(day_index + offset))
            if all(x is not None for x in future):
                denominator = anchor - repair_low
                repair_ratio = ((close - repair_low) / denominator
                                if denominator > 0 else None)
                share = (up_volume / (up_volume + down_volume)
                         if up_volume + down_volume > 0 else None)
                score = None
                if repair_ratio is not None and share is not None:
                    score = (max(0.0, min(1.0, repair_ratio)) + share
                             + math.exp(-failed_reclaim)
                             + (0.0 if new_low_after else 1.0)) / 4.0
                future_close = float(future[-1]["close"])
                future_high = max(float(x["high"]) for x in future)
                future_low = min(float(x["low"]) for x in future)
                events.append({
                    "event_date": day, "event_time": event_time,
                    "day_bar_idx": day_index, "global_bar_idx": global_index,
                    "H_t": running_high, "close": close, "anchor_high": anchor,
                    "repair_low": repair_low, "mid_level": mid,
                    "repair_confirm_index": confirm_index,
                    "repair_confirm_time": confirm_time,
                    "bars_since_confirm": global_index - confirm_index,
                    "repair_ratio": repair_ratio,
                    "repair_ratio_clipped": (max(0.0, min(1.0, repair_ratio))
                                               if repair_ratio is not None else None),
                    "up_volume_share": share, "up_volume": up_volume,
                    "down_volume": down_volume,
                    "failed_reclaim_count": failed_reclaim,
                    "new_low_after_confirmation": new_low_after,
                    "repair_score": score,
                    "feature_status": "valid" if score is not None else "invalid",
                    "forward_close_return_30m": future_close / close - 1.0,
                    "forward_high_return_30m": future_high / close - 1.0,
                    "forward_adverse_from_anchor_30m": 1.0 - future_low / anchor,
                    "forward_full_repair_30m": future_high >= anchor,
                })
        previous_close = close

    if not started:
        episode = {
            "episode_started": False, "repair_confirmed": False,
            "valid_episode": False, "episode_end_reason": "no_episode_started",
            "new_low_after_confirmation": False, "repair_events_n": 0,
        }
    else:
        if end_reason is None:
            end_reason = "path_end_censored"
            end_index = len(flat) - 1
            end_time = str(flat[-1][2]["time"])
        episode = {
            "episode_started": True, "anchor_high": anchor,
            "episode_start_index": start_index, "episode_start_time": start_time,
            "provisional_low": provisional_low, "low_age_final": low_age,
            "repair_confirmed": confirmed, "repair_low": repair_low,
            "mid_level": mid, "repair_confirm_index": confirm_index,
            "repair_confirm_time": confirm_time, "episode_end_index": end_index,
            "episode_end_time": end_time, "episode_end_reason": end_reason,
            "valid_episode": confirmed, "new_low_after_confirmation": new_low_after,
            "failed_reclaim_count_final": failed_reclaim if confirmed else None,
            "up_volume_share_final": (up_volume / (up_volume + down_volume)
                                        if confirmed and up_volume + down_volume > 0 else None),
            "repair_events_n": len(events),
        }
    return episode, events


def compare_values(actual, expected, field, key, mismatches, tolerance=3e-11):
    if actual in (None, "NA", "") and expected in (None, "NA", ""):
        return
    if isinstance(expected, bool) or str(expected).lower() in ("true", "false"):
        if boolean(actual) != boolean(expected):
            mismatches.append({"key": key, "field": field, "expected": expected, "actual": actual})
        return
    expected_num = num(expected)
    actual_num = num(actual)
    if expected_num is not None and actual_num is not None:
        scale = max(1.0, abs(expected_num), abs(actual_num))
        if abs(expected_num - actual_num) > tolerance * scale:
            mismatches.append({"key": key, "field": field, "expected": expected, "actual": actual})
        return
    if str(actual) != str(expected):
        mismatches.append({"key": key, "field": field, "expected": expected, "actual": actual})


def evaluate(events, confirmed_episode_n):
    summaries = {}
    daily_rows = []
    for factor in FACTORS:
        field = RAW[factor]
        expected_sign = EXPECTED[factor]
        valid = [e for e in events if num(e.get(field)) is not None
                 and num(e.get("forward_close_return_30m")) is not None]
        pooled, pooled_n = spearman(valid, field)
        daily = []
        for entry_date in sorted({e["entry_date"] for e in valid}):
            subset = [e for e in valid if e["entry_date"] == entry_date]
            ic, event_n = spearman(subset, field)
            daily_rows.append({
                "factor": factor, "entry_date": entry_date, "event_n": event_n,
                "candidate_path_n": len({e["candidate_code"] for e in subset}),
                "state_dates_n": len({e["event_date"] for e in subset}),
                "spearman_ic": ic, "expected_sign": expected_sign,
                "direction_match": ic is not None and ic * expected_sign > 0,
            })
            if ic is not None:
                daily.append((entry_date, ic))
        ics = [x[1] for x in daily]
        mean_ic = float(np.mean(ics)) if ics else None
        median_ic = float(np.median(ics)) if ics else None
        std_ic = float(np.std(ics, ddof=1)) if len(ics) >= 2 else 0.0
        cluster_t = (mean_ic / (std_ic / math.sqrt(len(ics)))
                     if mean_ic is not None and std_ic > 0 else None)
        cluster_p = (float(ttest_1samp(ics, 0.0).pvalue)
                     if len(ics) >= 2 and std_ic > 0 else None)
        if daily:
            excluded = max(daily, key=lambda item: (expected_sign * item[1], item[0]))
            remaining = [ic for date, ic in daily if date != excluded[0]]
            excluded_mean = float(np.mean(remaining)) if remaining else None
        else:
            excluded, excluded_mean = (None, None), None
        pop = [e for e in valid if e["pop_proxy"]]
        nonpop = [e for e in valid if not e["pop_proxy"]]
        consumer = [e for e in valid if e["board"] == "大消费"]
        nonconsumer = [e for e in valid if e["board"] != "大消费"]

        max_old = max_attack = 0.0
        attack_incremental_n = 0
        for control in CONTROLS:
            corr, _ = spearman(valid, field, control)
            values = sorted(num(e[control]) for e in valid if num(e.get(control)) is not None)
            if not values:
                continue
            median = float(np.median(values))
            high = [e for e in valid if num(e.get(control)) is not None and num(e[control]) > median]
            low = [e for e in valid if num(e.get(control)) is not None and num(e[control]) <= median]
            high_ic, _ = spearman(high, field)
            low_ic, _ = spearman(low, field)
            incremental = (high_ic is not None and low_ic is not None
                           and high_ic * expected_sign > 0 and low_ic * expected_sign > 0)
            if control.startswith("attack_") and incremental:
                attack_incremental_n += 1
            if corr is not None:
                if control.startswith("old_"):
                    max_old = max(max_old, abs(corr))
                else:
                    max_attack = max(max_attack, abs(corr))
        bull = [e for e in valid if e.get("old_bull") is True]
        bear = [e for e in valid if e.get("old_bull") is False]
        bull_ic, _ = spearman(bull, field)
        bear_ic, _ = spearman(bear, field)
        old_bull_incremental = (bull_ic is not None and bear_ic is not None
                                and bull_ic * expected_sign > 0 and bear_ic * expected_sign > 0)
        highly_synonymous = max(max_old, max_attack) >= 0.85
        overlap_pass = (not highly_synonymous and old_bull_incremental
                        and attack_incremental_n >= 4)
        summaries[factor] = {
            "event_n": len(valid),
            "independent_path_n": len({(e["candidate_code"], e["entry_date"]) for e in valid}),
            "confirmed_episode_n": confirmed_episode_n,
            "state_dates_n": len({e["event_date"] for e in valid}),
            "entry_dates_n": len({e["entry_date"] for e in valid}),
            "event_clusters_n": len({(e["candidate_code"], e["entry_date"], e["event_date"])
                                      for e in valid}),
            "effective_entry_dates_n": len(ics),
            "pooled_spearman_ic": pooled, "pooled_event_n": pooled_n,
            "entry_date_mean_ic": mean_ic, "entry_date_median_ic": median_ic,
            "direction_win_rate": (sum(ic * expected_sign > 0 for ic in ics) / len(ics)
                                    if ics else None),
            "cluster_t": cluster_t, "cluster_p_two_sided": cluster_p,
            "excl_max_entry_date": excluded[0],
            "excl_max_entry_date_mean_ic": excluded_mean,
            "excl_max_not_reversed": (excluded_mean is not None
                                       and excluded_mean * expected_sign >= 0),
            "pop_pooled_ic": spearman(pop, field)[0],
            "nonpop_pooled_ic": spearman(nonpop, field)[0],
            "consumer_pooled_ic": spearman(consumer, field)[0],
            "nonconsumer_pooled_ic": spearman(nonconsumer, field)[0],
            "max_abs_old_corr": max_old, "max_abs_attack_corr": max_attack,
            "old_bull_incremental": old_bull_incremental,
            "attack_controls_incremental_n": attack_incremental_n,
            "old_signal_overlap_pass": overlap_pass,
            "highly_synonymous": highly_synonymous,
        }
    qvalues = bh_qvalues([summaries[f]["cluster_p_two_sided"] for f in FACTORS])
    nominations = []
    for factor, qvalue in zip(FACTORS, qvalues):
        summary = summaries[factor]
        sign = EXPECTED[factor]
        summary["fdr_q_bh"] = qvalue
        summary["fdr_pass_q_0_10"] = qvalue is not None and qvalue <= 0.10
        mean_ic = summary["entry_date_mean_ic"]
        pooled = summary["pooled_spearman_ic"]
        conditions = {
            "effective_entry_dates_ge_6_and_confirmed_episodes_ge_20": (
                summary["effective_entry_dates_n"] >= 6 and confirmed_episode_n >= 20),
            "primary_direction_entry_date_mean_matches_expected": (
                mean_ic is not None and mean_ic * sign > 0),
            "pooled_and_cluster_not_opposite": not (
                pooled is not None and mean_ic is not None and pooled * mean_ic < 0),
            "fdr_q_le_0_10": summary["fdr_pass_q_0_10"],
            "excl_max_not_reversed": summary["excl_max_not_reversed"],
            "old_signal_and_attack_overlap_new_info": summary["old_signal_overlap_pass"],
        }
        summary["conditions"] = conditions
        summary["factor_status"] = "NOMINATED" if all(conditions.values()) else "DISCOVERY_NEGATIVE"
        if all(conditions.values()):
            nominations.append(factor)
    return summaries, daily_rows, nominations


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--original", type=Path,
                        default=Path("t_io/validation/osc_repair_auction_1_20261218"))
    parser.add_argument("--out", type=Path,
                        default=Path("t_io/validation/osc_repair_auction_1_acceptance_kimi"))
    args = parser.parse_args()
    root = args.root.resolve()
    original = (root / args.original).resolve() if not args.original.is_absolute() else args.original
    out = (root / args.out).resolve() if not args.out.is_absolute() else args.out
    out.mkdir(parents=True, exist_ok=True)

    repaired = root / "t_io/validation/osc_entry_quality_discovery_20261218_repaired"
    overlay = root / "t_io/validation/osc_entry_quality_repair_20261218/minutes"
    coverage_summary = read_json(repaired / "coverage_summary.json")
    train_dates = sorted(d for d in coverage_summary["strict_pit_complete_day_dates"] if d <= TRAIN_END)
    candidates = []
    for row in read_csv(repaired / "candidate_panel.csv"):
        if row["date"] in set(train_dates):
            item = dict(row)
            item["code"] = item["code"].zfill(6)
            candidates.append(item)
    calendar_rows = read_json(root / "t_io/cache/daily_kline/index_sh000001.json")["rows"]
    calendar = sorted({str(r["date"])[:10] for r in calendar_rows
                       if str(r["date"])[:10] <= "2026-12-17"})
    calendar_index = {d: i for i, d in enumerate(calendar)}

    original_episodes = {(r["candidate_code"], r["entry_date"]): r
                         for r in read_csv(original / "repair_episodes.csv")}
    original_events = {(r["candidate_code"], r["entry_date"], r["event_time"]): r
                       for r in read_csv(original / "repair_state_events.csv")}
    rebuilt_episodes = {}
    rebuilt_events = {}
    path_counts = {"valid": 0, "invalid": 0}
    invalid_paths = []
    mismatches = []

    by_code = defaultdict(list)
    for candidate in candidates:
        by_code[candidate["code"]].append(candidate)
    for code in sorted(by_code):
        suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
        payload = read_json(overlay / f"{code}.{suffix}_5min.json")
        bars_by_day_all = defaultdict(list)
        for bar in payload.get("rows", []):
            bars_by_day_all[str(bar["time"])[:10]].append(bar)
        for candidate in by_code[code]:
            entry_date = candidate["date"]
            start = calendar_index[entry_date]
            days = calendar[start + 1:start + 6]
            bars_by_day = {day: bars_by_day_all.get(day, []) for day in days}
            reference = num(candidate["entry_price"])
            reasons = []
            if len(days) != 5:
                reasons.append("insufficient_future_calendar_days_for_D1_D5")
            for day in days:
                rows = bars_by_day[day]
                stamps = [str(r.get("time")) for r in rows]
                by_clock = {stamp[11:16]: r for stamp, r in zip(stamps, rows)
                            if stamp.startswith(day)}
                missing = [clock for clock in CLOCKS if clock not in by_clock]
                if missing:
                    reasons.append(f"missing_bars:{day}:{missing[0]}")
                if len(stamps) != len(set(stamps)):
                    reasons.append(f"duplicate_bars:{day}")
                if any(not finite_bar(r) for r in rows):
                    reasons.append(f"invalid_bars:{day}")
            if reference is None or reference <= 0:
                reasons.append("missing_or_invalid_reference_price")
            key = (code, entry_date)
            original_episode = original_episodes[key]
            if reasons or len(days) != 5:
                path_counts["invalid"] += 1
                invalid_paths.append({"code": code, "entry_date": entry_date,
                                      "reasons": list(dict.fromkeys(reasons))})
                compare_values(original_episode["path_status"], "invalid", "path_status", key, mismatches)
                continue
            path_counts["valid"] += 1
            episode, events = independent_path(reference, days, bars_by_day)
            episode = {**episode, "path_status": "valid"}
            rebuilt_episodes[key] = episode
            compare_fields = (
                "path_status", "episode_started", "anchor_high", "episode_start_index",
                "episode_start_time", "provisional_low", "low_age_final", "repair_confirmed",
                "repair_low", "mid_level", "repair_confirm_index", "repair_confirm_time",
                "episode_end_index", "episode_end_time", "episode_end_reason", "valid_episode",
                "new_low_after_confirmation", "failed_reclaim_count_final",
                "up_volume_share_final", "repair_events_n",
            )
            for field in compare_fields:
                compare_values(original_episode.get(field), episode.get(field), field, key, mismatches)

            first_day_early_high = max(
                (float(r["high"]) for r in bars_by_day[days[0]]
                 if str(r["time"])[11:16] in POP_CLOCKS), default=None)
            pop_proxy = first_day_early_high is not None and first_day_early_high >= reference * 1.02
            for event in events:
                event.update({"candidate_code": code, "entry_date": entry_date,
                              "board": candidate["board"], "pop_proxy": pop_proxy})
                event_key = (code, entry_date, event["event_time"])
                rebuilt_events[event_key] = event
                original_event = original_events.get(event_key)
                if original_event is None:
                    mismatches.append({"key": event_key, "field": "event_existence",
                                       "expected": "present", "actual": "missing"})
                    continue
                event_fields = (
                    "event_date", "day_bar_idx", "global_bar_idx", "H_t", "close",
                    "anchor_high", "repair_low", "mid_level", "repair_confirm_index",
                    "repair_confirm_time", "bars_since_confirm", "repair_ratio",
                    "repair_ratio_clipped", "up_volume_share", "up_volume", "down_volume",
                    "failed_reclaim_count", "new_low_after_confirmation", "repair_score",
                    "feature_status", "forward_close_return_30m", "forward_high_return_30m",
                    "forward_adverse_from_anchor_30m", "forward_full_repair_30m",
                )
                for field in event_fields:
                    compare_values(original_event.get(field), event.get(field),
                                   field, event_key, mismatches)

    for event_key in sorted(set(original_events) - set(rebuilt_events)):
        mismatches.append({"key": event_key, "field": "event_existence",
                           "expected": "missing", "actual": "present"})

    # 控制变量仅用于重叠审计；主因子、标签和 IC 已全部从原始行情独立重建。
    for key, event in rebuilt_events.items():
        original_event = original_events.get(key, {})
        for control in CONTROLS:
            event[control] = num(original_event.get(control))
        event["old_bull"] = boolean(original_event.get("old_bull"))
    confirmed_episode_n = sum(bool(e["valid_episode"]) for e in rebuilt_episodes.values())
    summaries, daily_rows, nominations = evaluate(list(rebuilt_events.values()), confirmed_episode_n)

    original_summaries = {r["factor"]: r for r in read_csv(original / "factor_summary.csv")}
    statistic_mismatches = []
    statistic_fields = (
        "event_n", "independent_path_n", "confirmed_episode_n", "state_dates_n",
        "entry_dates_n", "event_clusters_n", "effective_entry_dates_n",
        "pooled_spearman_ic", "entry_date_mean_ic", "entry_date_median_ic",
        "direction_win_rate", "cluster_t", "cluster_p_two_sided", "fdr_q_bh",
        "fdr_pass_q_0_10", "excl_max_entry_date", "excl_max_entry_date_mean_ic",
        "excl_max_not_reversed", "pop_pooled_ic", "nonpop_pooled_ic",
        "consumer_pooled_ic", "nonconsumer_pooled_ic", "max_abs_old_corr",
        "max_abs_attack_corr", "old_bull_incremental", "attack_controls_incremental_n",
        "old_signal_overlap_pass", "highly_synonymous", "factor_status",
    )
    for factor in FACTORS:
        for field in statistic_fields:
            # old/ATTACK 控制列在原 CSV 中已截断至 12 位；由这些列重算的相关
            # 系数只允许存在相应的输入舍入误差，主因子与 IC 仍按严容差核对。
            tolerance = 5e-5 if field in ("max_abs_old_corr", "max_abs_attack_corr") else 2e-10
            compare_values(original_summaries[factor].get(field), summaries[factor].get(field),
                           field, factor, statistic_mismatches, tolerance=tolerance)

    original_daily = {(r["factor"], r["entry_date"]): r
                      for r in read_csv(original / "factor_daily_ic.csv")}
    daily_mismatches = []
    for row in daily_rows:
        key = (row["factor"], row["entry_date"])
        for field in ("event_n", "candidate_path_n", "state_dates_n", "spearman_ic",
                      "expected_sign", "direction_match"):
            compare_values(original_daily.get(key, {}).get(field), row.get(field),
                           field, key, daily_mismatches, tolerance=2e-10)

    input_manifest = read_json(original / "input_manifest.json")
    hash_checks = {}
    for relative, expected_hash in input_manifest["files"].items():
        if not isinstance(expected_hash, str) or len(expected_hash) != 64:
            continue
        if relative == "overlay_manifest_sha256":
            path = root / "t_io/validation/osc_entry_quality_repair_20261218/repair_manifest.json"
        elif relative == "config_sha256":
            continue
        else:
            path = root / relative
        actual_hash = sha256(path) if path.exists() else None
        hash_checks[relative] = {"expected": expected_hash, "actual": actual_hash,
                                 "pass": actual_hash == expected_hash}
    config_doc = read_json(original / "config.json")
    expected_config_hash = config_doc.pop("config_sha256")
    config_hash_actual = compact_hash(config_doc)
    hash_checks["config_sha256"] = {"expected": expected_config_hash,
                                     "actual": config_hash_actual,
                                     "pass": expected_config_hash == config_hash_actual}
    freeze = read_json(original / "train_freeze.json")
    freeze_payload = {k: v for k, v in freeze.items()
                      if k not in ("train_freeze_hash", "created_at")}
    freeze_hash_actual = compact_hash(freeze_payload)
    hash_checks["train_freeze_hash"] = {"expected": freeze["train_freeze_hash"],
                                         "actual": freeze_hash_actual,
                                         "pass": freeze_hash_actual == freeze["train_freeze_hash"]}

    original_summary = read_json(original / "summary.json")
    validation_confirmation = read_json(original / "validation_confirmation.json")
    performance_files = {}
    for name in ("signals.csv", "pairs.csv", "exit_audit.csv"):
        performance_files[name] = {"data_rows": len(read_csv(original / name))}
    stage_gates = {
        "train_dates_only_through_2026_11_13": all(d <= TRAIN_END for d in train_dates),
        "train_date_count_13": len(train_dates) == 13,
        "train_candidate_count_183": len(candidates) == 183,
        "original_status_discovery_negative": original_summary["status"] == "DISCOVERY_NEGATIVE",
        "no_nomination": original_summary["factor_nominations"] == [],
        "validation_not_run": validation_confirmation["status"] == "NOT_RUN_A_STAGE_NO_NOMINATION",
        "validation_labels_not_read_flag": not validation_confirmation["validation_labels_read"],
        "validation_directory_absent": not (original / "validation").exists(),
        "performance_not_executed": not original_summary["performance_executed"],
        "performance_null": original_summary["performance"] is None,
        "performance_csv_empty": all(x["data_rows"] == 0 for x in performance_files.values()),
        "formal_challenger_not_authorized": not original_summary["formal_challenger_authorized"],
        "production_not_authorized": not original_summary["production_change_authorized"],
        "candidate_panel_has_no_outcome_columns": not any(
            token in read_csv(repaired / "candidate_panel.csv")[0]
            for token in ("forward_close_return_30m", "outcome", "mfe", "mae", "exit_price")),
    }

    replay1 = root / "t_io/validation/osc_repair_auction_1_20261218_kimi_replay/train"
    replay2 = root / "t_io/validation/osc_repair_auction_1_20261218_kimi_replay_2/train"
    replay_checks = {"original_digest": (original / "deterministic_digest.txt").read_text().strip()}
    for name, path in (("replay1", replay1), ("replay2", replay2)):
        if not (path / "deterministic_digest.txt").exists():
            continue
        replay_checks[f"{name}_digest"] = (path / "deterministic_digest.txt").read_text().strip()
        replay_checks[f"{name}_matches_original_digest"] = (
            replay_checks[f"{name}_digest"] == replay_checks["original_digest"])
        replay_checks[f"{name}_core_files"] = {}
        for filename in ("repair_state_events.csv", "repair_episodes.csv", "factor_summary.csv",
                         "factor_daily_ic.csv", "old_signal_overlap.csv", "factor_nominations.json"):
            same = (path / filename).read_bytes() == (original / filename).read_bytes()
            replay_checks[f"{name}_core_files"][filename] = same
    if "replay2_digest" in replay_checks and "replay1_digest" in replay_checks:
        replay_checks["fresh_replays_digest_match"] = (
            replay_checks["replay1_digest"] == replay_checks["replay2_digest"])

    state_machine_pass = not mismatches
    statistics_pass = not statistic_mismatches and not daily_mismatches
    hashes_pass = all(x["pass"] for x in hash_checks.values())
    nominations_match = nominations == original_summary["factor_nominations"]
    research_reproduced = (state_machine_pass and statistics_pass and hashes_pass
                           and nominations_match and all(stage_gates.values())
                           and path_counts == {"valid": 182, "invalid": 1}
                           and len(rebuilt_events) == 4499 and confirmed_episode_n == 74)
    original_digest_reproduced = replay_checks.get("replay1_matches_original_digest") is True
    verdict = ("ACCEPT_DISCOVERY_NEGATIVE" if research_reproduced and original_digest_reproduced
               else "RESEARCH_NEGATIVE_REPRODUCED_ARTIFACT_DIGEST_STALE"
               if research_reproduced else "RETURN_FOR_FIX")

    result = {
        "schema": "osc-repair-auction-1.kimi-independent-acceptance.v1",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "verdict": verdict,
        "research_reproduced": research_reproduced,
        "state_machine_pass": state_machine_pass,
        "statistics_pass": statistics_pass,
        "hashes_pass": hashes_pass,
        "nominations_match": nominations_match,
        "independent_nominations": nominations,
        "train_candidates": len(candidates), "path_counts": path_counts,
        "invalid_paths": invalid_paths, "confirmed_episodes": confirmed_episode_n,
        "events": len(rebuilt_events),
        "event_paths": len({(e["candidate_code"], e["entry_date"])
                             for e in rebuilt_events.values()}),
        "state_dates": len({e["event_date"] for e in rebuilt_events.values()}),
        "entry_dates": len({e["entry_date"] for e in rebuilt_events.values()}),
        "event_clusters": len({(e["candidate_code"], e["entry_date"], e["event_date"])
                                for e in rebuilt_events.values()}),
        "episode_or_event_mismatch_n": len(mismatches),
        "statistic_mismatch_n": len(statistic_mismatches),
        "daily_ic_mismatch_n": len(daily_mismatches),
        "episode_or_event_mismatch_examples": mismatches[:30],
        "statistic_mismatch_examples": statistic_mismatches[:30],
        "daily_ic_mismatch_examples": daily_mismatches[:30],
        "independent_factor_summary": summaries,
        "stage_gates": stage_gates, "performance_files": performance_files,
        "hash_checks": hash_checks, "replay_checks": replay_checks,
        "scope_note": "主因子、episode、标签与统计不导入被验 core/replay；old/ATTACK 控制列仅用于重叠审计复核。",
        "production_change_authorized": False,
        "validation_or_ra1_run_by_acceptance": False,
    }
    (out / "acceptance_summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8")
    (out / "independent_factor_summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8")
    print(json.dumps({k: result[k] for k in (
        "verdict", "research_reproduced", "state_machine_pass", "statistics_pass",
        "hashes_pass", "nominations_match", "train_candidates", "path_counts",
        "confirmed_episodes", "events", "episode_or_event_mismatch_n",
        "statistic_mismatch_n", "daily_ic_mismatch_n", "replay_checks")},
        ensure_ascii=False, indent=2))
    return 0 if research_reproduced else 2


if __name__ == "__main__":
    raise SystemExit(main())
