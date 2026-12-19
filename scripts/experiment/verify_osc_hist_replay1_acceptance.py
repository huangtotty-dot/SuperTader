# -*- coding: utf-8 -*-
"""Kimi 对 OSC HIST-REPLAY-1 官方产物的独立只读复算。

不调用被验收模块的指标函数；从 CSV/JSON 重建主要统计与会计勾稽。
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
RUN = ROOT / "t_io" / "validation" / "osc_hist_replay1" / "hist1_20261218_003"
OUT = ROOT / "t_io" / "validation" / "osc_hist_replay1" / "kimi_acceptance_hist1_20261218_003"
STARTING_CASH = 400000.0
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
ARMS = ("gap_ascending", "gap_descending")
PREFIX = {"gap_ascending": "asc", "gap_descending": "desc"}
BLOCKS = (
    ("S1", "2026-10-19", "2026-11-13"),
    ("S2", "2026-11-16", "2026-11-27"),
    ("S3", "2026-11-30", "2026-12-17"),
)


def finite_series(df, col):
    return pd.to_numeric(df[col], errors="coerce")


def mean(values):
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return float(np.mean(vals)) if vals else None


def median(values):
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return float(np.median(vals)) if vals else None


def paired_t(values):
    vals = np.asarray([float(v) for v in values], dtype=float)
    if len(vals) < 2:
        return None
    std = float(np.std(vals, ddof=1))
    avg = float(np.mean(vals))
    if std == 0:
        return None if avg == 0 else math.copysign(999.0, avg)
    return avg / (std / math.sqrt(len(vals)))


def max_drawdown_with_start(equity):
    vals = [STARTING_CASH] + [float(v) for v in equity]
    peak = vals[0]
    mdd = 0.0
    for value in vals:
        peak = max(peak, value)
        mdd = max(mdd, (peak - value) / peak)
    return mdd


def read_minute(code):
    suffix = "SH" if str(code).startswith(("5", "6", "9")) else "SZ"
    path = ROOT / "t_io" / "cache" / "tushare_mins" / f"{code}.{suffix}_5min.json"
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def read_daily(code):
    path = ROOT / "t_io" / "cache" / "daily_kline" / f"{code}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def main():
    global RUN, OUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default="hist1_20261218_003")
    args = parser.parse_args()
    RUN = ROOT / "t_io" / "validation" / "osc_hist_replay1" / args.run_id
    OUT = ROOT / "t_io" / "validation" / "osc_hist_replay1" / f"kimi_acceptance_{args.run_id}"
    OUT.mkdir(parents=True, exist_ok=True)
    # 全部先按字符串读取，避免 000xxx 股票代码被 pandas 静默转成整数。
    paired = pd.read_csv(RUN / "paired_cohort_returns.csv", dtype=str)
    trades = pd.read_csv(RUN / "trades.csv", keep_default_na=False, dtype=str)
    equity = pd.read_csv(RUN / "cohort_daily_equity.csv", keep_default_na=False, dtype=str)
    audit = pd.read_csv(RUN / "daily_data_audit.csv", keep_default_na=False, dtype=str)
    robustness = pd.read_csv(RUN / "robustness.csv", keep_default_na=False, dtype=str)
    exclusions = pd.read_csv(RUN / "exclusions.csv", keep_default_na=False, dtype=str)
    metrics_reported = json.loads((RUN / "metrics.json").read_text(encoding="utf-8-sig"))
    gm = json.loads((RUN / "gm_crosscheck_summary.json").read_text(encoding="utf-8-sig"))

    numeric_paired = ["asc_return", "desc_return", "delta_final", "asc_mdd", "desc_mdd",
                      "worst_day_delta", "asc_closed_trades", "desc_closed_trades"]
    for col in numeric_paired:
        paired[col] = finite_series(paired, col)
    for col in ("qty", "entry_price", "prev_close", "gap", "buy_notional", "entry_fee",
                "exit_price", "sell_notional", "sell_fee", "cash_proceeds", "net_pnl",
                "net_return_pct"):
        trades[col] = finite_series(trades, col)
    for col in ("cash", "market_value", "total_equity"):
        equity[col] = finite_series(equity, col)

    eligible_dates = paired["entry_date"].astype(str).tolist()
    eligible_set = set(eligible_dates)
    closed = trades[trades["round_trip_status"].eq("closed_data_complete")].copy()
    paired_closed = closed[closed["entry_date"].astype(str).isin(eligible_set)].copy()

    # 从逐笔净损益重建最终权益，不采用 paired CSV 的收益列。
    reconstructed_returns = {}
    final_equity_residuals = []
    for date in eligible_dates:
        reconstructed_returns[date] = {}
        for arm in ARMS:
            pnl = paired_closed[(paired_closed["entry_date"].astype(str) == date)
                                & (paired_closed["arm"] == arm)]["net_pnl"].sum()
            reconstructed = STARTING_CASH + float(pnl)
            reconstructed_returns[date][arm] = reconstructed / STARTING_CASH - 1.0
            er = equity[(equity["entry_date"].astype(str) == date) & (equity["arm"] == arm)]
            er = er.sort_values("date")
            if len(er):
                final_equity_residuals.append(float(er.iloc[-1]["total_equity"]) - reconstructed)

    deltas = [reconstructed_returns[d]["gap_ascending"] - reconstructed_returns[d]["gap_descending"]
              for d in eligible_dates]
    # 活跃日定义：至少一臂存在闭合往返。
    active_dates = sorted(set(paired_closed["entry_date"].astype(str)))
    zero_trade_dates = sorted(eligible_set - set(active_dates))
    active_deltas = [reconstructed_returns[d]["gap_ascending"] - reconstructed_returns[d]["gap_descending"]
                     for d in active_dates]

    # 成本由买卖名义额独立加收。
    cost = {}
    for rate in (0.0, 0.001, 0.002):
        ds = []
        for date in eligible_dates:
            arm_delta = {}
            for arm in ARMS:
                t = paired_closed[(paired_closed["entry_date"].astype(str) == date)
                                  & (paired_closed["arm"] == arm)]
                extra = float((t["buy_notional"] + t["sell_notional"]).sum()) * rate
                arm_delta[arm] = reconstructed_returns[date][arm] - extra / STARTING_CASH
            ds.append(arm_delta["gap_ascending"] - arm_delta["gap_descending"])
        cost[str(rate)] = {"n": len(ds), "mean_delta": mean(ds)}

    # 从 equity CSV 独立对齐逐日差与 prepend 起始现金的 MDD。
    all_day_deltas = []
    corrected_mdd = {arm: {} for arm in ARMS}
    mdd_reported_diff = []
    for date in eligible_dates:
        for arm in ARMS:
            er = equity[(equity["entry_date"].astype(str) == date) & (equity["arm"] == arm)].sort_values("date")
            corrected_mdd[arm][date] = max_drawdown_with_start(er["total_equity"].tolist())
            reported = float(paired.loc[paired["entry_date"].astype(str).eq(date),
                                        PREFIX[arm] + "_mdd"].iloc[0])
            mdd_reported_diff.append(corrected_mdd[arm][date] - reported)
        maps = {}
        for arm in ARMS:
            er = equity[(equity["entry_date"].astype(str) == date) & (equity["arm"] == arm)]
            maps[arm] = dict(zip(er["date"].astype(str), er["total_equity"]))
        dates = sorted(set(maps["gap_ascending"]) | set(maps["gap_descending"]))
        last = {arm: None for arm in ARMS}
        for h, day in enumerate(dates):
            for arm in ARMS:
                if day in maps[arm]:
                    last[arm] = maps[arm][day]
            if all(last[arm] is not None and math.isfinite(float(last[arm])) for arm in ARMS):
                delta = float(last["gap_ascending"]) / STARTING_CASH - float(last["gap_descending"]) / STARTING_CASH
                all_day_deltas.append({"entry_date": date, "date": day, "h": h, "delta_day": delta})

    asc_mdd = max(corrected_mdd["gap_ascending"].values())
    desc_mdd = max(corrected_mdd["gap_descending"].values())
    asc_mdd_date = max(corrected_mdd["gap_ascending"], key=corrected_mdd["gap_ascending"].get)
    desc_mdd_date = max(corrected_mdd["gap_descending"], key=corrected_mdd["gap_descending"].get)

    slices = {}
    for name, start, end in BLOCKS:
        dates = [d for d in eligible_dates if start <= d <= end]
        ds = [reconstructed_returns[d]["gap_ascending"] - reconstructed_returns[d]["gap_descending"]
              for d in dates]
        t = paired_closed[paired_closed["entry_date"].astype(str).isin(dates)]
        slices[name] = {
            "n_days": len(dates),
            "n_active_days": len(set(t["entry_date"].astype(str))),
            "mean_delta": mean(ds),
            "paired_t": paired_t(ds),
            "asc_mean_return": mean([reconstructed_returns[d]["gap_ascending"] for d in dates]),
            "desc_mean_return": mean([reconstructed_returns[d]["gap_descending"] for d in dates]),
            "closed_asc": int((t["arm"] == "gap_ascending").sum()),
            "closed_desc": int((t["arm"] == "gap_descending").sum()),
        }

    # 成交与费用逐笔勾稽。
    residual = {
        "buy_notional": closed["buy_notional"] - closed["qty"] * closed["entry_price"],
        "buy_fee": closed["entry_fee"] - closed["buy_notional"] * FEE_BUY,
        "sell_notional": closed["sell_notional"] - closed["qty"] * closed["exit_price"],
        "sell_fee": closed["sell_fee"] - closed["sell_notional"] * FEE_SELL,
        "cash_proceeds": closed["cash_proceeds"] - (closed["sell_notional"] - closed["sell_fee"]),
        "net_pnl": closed["net_pnl"] - (closed["cash_proceeds"] - closed["buy_notional"] - closed["entry_fee"]),
    }
    accounting = {k: {"max_abs_residual": float(v.abs().max()), "bad_over_1e_6": int((v.abs() > 1e-6).sum())}
                  for k, v in residual.items()}
    accounting["final_equity_from_trade_pnl"] = {
        "max_abs_residual": max([abs(v) for v in final_equity_residuals] or [0.0]),
        "bad_over_1e_6": sum(abs(v) > 1e-6 for v in final_equity_residuals),
    }
    eq_complete = equity[equity["status"].eq("complete")].copy()
    eq_residual = eq_complete["total_equity"] - eq_complete["cash"] - eq_complete["market_value"]
    accounting["equity_cash_plus_market_value"] = {
        "max_abs_residual": float(eq_residual.abs().max()),
        "bad_over_1e_6": int((eq_residual.abs() > 1e-6).sum()),
    }

    trade_stats = {}
    for arm in ARMS:
        t = paired_closed[paired_closed["arm"].eq(arm)]
        trade_stats[arm] = {
            "closed": int(len(t)),
            "avg_trade_return_pct": mean(t["net_return_pct"]),
            "win_rate": float((t["net_return_pct"] > 0).mean()),
            "pop_rate": float(t["exit_reason"].eq("pop_sell").mean()),
            "expiry_rate": float(t["exit_reason"].eq("horizon_expired").mean()),
            "stop_rate": float(t["exit_reason"].eq("sl5_deep").mean()),
            "exit_counts": dict(Counter(t["exit_reason"])),
        }

    # 入选顺序从 qualified_pool 独立重排，且比较 archived decision 与原始 10:00 close。
    selection_mismatches = []
    entry_price_diffs = []
    for date in eligible_dates:
        pool = pd.read_csv(RUN / "qualified_pool" / f"{date}.csv", dtype={"code": str})
        if pool.empty:
            continue
        pool["gap"] = finite_series(pool, "gap")
        pool["entry_price"] = finite_series(pool, "entry_price")
        for arm in ARMS:
            expected = pool.sort_values(["gap", "code"], ascending=[arm == "gap_ascending", True]).head(4)
            actual = trades[(trades["entry_date"].astype(str) == date) & (trades["arm"] == arm)].sort_values("rank")
            if expected["code"].astype(str).tolist() != actual["code"].astype(str).tolist():
                selection_mismatches.append({"date": date, "arm": arm,
                                             "expected": expected["code"].tolist(),
                                             "actual": actual["code"].tolist()})
        for _, row in pool.iterrows():
            minute = read_minute(str(row["code"]))
            bars = [r for r in minute.get("rows") or []
                    if str(r.get("time") or "") == f"{date} 10:00:00"]
            if len(bars) == 1:
                close = float(bars[0]["close"])
                entry_price_diffs.append({"date": date, "code": str(row["code"]),
                                          "decision_entry_price": float(row["entry_price"]),
                                          "minute_1000_close": close,
                                          "diff": close - float(row["entry_price"]),
                                          "diff_pct": close / float(row["entry_price"]) - 1.0})
    large_entry_diffs = sorted([r for r in entry_price_diffs
                                if abs(r["diff"]) > max(0.01, abs(r["decision_entry_price"]) * 0.001)],
                               key=lambda r: abs(r["diff_pct"]), reverse=True)
    selected_keys = set(zip(trades[trades["entry_date"].astype(str).isin(eligible_set)]["entry_date"].astype(str),
                            trades[trades["entry_date"].astype(str).isin(eligible_set)]["code"].astype(str)))
    selected_entry_diffs = [r for r in entry_price_diffs if (r["date"], r["code"]) in selected_keys]
    selected_large_entry_diffs = [r for r in large_entry_diffs if (r["date"], r["code"]) in selected_keys]

    # 公司行动代理：事后复权日线 close / 原始 15:00 close 的比值在持有期是否突变。
    # 这只是交叉检查，不代替完整公司行动数据库或显式阻断闸门。
    adjustment_ratios = []
    unique_closed = paired_closed.drop_duplicates(["entry_date", "code"])
    for _, tr in unique_closed.iterrows():
        code = str(tr["code"])
        daily = {str(r.get("date"))[:10]: r for r in read_daily(code).get("rows") or []
                 if isinstance(r, dict)}
        minute_rows = read_minute(code).get("rows") or []
        raw_eod = {str(r.get("time"))[:10]: r for r in minute_rows
                   if str(r.get("time") or "")[11:16] == "15:00"}
        ratios = []
        for date in sorted(set(daily) & set(raw_eod)):
            if str(tr["entry_date"]) <= date <= str(tr["exit_date"]):
                try:
                    ratio = float(daily[date]["close"]) / float(raw_eod[date]["close"])
                    if math.isfinite(ratio) and ratio > 0:
                        ratios.append((date, ratio))
                except (KeyError, TypeError, ValueError, ZeroDivisionError):
                    pass
        if len(ratios) >= 2:
            changes = [abs(ratios[i][1] / ratios[i - 1][1] - 1.0) for i in range(1, len(ratios))]
            adjustment_ratios.append({"entry_date": str(tr["entry_date"]), "code": code,
                                      "exit_date": str(tr["exit_date"]), "n_ratio_days": len(ratios),
                                      "max_ratio_step": max(changes), "ratios": ratios})
    adjustment_flags = [r for r in adjustment_ratios if r["max_ratio_step"] > 0.005]

    # GM：同时统计显式 diff_class=unexplained 与 explained=false，避免计数器掩盖比较失败。
    gm_false_explained = []
    gm_unexplained_rows = []
    gm_status = {}
    for result in gm.get("results") or []:
        for arm, payload in (result.get("arms") or {}).items():
            gm_status[f"{result.get('date')}|{arm}"] = payload.get("gm_status")
            for family in ("selection_diff", "fill_diff", "exit_diff", "equity_diff"):
                for row in payload.get(family) or []:
                    item = {"date": result.get("date"), "arm": arm, "family": family,
                            "code": row.get("code"), "day": row.get("date"),
                            "diff_class": row.get("diff_class"), "note": row.get("note")}
                    if row.get("explained") is False:
                        gm_false_explained.append(item)
                    if "unexplained" in str(row.get("diff_class") or "").split("|"):
                        gm_unexplained_rows.append(item)

    # 修复版新增审计：直接从明细重算，不采用 summary 的计数。
    entry_audit_path = RUN / "entry_price_source_audit.csv"
    entry_official = pd.read_csv(entry_audit_path, keep_default_na=False, dtype=str) if entry_audit_path.exists() else pd.DataFrame()
    entry_audit_recalc = {"available": not entry_official.empty}
    if not entry_official.empty:
        decision_px = pd.to_numeric(entry_official["decision_entry_price"], errors="coerce")
        minute_px = pd.to_numeric(entry_official["tushare_1000_close"], errors="coerce")
        comparable = decision_px.gt(0) & minute_px.gt(0)
        abs_diff = (minute_px - decision_px).abs()
        rel_diff = abs_diff / decision_px.abs()
        within = (abs_diff <= 0.01) | (rel_diff <= 0.001)
        selected = entry_official["selected_any"].str.lower().eq("true")
        eligible = entry_official["date_status"].eq("eligible")
        reported_conflict = entry_official["source_conflict"].str.lower().eq("true")
        computed_conflict = comparable & ~within
        conflict_mismatch = reported_conflict.ne(computed_conflict)
        def _entry_counts(mask):
            return {
                "rows": int(mask.sum()),
                "comparable": int((mask & comparable).sum()),
                "unavailable": int((mask & ~comparable).sum()),
                "within_tolerance": int((mask & comparable & within).sum()),
                "source_conflict": int((mask & computed_conflict).sum()),
                "max_rel_diff": float(rel_diff[mask & comparable].max()) if bool((mask & comparable).any()) else None,
            }
        entry_audit_recalc = {
            "available": True,
            "all": _entry_counts(pd.Series(True, index=entry_official.index)),
            "selected_any": _entry_counts(selected),
            "eligible_dates": _entry_counts(eligible),
            "eligible_and_selected_any": _entry_counts(eligible & selected),
            "status_counts": dict(Counter(entry_official["status"])),
            "conflict_flag_mismatch_count": int(conflict_mismatch.sum()),
            "leading_zero_code_rows": int(entry_official["code"].str.match(r"^0\d{5}$").sum()),
        }

    ca_path = RUN / "corporate_action_audit.csv"
    ca_official = pd.read_csv(ca_path, keep_default_na=False, dtype=str) if ca_path.exists() else pd.DataFrame()
    ca_recalc = {"available": not ca_official.empty}
    if not ca_official.empty:
        checked_days = pd.to_numeric(ca_official["checked_days"], errors="coerce").fillna(0)
        total_days = pd.to_numeric(ca_official["total_days"], errors="coerce").fillna(0)
        status_counts = dict(Counter(ca_official["corporate_action_status"]))
        ca_recalc = {
            "available": True,
            "rows": int(len(ca_official)),
            "status_counts": status_counts,
            "status_sum": int(sum(status_counts.values())),
            "closed_by_status": dict(Counter(ca_official.loc[ca_official["round_trip_status"].eq("closed_data_complete"), "corporate_action_status"])),
            "not_checked_rows": ca_official.loc[ca_official["corporate_action_status"].eq("not_checked")].to_dict("records"),
            "covered_day_observations": int(checked_days.sum()),
            "unverified_day_observations": int((total_days - checked_days).clip(lower=0).sum()),
            "partial_or_unavailable_closed_rows": ca_official.loc[
                ca_official["round_trip_status"].eq("closed_data_complete")
                & ca_official["corporate_action_status"].ne("verified")].to_dict("records"),
        }

    sensitivity_path = RUN / "price_source_sensitivity.json"
    sensitivity_reported = json.loads(sensitivity_path.read_text(encoding="utf-8-sig")) if sensitivity_path.exists() else {}
    s_trades_path = RUN / "price_source_sensitivity_trades.csv"
    s_paired_path = RUN / "price_source_sensitivity_paired_cohort_returns.csv"
    s_equity_path = RUN / "price_source_sensitivity_cohort_daily_equity.csv"
    s_audit_path = RUN / "price_source_sensitivity_daily_data_audit.csv"
    sensitivity_artifacts = {
        "reported_summary": sensitivity_reported,
        "trades_detail_exists": s_trades_path.exists(),
        "paired_returns_detail_exists": s_paired_path.exists(),
        "equity_detail_exists": s_equity_path.exists(),
        "daily_audit_detail_exists": s_audit_path.exists(),
        "independent_recalculation_status": "blocked_missing_official_trade_and_paired_detail",
    }
    if all(p.exists() for p in (s_trades_path, s_paired_path, s_equity_path, s_audit_path)):
        s_trades = pd.read_csv(s_trades_path, keep_default_na=False, dtype=str)
        s_paired = pd.read_csv(s_paired_path, keep_default_na=False, dtype=str)
        s_equity = pd.read_csv(s_equity_path, keep_default_na=False, dtype=str)
        s_audit = pd.read_csv(s_audit_path, keep_default_na=False, dtype=str)
        for col in ("qty", "entry_price", "prev_close", "gap", "entry_minute_close",
                    "buy_notional", "entry_fee", "exit_price", "sell_notional",
                    "sell_fee", "cash_proceeds", "net_pnl", "net_return_pct"):
            s_trades[col] = finite_series(s_trades, col)
        for col in ("cash", "market_value", "total_equity"):
            s_equity[col] = finite_series(s_equity, col)
        s_dates = s_paired["entry_date"].astype(str).tolist()
        s_closed = s_trades[s_trades["round_trip_status"].eq("closed_data_complete")].copy()
        s_pc = s_closed[s_closed["entry_date"].astype(str).isin(set(s_dates))].copy()
        s_returns = {d: {} for d in s_dates}
        s_equity_residuals = []
        s_mdds = {arm: {} for arm in ARMS}
        for d in s_dates:
            for arm in ARMS:
                pnl = s_pc[(s_pc["entry_date"].astype(str) == d) & (s_pc["arm"] == arm)]["net_pnl"].sum()
                s_returns[d][arm] = float(pnl) / STARTING_CASH
                er = s_equity[(s_equity["entry_date"].astype(str) == d) & (s_equity["arm"] == arm)].sort_values("date")
                if len(er):
                    s_equity_residuals.append(float(er.iloc[-1]["total_equity"]) - (STARTING_CASH + float(pnl)))
                    s_mdds[arm][d] = max_drawdown_with_start(er["total_equity"].tolist())
        s_deltas = [s_returns[d]["gap_ascending"] - s_returns[d]["gap_descending"] for d in s_dates]
        s_residual = {
            "buy_notional": s_closed["buy_notional"] - s_closed["qty"] * s_closed["entry_price"],
            "buy_fee": s_closed["entry_fee"] - s_closed["buy_notional"] * FEE_BUY,
            "sell_notional": s_closed["sell_notional"] - s_closed["qty"] * s_closed["exit_price"],
            "sell_fee": s_closed["sell_fee"] - s_closed["sell_notional"] * FEE_SELL,
            "cash_proceeds": s_closed["cash_proceeds"] - (s_closed["sell_notional"] - s_closed["sell_fee"]),
            "net_pnl": s_closed["net_pnl"] - (s_closed["cash_proceeds"] - s_closed["buy_notional"] - s_closed["entry_fee"]),
        }
        s_accounting = {k: {"max_abs_residual": float(v.abs().max()), "bad_over_1e_6": int((v.abs() > 1e-6).sum())}
                        for k, v in s_residual.items()}
        s_accounting["final_equity_from_trade_pnl"] = {
            "max_abs_residual": max([abs(v) for v in s_equity_residuals] or [0.0]),
            "bad_over_1e_6": sum(abs(v) > 1e-6 for v in s_equity_residuals),
        }
        s_eq_complete = s_equity[s_equity["status"].eq("complete")]
        s_eq_residual = s_eq_complete["total_equity"] - s_eq_complete["cash"] - s_eq_complete["market_value"]
        s_accounting["equity_cash_plus_market_value"] = {
            "max_abs_residual": float(s_eq_residual.abs().max()),
            "bad_over_1e_6": int((s_eq_residual.abs() > 1e-6).sum()),
        }
        entry_gap_residual = (s_closed["gap"] - (s_closed["entry_price"] / s_closed["prev_close"] - 1.0)).abs()
        entry_minute_residual = (s_closed["entry_price"] - s_closed["entry_minute_close"]).abs()
        main_eligible_missing = sorted(set(eligible_dates) - set(s_dates))
        blocked_main_eligible = s_audit[s_audit["date"].astype(str).isin(main_eligible_missing)][
            ["date", "status", "final_reasons"]].to_dict("records")
        s_recalculated = {
            "n_paired_days": len(s_dates),
            "paired_dates": s_dates,
            "closed_round_trips_asc": int((s_pc["arm"] == "gap_ascending").sum()),
            "closed_round_trips_desc": int((s_pc["arm"] == "gap_descending").sum()),
            "mean_delta_final": mean(s_deltas),
            "median_delta_final": median(s_deltas),
            "paired_t": paired_t(s_deltas),
            "asc_mean_return": mean([s_returns[d]["gap_ascending"] for d in s_dates]),
            "desc_mean_return": mean([s_returns[d]["gap_descending"] for d in s_dates]),
            "asc_max_cohort_mdd": max(s_mdds["gap_ascending"].values(), default=None),
            "desc_max_cohort_mdd": max(s_mdds["gap_descending"].values(), default=None),
        }
        sensitivity_artifacts.update({
            "independent_recalculation_status": "completed",
            **s_recalculated,
            "accounting": s_accounting,
            "entry_price_source_counts": dict(Counter(s_closed["entry_price_source"])),
            "entry_gap_max_abs_residual": float(entry_gap_residual.max()),
            "entry_minute_max_abs_residual": float(entry_minute_residual.max()),
            "main_eligible_dates_excluded": main_eligible_missing,
            "main_eligible_exclusion_detail": blocked_main_eligible,
            "reported_minus_recalculated": {
                key: (float(sensitivity_reported[key]) - float(s_recalculated[key]))
                for key in ("mean_delta_final", "median_delta_final", "paired_t",
                            "asc_mean_return", "desc_mean_return")
                if key in sensitivity_reported
            },
            "detail_files_complete": True,
        })

    result = {
        "run_id": args.run_id,
        "method": "independent pandas recalculation from official CSV/JSON; no project metric functions",
        "sample": {
            "audit_rows": int(len(audit)),
            "status_counts": dict(Counter(audit["status"])),
            "eligible_days": int(len(eligible_dates)),
            "active_days": int(len(active_dates)),
            "zero_trade_dates_counted_in_paired": zero_trade_dates,
            "closed_asc": int((paired_closed["arm"] == "gap_ascending").sum()),
            "closed_desc": int((paired_closed["arm"] == "gap_descending").sum()),
            "exclusion_rows": int(len(exclusions)),
            "exclusion_stage_counts": dict(Counter(exclusions["stage"])),
        },
        "main_recalculation": {
            "mean_delta_final": mean(deltas),
            "median_delta_final": median(deltas),
            "paired_t": paired_t(deltas),
            "asc_mean_return": mean([reconstructed_returns[d]["gap_ascending"] for d in eligible_dates]),
            "desc_mean_return": mean([reconstructed_returns[d]["gap_descending"] for d in eligible_dates]),
            "mean_delta_active_days_only_diagnostic": mean(active_deltas),
            "median_delta_active_days_only_diagnostic": median(active_deltas),
            "cost_scenarios": cost,
            "mean_delta_after_remove_max": mean(sorted(deltas)[:-1]),
            "worst_daily_delta": min(r["delta_day"] for r in all_day_deltas),
            "reported_asc_max_cohort_mdd": float(paired["asc_mdd"].max()),
            "reported_desc_max_cohort_mdd": float(paired["desc_mdd"].max()),
            "corrected_asc_max_cohort_mdd_including_start": asc_mdd,
            "corrected_desc_max_cohort_mdd_including_start": desc_mdd,
            "corrected_asc_mdd_date": asc_mdd_date,
            "corrected_desc_mdd_date": desc_mdd_date,
            "corrected_mdd_asc_minus_desc": asc_mdd - desc_mdd,
            "max_single_cohort_mdd_understatement": max(mdd_reported_diff),
            "g2_mdd_condition_with_corrected_values": bool(asc_mdd > desc_mdd + 0.005),
        },
        "time_slices": slices,
        "trade_stats": trade_stats,
        "accounting": accounting,
        "selection_mismatches": selection_mismatches,
        "entry_price_crosscheck": {
            "pool_rows_with_minute_1000": len(entry_price_diffs),
            "large_diff_count_over_0p1pct": len(large_entry_diffs),
            "large_diffs": large_entry_diffs,
            "max_abs_diff_pct": max([abs(r["diff_pct"]) for r in entry_price_diffs] or [0.0]),
            "selected_rows_with_minute_1000": len(selected_entry_diffs),
            "selected_large_diff_count_over_0p1pct": len(selected_large_entry_diffs),
            "selected_large_diffs": selected_large_entry_diffs,
            "selected_max_abs_diff_pct": max([abs(r["diff_pct"]) for r in selected_entry_diffs] or [0.0]),
        },
        "corporate_action_proxy": {
            "unique_trades_with_at_least_2_ratio_days": len(adjustment_ratios),
            "unique_closed_trades": int(len(unique_closed)),
            "flags_over_0p5pct_ratio_step": adjustment_flags,
            "note": "复权日线/原始15:00价格比值交叉检查；不是完整公司行动闸门。",
        },
        "gm_crosscheck": {
            "reported_unexplained_count": gm.get("unexplained_count"),
            "actual_unexplained_class_rows": gm_unexplained_rows,
            "explained_false_rows": gm_false_explained,
            "gm_run_status": gm_status,
        },
        "entry_price_source_audit_recalculation": entry_audit_recalc,
        "corporate_action_audit_recalculation": ca_recalc,
        "price_source_sensitivity_audit": sensitivity_artifacts,
        "reported_metrics_for_comparison": {
            "mean_delta_final": metrics_reported.get("mean_delta_final"),
            "asc_max_cohort_mdd": metrics_reported.get("asc_max_cohort_mdd"),
            "desc_max_cohort_mdd": metrics_reported.get("desc_max_cohort_mdd"),
        },
    }
    (OUT / "recalculation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8")
    concise = {
        "output": str(OUT / "recalculation.json"),
        "sample": result["sample"],
        "main_recalculation": result["main_recalculation"],
        "time_slices": result["time_slices"],
        "accounting": accounting,
        "entry_price_crosscheck": {k: v for k, v in result["entry_price_crosscheck"].items()
                                   if k not in ("large_diffs", "selected_large_diffs")},
        "selected_large_entry_diffs": selected_large_entry_diffs,
        "corporate_action_proxy": result["corporate_action_proxy"],
        "gm_false_explained_count": len(gm_false_explained),
        "gm_status": gm_status,
        "entry_price_source_audit_recalculation": entry_audit_recalc,
        "corporate_action_audit_recalculation": ca_recalc,
        "price_source_sensitivity_audit": sensitivity_artifacts,
    }
    print(json.dumps(concise, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
