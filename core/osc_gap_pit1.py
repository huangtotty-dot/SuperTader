# -*- coding: utf-8 -*-
"""OSC GAP-PIT-1：PIT 全候选快照、完整性与决策重算闸门。

纯函数、零 IO、零网络、零订单。这里只证明入场研究输入可重算，不构造收益，
不选择 gap 方向，也不授权生产变更。schema 1 可读，但缺少当时决策参数时
必须保持 not_run/insufficient_data，不能用当前默认值回填历史。
"""
from __future__ import annotations

import math

SCHEMA = "osc-gap-pit1-readiness.v1"
INDEPENDENT_ENTRY_START = "2026-12-18"
BAR_FIELDS = ("open", "high", "low", "close", "volume", "amount")
EXPECTED_SOURCE = "gm_history_1800s_adjust_prev_eob_1000"
EXPECTED_FIELD_STR = "symbol,eob,open,high,low,close,volume,amount"


def _codes(values) -> set[str]:
    return {str(code) for code in (values or []) if str(code)}


def _positive(value) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(number) and number > 0


def bar_problem(bar) -> str | None:
    """与生产 10:00 严格解析器同口径；合法 OHLCV 不等于保证可成交。"""
    if not isinstance(bar, dict):
        return "missing_10am_bar"
    try:
        values = {field: float(bar[field]) for field in BAR_FIELDS}
    except (KeyError, TypeError, ValueError, OverflowError):
        return "invalid_10am_bar_schema"
    if not all(math.isfinite(value) for value in values.values()):
        return "non_finite_10am_bar"
    open_, high = values["open"], values["high"]
    low, close = values["low"], values["close"]
    volume, amount = values["volume"], values["amount"]
    if min(open_, high, low, close) <= 0:
        return "ohlc_not_positive"
    if volume <= 0:
        return "volume_not_positive"
    if amount <= 0:
        return "amount_not_positive"
    if high < low or not (low <= open_ <= high and low <= close <= high):
        return "high_low_invalid"
    vwap = amount / volume
    if not math.isfinite(vwap) or not (low <= vwap <= high):
        return "vwap_out_of_range"
    return None


def build_gate_coverage(candidates, bars, data_status) -> dict:
    """逐集合勾稽；任何一只缺失或非法都否定整日，不允许子集洗白。"""
    candidates = candidates if isinstance(candidates, dict) else {}
    bars = bars if isinstance(bars, dict) else {}
    status = data_status if isinstance(data_status, dict) else {}
    expected = _codes(candidates)
    bar_set = _codes(bars)
    requested_list = [str(code) for code in (status.get("requested") or [])]
    requested = _codes(requested_list)
    valid = _codes(status.get("valid"))
    incomplete = _codes(status.get("incomplete"))
    missing = _codes(status.get("missing"))
    duplicates = _codes(status.get("duplicates"))
    final_invalid = status.get("invalid") if isinstance(status.get("invalid"), dict) else {}

    invalid_bars = {code: problem for code in sorted(expected & bar_set)
                    if (problem := bar_problem(bars.get(code))) is not None}
    invalid_metadata = {}
    for code in sorted(expected):
        rec = candidates.get(code)
        problems = []
        if not isinstance(rec, dict):
            problems.append("candidate_metadata_missing")
        else:
            if not _positive(rec.get("prev_close")):
                problems.append("prev_close_missing_or_nonpositive")
            if not _positive(rec.get("ma20")):
                problems.append("ma20_missing_or_nonpositive")
        if problems:
            invalid_metadata[code] = problems

    problems = []
    if len(requested_list) != len(requested):
        problems.append("requested_contains_duplicates")
    if status.get("requested_count") != len(requested_list):
        problems.append("requested_count_mismatch")
    if status.get("valid_count") != len(valid):
        problems.append("valid_count_mismatch")
    if valid != bar_set:
        problems.append("valid_set_not_equal_bars")
    if incomplete:
        problems.append("final_incomplete_nonempty")
    if missing:
        problems.append("final_missing_nonempty")
    if final_invalid:
        problems.append("final_invalid_nonempty")
    if duplicates:
        problems.append("final_duplicates_nonempty")
    if status.get("source") != "gm.history":
        problems.append("data_source_not_gm_history")
    window = status.get("window") if isinstance(status.get("window"), dict) else {}
    if window.get("frequency") != "1800s":
        problems.append("window_frequency_mismatch")
    if window.get("fields") != EXPECTED_FIELD_STR:
        problems.append("window_fields_mismatch")
    if window.get("adjust") != "ADJUST_PREV":
        problems.append("window_adjust_mismatch")

    set_differences = {
        "missing_bars": sorted(expected - bar_set),
        "unexpected_bars": sorted(bar_set - expected),
        "requested_missing_candidates": sorted(expected - requested),
        "unexpected_requested": sorted(requested - expected),
    }
    if any(set_differences.values()):
        problems.append("candidate_bar_requested_set_mismatch")
    complete = bool(expected) and not invalid_bars and not invalid_metadata and not problems
    isolated = status.get("isolated") if isinstance(status.get("isolated"), dict) else {}
    return {
        "complete": complete,
        "expected_count": len(expected),
        "bar_count": len(bar_set),
        "requested_count": len(requested),
        "valid_count": len(valid & expected),
        "expected_codes": sorted(expected),
        **set_differences,
        "invalid_bars": invalid_bars,
        "invalid_metadata": invalid_metadata,
        "final_incomplete": sorted(incomplete),
        "final_missing": sorted(missing),
        "final_invalid": final_invalid,
        "final_duplicates": sorted(duplicates),
        # 原始覆盖完整性与风控隔离分开表达；隔离不把 complete 洗成 True。
        "isolated": {str(k): list(v or []) for k, v in isolated.items()},
        "isolated_count": len(isolated),
        "disposition": status.get("disposition"),
        "problems": problems,
        # 曾经重试/异常但最终齐全可恢复；历史错误单独保留，不误判为最终缺数。
        "had_failure_recovered": bool(status.get("had_failure")) and complete,
        "historical_error_count": len(status.get("errors") or []),
        "historical_row_error_count": len(status.get("row_errors") or []),
    }


def audit_snapshot_identity(snapshot, date: str) -> dict:
    problems = []
    if not isinstance(snapshot, dict):
        return {"ok": False, "problems": ["snapshot_not_mapping"]}
    if snapshot.get("schema") not in (1, 2):
        problems.append("unsupported_snapshot_schema")
    if str(snapshot.get("date") or "") != str(date):
        problems.append("snapshot_date_mismatch")
    if snapshot.get("source") != EXPECTED_SOURCE:
        problems.append("snapshot_source_mismatch")
    captured = str(snapshot.get("captured_at") or "")
    if not captured.startswith(str(date) + " 10:00:"):
        problems.append("snapshot_capture_not_1000")
    return {"ok": not problems, "problems": problems}


def audit_prescreen(snapshot, prescreen, date: str) -> dict:
    """预筛全集 = 允许池 + 分板排除；板块过滤前的票不得无声消失。"""
    problems = []
    pre_candidates = (prescreen or {}).get("candidates") or {}
    if not isinstance(pre_candidates, dict):
        pre_candidates = {}
    expected = _codes((snapshot or {}).get("candidates"))
    universe = _codes(pre_candidates)
    if str((prescreen or {}).get("date") or "") != str(date):
        problems.append("prescreen_date_mismatch")
    if (prescreen or {}).get("ok") is not True:
        problems.append("prescreen_not_ok")
    if (prescreen or {}).get("universe") != "full_market":
        problems.append("prescreen_not_full_market")
    if (prescreen or {}).get("candidates_n") != len(pre_candidates):
        problems.append("prescreen_count_mismatch")

    gate = (snapshot or {}).get("board_gate")
    mode = "schema2_allowed_blocked_unavailable"
    if gate is None:
        mode = "legacy_equal_sets_only"
        allowed, excluded = expected, set()
        if expected != universe:
            problems.append("legacy_prescreen_candidate_set_mismatch")
    else:
        allowed = _codes(gate.get("allowed"))
        blocked_rows = gate.get("blocked") or []
        unavailable_rows = gate.get("unavailable") or []
        blocked = _codes(row.get("code") for row in blocked_rows if isinstance(row, dict))
        unavailable = _codes(row.get("code") for row in unavailable_rows if isinstance(row, dict))
        excluded = blocked | unavailable
        if allowed != expected:
            problems.append("board_allowed_not_equal_snapshot_candidates")
        if allowed & excluded or blocked & unavailable:
            problems.append("board_gate_sets_overlap")
        if allowed | excluded != universe:
            problems.append("board_gate_union_not_equal_prescreen")
        if len(blocked_rows) != len(blocked) or len(unavailable_rows) != len(unavailable):
            problems.append("board_gate_exclusion_duplicate_or_missing_code")

    metadata_mismatches = []
    for code in sorted(expected & universe):
        snap_rec = ((snapshot or {}).get("candidates") or {}).get(code) or {}
        pre_rec = pre_candidates.get(code) or {}
        for field in ("prev_close", "ma20", "board"):
            if snap_rec.get(field) != pre_rec.get(field):
                metadata_mismatches.append(f"{code}:{field}")
    if metadata_mismatches:
        problems.append("candidate_metadata_not_equal_prescreen")
    return {"ok": not problems, "mode": mode, "prescreen_count": len(universe),
            "allowed_count": len(allowed), "excluded_count": len(excluded),
            "unexplained_prescreen_codes": sorted(universe - allowed - excluded),
            "unexpected_allowed_codes": sorted(allowed - universe),
            "metadata_mismatches": metadata_mismatches, "problems": problems}


def audit_range_proof(snapshot, day_state, date: str) -> dict:
    proof = (((day_state or {}).get("board_gate") or {}).get("input_proof") or {})
    market = proof.get("market") or {}
    checks = {
        "snapshot_range": (snapshot or {}).get("regime") == "range",
        "proof_date": str(proof.get("date") or "") == str(date),
        "last_index_range": proof.get("last_index_regime") == "range",
        "market_range": market.get("regime") == "range",
        "morning_mode": market.get("mode") == "morning",
        "requested_date": str(market.get("requested_date") or "") == str(date),
        "forming_bar_removed": str(market.get("forming_bar_removed")) == "True",
    }
    return {"ok": all(checks.values()), "checks": checks,
            "failed": sorted(key for key, value in checks.items() if not value)}


def _same_number(left, right) -> bool:
    try:
        return math.isclose(float(left), float(right), rel_tol=1e-12, abs_tol=1e-12)
    except (TypeError, ValueError, OverflowError):
        return left is None and right is None


def reconstruct_decision(snapshot, recorded, evaluate_fn=None) -> dict:
    """用快照全候选调用生产同一个纯决策核，禁止从 decision.stocks 反推合格池。"""
    params = (snapshot or {}).get("execution_params")
    if not isinstance(params, dict) or "top_n" not in params or "gap_cap" not in params:
        return {"ok": False, "status": "not_run/insufficient_data",
                "reason": "missing_historical_decision_params", "mismatches": []}
    if evaluate_fn is None:
        from execution.auto.oversold_gap_confirm.decision import evaluate as evaluate_fn
    candidates = (snapshot or {}).get("candidates") or {}
    prev_close = {code: (rec or {}).get("prev_close") for code, rec in candidates.items()}
    ma20 = {code: (rec or {}).get("ma20") for code, rec in candidates.items()}
    board = {code: (rec or {}).get("board", "") for code, rec in candidates.items()}
    try:
        top_n = int(params["top_n"])
        gap_cap = params["gap_cap"]
        full = evaluate_fn(prev_close, ma20, (snapshot or {}).get("bars") or {},
                           board=board, allowed_boards=None, top_n=top_n, gap_cap=gap_cap)
    except Exception as exc:
        return {"ok": False, "status": "not_run/insufficient_data",
                "reason": "decision_replay_exception:" + type(exc).__name__, "mismatches": []}

    mismatches = []
    funnel = (recorded or {}).get("funnel") or {}
    expected_scalars = {
        "pool_n": full.get("pool_n"),
        "n_tradable": full.get("n_tradable"),
        "n_failures": (full.get("diag") or {}).get("n_failures"),
    }
    for key, value in expected_scalars.items():
        if funnel.get(key) != value:
            mismatches.append(f"funnel.{key}:recorded={funnel.get(key)!r},replay={value!r}")
    if str((recorded or {}).get("date") or "") != str((snapshot or {}).get("date") or ""):
        mismatches.append("decision_date_mismatch")
    if (recorded or {}).get("rejected_gap") != full.get("rejected_gap"):
        mismatches.append("rejected_gap_mismatch")
    gates = (full.get("diag") or {}).get("gates") or {}
    for key, value in gates.items():
        if funnel.get(key) != value:
            mismatches.append(f"funnel.{key}_mismatch")
    if ((recorded or {}).get("reason_counts") or {}) != ((full.get("diag") or {}).get("reasons") or {}):
        mismatches.append("reason_counts_mismatch")

    tradable = [row for row in full.get("signals") or [] if row.get("decision") == "trade"]
    tradable_codes = sorted(str(row.get("code")) for row in tradable)
    recorded_ok = [str(row.get("code")) for row in (recorded or {}).get("stocks") or []
                   if row.get("reason") == "ok"]
    if sorted(recorded_ok) != tradable_codes or len(recorded_ok) != len(set(recorded_ok)):
        mismatches.append("full_reason_ok_pool_mismatch")
    replay_picks = [str(row.get("code")) for row in full.get("picks") or []]
    recorded_picks = [str(row.get("code")) for row in (recorded or {}).get("picks") or []]
    if replay_picks != recorded_picks:
        mismatches.append("picks_or_descending_order_mismatch")
    replay_capped = sorted(str(row.get("code")) for row in full.get("signals") or []
                           if row.get("reason") == "gap_capped")
    recorded_capped = sorted(str(row.get("code")) for row in (recorded or {}).get("gap_capped") or [])
    if replay_capped != recorded_capped:
        mismatches.append("gap_capped_mismatch")
    recorded_pick_rows = {str(row.get("code")): row for row in (recorded or {}).get("picks") or []}
    for row in full.get("picks") or []:
        old = recorded_pick_rows.get(str(row.get("code"))) or {}
        for field in ("gap", "open_gap"):
            if not _same_number(old.get(field), row.get(field)):
                mismatches.append(f"pick_{row.get('code')}_{field}_mismatch")

    return {
        "ok": not mismatches,
        "status": "reconciled" if not mismatches else "not_run/insufficient_data",
        "reason": "ok" if not mismatches else "decision_replay_mismatch",
        "mismatches": mismatches,
        "params": {"top_n": top_n, "gap_cap": gap_cap, "allowed_boards": None},
        "pool_n": full.get("pool_n"),
        "qualified_n": len(tradable),
        "qualified_codes": tradable_codes,
        "picks": replay_picks,
        "gap_capped": replay_capped,
        "production_order_replayed": "gap_descending",
    }


def audit_day(snapshot, decision, prescreen, day_state, date: str,
              independent_start: str = INDEPENDENT_ENTRY_START) -> dict:
    identity = audit_snapshot_identity(snapshot, date)
    coverage = build_gate_coverage((snapshot or {}).get("candidates"),
                                   (snapshot or {}).get("bars"),
                                   (snapshot or {}).get("data_status"))
    pre = audit_prescreen(snapshot, prescreen, date)
    regime = audit_range_proof(snapshot, day_state, date)
    # 入场覆盖不完整时仍尝试诊断重算，但它绝无可能放行整日。
    replay = reconstruct_decision(snapshot, decision)
    entry_ready = identity["ok"] and coverage["complete"] and pre["ok"] and regime["ok"] and replay["ok"]
    if not regime["ok"] and (snapshot or {}).get("regime") != "range":
        status = "not_applicable/non_range"
    else:
        status = "entry_snapshot_ready/open_censored" if entry_ready else "not_run/insufficient_data"
    reasons = (list(identity["problems"]) + list(coverage["problems"])
               + list(pre["problems"]) + ["range_proof:" + x for x in regime["failed"]])
    if not replay["ok"]:
        reasons.append(replay["reason"])
    return {
        "date": str(date), "schema": (snapshot or {}).get("schema"),
        "status": status, "entry_snapshot_ready": entry_ready,
        "independent_sample_eligible": entry_ready and str(date) >= str(independent_start),
        "sample_role": ("independent" if str(date) >= str(independent_start) else "development"),
        "round_trip_status": "open_censored" if entry_ready else "not_constructed",
        "outcome_data_loaded": False,
        "closed_round_trips_constructed": 0,
        "reasons": reasons,
        "identity": identity, "coverage": coverage, "prescreen": pre,
        "range_proof": regime, "decision_replay": replay,
        "performance_comparison": "not_run/readiness_only",
        "production_change_authorized": False,
    }
