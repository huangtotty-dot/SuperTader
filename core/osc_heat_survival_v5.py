# -*- coding: utf-8 -*-
"""OSC 板块热度生存期 V5：EOD 面板、删失、时间外低容量留存模型。

纯离线研究：不读取交易网关、不产生订单、不修改真实持仓或生产参数。
板块连续留存不是个股收益，也不是 OSC 可成交结果。
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np

VERSION = "osc-heat-survival-v5.1"
AS_OF = "2026-12-15"
MIN_BOARDS = 16
HORIZONS = (1, 2, 3)
CORE_FEATURES = ("age_cap3", "rank_delta", "heat_delta", "limit_up_delta")
EXTENDED_FEATURES = CORE_FEATURES + ("breadth_delta", "turnover_log")


def config():
    return {
        "version": VERSION,
        "as_of_complete_day": AS_OF,
        "min_boards": MIN_BOARDS,
        "primary_k": 5,
        "robustness_k": 10,
        "horizons": list(HORIZONS),
        "train_fraction": 0.70,
        "l2": 2.0,
        "intercept_penalized": False,
        "max_iter": 100,
        "tolerance": 1e-9,
        "bootstrap_n": 1000,
        "bootstrap_seed": 20261216,
        "calibration_bins": [0.0, 0.25, 0.50, 0.75, 1.0],
        "extended_min_coverage": 0.70,
        "core_features": list(CORE_FEATURES),
        "extended_features": list(EXTENDED_FEATURES),
        "heat_field_priority": ["热度", "热度分", "平均分"],
        "left_censored_episodes_in_model": False,
        "future_labels_used_as_features": False,
        "production_change_authorized": False,
    }


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def config_hash(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def finite(value):
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _heat(item):
    for field in ("热度", "热度分", "平均分"):
        value = finite(item.get(field))
        if value is not None:
            return value, field
    return None, None


def load_panel(summary_path, calendar_path, as_of=AS_OF, min_boards=MIN_BOARDS):
    """读取完整 EOD 快照；非交易日、forming 与少于 min_boards 的快照排除。"""
    summary = json.loads(Path(summary_path).read_text(encoding="utf-8"))
    cal_rows = json.loads(Path(calendar_path).read_text(encoding="utf-8"))["rows"]
    cal = [str(r["date"])[:10] for r in cal_rows if str(r["date"])[:10] <= as_of]
    cal_set = set(cal)
    panel, days = {}, []
    audit = defaultdict(int)
    for compact, items in summary.items():
        text = str(compact)
        day = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
        if day > as_of:
            audit["excluded_after_as_of_or_forming"] += 1
            continue
        if day not in cal_set:
            audit["excluded_non_trading_day"] += 1
            continue
        if len(items) < min_boards:
            audit["excluded_insufficient_boards"] += 1
            continue
        records = {}
        for item in items:
            board = str(item.get("板块") or "").strip()
            rank = finite(item.get("排名"))
            if not board:
                audit["excluded_missing_board"] += 1
                continue
            if rank is None:
                # 原始快照已有该板块但附项无排名：它不可能进入前K，不能因此整天制造缺口。
                audit["missing_rank_set_outside_head"] += 1
                rank = 9999
            heat, heat_source = _heat(item)
            records[board] = {
                "rank": int(rank),
                "heat": heat,
                "heat_source": heat_source,
                "limit_up": finite(item.get("涨停数")),
                "breadth": finite(item.get("上涨家数占比%")),
                "turnover_multiple": finite(item.get("成交额放大倍数")),
            }
        panel[day] = records
        days.append(day)
    days.sort()
    if len(days) < 20:
        raise ValueError("有效板块面板不足20个交易日，拒绝建模")
    audit["valid_days"] = len(days)
    audit["first_day"] = days[0]
    audit["last_day"] = days[-1]
    return cal, days, panel, dict(audit)


def build_episodes(cal, days, panel, k):
    """连续前 K 高热段；样本首段和缺口后首段左删失，缺口绝不记退潮。"""
    day_set = set(days)
    first, last = days[0], days[-1]
    active, finished = {}, []
    previous_observed = None
    for day in [d for d in cal if first <= d <= last]:
        if day not in day_set:
            for board, ep in active.items():
                finished.append({**ep, "end": previous_observed, "right_censored": True,
                                 "gap_censored": True, "end_reason": "summary_gap"})
            active, previous_observed = {}, None
            continue
        current = {b for b, rec in panel[day].items() if rec["rank"] <= k}
        for board in list(active):
            if board not in current:
                ep = active.pop(board)
                finished.append({**ep, "end": previous_observed, "right_censored": False,
                                 "gap_censored": False, "end_reason": "dropped_out"})
        for board in current:
            if board in active:
                active[board]["duration"] += 1
            else:
                active[board] = {
                    "board": board, "k": k, "start": day, "duration": 1,
                    "left_censored": previous_observed is None,
                }
        previous_observed = day
    for board, ep in active.items():
        finished.append({**ep, "end": last, "right_censored": True,
                         "gap_censored": False, "end_reason": "sample_end"})
    finished.sort(key=lambda e: (e["start"], e["board"], e["end"]))
    for i, ep in enumerate(finished, 1):
        ep["episode_id"] = f"top{k}_{i:04d}"
    return finished


def _label(cal, day_set, panel, day, board, k, horizon):
    if day not in cal:
        return None, None
    start = cal.index(day)
    for step in range(1, horizon + 1):
        idx = start + step
        if idx >= len(cal):
            return None, None
        future = cal[idx]
        if future not in day_set:
            return None, None
        rec = panel[future].get(board)
        if rec is None or rec["rank"] > k:
            return 0, future
    return 1, cal[start + horizon]


def build_board_day_rows(cal, days, panel, episodes, k):
    """只用当前及上一有效 EOD 构造输入，未来数据只进入标签列。"""
    day_set = set(days)
    cal_idx = {d: i for i, d in enumerate(cal)}
    rows = []
    for ep in episodes:
        for age, day in enumerate(cal[cal_idx[ep["start"]]:cal_idx[ep["end"]] + 1], 1):
            rec = panel[day][ep["board"]]
            prev_day = cal[cal_idx[day] - 1] if cal_idx[day] > 0 else None
            prev = panel.get(prev_day, {}).get(ep["board"]) if prev_day in day_set else None
            rank_delta = float(prev["rank"] - rec["rank"]) if prev else None
            heat_delta = (rec["heat"] - prev["heat"]
                          if prev and rec["heat"] is not None and prev["heat"] is not None
                          and rec["heat_source"] == prev["heat_source"] else None)
            limit_delta = (rec["limit_up"] - prev["limit_up"]
                           if prev and rec["limit_up"] is not None and prev["limit_up"] is not None
                           else None)
            breadth_delta = (rec["breadth"] - prev["breadth"]
                             if prev and rec["breadth"] is not None and prev["breadth"] is not None
                             else None)
            turnover = rec["turnover_multiple"]
            turnover_log = math.log(turnover) if turnover is not None and turnover > 0 else None
            row = {
                "episode_id": ep["episode_id"], "board": ep["board"], "k": k, "day": day,
                "episode_start": ep["start"], "episode_end": ep["end"],
                "left_censored": ep["left_censored"], "end_reason": ep["end_reason"],
                "age": age, "age_cap3": float(min(age, 3)), "rank": rec["rank"],
                "rank_prev": prev["rank"] if prev else None, "rank_delta": rank_delta,
                "heat": rec["heat"], "heat_source": rec["heat_source"], "heat_delta": heat_delta,
                "limit_up": rec["limit_up"], "limit_up_delta": limit_delta,
                "breadth": rec["breadth"], "breadth_delta": breadth_delta,
                "turnover_multiple": turnover, "turnover_log": turnover_log,
            }
            for horizon in HORIZONS:
                label, label_end = _label(cal, day_set, panel, day, ep["board"], k, horizon)
                row[f"h{horizon}_retained"] = label
                row[f"h{horizon}_label_end"] = label_end
            rows.append(row)
    return rows


def kaplan_meier(episodes):
    """主 KM 排除左删失；P(T>=t) 取 t 时点事件前的生存率。"""
    usable = [e for e in episodes if not e["left_censored"]]
    durations = [int(e["duration"]) for e in usable]
    survival = 1.0
    curve, survival_ge = [], {}
    for t in sorted(set(durations)):
        at_risk = sum(d >= t for d in durations)
        events = sum(int(e["duration"]) == t and e["end_reason"] == "dropped_out" for e in usable)
        censored = sum(int(e["duration"]) == t and e["end_reason"] != "dropped_out" for e in usable)
        survival_ge[str(t)] = survival
        curve.append({"t": t, "at_risk": at_risk, "events": events,
                      "censored": censored, "survival_after_t": survival * (1 - events / at_risk)})
        survival *= 1 - events / at_risk
    complete = [int(e["duration"]) for e in usable if e["end_reason"] == "dropped_out"]
    a = np.asarray(complete, dtype=float)
    def probability_ge(t):
        value = 1.0
        for point in curve:
            if point["t"] < t:
                value = point["survival_after_t"]
        return value if durations else None

    return {
        "episodes_total": len(episodes),
        "left_censored_excluded": sum(bool(e["left_censored"]) for e in episodes),
        "km_episodes": len(usable),
        "event_episodes": sum(e["end_reason"] == "dropped_out" for e in usable),
        "right_or_gap_censored": sum(e["end_reason"] != "dropped_out" for e in usable),
        "summary_gap_censored": sum(e["end_reason"] == "summary_gap" for e in episodes),
        "complete_uncensored_episodes": len(complete),
        "complete_duration_days": {
            "mean": float(a.mean()) if len(a) else None,
            "median": float(np.median(a)) if len(a) else None,
            "p75": float(np.percentile(a, 75)) if len(a) else None,
            "max": int(a.max()) if len(a) else None,
            "le2_days_pct": float(np.mean(a <= 2) * 100) if len(a) else None,
        },
        "km_curve": curve,
        "survival_probability": {f"P_T_ge_{t}": probability_ge(t) for t in (2, 3, 4)},
    }


def descriptive_retention(rows):
    """板块·日描述留存；重复出现，不解释为独立事件。"""
    rows = [r for r in rows if not r["left_censored"]]

    def sign_group(value):
        if value is None:
            return "unknown"
        return "up" if value > 0 else ("down" if value < 0 else "flat")

    specs = {
        "age": lambda r: str(r["age"]) if r["age"] <= 2 else "3+",
        "entry_state": lambda r: "new_entry" if r["age"] == 1 else "persistent",
        "rank_change": lambda r: sign_group(r["rank_delta"]),
        "heat_change": lambda r: sign_group(r["heat_delta"]),
        "limit_up_change": lambda r: sign_group(r["limit_up_delta"]),
    }
    output = []
    for name, getter in specs.items():
        for group in sorted({getter(r) for r in rows}):
            subset = [r for r in rows if getter(r) == group]
            for horizon in HORIZONS:
                known = [r for r in subset if r[f"h{horizon}_retained"] is not None]
                output.append({
                    "dimension": name, "group": group, "horizon": f"H{horizon}",
                    "known_board_days": len(known),
                    "eod_days": len({r["day"] for r in known}),
                    "retained": sum(r[f"h{horizon}_retained"] for r in known),
                    "retention_pct": (100 * np.mean([r[f"h{horizon}_retained"] for r in known])
                                      if known else None),
                    "independence_note": "板块·日重复出现，仅描述，不作独立样本显著性断言",
                })
    return output


def temporal_assignments(days, episodes, rows, train_fraction=0.70):
    """按完整高热段隔离时间；跨切点段两边同时剔除。"""
    split_idx = int(len(days) * train_fraction)
    if not 1 <= split_idx < len(days):
        raise ValueError("时间切分无有效训练或测试日期")
    train_end, test_start = days[split_idx - 1], days[split_idx]
    episode_map = {e["episode_id"]: e for e in episodes}
    crossing = {e["episode_id"] for e in episodes
                if e["start"] < test_start and e["end"] >= train_end}
    assignments = {}
    for row in rows:
        ep = episode_map[row["episode_id"]]
        if ep["left_censored"]:
            assignment = "excluded_left_censored"
        elif ep["episode_id"] in crossing:
            assignment = "excluded_crossing_split"
        elif ep["start"] >= test_start:
            assignment = "test"
        elif ep["end"] < train_end:
            assignment = "train"
        else:
            raise AssertionError(f"高热段时间归属异常: {ep['episode_id']}")
        assignments[row["episode_id"], row["board"], row["day"]] = assignment
    split = {
        "valid_days": len(days), "train_days": split_idx, "test_days": len(days) - split_idx,
        "train_start": days[0], "train_end": train_end,
        "test_start": test_start, "test_end": days[-1],
        "crossing_episodes_excluded": len(crossing),
        "crossing_episode_ids": sorted(crossing),
        "left_censored_episodes_excluded_from_model": sum(e["left_censored"] for e in episodes),
    }
    return split, assignments


def sample_for_horizon(rows, assignments, split, horizon, features=CORE_FEATURES):
    """Base/Age/Core 共用相同样本；训练标签严禁越过训练期末。"""
    result = {"train": [], "test": []}
    for row in rows:
        assignment = assignments[(row["episode_id"], row["board"], row["day"])]
        if assignment not in result:
            continue
        label = row[f"h{horizon}_retained"]
        label_end = row[f"h{horizon}_label_end"]
        if label is None or any(finite(row.get(f)) is None for f in features):
            continue
        if assignment == "train" and (label_end is None or label_end > split["train_end"]):
            continue
        result[assignment].append(row)
    return result


def fit_logistic(x, y, l2=2.0, max_iter=100, tolerance=1e-9):
    """固定 L2 的 Newton/IRLS；截距不惩罚，带确定性回溯线搜索。"""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    design = np.column_stack([np.ones(len(x)), x])
    beta = np.zeros(design.shape[1], dtype=float)
    penalty = np.r_[0.0, np.repeat(float(l2), x.shape[1])]

    def objective(b):
        z = np.clip(design @ b, -40, 40)
        return float(np.sum(np.logaddexp(0, z) - y * z) + 0.5 * np.sum(penalty * b * b))

    converged = False
    iterations = 0
    for iterations in range(1, max_iter + 1):
        z = np.clip(design @ beta, -40, 40)
        p = 1.0 / (1.0 + np.exp(-z))
        gradient = design.T @ (p - y) + penalty * beta
        weights = np.maximum(p * (1 - p), 1e-9)
        hessian = design.T @ (design * weights[:, None]) + np.diag(penalty)
        step = np.linalg.solve(hessian, gradient)
        old_obj = objective(beta)
        scale = 1.0
        for _ in range(30):
            candidate = beta - scale * step
            if objective(candidate) <= old_obj + 1e-12:
                beta = candidate
                break
            scale *= 0.5
        else:
            raise RuntimeError("Logistic 线搜索未找到下降步")
        if np.max(np.abs(scale * step)) < tolerance:
            converged = True
            break
    return {"coefficients": beta, "converged": converged, "iterations": iterations,
            "objective": objective(beta)}


def fit_standardizer(x):
    x = np.asarray(x, dtype=float)
    mean = x.mean(axis=0)
    scale = x.std(axis=0, ddof=0)
    scale = np.where(scale > 1e-12, scale, 1.0)
    return mean, scale


def predict_logistic(model, x):
    x = np.asarray(x, dtype=float)
    mean, scale = model["mean"], model["scale"]
    z = np.clip(model["fit"]["coefficients"][0]
                + ((x - mean) / scale) @ model["fit"]["coefficients"][1:], -40, 40)
    return 1.0 / (1.0 + np.exp(-z))


def train_model(train_rows, test_rows, horizon, features):
    x_train = np.asarray([[float(r[f]) for f in features] for r in train_rows], dtype=float)
    y_train = np.asarray([r[f"h{horizon}_retained"] for r in train_rows], dtype=float)
    x_test = np.asarray([[float(r[f]) for f in features] for r in test_rows], dtype=float)
    mean, scale = fit_standardizer(x_train)
    fit = fit_logistic((x_train - mean) / scale, y_train)
    model = {"features": list(features), "mean": mean, "scale": scale, "fit": fit}
    return model, predict_logistic(model, x_test)


def binary_metrics(y, probability):
    y = np.asarray(y, dtype=float)
    p = np.asarray(probability, dtype=float)
    if not len(y):
        return {"n": 0, "brier": None, "log_loss": None, "auc": None}
    clipped = np.clip(p, 1e-12, 1 - 1e-12)
    return {
        "n": len(y),
        "retained": int(y.sum()), "dropout": int(len(y) - y.sum()),
        "retention_rate": float(y.mean()),
        "brier": float(np.mean((p - y) ** 2)),
        "log_loss": float(-np.mean(y * np.log(clipped) + (1 - y) * np.log(1 - clipped))),
        "auc": auc(y, p),
    }


def auc(y, probability):
    """Mann–Whitney AUC，并列预测值使用平均秩。"""
    y = np.asarray(y, dtype=int)
    p = np.asarray(probability, dtype=float)
    n_pos, n_neg = int(y.sum()), int(len(y) - y.sum())
    if not n_pos or not n_neg:
        return None
    order = np.argsort(p, kind="mergesort")
    sorted_p = p[order]
    ranks = np.empty(len(p), dtype=float)
    i = 0
    while i < len(p):
        j = i + 1
        while j < len(p) and sorted_p[j] == sorted_p[i]:
            j += 1
        ranks[order[i:j]] = (i + 1 + j) / 2.0
        i = j
    return float((ranks[y == 1].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def calibration_rows(y, probability, model, horizon):
    y = np.asarray(y, dtype=float)
    p = np.asarray(probability, dtype=float)
    rows = []
    for i, (low, high) in enumerate(zip((0.0, 0.25, 0.50, 0.75), (0.25, 0.50, 0.75, 1.0)), 1):
        mask = (p >= low) & (p < high) if high < 1 else (p >= low) & (p <= high)
        rows.append({"horizon": f"H{horizon}", "model": model, "bin": i,
                     "lower": low, "upper": high, "n": int(mask.sum()),
                     "mean_predicted": float(p[mask].mean()) if mask.any() else None,
                     "observed_retention": float(y[mask].mean()) if mask.any() else None})
    return rows


def clustered_bootstrap_difference(rows, probability_a, probability_b, horizon,
                                   n_boot=1000, seed=20261216):
    """按 EOD 日期整簇有放回抽样；返回 Brier(A)-Brier(B) 的95%区间。"""
    y = np.asarray([r[f"h{horizon}_retained"] for r in rows], dtype=float)
    a, b = np.asarray(probability_a), np.asarray(probability_b)
    losses = (a - y) ** 2 - (b - y) ** 2
    dates = sorted({r["day"] for r in rows})
    if not dates:
        return {"point": None, "ci95_low": None, "ci95_high": None,
                "clusters": 0, "bootstrap_n": n_boot, "seed": seed}
    sums = np.asarray([losses[[i for i, r in enumerate(rows) if r["day"] == day]].sum()
                       for day in dates])
    counts = np.asarray([sum(r["day"] == day for r in rows) for day in dates], dtype=float)
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(dates), size=(n_boot, len(dates)))
    estimates = sums[draws].sum(axis=1) / counts[draws].sum(axis=1)
    return {"point": float(losses.mean()), "ci95_low": float(np.percentile(estimates, 2.5)),
            "ci95_high": float(np.percentile(estimates, 97.5)),
            "clusters": len(dates), "bootstrap_n": n_boot, "seed": seed}


def sample_audit(train_rows, test_rows, horizon):
    result = {}
    for name, rows in (("train", train_rows), ("test", test_rows)):
        labels = [r[f"h{horizon}_retained"] for r in rows]
        result[name] = {
            "board_days": len(rows), "eod_days": len({r["day"] for r in rows}),
            "episodes": len({r["episode_id"] for r in rows}),
            "retained": int(sum(labels)), "dropout": int(len(labels) - sum(labels)),
            "both_classes": bool(labels and 0 < sum(labels) < len(labels)),
        }
    return result
