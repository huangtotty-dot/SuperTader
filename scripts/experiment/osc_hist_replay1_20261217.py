# -*- coding: utf-8 -*-
"""OSC HIST-REPLAY-1 历史重建回测执行脚本（只读归档、固定规则、一次全样本运行）。

用法：
    python scripts/experiment/osc_hist_replay1_20261217.py \
        --simulation-time "2026-12-17 23:59:59"
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_hist_replay1 as H  # noqa: E402
from core import osc_gap_pit1_close as C  # noqa: E402

OUT_BASE_REL = Path("t_io") / "validation" / "osc_hist_replay1"
ARMS = ("gap_ascending", "gap_descending")
STATE_REL = Path("t_io") / "state" / "weak_strong_book"


def _json_safe(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {str(k): _json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_json_safe(x) for x in v]
    return str(v)


def _write_json(path: Path, payload):
    path.write_text(json.dumps(_json_safe(payload), ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def _write_csv(path: Path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            out = {}
            for field in fields:
                val = row.get(field)
                if val is None:
                    out[field] = "NA"
                elif isinstance(val, (dict, list, tuple)):
                    out[field] = json.dumps(_json_safe(val), ensure_ascii=False,
                                            sort_keys=True, allow_nan=False)
                else:
                    out[field] = val
            w.writerow(out)


def _sha256(path: Path):
    try:
        raw = path.read_bytes()
    except Exception:
        return {"exists": False}
    return {"exists": True, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def _prepare_out(root: Path, out_arg: str | None, run_id: str):
    base = (root / OUT_BASE_REL).resolve()
    if out_arg:
        out = Path(out_arg).resolve()
    else:
        out = (base / run_id).resolve()
    if out != base and not out.is_relative_to(base):
        raise SystemExit("输出目录必须位于 t_io/validation/osc_hist_replay1 下")
    if out == base:
        raise SystemExit("输出目录必须是独立 run_id 子目录")
    if out.exists() and any(out.iterdir()):
        raise FileExistsError("run 目录已存在且非空，禁止覆盖: %s" % out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "qualified_pool").mkdir(parents=True, exist_ok=True)
    return out


def _tracked_input(tracker: dict, root: Path, path: Path):
    try:
        rel = str(path.resolve().relative_to(root.resolve())).replace("\\", "/")
    except Exception:
        rel = str(path)
    if rel not in tracker:
        tracker[rel] = _sha256(path)


def _scenario_dates(calendar_inventory: list[dict]):
    return [r["date"] for r in calendar_inventory]


def _replay_arm(date, arm, pool, access, trading_days, temp, min_gap):
    selected = H._w50().select_arms(pool, top_n=H.TOP_N, min_gap=min_gap)[arm]
    # select_arms 在同一调用内共享 row dict；当 top_n >= 池子大小时 desc 的 rank 会覆盖 asc。
    # 依据本臂最终排序列表重新编号，保证 selection_rank 与 arm 方向一致。
    for _rank, _row in enumerate(selected, 1):
        _row["selection_rank"] = _rank
    out = {"arm": arm, "status": "complete", "closed": False, "selected": selected,
           "entries": [], "trades": [], "equity": [], "reasons": []}
    selected_with_bars = []
    bar_problems = []
    for row in selected:
        eb = H.aggregate_entry_bar(access, row["code"], date, row.get("entry_price"))
        if eb["status"] != "complete":
            bar_problems.append(f"{row['code']}:entry_bar_{eb['status']}:" + "|".join(eb.get("reasons") or []))
            continue
        if eb.get("reasons"):
            bar_problems.extend(f"{row['code']}:" + x for x in eb["reasons"])
            continue
        r2 = dict(row)
        r2["entry_bar"] = eb["bar"]
        r2["entry_minute_close"] = eb.get("minute_close")
        r2["entry_minute_diff"] = eb.get("entry_minute_diff")
        _abs = abs(float(eb.get("entry_minute_diff") or 0.0))
        r2["price_source_conflict"] = bool(_abs > max(H.PRICE_SOURCE_ABS_TOL,
                                                       H.PRICE_SOURCE_REL_TOL * abs(float(row.get("entry_price") or 0.0))))
        selected_with_bars.append(r2)
    if bar_problems:
        out.update(status="not_run/insufficient_data", closed=False,
                   reasons=bar_problems)
        return out
    if not selected_with_bars:
        out.update(status="complete", closed=True, entries=[], trades=[], equity=H.build_cohort_equity(
            date, arm, H.STARTING_CASH, [], [], trading_days, access.simulation_time))
        return out
    entries, cash_after = H._w50().allocate_entries(
        selected_with_bars, H.STARTING_CASH,
        single_budget=H.SINGLE_BUDGET, daily_budget=H.DAILY_BUDGET,
        cash_headroom=H.CASH_HEADROOM)
    out["entries"] = entries
    out["cash_after_reference"] = float(cash_after)
    trades = []
    insufficient = []
    open_censored = False
    for row in entries:
        if row.get("entry_status") == "filled" and int(row.get("qty") or 0) > 0:
            tr = H.replay_trade_historical(row, access, trading_days, temp=temp)
            trades.append(tr)
            if tr.get("round_trip_status") == "not_run/insufficient_data":
                insufficient.append(f"{row['code']}:" + "|".join(tr.get("reasons") or []))
            elif tr.get("round_trip_status") == "open_censored":
                open_censored = True
        else:
            tr = dict(row)
            tr.update({"round_trip_status": "not_applicable/no_fill",
                       "exit_date": None, "exit_reason": None, "exit_price": None,
                       "sell_notional": None, "sell_fee": None, "cash_proceeds": None,
                       "net_pnl": None, "net_return_pct": None, "observations": [],
                       "reasons": ["entry_not_filled:" + str(row.get("entry_status"))]})
            trades.append(tr)
    out["trades"] = trades
    if insufficient:
        out.update(status="not_run/insufficient_data", closed=False, reasons=insufficient)
    elif open_censored:
        out.update(status="open_censored", closed=False, reasons=["open_censored"])
    else:
        out.update(status="complete", closed=True)
    out["equity"] = H.build_cohort_equity(
        date, arm, H.STARTING_CASH, entries, trades, trading_days, access.simulation_time)
    # 若权益路径末端不是 complete，闭合状态必须同步阻断
    if out.get("closed") and out["equity"] and out["equity"][-1].get("status") != "complete":
        out["closed"] = False
        out["status"] = out["equity"][-1].get("status")
        out["reasons"].extend(out["equity"][-1].get("reasons") or [])
    return out


def replay_day(date: str, audit: dict, access: H.HistoricalDataAccess,
               trading_days, temp=H.TEMP, min_gap=H.MIN_GAP) -> dict:
    day = {
        "date": date, "status": "insufficient_data",
        "reasons": list(audit.get("reasons") or []),
        "pool_n": len(audit.get("qualified_pool") or []),
        "arms": {},
    }
    if audit.get("status") != "eligible_pending_outcomes":
        day["status"] = audit.get("status") or "insufficient_data"
        return day
    pool = audit.get("qualified_pool") or []
    for arm in ARMS:
        arm_res = _replay_arm(date, arm, pool, access, trading_days, temp, min_gap)
        day["arms"][arm] = arm_res
        if arm_res["status"] == "not_run/insufficient_data":
            day["status"] = "not_run/insufficient_data"
            day["reasons"].extend(arm_res.get("reasons") or [])
        elif arm_res["status"] == "open_censored" and day["status"] != "not_run/insufficient_data":
            day["status"] = "open_censored"
            day["reasons"].extend(arm_res.get("reasons") or [])
    if day["status"] != "not_run/insufficient_data" and day["status"] != "open_censored":
        if all(day["arms"][a]["closed"] for a in ARMS):
            day["status"] = "eligible"
        else:
            day["status"] = "open_censored"
    day["reasons"] = sorted(set(day["reasons"]))
    return day


def run_scenario(root: Path, dates: list[str], audits: dict, access, trading_days,
                 temp=H.TEMP, min_gap=H.MIN_GAP):
    day_results = []
    for date in dates:
        day_results.append(replay_day(date, audits.get(date) or {}, access,
                                      trading_days, temp=temp, min_gap=min_gap))
    return day_results


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", default=None)
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--simulation-time", default="2026-12-17 23:59:59")
    ap.add_argument("--skip-sensitivity", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    run_id = args.run_id or f"hist1_{datetime.now():%Y%m%d_%H%M%S}"
    out = _prepare_out(root, args.out, run_id)
    sim_time = args.simulation_time
    access = H.HistoricalDataAccess(root, sim_time)
    tracker = {}
    # Step 0: freeze control files/hashes
    control_files = [
        root / "doc" / "research" / "2026-12-17_OSC_HIST-REPLAY-1_历史重建回测预注册.md",
        root / "doc" / "research" / "2026-12-17_OSC_GAP-PIT-1_入场gap排序_预注册.md",
        root / "core" / "osc_hist_replay1.py",
        root / "core" / "osc_gap_pit1_close.py",
        root / "scripts" / "experiment" / "gap_range_ordering_w50.py",
        Path(__file__).resolve(),
    ]
    for fp in control_files:
        _tracked_input(tracker, root, fp)
    state_dir = root / STATE_REL
    pre_dates = sorted(p.stem.split("_", 1)[1] for p in state_dir.glob("prescreen_*.json"))
    dec_dates = sorted(p.stem.split("_", 1)[1] for p in state_dir.glob("decision_*.json"))
    all_dates = sorted(set(pre_dates) | set(dec_dates))
    # 研究范围固定
    all_dates = [d for d in all_dates if H.MAIN_START <= d <= H.MAIN_END]
    board_events_path = root / "t_io" / "logs" / "auto_backtrace.jsonl"
    board_events = H.load_board_filter_events(board_events_path)
    _tracked_input(tracker, root, board_events_path)
    index_path = root / "t_io" / "cache" / "daily_kline" / "index_sh000001.json"
    _tracked_input(tracker, root, index_path)
    trading_days = access.trading_days()
    # Step 1: data audit
    calendar_rows = []
    audit_rows = []
    audit_by_date = {}
    exclusions = []
    for date in all_dates:
        pre_path = state_dir / f"prescreen_{date}.json"
        dec_path = state_dir / f"decision_{date}.json"
        ds_path = state_dir / f"day_state_{date}.json"
        _tracked_input(tracker, root, pre_path)
        _tracked_input(tracker, root, dec_path)
        _tracked_input(tracker, root, ds_path)
        pre = access.load_prescreen(date)
        dec = access.load_decision(date)
        ds = access.load_day_state(date)
        row_cal = {
            "date": date,
            "prescreen_exists": pre_path.exists(),
            "decision_exists": dec_path.exists(),
            "day_state_exists": ds_path.exists(),
            "prescreen_generated_at": pre.get("generated_at"),
            "decision_generated_at": dec.get("generated_at"),
            "prescreen_candidates_n": pre.get("candidates_n"),
            "decision_stocks_n": len(dec.get("stocks") or []),
        }
        calendar_rows.append(row_cal)
        if not dec_path.exists():
            audit = {"date": date, "status": "archive_decision_missing",
                     "reasons": ["archive_decision_missing"], "qualified_pool": [],
                     "excluded": [], "funnel_reconciled": False}
        else:
            audit = H.audit_archive_day(date, dec, pre, ds, board_events.get(date) or [])
        audit_by_date[date] = audit
        exclusions.extend(audit.get("excluded") or [])
        # qualified pool csv
        pool_rows = audit.get("qualified_pool") or []
        _write_csv(out / "qualified_pool" / f"{date}.csv", [
            "date", "code", "name", "board", "gap", "entry_price", "prev_close",
            "ma20", "dev20", "entry_price_source"], pool_rows)
        if not dec_path.exists():
            audit = {"date": date, "status": "archive_decision_missing",
                     "reasons": ["archive_decision_missing"], "qualified_pool": [],
                     "excluded": [], "funnel_reconciled": False}
            audit_by_date[date] = audit
        audit_rows.append({
            "date": date,
            "archive_status": audit.get("status"),
            "funnel_reconciled": audit.get("funnel_reconciled"),
            "board_reconciliation": (audit.get("board_reconciliation") or {}).get("mode"),
            "qualified_n": len(audit.get("qualified_pool") or []),
            "n_decision_stocks": audit.get("n_decision_stocks"),
            "reasons": audit.get("reasons") or [],
        })
    # 主 replay（temp=40, min_gap=0）
    main_days = run_scenario(root, all_dates, audit_by_date, access, trading_days,
                             temp=H.TEMP, min_gap=H.MIN_GAP)
    day_by_date = {d["date"]: d for d in main_days}
    # 最终日审计状态 + 交易/权益明细
    final_audit_rows = []
    trade_rows = []
    equity_rows = []
    for row in audit_rows:
        date = row["date"]
        dr = day_by_date.get(date) or {}
        final_status = row["archive_status"]
        if final_status == "eligible_pending_outcomes":
            final_status = dr.get("status")
        if final_status == "not_run/insufficient_data":
            final_status = "insufficient_data"
        final_reasons = sorted(set(list(row["reasons"]) + list(dr.get("reasons") or [])))
        final_audit_rows.append({
            **row, "status": final_status, "final_reasons": final_reasons,
            "selected_asc": len((dr.get("arms", {}).get("gap_ascending") or {}).get("selected") or []),
            "selected_desc": len((dr.get("arms", {}).get("gap_descending") or {}).get("selected") or []),
            "closed_trades_asc": sum(1 for t in (dr.get("arms", {}).get("gap_ascending") or {}).get("trades") or []
                                     if t.get("round_trip_status") == "closed_data_complete"),
            "closed_trades_desc": sum(1 for t in (dr.get("arms", {}).get("gap_descending") or {}).get("trades") or []
                                      if t.get("round_trip_status") == "closed_data_complete"),
            "equity_rows_asc": len((dr.get("arms", {}).get("gap_ascending") or {}).get("equity") or []),
        })
        for arm in ARMS:
            arm_res = (dr.get("arms", {}) or {}).get(arm) or {}
            for row_e in arm_res.get("entries") or []:
                pass
            for t in arm_res.get("trades") or []:
                trade_rows.append({
                    "entry_date": date, "arm": arm, "code": t.get("code"),
                    "rank": t.get("selection_rank"), "gap": t.get("gap"),
                    "entry_status": t.get("entry_status"), "qty": t.get("qty"),
                    "entry_price": t.get("entry_price"), "prev_close": t.get("prev_close"),
                    "ma20": t.get("ma20"), "dev20": t.get("dev20"),
                    "entry_price_source": t.get("entry_price_source"),
                    "entry_minute_close": t.get("entry_minute_close"),
                    "entry_minute_diff": t.get("entry_minute_diff"),
                    "price_source_conflict": t.get("price_source_conflict"),
                    "buy_notional": t.get("buy_notional"), "entry_fee": t.get("entry_fee"),
                    "round_trip_status": t.get("round_trip_status"),
                    "exit_date": t.get("exit_date"), "exit_reason": t.get("exit_reason"),
                    "exit_price": t.get("exit_price"), "sell_notional": t.get("sell_notional"),
                    "sell_fee": t.get("sell_fee"), "cash_proceeds": t.get("cash_proceeds"),
                    "net_pnl": t.get("net_pnl"), "net_return_pct": t.get("net_return_pct"),
                    "observations_n": len(t.get("observations") or []),
                    "corporate_action_status": t.get("corporate_action_status"),
                    "corporate_action_checked_days": t.get("corporate_action_checked_days"),
                    "corporate_action_total_days": t.get("corporate_action_total_days"),
                    "corporate_action_missing_dates": t.get("corporate_action_missing_dates") or [],
                    "corporate_action_jumps": t.get("corporate_action_jumps") or [],
                    "reasons": t.get("reasons") or [],
                })
            for eq in arm_res.get("equity") or []:
                equity_rows.append(eq)
    metrics = H.compute_metrics(main_days)
    # 时间块
    time_slice_rows = []
    # 活跃日 counts per block需要 final_audit_rows 已准备；先占位，稍后填
    for name, v in (metrics.get("time_slices") or {}).items():
        time_slice_rows.append({"slice": name, **v})
    # 稳健性：成本（主样本 0/10/20bp）+ temp=50/70 + min_gap=0.1%/0.2%
    robustness_rows = []
    for cost, v in (metrics.get("cost_scenarios") or {}).items():
        robustness_rows.append({"scenario": f"cost_{int(float(cost) * 10000)}bp",
                                "temp": H.TEMP, "min_gap": H.MIN_GAP,
                                "n_days": v.get("n"), "mean_delta": v.get("mean_delta"),
                                "closed_trades_asc": metrics.get("closed_round_trips_asc"),
                                "closed_trades_desc": metrics.get("closed_round_trips_desc")})
    if not args.skip_sensitivity:
        for temp in H.SENSITIVITY_TEMPS:
            if abs(float(temp) - H.TEMP) < 1e-9:
                m = metrics
            else:
                days = run_scenario(root, all_dates, audit_by_date, access, trading_days,
                                    temp=temp, min_gap=H.MIN_GAP)
                m = H.compute_metrics(days)
            robustness_rows.append({
                "scenario": f"temp_{int(temp)}", "temp": temp, "min_gap": H.MIN_GAP,
                "n_days": m.get("n_paired_days"), "mean_delta": m.get("mean_delta_final"),
                "median_delta": m.get("median_delta_final"), "paired_t": m.get("paired_t"),
                "asc_mean_return": m.get("asc_mean_return"),
                "closed_trades_asc": m.get("closed_round_trips_asc"),
                "closed_trades_desc": m.get("closed_round_trips_desc"),
            })
        for mg in H.SENSITIVITY_MIN_GAPS:
            if abs(float(mg) - H.MIN_GAP) < 1e-12:
                m = metrics
            else:
                days = run_scenario(root, all_dates, audit_by_date, access, trading_days,
                                    temp=H.TEMP, min_gap=mg)
                m = H.compute_metrics(days)
            robustness_rows.append({
                "scenario": f"min_gap_{mg * 100:.1f}pct", "temp": H.TEMP, "min_gap": mg,
                "n_days": m.get("n_paired_days"), "mean_delta": m.get("mean_delta_final"),
                "median_delta": m.get("median_delta_final"), "paired_t": m.get("paired_t"),
                "asc_mean_return": m.get("asc_mean_return"),
                "closed_trades_asc": m.get("closed_round_trips_asc"),
                "closed_trades_desc": m.get("closed_round_trips_desc"),
            })
    # P0-2：跨源 10:00 入场价审计（全部 archived decision 候选 + 入选标记）
    source_rows = []
    selected_asc_by_date = {}
    selected_desc_by_date = {}
    for d in main_days:
        arms = d.get("arms") or {}
        selected_asc_by_date[d["date"]] = {str(r.get("code")) for r in (arms.get("gap_ascending") or {}).get("selected") or []}
        selected_desc_by_date[d["date"]] = {str(r.get("code")) for r in (arms.get("gap_descending") or {}).get("selected") or []}
    date_status_map = {r["date"]: r["status"] for r in final_audit_rows}
    audit_by_date_pool = {}
    for r in final_audit_rows:
        date = r["date"]
        audit = audit_by_date.get(date) or {}
        for row in audit.get("qualified_pool") or []:
            src = H.audit_entry_price_source(row, access)
            selected_asc = row["code"] in selected_asc_by_date.get(date, set())
            selected_desc = row["code"] in selected_desc_by_date.get(date, set())
            source_rows.append({
                "date": date, "date_status": date_status_map.get(date, ""),
                "code": row["code"], "name": row.get("name"), "board": row.get("board"),
                "selected_asc": selected_asc, "selected_desc": selected_desc,
                "selected_any": bool(selected_asc or selected_desc),
                **{k: src.get(k) for k in (
                    "decision_entry_price", "decision_price_source", "tushare_1000_close",
                    "tushare_bar_time", "tushare_minute_file_exists", "tushare_saved_at",
                    "abs_diff", "rel_diff", "rel_diff_pct", "within_tolerance", "source_conflict",
                    "status", "tolerance_rel", "tolerance_abs")},
                "gap": row.get("gap"), "prev_close": row.get("prev_close"),
            })
    comp_rows = [r for r in source_rows if r["tushare_1000_close"] is not None]
    sel_rows = [r for r in comp_rows if r["selected_any"]]
    def _max_rel(rows):
        vals = [float(r["rel_diff"]) for r in rows if r.get("rel_diff") is not None]
        return max(vals) if vals else None
    source_summary = {
        "total_rows": len(source_rows), "comparable_rows": len(comp_rows),
        "unavailable_rows": len(source_rows) - len(comp_rows),
        "within_tolerance_rows": sum(1 for r in comp_rows if r["within_tolerance"]),
        "source_conflict_rows": sum(1 for r in comp_rows if r["source_conflict"]),
        "selected_rows": len(sel_rows),
        "selected_conflict_rows": sum(1 for r in sel_rows if r["source_conflict"]),
        "selected_within_rows": sum(1 for r in sel_rows if r["within_tolerance"]),
        "max_rel_diff_all": _max_rel(comp_rows),
        "max_rel_diff_selected": _max_rel(sel_rows),
        "tolerance_rel": H.PRICE_SOURCE_REL_TOL,
        "tolerance_abs": H.PRICE_SOURCE_ABS_TOL,
        "primary_entry_source": "archived_decision",
        "exit_eod_source": "tushare_mins_5min_raw",
        "over_tolerance_rule": "不静默删除/不改主预注册口径；flag source_conflict，并输出同一样本统一 Tushare 10:00 close 敏感性；G3 需 Kimi 确认统一数据源后再放行",
    }
    # 统一 Tushare 10:00 close 价格源敏感性（同区间、同规则；缺 minute close 的日期在该情景阻断）
    minute_audit = {}
    for date in all_dates:
        audit = audit_by_date.get(date) or {}
        if audit.get("status") != "eligible_pending_outcomes":
            minute_audit[date] = audit
            continue
        new_pool = []
        problems = []
        for row in audit.get("qualified_pool") or []:
            src = H.audit_entry_price_source(row, access)
            tclose = src.get("tushare_1000_close")
            if tclose is None or tclose <= 0:
                problems.append(f"{row['code']}:missing_tushare_1000_close")
                continue
            r2 = dict(row)
            r2["entry_price"] = float(tclose)
            r2["gap"] = float(tclose) / float(row["prev_close"]) - 1.0
            r2["entry_price_source"] = "tushare_mins_1000_close"
            new_pool.append(r2)
        if problems:
            minute_audit[date] = {**audit, "status": "insufficient_data",
                                  "reasons": list(audit.get("reasons") or []) + ["price_source_sensitivity:" + "|".join(problems[:5])],
                                  "qualified_pool": []}
        else:
            minute_audit[date] = {**audit, "qualified_pool": sorted(new_pool, key=lambda x: x["code"])}
    minute_days = run_scenario(root, all_dates, minute_audit, access, trading_days,
                               temp=H.TEMP, min_gap=H.MIN_GAP)
    minute_metrics = H.compute_metrics(minute_days)
    # 逐日/逐笔/逐日权益/配对收益明细，供独立复算
    minute_day_map = {d["date"]: d for d in minute_days}
    minute_final_audit = []
    minute_trade_rows = []
    minute_equity_rows = []
    for base_r in final_audit_rows:
        date = base_r["date"]
        dr = minute_day_map.get(date) or {}
        status = base_r["archive_status"]
        if status == "eligible_pending_outcomes":
            ma = minute_audit.get(date) or {}
            if ma.get("status") == "insufficient_data":
                status = "insufficient_data"
            else:
                status = dr.get("status", "insufficient_data")
        if status == "not_run/insufficient_data":
            status = "insufficient_data"
        reasons = sorted(set(list(base_r.get("reasons") or []) + list(dr.get("reasons") or [])
                             + list((minute_audit.get(date) or {}).get("reasons") or [])))
        arms = dr.get("arms") or {}
        minute_final_audit.append({
            **base_r, "status": status, "final_reasons": reasons,
            "selected_asc": len((arms.get("gap_ascending") or {}).get("selected") or []),
            "selected_desc": len((arms.get("gap_descending") or {}).get("selected") or []),
            "closed_trades_asc": sum(1 for t in (arms.get("gap_ascending") or {}).get("trades") or []
                                     if t.get("round_trip_status") == "closed_data_complete"),
            "closed_trades_desc": sum(1 for t in (arms.get("gap_descending") or {}).get("trades") or []
                                      if t.get("round_trip_status") == "closed_data_complete"),
            "equity_rows_asc": len((arms.get("gap_ascending") or {}).get("equity") or []),
        })
        for arm in ARMS:
            arm_res = arms.get(arm) or {}
            for t in arm_res.get("trades") or []:
                minute_trade_rows.append({
                    "entry_date": date, "arm": arm, "code": t.get("code"),
                    "rank": t.get("selection_rank"), "gap": t.get("gap"),
                    "entry_status": t.get("entry_status"), "qty": t.get("qty"),
                    "entry_price": t.get("entry_price"), "prev_close": t.get("prev_close"),
                    "ma20": t.get("ma20"), "dev20": t.get("dev20"),
                    "entry_price_source": t.get("entry_price_source"),
                    "entry_minute_close": t.get("entry_minute_close"),
                    "entry_minute_diff": t.get("entry_minute_diff"),
                    "price_source_conflict": t.get("price_source_conflict"),
                    "buy_notional": t.get("buy_notional"), "entry_fee": t.get("entry_fee"),
                    "round_trip_status": t.get("round_trip_status"),
                    "exit_date": t.get("exit_date"), "exit_reason": t.get("exit_reason"),
                    "exit_price": t.get("exit_price"), "sell_notional": t.get("sell_notional"),
                    "sell_fee": t.get("sell_fee"), "cash_proceeds": t.get("cash_proceeds"),
                    "net_pnl": t.get("net_pnl"), "net_return_pct": t.get("net_return_pct"),
                    "observations_n": len(t.get("observations") or []),
                    "corporate_action_status": t.get("corporate_action_status"),
                    "reasons": t.get("reasons") or [],
                })
            for eq in arm_res.get("equity") or []:
                minute_equity_rows.append(eq)
    minute_paired_rows = []
    for p in minute_metrics.get("paired") or []:
        minute_paired_rows.append({
            "entry_date": p["date"], "asc_return": p.get("gap_ascending_return"),
            "desc_return": p.get("gap_descending_return"),
            "delta_final": p.get("delta_final"),
            "asc_closed_trades": p.get("gap_ascending_closed_trades"),
            "desc_closed_trades": p.get("gap_descending_closed_trades"),
            "asc_mdd": p.get("gap_ascending_mdd"), "desc_mdd": p.get("gap_descending_mdd"),
            "worst_day_delta": min((d["delta_day"] for d in p.get("day_deltas") or []), default=None),
            "day_deltas": p.get("day_deltas") or [],
        })
    blocked_dates = [
        {"date": r["date"], "status": r["status"], "reasons": r.get("final_reasons") or []}
        for r in minute_final_audit if r["status"] == "insufficient_data"
        and any("price_source_sensitivity" in x for x in (r.get("final_reasons") or []))
    ]
    price_source_sensitivity = {
        "description": "统一用 Tushare 10:00 close 重算 gap/入场价，退出/EOD 仍为 Tushare 5min；同区间同规则",
        "blocked_dates": blocked_dates,
        "n_paired_days": minute_metrics.get("n_paired_days"),
        "mean_delta_final": minute_metrics.get("mean_delta_final"),
        "median_delta_final": minute_metrics.get("median_delta_final"),
        "paired_t": minute_metrics.get("paired_t"),
        "asc_mean_return": minute_metrics.get("asc_mean_return"),
        "desc_mean_return": minute_metrics.get("desc_mean_return"),
        "closed_round_trips_asc": minute_metrics.get("closed_round_trips_asc"),
        "closed_round_trips_desc": minute_metrics.get("closed_round_trips_desc"),
    }
    robustness_rows.append({
        "scenario": "price_source_tushare_1000_close", "temp": H.TEMP, "min_gap": H.MIN_GAP,
        "n_days": minute_metrics.get("n_paired_days"),
        "mean_delta": minute_metrics.get("mean_delta_final"),
        "median_delta": minute_metrics.get("median_delta_final"),
        "paired_t": minute_metrics.get("paired_t"),
        "asc_mean_return": minute_metrics.get("asc_mean_return"),
        "closed_trades_asc": minute_metrics.get("closed_round_trips_asc"),
        "closed_trades_desc": minute_metrics.get("closed_round_trips_desc"),
    })
    # 活跃日诊断（不改变预注册主口径）
    active_dates = [r["date"] for r in final_audit_rows
                    if r["status"] == "eligible" and (r["closed_trades_asc"] + r["closed_trades_desc"]) > 0]
    active_days = [d for d in main_days if d["date"] in set(active_dates)]
    active_metrics = H.compute_metrics(active_days)
    active_slice_counts = {}
    for name, start, end in H.BLOCKS:
        active_slice_counts[name] = sum(1 for d in active_dates if start <= d <= end)
    # 公司行动覆盖/异常汇总
    ca_rows = []
    for t in trade_rows:
        if not (t.get("entry_status") == "filled" and int(t.get("qty") or 0) > 0):
            continue
        ca_rows.append({
            "entry_date": t["entry_date"], "arm": t["arm"], "code": t["code"],
            "closed": t["round_trip_status"] == "closed_data_complete",
            "round_trip_status": t["round_trip_status"],
            "exit_date": t.get("exit_date"),
            "corporate_action_status": t.get("corporate_action_status"),
            "checked_days": t.get("corporate_action_checked_days"),
            "total_days": t.get("corporate_action_total_days"),
            "missing_dates": t.get("corporate_action_missing_dates") or [],
            "jumps": t.get("corporate_action_jumps") or [],
        })
    def _ca_count(status, closed=None):
        return sum(1 for r in ca_rows if r["corporate_action_status"] == status
                   and (closed is None or bool(r.get("closed")) == closed))
    ca_summary = {
        "trades_checked": len(ca_rows),
        "verified_trades": _ca_count("verified"),
        "partial_unavailable_trades": _ca_count("partial_unavailable"),
        "unavailable_trades": _ca_count("unavailable"),
        "inconsistent_trades": _ca_count("inconsistent"),
        "not_checked_trades": _ca_count("not_checked"),
        "not_checked_nonclosed_trades": _ca_count("not_checked", closed=False),
        "not_checked_closed_trades": _ca_count("not_checked", closed=True),
        "closed_total": sum(1 for r in ca_rows if r.get("closed")),
        "closed_verified": _ca_count("verified", closed=True),
        "closed_partial_or_unavailable": _ca_count("partial_unavailable", closed=True) + _ca_count("unavailable", closed=True),
        "closed_unavailable": _ca_count("unavailable", closed=True),
        "closed_inconsistent": _ca_count("inconsistent", closed=True),
        "closed_not_checked": _ca_count("not_checked", closed=True),
        "status_counts_sum": (_ca_count("verified") + _ca_count("partial_unavailable")
                              + _ca_count("unavailable") + _ca_count("inconsistent")
                              + _ca_count("not_checked")),
        "status_counts_balanced": True,
        "covered_day_observations": sum(int(r["checked_days"] or 0) for r in ca_rows),
        "unverified_day_observations": sum(max(0, int(r["total_days"] or 0) - int(r["checked_days"] or 0)) for r in ca_rows),
        "missing_detail": [r for r in ca_rows if r["missing_dates"]],
        "jump_detail": [r for r in ca_rows if r["jumps"]],
        "note": "检查 daily_kline(事后复权)/原始15:00 close 复权因子链；未使用复权日线估值不等于公司行动全部通过。",
    }
    ca_summary["status_counts_balanced"] = (
        ca_summary["status_counts_sum"] == ca_summary["trades_checked"])
    paired_rows = []
    for p in metrics.get("paired") or []:
        paired_rows.append({
            "entry_date": p["date"],
            "asc_return": p.get("gap_ascending_return"),
            "desc_return": p.get("gap_descending_return"),
            "delta_final": p.get("delta_final"),
            "asc_closed_trades": p.get("gap_ascending_closed_trades"),
            "desc_closed_trades": p.get("gap_descending_closed_trades"),
            "asc_mdd": p.get("gap_ascending_mdd"),
            "desc_mdd": p.get("gap_descending_mdd"),
            "worst_day_delta": min((d["delta_day"] for d in p.get("day_deltas") or []), default=None),
            "day_deltas": p.get("day_deltas") or [],
        })
    # 数据/实现审计问题
    audit_problems = []
    for r in final_audit_rows:
        if r["status"] == "insufficient_data":
            audit_problems.append(r["date"] + ":" + "|".join(r.get("final_reasons") or []))
    # 抽样 GM crosscheck 占位（后续独立步骤完成并重算 verdict；主运行阶段不得放行 G3）
    gm_summary = {"status": "not_run", "reason": "pending_step5_gm_sampling",
                  "sample_dates": [], "unexplained_count": None,
                  "explained_false_count": None, "gm_runs_noncomplete": None}
    price_source_review = {
        "audit_completed": True,
        "source_confirmed": False,
        "status": "completed_pending_kimi_confirmation",
        "primary_entry_source": "archived_decision",
        "exit_eod_source": "tushare_mins_5min_raw",
        "source_conflict_rows": source_summary.get("source_conflict_rows"),
        "selected_conflict_rows": source_summary.get("selected_conflict_rows"),
        "note": "价差审计已落盘；统一分钟价敏感性明细见 price_source_sensitivity_*；统一口径确认前 G3 硬阻断。",
    }
    verdict = H.decide_verdict(metrics, audit_problems=audit_problems,
                               implementation_problems=None, gm_unexplained=0,
                               sensitivity=None, gm_crosscheck=gm_summary,
                               corporate_action=ca_summary,
                               price_source_review=price_source_review)
    # 写入产物
    prereg_path = root / "doc" / "research" / "2026-12-17_OSC_HIST-REPLAY-1_历史重建回测预注册.md"
    prereg_hash = _sha256(prereg_path).get("sha256")
    config = {
        "schema": H.SCHEMA, "version": H.VERSION, "run_id": run_id,
        "preregistration_sha256": prereg_hash,
        "entry_price_primary_source": "archived_decision",
        "exit_eod_source": "tushare_mins_5min_raw",
        "price_source_tolerance_rel": H.PRICE_SOURCE_REL_TOL,
        "price_source_tolerance_abs": H.PRICE_SOURCE_ABS_TOL,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "simulation_time": sim_time, "retrospective_history": True,
        "top_n": H.TOP_N, "starting_cash": H.STARTING_CASH,
        "single_budget": H.SINGLE_BUDGET, "daily_budget": H.DAILY_BUDGET,
        "cash_headroom": H.CASH_HEADROOM, "temp": H.TEMP, "min_gap": H.MIN_GAP,
        "sample_start": H.MAIN_START, "sample_end": H.MAIN_END,
        "time_blocks": [{"name": n, "start": s, "end": e} for n, s, e in H.BLOCKS],
        "fee_buy": float(H._w50().FEE_BUY), "fee_sell": float(H._w50().FEE_SELL),
        "impact_scenarios": list(H.IMPACT_SCENARIOS),
        "production_change_authorized": False, "research_only": True,
    }
    _write_json(out / "config.json", config)
    manifest = {
        "schema": H.SCHEMA, "run_id": run_id, "generated_at": config["generated_at"],
        "simulation_time": sim_time, "inputs": tracker,
        "note": "历史归档日线/分钟缓存通过 HistoricalDataAccess 读取，retrieved_at 与原 saved_at 分离，retrospective_history=true。",
    }
    _write_json(out / "run_manifest.json", manifest)
    _write_csv(out / "calendar_inventory.csv", [
        "date", "prescreen_exists", "decision_exists", "day_state_exists",
        "prescreen_generated_at", "decision_generated_at",
        "prescreen_candidates_n", "decision_stocks_n"], calendar_rows)
    _write_csv(out / "daily_data_audit.csv", [
        "date", "archive_status", "status", "funnel_reconciled", "board_reconciliation",
        "qualified_n", "n_decision_stocks", "selected_asc", "selected_desc",
        "closed_trades_asc", "closed_trades_desc", "equity_rows_asc",
        "reasons", "final_reasons"], final_audit_rows)
    _write_csv(out / "exclusions.csv", [
        "date", "code", "reason", "stage"], exclusions)
    _write_csv(out / "trades.csv", [
        "entry_date", "arm", "code", "rank", "gap", "entry_status", "qty",
        "entry_price", "prev_close", "ma20", "dev20", "entry_price_source",
        "entry_minute_close", "entry_minute_diff", "price_source_conflict",
        "buy_notional", "entry_fee", "round_trip_status", "exit_date",
        "exit_reason", "exit_price", "sell_notional", "sell_fee", "cash_proceeds",
        "net_pnl", "net_return_pct", "observations_n",
        "corporate_action_status", "corporate_action_checked_days",
        "corporate_action_total_days", "corporate_action_missing_dates",
        "corporate_action_jumps", "reasons"], trade_rows)
    _write_csv(out / "entry_price_source_audit.csv", [
        "date", "date_status", "code", "name", "board", "selected_asc", "selected_desc",
        "selected_any", "decision_entry_price", "decision_price_source", "tushare_1000_close",
        "tushare_bar_time", "tushare_minute_file_exists", "tushare_saved_at",
        "abs_diff", "rel_diff", "rel_diff_pct", "within_tolerance", "source_conflict",
        "status", "tolerance_rel", "tolerance_abs", "gap", "prev_close"], source_rows)
    _write_json(out / "price_source_sensitivity.json", price_source_sensitivity)
    _write_csv(out / "price_source_sensitivity_daily_data_audit.csv", [
        "date", "archive_status", "status", "funnel_reconciled", "board_reconciliation",
        "qualified_n", "n_decision_stocks", "selected_asc", "selected_desc",
        "closed_trades_asc", "closed_trades_desc", "equity_rows_asc",
        "reasons", "final_reasons"], minute_final_audit)
    _write_csv(out / "price_source_sensitivity_trades.csv", [
        "entry_date", "arm", "code", "rank", "gap", "entry_status", "qty",
        "entry_price", "prev_close", "ma20", "dev20", "entry_price_source",
        "entry_minute_close", "entry_minute_diff", "price_source_conflict",
        "buy_notional", "entry_fee", "round_trip_status", "exit_date",
        "exit_reason", "exit_price", "sell_notional", "sell_fee", "cash_proceeds",
        "net_pnl", "net_return_pct", "observations_n", "corporate_action_status",
        "reasons"], minute_trade_rows)
    _write_csv(out / "price_source_sensitivity_cohort_daily_equity.csv", [
        "entry_date", "arm", "date", "h", "status", "cash", "market_value",
        "total_equity", "open_positions", "reasons"], minute_equity_rows)
    _write_csv(out / "price_source_sensitivity_paired_cohort_returns.csv", [
        "entry_date", "asc_return", "desc_return", "delta_final",
        "asc_closed_trades", "desc_closed_trades", "asc_mdd", "desc_mdd",
        "worst_day_delta", "day_deltas"], minute_paired_rows)
    _write_json(out / "price_source_sensitivity_metrics.json", minute_metrics)
    _write_csv(out / "corporate_action_audit.csv", [
        "entry_date", "arm", "code", "closed", "round_trip_status", "exit_date",
        "corporate_action_status", "checked_days", "total_days", "missing_dates",
        "jumps"], ca_rows)
    _write_csv(out / "cohort_daily_equity.csv", [
        "entry_date", "arm", "date", "h", "status", "cash", "market_value",
        "total_equity", "open_positions", "reasons"], equity_rows)
    _write_csv(out / "paired_cohort_returns.csv", [
        "entry_date", "asc_return", "desc_return", "delta_final",
        "asc_closed_trades", "desc_closed_trades", "asc_mdd", "desc_mdd",
        "worst_day_delta", "day_deltas"], paired_rows)
    _write_csv(out / "time_slice_metrics.csv", [
        "slice", "start", "end", "n_days", "mean_delta", "median_delta", "t_stat",
        "asc_mean_return", "desc_mean_return", "closed_trades_asc", "closed_trades_desc"],
        time_slice_rows)
    _write_json(out / "metrics.json", metrics)
    _write_csv(out / "robustness.csv", [
        "scenario", "temp", "min_gap", "n_days", "mean_delta", "median_delta",
        "paired_t", "asc_mean_return", "closed_trades_asc", "closed_trades_desc"],
        robustness_rows)
    _write_json(out / "gm_crosscheck_summary.json", gm_summary)
    summary = {
        "schema": H.SCHEMA, "version": H.VERSION, "run_id": run_id,
        "status": verdict["verdict"], "verdict": verdict,
        "sample": {
            "candidate_dates": len(all_dates),
            "archive_decision_missing": sum(1 for r in final_audit_rows if r["status"] == "archive_decision_missing"),
            "eligible_days": sum(1 for r in final_audit_rows if r["status"] == "eligible"),
            "active_days": len(active_dates),
            "zero_trade_eligible_days": sum(1 for r in final_audit_rows
                                            if r["status"] == "eligible" and (r["closed_trades_asc"] + r["closed_trades_desc"]) == 0),
            "open_censored_days": sum(1 for r in final_audit_rows if r["status"] == "open_censored"),
            "insufficient_days": sum(1 for r in final_audit_rows if r["status"] in ("insufficient_data", "not_run/insufficient_data")),
            "paired_days": metrics.get("n_paired_days"),
            "closed_trades_asc": metrics.get("closed_round_trips_asc"),
            "closed_trades_desc": metrics.get("closed_round_trips_desc"),
        },
        "active_day_diagnostic": {
            "dates": active_dates,
            "n_days": active_metrics.get("n_paired_days"),
            "mean_delta_final": active_metrics.get("mean_delta_final"),
            "median_delta_final": active_metrics.get("median_delta_final"),
            "paired_t": active_metrics.get("paired_t"),
            "asc_mean_return": active_metrics.get("asc_mean_return"),
            "desc_mean_return": active_metrics.get("desc_mean_return"),
            "closed_trades_asc": active_metrics.get("closed_round_trips_asc"),
            "closed_trades_desc": active_metrics.get("closed_round_trips_desc"),
            "time_slice_active_days": active_slice_counts,
            "note": "仅诊断披露，不改变预注册主口径（17 配对日含零交易日）。",
        },
        "entry_price_source_audit": source_summary,
        "price_source_review": price_source_review,
        "price_source_sensitivity": price_source_sensitivity,
        "corporate_action": ca_summary,
        "main_metrics": {
            "mean_delta_final": metrics.get("mean_delta_final"),
            "median_delta_final": metrics.get("median_delta_final"),
            "paired_t": metrics.get("paired_t"),
            "asc_mean_return": metrics.get("asc_mean_return"),
            "desc_mean_return": metrics.get("desc_mean_return"),
            "cost_scenarios": metrics.get("cost_scenarios"),
            "mean_delta_after_remove_max": metrics.get("mean_delta_after_remove_max"),
            "worst_daily_delta": metrics.get("worst_daily_delta"),
            "asc_max_cohort_mdd": metrics.get("asc_max_cohort_mdd"),
            "desc_max_cohort_mdd": metrics.get("desc_max_cohort_mdd"),
        },
        "time_slices": metrics.get("time_slices"),
        "gm_crosscheck": gm_summary,
        "production_change_authorized": False,
        "non_production_release_notice": "历史模拟仅用于研究；不构成生产放行或实盘授权。",
    }
    _write_json(out / "summary.json", summary)
    print(json.dumps({"out": str(out), "status": summary["status"],
                      "sample": summary["sample"],
                      "main_metrics": summary["main_metrics"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
