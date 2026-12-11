#!/usr/bin/env python3
"""hot_C臂研究员_W50：真实 hot 入场批次的离线 A/C 配对研究。

A = 生产实际卖出成交（多腿 VWAP、实际费用）。
C = 同一入场批次在下一 probe 交易日 10:00 无条件按 final probe 参考价卖出。

只读本地生产痕迹与缓存；不联网、不交易、不导入生产交易模块。输出仅写入
 t_io/validation/osc_hot_c_arm_w50/ 下的四个规定文件。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

RESEARCH_ID = "hot_C臂研究员_W50"
SCHEMA_VERSION = "1.0"
HOT_TEMP_EXCLUSIVE = 60.0
FEE_FLOOR_RMB = 5.0
FEE_EPS = 1e-8
ENTRY_PRICE_ROUNDING_TOL = 0.00005001
FULL_MORNING_N_BARS = 30
OUTPUT_REL = Path("t_io/validation/osc_hot_c_arm_w50")
STATE_REL = Path("t_io/state/weak_strong_book")

# Student t 双侧 95% 临界值；df>30 时使用正态近似并在方法中披露。
T95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
    6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
    11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
    16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086,
    21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060,
    26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
}


def num(value: Any) -> float | None:
    """只接受有限数值；bool 不视为数值。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def mean(values: Sequence[float]) -> float | None:
    return statistics.mean(values) if values else None


def median(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None


def paired_ci(values: Sequence[float]) -> list[float] | None:
    """逐批配对差均值的 95% CI；n<2 或零方差严格返回 NA。"""
    if len(values) < 2:
        return None
    sd = statistics.stdev(values)
    if math.isclose(sd, 0.0, abs_tol=1e-15):
        return None
    df = len(values) - 1
    critical = T95.get(df, 1.96)
    half_width = critical * sd / math.sqrt(len(values))
    center = statistics.mean(values)
    return [center - half_width, center + half_width]


def estimate_sell_fee(gross: float, rate: float) -> float:
    """GM 样本费用计划推断：max(5 元, rate*gross)，不是券商费用拆分。"""
    return max(FEE_FLOOR_RMB, gross * rate)


def temperature_class(temp: float | None) -> str:
    if temp is None:
        return "temp_unavailable"
    return "hot" if temp > HOT_TEMP_EXCLUSIVE else "non_hot"


def _date_from_name(path: Path, prefix: str) -> str:
    match = re.search(r"(\d{4}-\d{2}-\d{2})", path.name[len(prefix):])
    if not match:
        raise ValueError(f"无法从文件名解析日期: {path}")
    return match.group(1)


def build_buy_batches(fill_docs: Sequence[tuple[Path, Mapping[str, Any]]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """仅取顶层 buys 的实际成交，按 (entry_date, code) 聚合真实批次。"""
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    issues: list[dict[str, Any]] = []
    for path, doc in fill_docs:
        date = str(doc.get("date") or _date_from_name(path, "fills_"))
        for ordinal, rec in enumerate(doc.get("buys") or []):
            qty = num(rec.get("filled_qty"))
            if qty is None or qty <= 0:
                continue
            code = str(rec.get("code") or "")
            price = num(rec.get("filled_price"))
            if not code or price is None or price <= 0:
                issues.append({"kind": "invalid_actual_buy", "source": str(path), "ordinal": ordinal})
                continue
            key = (date, code)
            batch = grouped.setdefault(key, {
                "batch_id": f"{date}_{code}", "entry_date": date, "code": code,
                "qty": 0.0, "entry_gross": 0.0, "entry_fee_parts": [],
                "order_ids": [], "intent_ids": [], "buy_sources": [],
            })
            batch["qty"] += qty
            batch["entry_gross"] += qty * price
            batch["entry_fee_parts"].append(num(rec.get("fee_actual")))
            if rec.get("order_id"):
                batch["order_ids"].append(str(rec["order_id"]))
            if rec.get("intent_id"):
                batch["intent_ids"].append(str(rec["intent_id"]))
            batch["buy_sources"].append(str(path))
            expected_notional = num(rec.get("filled_notional"))
            if expected_notional is not None and abs(expected_notional - qty * price) > 0.01:
                issues.append({
                    "kind": "buy_notional_mismatch", "batch_id": batch["batch_id"],
                    "recorded": expected_notional, "qty_x_vwap": qty * price,
                })
    batches: list[dict[str, Any]] = []
    for key in sorted(grouped):
        batch = grouped[key]
        batch["entry_vwap"] = batch["entry_gross"] / batch["qty"]
        parts = batch.pop("entry_fee_parts")
        batch["entry_fee_actual"] = sum(parts) if all(v is not None for v in parts) else None
        if batch["entry_fee_actual"] is None:
            issues.append({"kind": "missing_entry_fee", "batch_id": batch["batch_id"]})
        batches.append(batch)
    return batches, issues


def collect_snapshots(position_doc: Mapping[str, Any], sell_docs: Sequence[tuple[Path, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    snapshots: list[dict[str, Any]] = []
    for section in ("open", "closed"):
        for code, rec in (position_doc.get(section) or {}).items():
            snapshots.append({**rec, "code": str(code), "snapshot_source": f"positions.{section}"})
    for path, doc in sell_docs:
        for code, rec in (doc.get("book_open") or {}).items():
            snapshots.append({**rec, "code": str(code), "snapshot_source": str(path)})
    return snapshots


def _direct_temp_candidates(batch: Mapping[str, Any], snapshots: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    candidates = []
    for rec in snapshots:
        if str(rec.get("code")) != str(batch["code"]):
            continue
        if rec.get("entry_date") != batch["entry_date"]:
            continue
        if num(rec.get("qty")) != num(batch["qty"]):
            continue
        rec_price = num(rec.get("entry_price"))
        if rec_price is None or abs(rec_price - batch["entry_vwap"]) > ENTRY_PRICE_ROUNDING_TOL:
            continue
        if num(rec.get("temp")) is None:
            continue
        candidates.append(rec)
    return candidates


def resolve_temperatures(batches: Sequence[Mapping[str, Any]], snapshots: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """直接快照优先；跨日加仓只可由同日其他代码的一致直接温度见证。"""
    resolved = [dict(batch) for batch in batches]
    direct_by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for batch in resolved:
        candidates = _direct_temp_candidates(batch, snapshots)
        temps = {round(num(rec["temp"]), 8) for rec in candidates}  # type: ignore[arg-type]
        batch["temp_snapshot_count"] = len(candidates)
        batch["temp_witness_codes"] = ""
        if len(temps) == 1:
            batch["temp"] = next(iter(temps))
            batch["temp_source"] = "direct_entry_snapshot"
            direct_by_date[batch["entry_date"]].append(batch)
        elif len(temps) > 1:
            batch["temp"] = None
            batch["temp_source"] = "conflicting_direct_snapshots"
            batch["temp_resolution_error"] = "conflicting_direct_temp"
        else:
            batch["temp"] = None
            batch["temp_source"] = "temp_unavailable"
    for batch in resolved:
        if batch.get("temp") is not None or batch.get("temp_resolution_error"):
            continue
        witnesses = [w for w in direct_by_date.get(batch["entry_date"], []) if w["code"] != batch["code"]]
        temps = {round(w["temp"], 8) for w in witnesses}
        if len(temps) == 1 and witnesses:
            batch["temp"] = next(iter(temps))
            batch["temp_source"] = "same_day_direct_temp_witness"
            batch["temp_witness_codes"] = ";".join(sorted({w["code"] for w in witnesses}))
        batch["temp_class"] = temperature_class(batch.get("temp"))
    for batch in resolved:
        batch["temp_class"] = temperature_class(batch.get("temp"))
    return resolved


def collect_sell_legs(sell_docs: Sequence[tuple[Path, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    legs: list[dict[str, Any]] = []
    for path, doc in sell_docs:
        date = str(doc.get("date") or _date_from_name(path, "sells_"))
        for ordinal, rec in enumerate(doc.get("sells") or []):
            qty = num(rec.get("filled_qty"))
            price = num(rec.get("filled_price"))
            if qty is None or qty <= 0 or price is None or price <= 0:
                continue
            legs.append({
                "code": str(rec.get("code") or ""), "entry_date": rec.get("entry_date"),
                "exit_date": date, "qty": qty, "price": price, "gross": qty * price,
                "fee_actual": num(rec.get("fee_actual")), "reason": rec.get("reason"),
                "order_id": rec.get("order_id"), "source": str(path), "ordinal": ordinal,
            })
    return legs


def aggregate_sell_legs(legs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """按真实数量聚合多腿卖出；费用有任何缺失即 NA，不按零处理。"""
    qty = sum(float(leg["qty"]) for leg in legs)
    gross = sum(float(leg["gross"]) for leg in legs)
    fee_parts = [num(leg.get("fee_actual")) for leg in legs]
    fee = sum(fee_parts) if legs and all(v is not None for v in fee_parts) else None
    nonfloor = [leg for leg, fee_part in zip(legs, fee_parts)
                if fee_part is not None and fee_part > FEE_FLOOR_RMB + FEE_EPS]
    nonfloor_gross = sum(float(leg["gross"]) for leg in nonfloor)
    nonfloor_fee = sum(float(leg["fee_actual"]) for leg in nonfloor)
    rates = [float(leg["fee_actual"]) / float(leg["gross"]) for leg in nonfloor]
    return {
        "qty": qty,
        "gross": gross,
        "vwap": gross / qty if qty > 0 else None,
        "fee_actual": fee,
        "fee_floor_applied": (any(v <= FEE_FLOOR_RMB + FEE_EPS for v in fee_parts)
                              if legs and all(v is not None for v in fee_parts) else None),
        "nonfloor_gross": nonfloor_gross,
        "nonfloor_fee": nonfloor_fee,
        "nonfloor_rates": rates,
        "exit_date": max((str(leg["exit_date"]) for leg in legs), default=None),
        "reasons": sorted({str(leg.get("reason") or "unknown") for leg in legs}),
        "leg_count": len(legs),
    }


def infer_common_sell_rate(legs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """辨认全体非最低实收费的共同费率；离群无法辨认时返回 rate=None。"""
    rates = []
    for leg in legs:
        fee = num(leg.get("fee_actual"))
        gross = num(leg.get("gross"))
        if fee is not None and gross is not None and gross > 0 and fee > FEE_FLOOR_RMB + FEE_EPS:
            rates.append(fee / gross)
    if not rates:
        return {"rate": None, "recognized": False, "n": 0, "reason": "no_non_floor_actual_sell"}
    center = statistics.median(rates)
    tolerance = max(1e-8, center * 0.001)  # 0.1% 相对容差，仅容纳成交回报舍入。
    recognized = all(abs(rate - center) <= tolerance for rate in rates)
    return {
        "rate": center if recognized else None,
        "recognized": recognized,
        "n": len(rates),
        "min_observed_rate": min(rates),
        "max_observed_rate": max(rates),
        "tolerance": tolerance,
        "reason": None if recognized else "non_floor_rates_not_common",
    }


def select_probe(probe_docs: Sequence[tuple[Path, Mapping[str, Any]]], batch: Mapping[str, Any]) -> dict[str, Any]:
    """D+1 由 probe 文件日期集合决定，随后严格校验 final/行/数量/价格/cutoff。"""
    dated = sorted(((str(doc.get("date") or _date_from_name(path, "preplace_probe_")), path, doc)
                    for path, doc in probe_docs), key=lambda item: item[0])
    later = [item for item in dated if item[0] > str(batch["entry_date"])]
    if not later:
        return {"status": "d1_horizon_pending", "d1_date": None, "row": None, "doc": None, "path": None}
    d1_date, path, doc = later[0]
    base = {"d1_date": d1_date, "row": None, "doc": doc, "path": path}
    if doc.get("phase") != "final":
        return {**base, "status": "d1_non_final"}
    rows = [row for row in (doc.get("rows") or [])
            if str(row.get("code")) == str(batch["code"])
            and row.get("entry_date") == batch["entry_date"]
            and num(row.get("qty")) == num(batch["qty"])]
    if not rows:
        return {**base, "status": "d1_missing_row"}
    if len(rows) != 1:
        return {**base, "status": "d1_duplicate_row"}
    row = rows[0]
    cutoff = str(doc.get("cutoff") or "")
    if not cutoff.startswith(d1_date) or cutoff[11:16] != "10:00":
        return {**base, "status": "d1_bad_cutoff", "row": row}
    price = num(row.get("px_10am_ref"))
    n_bars = num(row.get("n_bars"))
    if price is None or price <= 0:
        return {**base, "status": "d1_missing_price", "row": row}
    if n_bars is None or n_bars <= 0:
        return {**base, "status": "d1_missing_bars", "row": row}
    return {**base, "status": "ok", "row": row}


def compute_economics(batch: Mapping[str, Any], actual: Mapping[str, Any], c_price: float,
                      c_rate: float | None) -> dict[str, Any]:
    """统一金额与收益率口径；任何必要费用缺失都保留 NA。"""
    result: dict[str, Any] = {
        "entry_cost": None, "c_gross": None, "c_sell_fee_rate_est": c_rate,
        "c_sell_fee_est": None, "c_sell_fee_floor_applied": None,
        "a_net_rmb": None, "c_net_rmb": None, "a_net_return": None,
        "c_net_return": None, "delta_net_rmb": None, "delta_pp": None,
    }
    entry_fee = num(batch.get("entry_fee_actual"))
    entry_gross = num(batch.get("entry_gross"))
    qty = num(batch.get("qty"))
    if entry_fee is not None and entry_gross is not None:
        result["entry_cost"] = entry_gross + entry_fee
    if qty is not None:
        result["c_gross"] = qty * c_price
        if c_rate is not None:
            raw_fee = result["c_gross"] * c_rate
            result["c_sell_fee_est"] = estimate_sell_fee(result["c_gross"], c_rate)
            result["c_sell_fee_floor_applied"] = raw_fee < FEE_FLOOR_RMB - FEE_EPS
    cost = result["entry_cost"]
    a_fee = num(actual.get("fee_actual"))
    a_gross = num(actual.get("gross"))
    if cost is not None and a_fee is not None and a_gross is not None:
        result["a_net_rmb"] = a_gross - a_fee - cost
        result["a_net_return"] = result["a_net_rmb"] / cost
    if cost is not None and result["c_sell_fee_est"] is not None:
        result["c_net_rmb"] = result["c_gross"] - result["c_sell_fee_est"] - cost
        result["c_net_return"] = result["c_net_rmb"] / cost
    if result["a_net_rmb"] is not None and result["c_net_rmb"] is not None:
        result["delta_net_rmb"] = result["c_net_rmb"] - result["a_net_rmb"]
        result["delta_pp"] = (result["c_net_return"] - result["a_net_return"]) * 100.0
    return result


def reconcile_intent(batch: Mapping[str, Any], intents: Sequence[Mapping[str, Any]]) -> tuple[str, dict[str, Any]]:
    matches = [rec for rec in intents if rec.get("date") == batch["entry_date"]
               and str(rec.get("code")) == str(batch["code"])
               and str(rec.get("side") or "BUY").upper() == "BUY"]
    if not matches:
        return "intent_missing", {"batch_id": batch["batch_id"], "kind": "intent_missing"}
    qty = sum(num(rec.get("filled_qty")) or 0.0 for rec in matches)
    gross = sum((num(rec.get("filled_qty")) or 0.0) * (num(rec.get("filled_price")) or 0.0)
                for rec in matches)
    vwap = gross / qty if qty > 0 else None
    fees = [num(rec.get("fee_actual")) for rec in matches]
    fee = sum(fees) if all(v is not None for v in fees) else None
    mismatches = []
    if qty != batch["qty"]:
        mismatches.append("qty")
    if vwap is None or abs(vwap - batch["entry_vwap"]) > ENTRY_PRICE_ROUNDING_TOL:
        mismatches.append("vwap")
    if fee is None or batch["entry_fee_actual"] is None or abs(fee - batch["entry_fee_actual"]) > 0.01:
        mismatches.append("fee")
    intent_order_ids = {str(rec.get("order_id")) for rec in matches if rec.get("order_id")}
    if intent_order_ids and not intent_order_ids.intersection(batch.get("order_ids") or []):
        mismatches.append("order_id")
    status = "matched" if not mismatches else "mismatch:" + ",".join(mismatches)
    detail = {"batch_id": batch["batch_id"], "kind": status, "intent_qty": qty,
              "intent_vwap": vwap, "intent_fee": fee}
    return status, detail


def _c_fee_rate(actual: Mapping[str, Any], global_rate: float | None) -> tuple[float | None, str]:
    rates = [float(v) for v in actual.get("nonfloor_rates") or []]
    if rates:
        rate = float(actual["nonfloor_fee"]) / float(actual["nonfloor_gross"])
        tolerance = max(1e-8, rate * 0.001)
        if all(abs(item - rate) <= tolerance for item in rates):
            return rate, "batch_A_non_floor_actual_sell"
        return None, "unresolved_batch_non_floor_rates"
    if global_rate is not None:
        return global_rate, "global_actual_non_floor_sell"
    return None, "unresolved_c_sell_fee_rate"


def build_hot_trade(batch: Mapping[str, Any], sell_legs: Sequence[Mapping[str, Any]],
                    probe_docs: Sequence[tuple[Path, Mapping[str, Any]]],
                    global_rate: float | None) -> dict[str, Any]:
    legs = [leg for leg in sell_legs if leg["code"] == batch["code"]
            and leg.get("entry_date") == batch["entry_date"]]
    actual = aggregate_sell_legs(legs)
    probe = select_probe(probe_docs, batch)
    trade = dict(batch)
    trade.update({
        "status": "excluded", "exclusion_reason": None, "group": None,
        "a_exit_date": actual["exit_date"], "a_exit_qty": actual["qty"],
        "a_exit_vwap": actual["vwap"], "a_exit_gross": actual["gross"],
        "a_sell_fee_actual": actual["fee_actual"],
        "a_sell_fee_floor_applied": actual["fee_floor_applied"],
        "a_exit_reasons": ";".join(actual["reasons"]), "a_sell_leg_count": len(legs),
        "d1_date": probe["d1_date"], "probe_phase": (probe["doc"] or {}).get("phase"),
        "probe_cutoff": (probe["doc"] or {}).get("cutoff"),
        "probe_n_bars": (probe["row"] or {}).get("n_bars"),
        "probe_coverage_status": None, "c_px_10am": None,
        "c_sell_fee_rate_source": None,
        "entry_cost": batch["entry_gross"] + batch["entry_fee_actual"]
            if batch.get("entry_fee_actual") is not None else None,
    })
    if actual["vwap"] is None or actual["qty"] != batch["qty"]:
        if probe["status"] == "d1_horizon_pending":
            trade["status"] = "censored_open"
            trade["exclusion_reason"] = "d1_horizon_pending"
        else:
            trade["exclusion_reason"] = "a_not_fully_settled_or_qty_mismatch"
        return trade
    if batch.get("entry_fee_actual") is None:
        trade["exclusion_reason"] = "missing_entry_fee"
        return trade
    if actual["fee_actual"] is None:
        trade["exclusion_reason"] = "missing_a_sell_fee"
        return trade
    if probe["status"] != "ok":
        trade["exclusion_reason"] = ("d1_file_missing" if probe["status"] == "d1_horizon_pending"
                                      else probe["status"])
        return trade
    row = probe["row"]
    c_price = float(row["px_10am_ref"])
    c_rate, rate_source = _c_fee_rate(actual, global_rate)
    trade["c_sell_fee_rate_source"] = rate_source
    if c_rate is None:
        trade["exclusion_reason"] = "unresolved_c_sell_fee_rate"
        return trade
    trade["c_px_10am"] = c_price
    trade["probe_n_bars"] = num(row.get("n_bars"))
    trade["probe_coverage_status"] = ("full_observed_n_bars_30"
                                      if trade["probe_n_bars"] >= FULL_MORNING_N_BARS
                                      else "incomplete_morning_coverage_n_bars_lt_30")
    trade.update(compute_economics(batch, actual, c_price, c_rate))
    if trade["delta_net_rmb"] is None:
        trade["exclusion_reason"] = "economics_NA"
        return trade
    trade["status"] = "settled"
    trade["group"] = "pop" if actual["reasons"] == ["pop_sell"] else "non_pop"
    return trade


def summarize(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """人民币合计、逐批等权、资金加权三种口径分开报告。"""
    n = len(records)
    empty: dict[str, Any] = {"n": 0, "entry_date_n": 0}
    if not records:
        return empty
    a_rmb = [float(rec["a_net_rmb"]) for rec in records]
    c_rmb = [float(rec["c_net_rmb"]) for rec in records]
    delta_rmb = [float(rec["delta_net_rmb"]) for rec in records]
    a_ret = [float(rec["a_net_return"]) for rec in records]
    c_ret = [float(rec["c_net_return"]) for rec in records]
    delta_pp = [float(rec["delta_pp"]) for rec in records]
    costs = [float(rec["entry_cost"]) for rec in records]
    total_cost = sum(costs)
    dates = sorted({str(rec["entry_date"]) for rec in records})
    date_means = [statistics.mean([float(rec["delta_pp"]) for rec in records if rec["entry_date"] == date])
                  for date in dates]
    return {
        "n": n,
        "entry_date_n": len(dates),
        "entry_dates": dates,
        "a_net_rmb_sum": sum(a_rmb), "c_net_rmb_sum": sum(c_rmb),
        "delta_net_rmb_sum": sum(delta_rmb),
        "a_net_rmb_mean": mean(a_rmb), "c_net_rmb_mean": mean(c_rmb),
        "delta_net_rmb_mean": mean(delta_rmb), "delta_net_rmb_median": median(delta_rmb),
        "a_net_return_mean": mean(a_ret), "c_net_return_mean": mean(c_ret),
        "delta_pp_mean": mean(delta_pp), "delta_pp_median": median(delta_pp),
        "a_pooled_return": sum(a_rmb) / total_cost,
        "c_pooled_return": sum(c_rmb) / total_cost,
        "delta_pooled_pp": (sum(c_rmb) - sum(a_rmb)) / total_cost * 100.0,
        "improved_count": sum(value > 0 for value in delta_rmb),
        "improved_share": sum(value > 0 for value in delta_rmb) / n,
        "delta_pp_ci95": paired_ci(delta_pp),
        "delta_net_rmb_ci95": paired_ci(delta_rmb),
        "entry_date_cluster_delta_pp_mean": mean(date_means),
        "entry_date_cluster_delta_pp_ci95": paired_ci(date_means),
    }


class Loader:
    """只读 JSON、记录 hash 与内嵌 asof；不写输入文件。"""

    def __init__(self, root: Path):
        self.root = root
        self.cache: dict[Path, Any] = {}
        self.manifest: dict[str, dict[str, Any]] = {}
        self.times: list[str] = []

    def _register(self, path: Path, role: str) -> None:
        rel = path.resolve().relative_to(self.root.resolve()).as_posix()
        raw = path.read_bytes()
        self.manifest[rel] = {"path": rel, "sha256": hashlib.sha256(raw).hexdigest(),
                              "bytes": len(raw), "role": role}

    @staticmethod
    def _embedded_time(doc: Mapping[str, Any]) -> Iterable[str]:
        for key in ("updated_at", "generated_at", "saved_at", "finished_at"):
            value = doc.get(key)
            if isinstance(value, str):
                match = re.search(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2})?", value)
                if match:
                    yield match.group(0).replace("T", " ")

    def json(self, path: Path, role: str) -> Any:
        path = path.resolve()
        if path not in self.cache:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
            self.cache[path] = doc
            self._register(path, role)
            if isinstance(doc, Mapping):
                self.times.extend(self._embedded_time(doc))
        return self.cache[path]

    def hash_only(self, path: Path, role: str) -> None:
        if path.exists():
            self._register(path.resolve(), role)

    def asof(self) -> str | None:
        if not self.times:
            return None
        return max(self.times, key=lambda value: datetime.fromisoformat(value))


def minute_crosscheck(loader: Loader, code: str, d1_date: str | None,
                      probe_price: float | None) -> dict[str, Any]:
    empty = {"crosscheck_status": "crosscheck_unavailable", "minute_10am_close": None,
             "minute_10am_volume": None, "crosscheck_difference": None}
    if not d1_date or probe_price is None:
        return empty
    suffix = "SZ" if code.startswith(("0", "3")) else "SH"
    path = loader.root / "t_io/cache/tushare_mins" / f"{code}.{suffix}_5min.json"
    if not path.exists():
        return empty
    doc = loader.json(path, "independent_5min_crosscheck")
    target = f"{d1_date} 10:00:00"
    rows = [row for row in (doc.get("rows") or []) if row.get("time") == target]
    if len(rows) != 1:
        return empty
    close = num(rows[0].get("close"))
    volume = num(rows[0].get("volume"))
    if close is None:
        return empty
    difference = close - probe_price
    status = "crosscheck_match" if abs(difference) <= 0.0001 else "crosscheck_difference"
    if volume is None or volume <= 0:
        status = "crosscheck_zero_or_missing_volume"
    return {"crosscheck_status": status, "minute_10am_close": close,
            "minute_10am_volume": volume, "crosscheck_difference": difference}


def daily_qc(loader: Loader, trade: Mapping[str, Any]) -> dict[str, Any]:
    """日线仅作范围/跳变 QC，不估值、不替代价格，也不主动复权。"""
    path = loader.root / "t_io/cache/daily_kline" / f"{trade['code']}.json"
    base = {"daily_qc_status": "daily_cache_unavailable", "daily_qc_flags": "",
            "daily_adjustment_metadata": "not_present"}
    if not path.exists():
        return base
    doc = loader.json(path, "daily_range_jump_qc_only")
    rows = {row.get("date"): row for row in (doc.get("rows") or [])}
    adjustment_present = any(key in doc for key in ("adj_factor", "adjustment", "qfq", "hfq"))
    flags: list[str] = []
    checks = [("entry", trade["entry_date"], num(trade.get("entry_vwap")))]
    if trade.get("a_exit_date") and num(trade.get("a_exit_vwap")) is not None:
        checks.append(("A", trade["a_exit_date"], num(trade.get("a_exit_vwap"))))
    if trade.get("d1_date") and num(trade.get("c_px_10am")) is not None:
        checks.append(("C", trade["d1_date"], num(trade.get("c_px_10am"))))
    for label, date, price in checks:
        row = rows.get(date)
        if not row or price is None:
            flags.append(f"{label}:missing_daily_row")
            continue
        low, high = num(row.get("low")), num(row.get("high"))
        if low is None or high is None:
            flags.append(f"{label}:missing_daily_range")
        elif price < low - 0.011 or price > high + 0.011:
            flags.append(f"{label}:outside_daily_range")
    entry_row = rows.get(trade["entry_date"])
    d1_row = rows.get(trade.get("d1_date"))
    if entry_row and d1_row:
        close = num(entry_row.get("close"))
        next_open = num(d1_row.get("open"))
        if close and next_open is not None and abs(next_open / close - 1.0) > 0.20:
            flags.append("overnight_jump_gt_20pct")
    return {"daily_qc_status": "qc_flags" if flags else "no_range_jump_flag",
            "daily_qc_flags": ";".join(flags),
            "daily_adjustment_metadata": "present_uninterpreted" if adjustment_present else "not_present"}


def add_ledger_qc(trade: dict[str, Any], position_doc: Mapping[str, Any]) -> None:
    rec = None
    section = None
    for candidate_section in ("open", "closed"):
        candidate = (position_doc.get(candidate_section) or {}).get(trade["code"])
        if candidate:
            rec, section = candidate, candidate_section
            break
    trade["ledger_section"] = section
    trade["ledger_qty"] = num((rec or {}).get("qty"))
    trade["ledger_exit_qty"] = num((rec or {}).get("exit_qty"))
    trade["ledger_entry_date"] = (rec or {}).get("entry_date")
    mismatches = []
    if rec is None:
        mismatches.append("ledger_record_missing")
    else:
        if trade["ledger_qty"] != trade["qty"]:
            mismatches.append("ledger_qty_differs_actual_fill")
        if trade["ledger_entry_date"] != trade["entry_date"]:
            mismatches.append("ledger_entry_date_differs_add_on")
        if (trade["status"] == "settled" and trade["ledger_exit_qty"] is not None
                and trade["ledger_exit_qty"] != trade["a_exit_qty"]):
            mismatches.append("ledger_exit_qty_differs_actual_sell")
    trade["ledger_qty_qc"] = ";".join(mismatches) if mismatches else "consistent"


def _clean_json(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {str(key): _clean_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean_json(item) for item in value]
    return value


def _dump_json(path: Path, doc: Mapping[str, Any]) -> None:
    path.write_text(json.dumps(_clean_json(doc), ensure_ascii=False, indent=2,
                               allow_nan=False) + "\n", encoding="utf-8")


def _fmt(value: Any, digits: int = 4) -> str:
    if value is None:
        return "NA"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return f"{value:.{digits}f}"
    return str(value)


def _fmt_pct(value: Any, digits: int = 4) -> str:
    return "NA" if value is None else f"{100.0 * value:.{digits}f}%"


def _fmt_ci(value: Any, digits: int = 4) -> str:
    if not value:
        return "NA"
    return f"[{value[0]:.{digits}f}, {value[1]:.{digits}f}]"


def _metric_rows(results: Mapping[str, Mapping[str, Any]]) -> list[str]:
    labels = {"overall": "overall", "pop": "pop", "non_pop": "non-pop"}
    lines = ["| 分层 | n（入场日数） | A净额合计/元 | C净额合计/元 | C−A合计/元 | A等权净收益 | C等权净收益 | C−A等权均值/pp | C−A中位数/pp | 改善笔数 | 配对差95% CI/pp |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for key in ("overall", "pop", "non_pop"):
        r = results.get(key) or {"n": 0}
        if not r.get("n"):
            lines.append(f"| {labels[key]} | 0 | NA | NA | NA | NA | NA | NA | NA | NA | NA |")
            continue
        lines.append(
            f"| {labels[key]} | {r['n']}（{r['entry_date_n']}） | {_fmt(r['a_net_rmb_sum'], 2)} | "
            f"{_fmt(r['c_net_rmb_sum'], 2)} | {_fmt(r['delta_net_rmb_sum'], 2)} | "
            f"{_fmt_pct(r['a_net_return_mean'])} | {_fmt_pct(r['c_net_return_mean'])} | "
            f"{_fmt(r['delta_pp_mean'])} | {_fmt(r['delta_pp_median'])} | "
            f"{r['improved_count']} | {_fmt_ci(r['delta_pp_ci95'])} |"
        )
    return lines


def render_report(summary: Mapping[str, Any], quality: Mapping[str, Any],
                  trades: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        f"# {RESEARCH_ID}：hot 实际批次 A/C 离线配对研究",
        "",
        "**这是描述性反事实研究，不是生产放行；`production_gate=false`。C 的 10:00 参考价不等于全数量保证成交。**",
        "",
        f"- 输入 asof（仅取输入文件内嵌时间最大值）：`{summary.get('asof') or 'NA'}`",
        f"- 生产账本 updated_at：`{summary.get('positions_updated_at') or 'NA'}`",
        f"- hot 定义：每笔实际入场时 `temp > {HOT_TEMP_EXCLUSIVE:g}`，不是 `>=60`。",
        f"- 实际买入批次 {summary['counts']['actual_buy_batches']} 个；hot {summary['counts']['hot_batches']} 个，其中主配对 {summary['counts']['settled_main']} 个、开放删失 {summary['counts']['censored_open']} 个、其他排除 {summary['counts']['hot_excluded_other']} 个。",
        "- A=生产实际卖出 VWAP 与实收费；C=D+1（下一 probe 文件日期）10:00 无条件卖出反事实。",
        "",
        "## 1. 主结果",
        "",
    ]
    if not summary["counts"]["settled_main"]:
        lines += ["没有满足全部校验的已结算配对样本，全部绩效为 **NA**；不得写成 PASS。", ""]
    lines += _metric_rows(summary["results"])
    overall = summary["results"].get("overall") or {}
    if overall.get("n"):
        lines += [
            "",
            "资金加权（pooled）与逐批等权不是同一口径：",
            "",
            "| 分层 | A pooled | C pooled | C−A pooled/pp | 逐批C−A金额均值/元 | 金额中位数/元 | 日期聚类探索CI/pp |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for key, label in (("overall", "overall"), ("pop", "pop"), ("non_pop", "non-pop")):
            r = summary["results"][key]
            if not r.get("n"):
                continue
            lines.append(f"| {label} | {_fmt_pct(r['a_pooled_return'])} | {_fmt_pct(r['c_pooled_return'])} | "
                         f"{_fmt(r['delta_pooled_pp'])} | {_fmt(r['delta_net_rmb_mean'], 2)} | "
                         f"{_fmt(r['delta_net_rmb_median'], 2)} | {_fmt_ci(r['entry_date_cluster_delta_pp_ci95'])} |")
        lines += [
            "",
            f"主样本只有 **{overall['entry_date_n']} 个已结算入场日期**。表内逐批 CI 把批次当作独立观测，未解决同日相关性；日期聚类 CI 也只是每个入场日先等权平均后的探索性统计，不是正式 cluster-robust 推断。n<2 或零方差时 CI 严格为 NA。",
            "",
            "## 2. 批次明细",
            "",
            "| 批次 | temp（来源） | 状态/排除原因 | 分层 | A出场/VWAP | D+1/10:00参考 | A净额/元 | C净额/元 | C−A/pp | QC |",
            "|---|---|---|---|---|---:|---:|---:|---:|---|",
        ]
        for t in trades:
            temp = f"{_fmt(t.get('temp'), 1)} / {t.get('temp_source')}"
            state = t["status"] + (f"/{t['exclusion_reason']}" if t.get("exclusion_reason") else "")
            a_exit = f"{t.get('a_exit_date') or 'NA'} / {_fmt(t.get('a_exit_vwap'))}"
            d1 = f"{t.get('d1_date') or 'NA'} / {_fmt(t.get('c_px_10am'))}"
            qc = ";".join(str(v) for v in (t.get("probe_coverage_status"), t.get("crosscheck_status"),
                                                t.get("ledger_qty_qc"), t.get("daily_qc_flags")) if v)
            lines.append(f"| {t['batch_id']} | {temp} | {state} | {t.get('group') or 'NA'} | {a_exit} | {d1} | "
                         f"{_fmt(t.get('a_net_rmb'), 2)} | {_fmt(t.get('c_net_rmb'), 2)} | "
                         f"{_fmt(t.get('delta_pp'))} | {qc or 'NA'} |")
    else:
        lines += ["", "## 2. 批次明细", "", "无 settled 批次；完整排除/删失原因见 `trades.csv` 与 `data_quality.json`。"]
    lines += [
        "",
        "## 3. 冻结口径与温度来源",
        "",
        "- 入场只取 `fills_*.json` 顶层 `buys` 中 `filled_qty>0` 的真实成交，按 `(entry_date, code)` 建批次；不使用嵌套 backfill 记录，不用账本残余数量替代真实成交数量。",
        "- 温度只从当前 `positions.open/closed` 与 `sells_*.json.book_open` 的历史快照读取。直接采用须同时满足 entry_date、实际买入数量、入场价四舍五入容差匹配；多个直接快照必须一致。",
        "- 跨日加仓没有直接快照时，只接受同日其他代码已直接确认且一致的生产 temp 见证（`same_day_direct_temp_witness`）。依据是生产 `executor.py` 的 `_latest_sent_ma()` 每日单值机制；不重建、不反推综合温度。order_intents 不含 temp，仅用于对账。",
        "- 无直接温度且无同日一致见证记 `temp_unavailable`；它与明确 `non_hot` 分开，不混入 hot。",
        "- `cost = entry_gross + entry_fee_actual`；`A_net_rmb = A_gross - A_sell_fee_actual - cost`；`C_net_rmb = C_gross - C_sell_fee_est - cost`。收益率分母均为各自相同批次的 cost；`C−A pp` 是同一批次净收益率之差乘 100。",
        "- A 多笔实际卖出按数量聚合 gross、VWAP 与实收费。主结果同时给逐批等权、资金加权 pooled 和人民币合计，不能互换解释。",
        "",
        "## 4. C 费用、D+1 与可成交性",
        "",
        f"- C 保留相同实际入场费。C 卖出费为估算：优先用该批次 A 非最低费用卖出反推；若 A 触发 5 元下限，则用全体实际非最低卖出辨认的共同费率。本次全局辨认：`rate={_fmt(quality['fee_model']['global_non_floor_rate'].get('rate'), 8)}`，n={quality['fee_model']['global_non_floor_rate'].get('n', 0)}。费用计划为 `max(5, rate*gross_C)`。",
        "- 这是 **GM 实际样本费用计划推断**，不是券商逐项税费/佣金/规费拆分；无法辨认时该批为 NA/排除。`core/cost_model.py` 的默认费率未用于主口径。",
        "- D+1 由 `preplace_probe_*.json` 的日期集合确定；必须 phase=final，code/entry_date/qty 匹配，`px_10am_ref>0`、`n_bars>0`、cutoff=10:00。非 final、缺文件/行/价或数量不符均排除。",
        "- 开放且没有后续 probe 的批次记 `censored_open/d1_horizon_pending`，不进入 A/C 绩效，不用日线收盘价冒充。",
        "- C 使用冻结 final probe 的原始生产参考价，不替换成 5 分钟 close。分钟交叉核验只标记差异。`n_bars<30` 保留但标记早盘覆盖不完整。",
        "- 可成交性状态：`reference_bar_present_full_fill_unverified`。没有盘口深度保证 C 的全数量成交；分钟打印不等于全部数量可按该价成交，涨跌停和停牌元数据亦不完整。",
        "",
        "## 5. 稳健性切片（只描述、不寻优）",
        "",
        "### 5.1 入场月份",
        "",
    ]
    lines += _robustness_table(summary["robustness"]["entry_month"])
    lines += ["", "### 5.2 A 实收卖出费是否触发 5 元下限", ""]
    lines += _robustness_table(summary["robustness"]["a_sell_fee_floor"])
    lines += ["", "### 5.3 敏感性：剔除分钟/probe 跨源价格不一致样本", ""]
    lines += _metric_rows(summary["robustness"]["exclude_crosscheck_difference"])
    lines += [
        "小切片仅作描述，不能用于选择阈值或参数。剔除跨源不一致样本是敏感性分析，主结果并未替换或删除该样本。",
        "",
        "## 6. 数据质量与 bias checklist",
        "",
        f"- probe 覆盖：主样本 `n_bars<30` 共 {quality['quality_flags']['incomplete_probe_coverage_n']} 笔；分钟交叉核验 match={quality['quality_flags']['crosscheck_match_n']}、difference={quality['quality_flags']['crosscheck_difference_n']}、unavailable={quality['quality_flags']['crosscheck_unavailable_n']}。缺分钟行不补造价格。",
        "- 公司行动：`not_verified_no_dedicated_feed`。本地日线存在历史复权痕迹且缺少明确 adjustment 元数据；只用于入场价/A/C 是否处于当日 high-low 与隔夜跳变 QC，不用于估值或替代价格。probe 与实盘成交保持原始生产价格基，不主动复权。",
        "- [x] **选择偏差**：hot 阈值固定；但实际成交批次研究不是全市场随机样本，不能外推到全部 OSC 信号。",
        "- [x] **删失/存活偏差**：12-11 开放 hot 批次全部删失；已结算子样本可能不是 hot 总体的随机子集。缺失或已删除的本地日志无法从未存在的数据恢复。",
        "- [x] **前视/时间语义**：final probe 是事后读取的 10:00 截止参考文件，只用于反事实估值，不作为当时可下单保证；文件生成时刻晚于或等于 cutoff 的语义仍有限制。",
        "- [x] **反事实干扰**：C 是逐批独立反事实，不模拟卖出后现金、后续 A 路径、组合资金约束或多批次相互影响。",
        "- [x] **费用不对称**：A 用实收费，C 卖出费为样本推断估算；最低 5 元对小金额交易影响显著。",
        "- [x] **流动性/涨跌停/停牌**：全量成交未验证，盘口深度与完整交易状态元数据缺失。",
        "- [x] **公司行动/复权**：无专门公司行动与 adj factor 数据验证；日线只作 QC。",
        "- [x] **小样本与聚类**：批次少且同日高度相关；总体仅四个已结算入场日期，置信区间不稳定，pop/non-pop 及月份/费用切片更小。",
        "- [x] **多重比较**：月份、费用下限和敏感性切片均为预先规定的描述性检查，不据此寻优，不作显著性宣称。",
        "- [x] **账实差异**：以真实 fills/sells 为准；positions 的数量或 exit_qty 残余仅作 QC 告警，不改写真实成交。",
        "",
        "## 7. 输入路径、SHA-256 与复现",
        "",
        "完整逐文件清单同时保存在 `summary.json.inputs.manifest`；下表列出本报告生成时实际读取/登记的全部输入。asof 不使用运行时钟，而取输入内嵌时间最大值。",
        "",
        "| 路径 | 用途 | 字节 | SHA-256 |",
        "|---|---|---:|---|",
    ]
    for item in summary["inputs"]["manifest"]:
        lines.append(f"| `{item['path']}` | {item['role']} | {item['bytes']} | `{item['sha256']}` |")
    lines += [
        "",
        f"规范化清单 SHA-256：`{summary['inputs']['manifest_sha256']}`。",
        "",
        "在仓库根目录执行：",
        "",
        "```bash",
        "python -m unittest tests.phase3.test_osc_hot_c_arm_w50 -v",
        "python scripts/experiment/osc_hot_c_arm_w50.py",
        "```",
        "",
        "产物：`summary.json`、`trades.csv`、`data_quality.json`、`report.md`。所有结果由上述脚本从本地真实输入计算；没有交易、联网、推送或生产参数修改。",
        "",
        "`production_gate=false`",
        "",
    ]
    return "\n".join(lines)


def _robustness_table(groups: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines = ["| 切片 | n（入场日数） | A净额/元 | C净额/元 | C−A/元 | A等权 | C等权 | C−A均值/pp | C−A pooled/pp | 95% CI/pp |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for key, r in groups.items():
        if not r.get("n"):
            lines.append(f"| {key} | 0 | NA | NA | NA | NA | NA | NA | NA | NA |")
        else:
            lines.append(f"| {key} | {r['n']}（{r['entry_date_n']}） | {_fmt(r['a_net_rmb_sum'], 2)} | "
                         f"{_fmt(r['c_net_rmb_sum'], 2)} | {_fmt(r['delta_net_rmb_sum'], 2)} | "
                         f"{_fmt_pct(r['a_net_return_mean'])} | {_fmt_pct(r['c_net_return_mean'])} | "
                         f"{_fmt(r['delta_pp_mean'])} | {_fmt(r['delta_pooled_pp'])} | {_fmt_ci(r['delta_pp_ci95'])} |")
    return lines


def run(root: Path) -> dict[str, Any]:
    root = root.resolve()
    state = root / STATE_REL
    loader = Loader(root)
    position_path = state / "positions.json"
    position_doc = loader.json(position_path, "positions_and_temperature_snapshots")
    fill_docs = [(path, loader.json(path, "actual_buy_fills")) for path in sorted(state.glob("fills_*.json"))]
    sell_docs = [(path, loader.json(path, "actual_sells_and_temperature_snapshots"))
                 for pattern in ("sells_morning_*.json", "sells_close_*.json")
                 for path in sorted(state.glob(pattern))]
    probe_docs = [(path, loader.json(path, "d1_final_probe")) for path in sorted(state.glob("preplace_probe_*.json"))]
    intent_docs = [(path, loader.json(path, "order_intent_reconciliation_only"))
                   for path in sorted(state.glob("order_intents_*.json"))]
    loader.hash_only(root / "execution/auto/oversold_gap_confirm/executor.py",
                     "temperature_method_reference_not_executed")
    loader.hash_only(Path(__file__).resolve(), "research_script_reproducibility")
    loader.hash_only(root / "core/cost_model.py", "default_fee_model_hash_not_used")

    batches, input_issues = build_buy_batches(fill_docs)
    snapshots = collect_snapshots(position_doc, sell_docs)
    batches = resolve_temperatures(batches, snapshots)
    sell_legs = collect_sell_legs(sell_docs)
    global_rate = infer_common_sell_rate(sell_legs)
    intents = [dict(rec, date=str(rec.get("date") or doc.get("date")))
               for path, doc in intent_docs for rec in (doc.get("intents") or [])]

    hot_trades: list[dict[str, Any]] = []
    intent_details: list[dict[str, Any]] = []
    for batch in batches:
        if batch["temp_class"] != "hot":
            continue
        trade = build_hot_trade(batch, sell_legs, probe_docs, global_rate["rate"])
        trade["intent_reconciliation"], detail = reconcile_intent(batch, intents)
        intent_details.append(detail)
        add_ledger_qc(trade, position_doc)
        trade.update(minute_crosscheck(loader, trade["code"], trade.get("d1_date"), trade.get("c_px_10am")))
        trade.update(daily_qc(loader, trade))
        hot_trades.append(trade)

    main = [trade for trade in hot_trades if trade["status"] == "settled"]
    results = {key: summarize(records) for key, records in {
        "overall": main,
        "pop": [trade for trade in main if trade["group"] == "pop"],
        "non_pop": [trade for trade in main if trade["group"] == "non_pop"],
    }.items()}
    month_groups = defaultdict(list)
    floor_groups = defaultdict(list)
    for trade in main:
        month_groups[trade["entry_date"][:7]].append(trade)
        floor_groups["floor" if trade["a_sell_fee_floor_applied"] else "non_floor"].append(trade)
    sensitivity_main = [trade for trade in main if trade["crosscheck_status"] != "crosscheck_difference"]
    robustness = {
        "entry_month": {key: summarize(month_groups[key]) for key in sorted(month_groups)},
        "a_sell_fee_floor": {key: summarize(floor_groups[key]) for key in ("floor", "non_floor")},
        "exclude_crosscheck_difference": {
            "overall": summarize(sensitivity_main),
            "pop": summarize([t for t in sensitivity_main if t["group"] == "pop"]),
            "non_pop": summarize([t for t in sensitivity_main if t["group"] == "non_pop"]),
        },
    }

    classifications = [{"batch_id": b["batch_id"], "temp": b.get("temp"),
                        "temp_source": b.get("temp_source"), "temp_class": b["temp_class"],
                        "witness_codes": b.get("temp_witness_codes")} for b in batches]
    manifest = [loader.manifest[key] for key in sorted(loader.manifest)]
    manifest_sha = hashlib.sha256(json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                             separators=(",", ":")).encode("utf-8")).hexdigest()
    asof = loader.asof()
    counts = {
        "actual_buy_batches": len(batches),
        "hot_batches": len(hot_trades),
        "non_hot_batches": sum(b["temp_class"] == "non_hot" for b in batches),
        "temp_unavailable_batches": sum(b["temp_class"] == "temp_unavailable" for b in batches),
        "settled_main": len(main),
        "pop": sum(t["group"] == "pop" for t in main),
        "non_pop": sum(t["group"] == "non_pop" for t in main),
        "censored_open": sum(t["status"] == "censored_open" for t in hot_trades),
        "hot_excluded_other": sum(t["status"] == "excluded" for t in hot_trades),
    }
    summary: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "research_id": RESEARCH_ID,
        "production_gate": False,
        "research_status": "descriptive_results_available" if main else "NA_no_eligible_pairs",
        "asof": asof, "asof_basis": "max_embedded_timestamp_in_loaded_inputs",
        "positions_updated_at": position_doc.get("updated_at"),
        "counts": counts,
        "definitions": {
            "hot": "temp>60 at each actual entry batch",
            "A": "actual production sell fills aggregated by qty; actual fees",
            "C": "next probe trading date 10:00 final px_10am_ref unconditional full-qty counterfactual",
            "cost": "entry_gross+entry_fee_actual",
            "returns": "net_rmb/cost; delta_pp=(C_net_return-A_net_return)*100",
            "ci": "batch paired mean Student-t 95%; n<2 or zero variance=NA; date-cluster CI exploratory",
        },
        "results": results, "robustness": robustness,
        "censored_open": [{"batch_id": t["batch_id"], "reason": t["exclusion_reason"],
                           "temp": t["temp"], "temp_source": t["temp_source"]}
                          for t in hot_trades if t["status"] == "censored_open"],
        "excluded_hot": [{"batch_id": t["batch_id"], "reason": t["exclusion_reason"]}
                         for t in hot_trades if t["status"] == "excluded"],
        "inputs": {"root": str(root), "manifest": manifest, "manifest_sha256": manifest_sha},
        "artifacts": {name: str(root / OUTPUT_REL / name)
                      for name in ("summary.json", "trades.csv", "data_quality.json", "report.md")},
    }
    quality: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "research_id": RESEARCH_ID,
        "production_gate": False, "asof": asof,
        "counts": counts, "batch_classifications": classifications,
        "hot_batch_status": [{"batch_id": t["batch_id"], "status": t["status"],
                              "reason": t["exclusion_reason"], "intent": t["intent_reconciliation"],
                              "ledger_qc": t["ledger_qty_qc"], "probe_coverage": t.get("probe_coverage_status"),
                              "crosscheck": t.get("crosscheck_status"), "daily_qc": t.get("daily_qc_status"),
                              "daily_flags": t.get("daily_qc_flags")} for t in hot_trades],
        "quality_flags": {
            "incomplete_probe_coverage_n": sum((num(t.get("probe_n_bars")) or 0) < FULL_MORNING_N_BARS for t in main),
            "crosscheck_match_n": sum(t.get("crosscheck_status") == "crosscheck_match" for t in main),
            "crosscheck_difference_n": sum(t.get("crosscheck_status") == "crosscheck_difference" for t in main),
            "crosscheck_unavailable_n": sum(t.get("crosscheck_status") == "crosscheck_unavailable" for t in main),
            "crosscheck_other_n": sum(t.get("crosscheck_status") not in
                                      ("crosscheck_match", "crosscheck_difference", "crosscheck_unavailable") for t in main),
            "a_sell_fee_floor_n": sum(t.get("a_sell_fee_floor_applied") is True for t in main),
            "c_sell_fee_floor_n": sum(t.get("c_sell_fee_floor_applied") is True for t in main),
            "ledger_qc_flag_n": sum(t.get("ledger_qty_qc") != "consistent" for t in hot_trades),
            "intent_mismatch_n": sum(t.get("intent_reconciliation") != "matched" for t in hot_trades),
            "daily_qc_flag_n": sum(t.get("daily_qc_status") not in ("no_range_jump_flag",) for t in hot_trades),
        },
        "input_issues": input_issues,
        "intent_details": intent_details,
        "fee_model": {
            "entry": "actual fee_actual per buy fill; missing=NA",
            "A_sell": "actual fee_actual aggregated across sell legs; missing=NA",
            "C_sell": "estimated max(5,rate*gross); batch non-floor actual rate preferred, otherwise global common actual rate",
            "global_non_floor_rate": global_rate,
            "not_a_broker_fee_component_reconciliation": True,
            "core_cost_model_defaults_used": False,
        },
        "temperature": {
            "direct_rule": "same code+entry_date+actual qty and rounded entry price; direct snapshots must agree",
            "add_on_rule": "same-day direct temp witness from other codes; no inherited aggregate temp",
            "order_intents_temp_used": False,
            "composite_temp_reconstruction_used": False,
        },
        "probe_rule": "next date in preplace_probe files; final+identity+qty+positive price+n_bars+10:00 cutoff required",
        "crosscheck_rule": "frozen final probe remains primary; 5min close never replaces it",
        "corporate_action_status": "not_verified_no_dedicated_feed",
        "daily_cache_use": "range/jump QC only; no valuation, no replacement price, no active adjustment",
        "liquidity_status": "reference_bar_present_full_fill_unverified",
        "censoring": "open hot batches without later probe are censored, never valued at daily close",
        "bias_checklist": ["selection", "censoring_survival", "lookahead_timestamp_semantics",
                           "counterfactual_interference", "fee_estimation_asymmetry", "liquidity_limit_suspension",
                           "corporate_action_adjustment", "small_sample_date_clustering", "multiple_comparisons",
                           "ledger_fill_discrepancy"],
        "limitations": "Descriptive offline counterfactual only; not production evidence or a PASS gate.",
    }

    out = root / OUTPUT_REL
    out.mkdir(parents=True, exist_ok=True)
    _dump_json(out / "summary.json", summary)
    _dump_json(out / "data_quality.json", quality)
    columns = [
        "batch_id", "code", "entry_date", "qty", "temp", "temp_source", "temp_witness_codes",
        "temp_snapshot_count", "entry_vwap", "entry_gross", "entry_fee_actual", "entry_cost",
        "status", "exclusion_reason", "group", "intent_reconciliation",
        "a_exit_date", "a_exit_qty", "a_exit_vwap", "a_exit_gross", "a_sell_fee_actual",
        "a_sell_fee_floor_applied", "a_exit_reasons", "a_sell_leg_count",
        "d1_date", "probe_phase", "probe_cutoff", "probe_n_bars", "probe_coverage_status",
        "c_px_10am", "c_gross", "c_sell_fee_rate_est", "c_sell_fee_rate_source",
        "c_sell_fee_est", "c_sell_fee_floor_applied", "a_net_rmb", "c_net_rmb",
        "a_net_return", "c_net_return", "delta_net_rmb", "delta_pp",
        "crosscheck_status", "minute_10am_close", "minute_10am_volume", "crosscheck_difference",
        "daily_qc_status", "daily_qc_flags", "daily_adjustment_metadata",
        "ledger_section", "ledger_entry_date", "ledger_qty", "ledger_exit_qty", "ledger_qty_qc",
        "order_ids", "intent_ids", "buy_sources",
    ]
    with (out / "trades.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for trade in hot_trades:
            row = dict(trade)
            for key in ("order_ids", "intent_ids", "buy_sources"):
                row[key] = ";".join(row.get(key) or [])
            writer.writerow(row)
    (out / "report.md").write_text(render_report(summary, quality, hot_trades), encoding="utf-8")
    return {"summary": summary, "quality": quality, "trades": hot_trades, "output_dir": out}


def main() -> int:
    default_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_root,
                        help="仓库根目录；输出仍固定到指定 validation 子目录")
    args = parser.parse_args()
    result = run(args.root)
    summary = result["summary"]
    print(json.dumps({"research_id": RESEARCH_ID, "production_gate": False,
                      "counts": summary["counts"], "asof": summary["asof"],
                      "output_dir": str(result["output_dir"])}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
