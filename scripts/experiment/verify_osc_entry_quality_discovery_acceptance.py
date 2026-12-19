# -*- coding: utf-8 -*-
"""Kimi 独立验收 OSC 低 MFE 探索产物。

不导入被验脚本或其指标函数；只读归档、原始缓存和探索产物，独立重算特征、
路径标签、分组统计、延迟确认、费用与 cohort 权益。只写独立验收目录。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_DOWN
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "t_io/validation/osc_entry_quality_discovery_20261218"
HIST = ROOT / "t_io/validation/osc_hist_replay1/hist1_20261218_005"
OUT = ROOT / "t_io/validation/osc_entry_quality_discovery_20261218_kimi_acceptance"
FEE_BUY = Decimal("0.0000954")
FEE_SELL = Decimal("0.0005954")
START = Decimal("400000")
BLOCKS = (("E1", "2026-10-19", "2026-11-13"),
          ("E2", "2026-11-16", "2026-11-27"),
          ("E3", "2026-11-30", "2026-12-17"))
ENTRY_CLOCKS = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")
AFTER_ENTRY_CLOCKS = (tuple(f"10:{m:02d}" for m in range(5, 60, 5)) + ("11:00",)
                      + tuple(f"11:{m:02d}" for m in range(5, 31, 5))
                      + tuple(f"13:{m:02d}" for m in range(5, 60, 5))
                      + tuple(f"14:{m:02d}" for m in range(0, 56, 5)) + ("15:00",))
FULL_DAY_CLOCKS = ENTRY_CLOCKS + AFTER_ENTRY_CLOCKS
DAY_CLOCKS = ENTRY_CLOCKS + tuple(c for c in AFTER_ENTRY_CLOCKS if c <= "14:50")
FACTORS = ("morning_return", "late_momentum_15m", "range_position_30m",
           "upper_shadow_30m", "vwap_deviation", "dev20", "volume_confirm",
           "rel_to_board", "board_morning_median", "board_morning_breadth")


def read_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, encoding="utf-8-sig", na_values=["NA"])


def num(value):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def boolean(value):
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "1", "1.0"):
        return True
    if text in ("false", "0", "0.0"):
        return False
    return None


def text(value):
    """CSV 空单元格与脚本空字符串统一比较。"""
    if value is None or (isinstance(value, (float, np.floating)) and math.isnan(float(value))):
        return ""
    return str(value)


def close_enough(a, b, tol=1e-10):
    a, b = num(a), num(b)
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=tol)


def mean(values):
    values = [float(v) for v in values if num(v) is not None]
    return float(np.mean(values)) if values else None


def median(values):
    values = [float(v) for v in values if num(v) is not None]
    return float(np.median(values)) if values else None


def paired_t(values):
    values = np.asarray([float(v) for v in values if num(v) is not None], dtype=float)
    if len(values) < 2 or float(np.std(values, ddof=1)) <= 0:
        return None
    return float(np.mean(values) / (np.std(values, ddof=1) / math.sqrt(len(values))))


def json_safe(value):
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return str(value)


def write_json(path: Path, value):
    path.write_text(json.dumps(json_safe(value), ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@lru_cache(maxsize=None)
def calendar():
    payload = json.loads((ROOT / "t_io/cache/daily_kline/index_sh000001.json")
                         .read_text(encoding="utf-8-sig"))
    return tuple(sorted({str(r.get("date"))[:10] for r in payload.get("rows") or []
                         if str(r.get("date"))[:10] <= "2026-12-17"}))


@lru_cache(maxsize=None)
def bars_by_date(code: str, date: str):
    suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
    path = ROOT / f"t_io/cache/tushare_mins/{code}.{suffix}_5min.json"
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    out = defaultdict(list)
    for row in payload.get("rows") or []:
        if isinstance(row, dict) and str(row.get("time") or "").startswith(date):
            out[str(row.get("time"))].append(row)
    return dict(out)


def valid_bar(row):
    try:
        values = {k: float(row[k]) for k in ("open", "high", "low", "close", "volume")}
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    if not all(math.isfinite(v) for v in values.values()):
        return False
    if min(values[k] for k in ("open", "high", "low", "close")) <= 0:
        return False
    if values["volume"] <= 0 or values["high"] < values["low"]:
        return False
    return (values["low"] <= values["open"] <= values["high"]
            and values["low"] <= values["close"] <= values["high"])


def validated_bars(code: str, date: str, clocks):
    by_time = bars_by_date(code, date)
    if any(len(rows) != 1 for rows in by_time.values()):
        return None
    out = []
    for clock in clocks:
        rows = by_time.get(f"{date} {clock}:00") or []
        if len(rows) != 1 or not valid_bar(rows[0]):
            return None
        out.append(rows[0])
    return out


def vwap(bars):
    pv = sum(((float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0)
             * float(b["volume"]) for b in bars)
    volume = sum(float(b["volume"]) for b in bars)
    return pv / volume if volume > 0 else None


def raw_features(row):
    date, code = row["date"], row["code"]
    out = {k: None for k in ("morning_return", "late_momentum_15m", "range_position_30m",
                              "upper_shadow_30m", "vwap_deviation", "volume_confirm")}
    out["entry_open_source"] = None
    bars = validated_bars(code, date, ENTRY_CLOCKS)
    if bars is None:
        return out
    close10 = float(bars[-1]["close"])
    rows0930 = bars_by_date(code, date).get(f"{date} 09:30:00") or []
    open_price = num(rows0930[0].get("open")) if rows0930 else None
    if open_price is not None and open_price > 0:
        out["entry_open_source"] = "0930_open"
    else:
        open_price = float(bars[0]["open"])
        out["entry_open_source"] = "0935_open_fallback"
    out["morning_return"] = close10 / open_price - 1.0
    out["late_momentum_15m"] = close10 / float(bars[2]["close"]) - 1.0
    high = max(float(b["high"]) for b in bars)
    low = min(float(b["low"]) for b in bars)
    if high > low:
        out["range_position_30m"] = (close10 - low) / (high - low)
        out["upper_shadow_30m"] = (high - close10) / (high - low)
    value = vwap(bars)
    if value and value > 0:
        out["vwap_deviation"] = close10 / value - 1.0
    prior = [d for d in calendar() if d < date][-5:]
    if len(prior) == 5:
        prior_bars = [validated_bars(code, d, ENTRY_CLOCKS) for d in prior]
        if all(x is not None for x in prior_bars):
            volumes = [sum(float(b["volume"]) for b in x) for x in prior_bars]
            current = sum(float(b["volume"]) for b in bars)
            if mean(volumes) and mean(volumes) > 0:
                out["volume_confirm"] = current / mean(volumes)
    return out


def expected_exit(code, entry_date, entry_price, dev20, last_exit_date=None):
    """独立按 temp=40 规则重放退出，不调用项目退出函数。"""
    cal = list(calendar())
    start = cal.index(entry_date)
    end = cal.index(last_exit_date) if last_exit_date else len(cal) - 1
    for idx in range(start, end + 1):
        day = cal[idx]
        if day == entry_date:
            if validated_bars(code, day, ("15:00",)) is None:
                return {"status": "insufficient_data", "date": day}
            continue
        held = idx - start
        e1 = validated_bars(code, day, ENTRY_CLOCKS)
        if held == 1:
            if e1 is None:
                return {"status": "insufficient_data", "date": day}
            if max(float(b["high"]) for b in e1) >= entry_price * 1.02:
                return {"status": "closed", "exit_date": day, "exit_reason": "pop_sell",
                        "exit_price": float(e1[-1]["close"])}
        full = validated_bars(code, day, DAY_CLOCKS)
        if full is None:
            return {"status": "insufficient_data", "date": day}
        price1450 = float(full[-1]["close"])
        if held >= 3:
            return {"status": "closed", "exit_date": day,
                    "exit_reason": "horizon_expired", "exit_price": price1450}
        if price1450 < entry_price * 0.97:
            return {"status": "closed", "exit_date": day,
                    "exit_reason": "sl5_deep", "exit_price": price1450}
        if validated_bars(code, day, ("15:00",)) is None:
            return {"status": "insufficient_data", "date": day}
    return {"status": "open_censored"}


def path_labels(code, entry_date, entry_clock, entry_price, exit_date, exit_reason):
    cal = list(calendar())
    dates = cal[cal.index(entry_date):cal.index(exit_date) + 1]
    all_bars = []
    for pos, day in enumerate(dates):
        if pos == 0:
            clocks = tuple(c for c in AFTER_ENTRY_CLOCKS if c > entry_clock)
        elif pos == len(dates) - 1:
            clocks = ENTRY_CLOCKS if exit_reason == "pop_sell" else DAY_CLOCKS
        else:
            clocks = FULL_DAY_CLOCKS
        bars = validated_bars(code, day, clocks)
        if bars is None:
            return None
        all_bars.extend(bars)
    if not all_bars:
        return None
    highs = [float(b["high"]) for b in all_bars]
    lows = [float(b["low"]) for b in all_bars]
    mfe = max(max(highs) / entry_price - 1.0, 0.0)
    mae = min(min(lows) / entry_price - 1.0, 0.0)
    first = None
    start_dt = datetime.strptime(f"{entry_date} {entry_clock}:00", "%Y-%m-%d %H:%M:%S")
    for bar in all_bars:
        if float(bar["high"]) >= entry_price * 1.02:
            dt = datetime.strptime(str(bar["time"]), "%Y-%m-%d %H:%M:%S")
            first = (dt - start_dt).total_seconds() / 60.0
            break
    return {"mfe": mfe, "mae": mae, "low_mfe": mfe < 0.02,
            "hit2": mfe >= 0.02, "time_to_first_2pct": first}


def trade_values(entry_price, qty, exit_price):
    buy = Decimal(str(entry_price)) * int(qty)
    sell = Decimal(str(exit_price)) * int(qty)
    entry_fee = buy * FEE_BUY
    sell_fee = sell * FEE_SELL
    pnl = sell - sell_fee - buy - entry_fee
    return {"buy_notional": buy, "sell_notional": sell, "entry_fee": entry_fee,
            "sell_fee": sell_fee, "cash_proceeds": sell - sell_fee, "net_pnl": pnl,
            "net_return_pct": pnl / (buy + entry_fee) * Decimal(100)}


def allocate(confirmed):
    cash = START
    budget_left = START
    daily_left = START
    fills = []
    for row in confirmed:
        price = Decimal(str(row["entry_price"]))
        cap = min(Decimal("100000"), daily_left, budget_left * Decimal("0.95"))
        qty = int((cap / price / 100).to_integral_value(rounding=ROUND_DOWN)) * 100
        if qty >= 100:
            buy = price * qty
            fee = buy * FEE_BUY
            if buy + fee <= cash:
                cash -= buy + fee
                budget_left -= buy
                daily_left -= buy
                fills.append({**row, "qty": qty})
    return fills


def independent_daily_equity(entry_date, fills):
    if not fills:
        return {entry_date: float(START)}
    last = max(x["exit"]["exit_date"] for x in fills)
    dates = [d for d in calendar() if entry_date <= d <= last]
    cash = START - sum((x["values"]["buy_notional"] + x["values"]["entry_fee"] for x in fills), Decimal(0))
    out = {}
    for day in dates:
        market = Decimal(0)
        for fill in fills:
            if fill["exit"]["exit_date"] == day:
                cash += fill["values"]["cash_proceeds"]
            elif fill["exit"]["exit_date"] > day:
                bars = validated_bars(fill["code"], day, ("15:00",))
                if bars is None:
                    raise ValueError(f"missing_eod:{fill['code']}:{day}")
                market += Decimal(fill["qty"]) * Decimal(str(float(bars[0]["close"])))
        out[day] = float(cash + market)
    return out


def confirm(code, date, variant):
    conf_clocks = (("10:05", "10:10", "10:15", "10:20", "10:25", "10:30")
                   if variant == "10:30" else ("10:05", "10:10", "10:15"))
    clocks = ENTRY_CLOCKS + conf_clocks
    bars = validated_bars(code, date, clocks)
    if bars is None:
        return {"data_ok": False}
    close10 = float(bars[len(ENTRY_CLOCKS) - 1]["close"])
    last = bars[-1]
    close = float(last["close"])
    value = vwap(bars)
    one_price = len({float(last[k]) for k in ("open", "high", "low", "close")}) == 1
    ok = close >= close10 and value is not None and close >= value and not one_price
    if one_price:
        reason = "one_price_bar_unexecutable"
    elif close < close10:
        reason = "close_below_1000"
    elif value is not None and close < value:
        reason = "close_below_vwap"
    else:
        reason = ""
    return {"data_ok": True, "ok": ok, "entry_price": close, "reason": reason}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    checks = []

    def check(name, passed, observed=None, expected=None, severity="critical", note=""):
        checks.append({"check": name, "passed": bool(passed), "severity": severity,
                       "observed": observed, "expected": expected, "note": note})

    cand = read_csv(SRC / "candidate_panel.csv")
    outcome = read_csv(SRC / "outcome_panel.csv")
    coverage_date = read_csv(SRC / "coverage_by_date.csv")
    factor_official = read_csv(SRC / "factor_summary.csv")
    pairs = read_csv(SRC / "delayed_entry_pairs.csv")
    cohorts = read_csv(SRC / "delayed_entry_cohorts.csv")
    hist_trades = read_csv(HIST / "trades.csv")
    hist_equity = read_csv(HIST / "cohort_daily_equity.csv")
    audit = read_csv(HIST / "daily_data_audit.csv")
    summary = json.loads((SRC / "summary.json").read_text(encoding="utf-8"))
    coverage_summary = json.loads((SRC / "coverage_summary.json").read_text(encoding="utf-8"))
    manifest = json.loads((SRC / "input_manifest.json").read_text(encoding="utf-8"))
    with (SRC / "experiments.jsonl").open(encoding="utf-8") as handle:
        experiments = [json.loads(line) for line in handle if line.strip()]

    pool_frames = []
    pool_hasher = hashlib.sha256()
    pool_files = sorted((HIST / "qualified_pool").glob("*.csv"))
    for path in pool_files:
        pool_hasher.update(path.name.encode("utf-8"))
        pool_hasher.update(sha256(path).encode("utf-8"))
        frame = read_csv(path)
        frame["date"] = path.stem
        pool_frames.append(frame)
    pool = pd.concat(pool_frames, ignore_index=True)
    for frame in (pool, cand, outcome, pairs):
        frame["code"] = frame["code"].astype(str)
    check("pool_files_44", len(pool_files) == 44, len(pool_files), 44)
    check("pool_manifest_hash", pool_hasher.hexdigest() == manifest["qualified_pool_manifest_sha256"],
          pool_hasher.hexdigest(), manifest["qualified_pool_manifest_sha256"])
    check("script_hash", sha256(ROOT / "scripts/experiment/osc_entry_quality_discovery_20261218.py")
          == manifest["script_sha256"])
    check("candidate_rows_1173", len(pool) == len(cand) == len(outcome) == 1173,
          [len(pool), len(cand), len(outcome)], [1173, 1173, 1173])
    keys = ["date", "code"]
    check("candidate_key_unique", not cand.duplicated(keys).any() and not outcome.duplicated(keys).any())
    check("pool_panel_one_to_one", set(map(tuple, pool[keys].values)) == set(map(tuple, cand[keys].values)))
    check("code_strings_six_digits", cand["code"].str.fullmatch(r"\d{6}").all())
    status_counts = outcome["outcome_status"].value_counts().to_dict()
    check("outcome_status_counts", status_counts == {"closed_data_complete": 882,
          "not_run/insufficient_data": 282, "insufficient_path_data": 9}, status_counts)
    complete_dates = coverage_date.loc[coverage_date["complete_day"].str.lower() == "true", "date"].tolist()
    check("complete_dates_11", len(complete_dates) == 11, complete_dates)
    audit_status = dict(zip(audit["date"], audit["status"]))
    clean_complete = [d for d in complete_dates if audit_status.get(d) == "eligible"]
    check("strict_pit_complete_dates_10", len(clean_complete) == 10, clean_complete, 10,
          severity="disclosure", note="2026-10-22 标签闭合但 hist PIT 审计为 insufficient_data")
    check("ledger_14", len(experiments) == 14 and summary["experiment_count"] == 14,
          len(experiments), 14)
    check("ledger_statuses", Counter(x["result_status"] for x in experiments)
          == {"BLOCKED_DATA": 12, "DISCOVERY_NEGATIVE": 2},
          dict(Counter(x["result_status"] for x in experiments)))
    required = {"experiment_id", "hypothesis", "feature_or_rule", "window", "threshold",
                "sample_start", "sample_end", "coverage", "result_status", "key_metrics",
                "code_sha256", "input_manifest_sha256", "created_at"}
    check("ledger_schema_and_unique", len({x["experiment_id"] for x in experiments}) == 14
          and all(required <= set(x) for x in experiments))
    check("no_nomination_no_production", summary["nominations"] == []
          and summary["production_change_authorized"] is False)

    # 从原始分钟棒独立重算全部候选的 10:00 前特征。
    feature_records = []
    for row in cand.to_dict("records"):
        feature_records.append({**row, **raw_features(row)})
    feature_by_group = defaultdict(list)
    for row in feature_records:
        if num(row.get("morning_return")) is not None:
            feature_by_group[(row["date"], str(row.get("board") or ""))].append(row)
    for row in feature_records:
        group = feature_by_group.get((row["date"], str(row.get("board") or "")), [])
        returns = [float(x["morning_return"]) for x in group]
        for key in ("rel_to_board", "board_morning_median", "board_morning_breadth"):
            row[key] = None
        if len(group) >= 2 and num(row.get("morning_return")) is not None:
            med = median(returns)
            row["rel_to_board"] = float(row["morning_return"]) - med
            row["board_morning_median"] = med
            row["board_morning_breadth"] = sum(v > 0 for v in returns) / len(returns)
    feature_mismatches = []
    for original, recomputed in zip(cand.to_dict("records"), feature_records):
        for factor in ("morning_return", "late_momentum_15m", "range_position_30m",
                       "upper_shadow_30m", "vwap_deviation", "volume_confirm", "rel_to_board",
                       "board_morning_median", "board_morning_breadth"):
            if not close_enough(original.get(factor), recomputed.get(factor), 1e-11):
                feature_mismatches.append({"date": original["date"], "code": original["code"],
                                           "factor": factor, "official": original.get(factor),
                                           "recalc": recomputed.get(factor)})
        if text(original.get("entry_open_source")) != text(recomputed.get("entry_open_source")):
            feature_mismatches.append({"date": original["date"], "code": original["code"],
                                       "factor": "entry_open_source"})
    check("raw_features_all_match", not feature_mismatches, feature_mismatches[:20], [])
    feature_coverage = {f: sum(num(r.get(f)) is not None for r in feature_records) for f in FACTORS}
    check("raw_feature_coverage", feature_coverage == {"morning_return": 940,
          "late_momentum_15m": 940, "range_position_30m": 939, "upper_shadow_30m": 939,
          "vwap_deviation": 940, "dev20": 1173, "volume_confirm": 935, "rel_to_board": 910,
          "board_morning_median": 910, "board_morning_breadth": 910}, feature_coverage)

    # 独立重放所有已闭合候选的退出、路径和费用。
    cand_by_key = {(r["date"], r["code"]): r for r in cand.to_dict("records")}
    outcome_mismatches = []
    labeled_n = 0
    for row in outcome.to_dict("records"):
        if row["outcome_status"] != "closed_data_complete":
            if any(num(row.get(k)) is not None for k in ("mfe_until_frozen_exit", "mae_until_frozen_exit")):
                outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "invalid_has_path"})
            continue
        labeled_n += 1
        base = cand_by_key[(row["date"], row["code"])]
        entry_price = float(base["entry_price"])
        expected = expected_exit(row["code"], row["date"], entry_price, float(base["dev20"]), row["exit_date"])
        if expected.get("status") != "closed":
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "exit_not_replayed"})
            continue
        for key in ("exit_date", "exit_reason"):
            if str(row[key]) != str(expected[key]):
                outcome_mismatches.append({"date": row["date"], "code": row["code"],
                                           "issue": key, "official": row[key], "recalc": expected[key]})
        if not close_enough(row["exit_price"], expected["exit_price"]):
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "exit_price"})
        path = path_labels(row["code"], row["date"], "10:00", entry_price,
                           row["exit_date"], row["exit_reason"])
        if path is None:
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "path_missing"})
            continue
        for official_key, recalc_key in (("mfe_until_frozen_exit", "mfe"), ("mae_until_frozen_exit", "mae"),
                                         ("time_to_first_2pct", "time_to_first_2pct")):
            if not close_enough(row.get(official_key), path.get(recalc_key), 1e-10):
                outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": official_key})
        for official_key, recalc_key in (("low_mfe", "low_mfe"), ("hit_2pct_before_exit", "hit2")):
            if boolean(row.get(official_key)) != path[recalc_key]:
                outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": official_key})
        if boolean(row["pop_label"]) != (row["exit_reason"] == "pop_sell") or \
                boolean(row["sl5_label"]) != (row["exit_reason"] == "sl5_deep"):
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "exit_labels"})
        values = trade_values(entry_price, 100, float(row["exit_price"]))
        if not close_enough(row["frozen_net_return"], values["net_return_pct"], 1e-9):
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "frozen_net_return"})
        held = list(calendar()).index(row["exit_date"]) - list(calendar()).index(row["date"])
        if int(float(row["entry_to_exit_days"])) != held:
            outcome_mismatches.append({"date": row["date"], "code": row["code"], "issue": "holding_days"})
    check("outcomes_882_independent_replay", labeled_n == 882 and not outcome_mismatches,
          {"labeled": labeled_n, "mismatches": outcome_mismatches[:20]}, {"labeled": 882, "mismatches": []})

    # 从特征和标签独立重做按日三分位统计。
    merged = cand.merge(outcome[keys + ["low_mfe", "pop_label", "hit_2pct_before_exit", "sl5_label"]],
                        on=keys, how="left", validate="one_to_one")
    feature_map = {(r["date"], r["code"]): r for r in feature_records}
    for factor in FACTORS:
        if factor != "dev20":
            merged[factor] = [feature_map[(r["date"], r["code"])].get(factor)
                              for r in merged.to_dict("records")]
    for col in ("low_mfe", "pop_label", "hit_2pct_before_exit", "sl5_label"):
        merged[col] = merged[col].map(boolean)
    factor_daily_rows = []
    factor_recalc_rows = []
    factor_comparisons = []
    for factor in FACTORS:
        daily = []
        for date, group in merged.groupby("date", sort=True):
            valid = group[group["low_mfe"].notna() & group[factor].map(num).notna()].copy()
            if len(valid) < 4:
                continue
            valid["factor_value"] = valid[factor].astype(float)
            valid = valid.sort_values(["factor_value", "code"], kind="mergesort")
            k = max(1, int(math.ceil(len(valid) / 3.0)))
            low, high = valid.iloc[:k], valid.iloc[-k:]
            rec = {"date": date, "factor": factor, "n": len(valid)}
            for metric in ("low_mfe", "pop_label", "hit_2pct_before_exit", "sl5_label"):
                high_rate = float(high[metric].mean())
                low_rate = float(low[metric].mean())
                rec[f"high_{metric}"] = high_rate
                rec[f"low_{metric}"] = low_rate
                rec[f"spread_{metric}"] = high_rate - low_rate
            rec["good_low_mfe"] = -rec["spread_low_mfe"]
            rec["good_pop"] = rec["spread_pop_label"]
            rec["good_hit2"] = rec["spread_hit_2pct_before_exit"]
            rec["good_sl5"] = -rec["spread_sl5_label"]
            daily.append(rec)
            factor_daily_rows.append(rec)
        good = [r["good_low_mfe"] for r in daily]
        blocks = {}
        for name, start, end in BLOCKS:
            vals = [r["good_low_mfe"] for r in daily if start <= r["date"] <= end]
            blocks[name] = {"dates": len(vals), "median_good_low_mfe": median(vals)}
        excluded = median(sorted(good)[:-1]) if len(good) >= 2 else (0.0 if good else None)
        promising_blocks = sum(v["median_good_low_mfe"] is not None and v["median_good_low_mfe"] > 0
                               for v in blocks.values())
        valid_mask = merged["low_mfe"].notna() & merged[factor].map(num).notna()
        rec = {"factor": factor, "valid_candidates": int(valid_mask.sum()), "valid_dates": len(daily),
               "low_mfe_good_median": median(good),
               "low_mfe_direction_win_rate": mean([v > 0 for v in good]),
               "pop_good_median": median([r["good_pop"] for r in daily]),
               "pop_direction_win_rate": mean([r["good_pop"] > 0 for r in daily]),
               "hit2_good_median": median([r["good_hit2"] for r in daily]),
               "sl5_good_median": median([r["good_sl5"] for r in daily]),
               "median_low_mfe_rate_high": median([r["high_low_mfe"] for r in daily]),
               "median_low_mfe_rate_low": median([r["low_low_mfe"] for r in daily]),
               "median_pop_rate_high": median([r["high_pop_label"] for r in daily]),
               "median_pop_rate_low": median([r["low_pop_label"] for r in daily]),
               "median_hit2_rate_high": median([r["high_hit_2pct_before_exit"] for r in daily]),
               "median_hit2_rate_low": median([r["low_hit_2pct_before_exit"] for r in daily]),
               "median_sl5_rate_high": median([r["high_sl5_label"] for r in daily]),
               "median_sl5_rate_low": median([r["low_sl5_label"] for r in daily]),
               "promising_blocks": promising_blocks, "excl_max_date_good_low_mfe_median": excluded,
               "direction_stable_exploratory": promising_blocks >= 2 and excluded is not None and excluded > 0,
               "block_summary": blocks}
        factor_recalc_rows.append(rec)
        official = factor_official[factor_official["factor"] == factor].iloc[0]
        metrics = [k for k in rec if k not in ("factor", "block_summary")]
        for metric in metrics:
            expected = official.get(metric)
            if metric in ("valid_candidates", "valid_dates", "promising_blocks"):
                match = int(float(expected)) == rec[metric]
            elif metric == "direction_stable_exploratory":
                match = boolean(expected) == rec[metric]
            else:
                match = close_enough(expected, rec[metric], 1e-11)
            factor_comparisons.append({"factor": factor, "metric": metric, "recalc": rec[metric],
                                       "official": expected, "match": match})
        for block in blocks:
            for metric in ("dates", "median_good_low_mfe"):
                expected = summary["factors"][factor]["block_summary"][block][metric]
                match = (int(expected) == blocks[block][metric] if metric == "dates"
                         else close_enough(expected, blocks[block][metric], 1e-11))
                factor_comparisons.append({"factor": factor, "metric": f"{block}.{metric}",
                                           "recalc": blocks[block][metric], "official": expected, "match": match})
    check("factor_stats_all_match", all(x["match"] for x in factor_comparisons),
          [x for x in factor_comparisons if not x["match"]][:20], [])
    range_rec = next(x for x in factor_recalc_rows if x["factor"] == "range_position_30m")
    check("range_position_only_auxiliary_observation",
          range_rec["valid_candidates"] == 881 and range_rec["valid_dates"] == 20
          and close_enough(range_rec["low_mfe_good_median"], 0.0438349742147211)
          and range_rec["direction_stable_exploratory"] and len(complete_dates) < 20,
          {k: range_rec[k] for k in ("valid_candidates", "valid_dates", "low_mfe_good_median",
                                      "direction_stable_exploratory")})

    # 独立核对延迟确认名单、逐笔费用与 cohort 权益。
    pair_index = {(r["variant"], r["entry_date"], r["code"]): r for r in pairs.to_dict("records")}
    eligible_dates = audit.loc[audit["status"] == "eligible", "date"].tolist()
    selection_mismatches = []
    confirmation_mismatches = []
    for date in eligible_dates:
        day_pool = pool[pool["date"] == date].copy()
        if day_pool.empty:
            continue
        day_pool["gap_num"] = day_pool["gap"].astype(float)
        selected = day_pool.sort_values(["gap_num", "code"], ascending=[False, True]).head(4)
        for rank, selected_row in enumerate(selected.to_dict("records"), 1):
            for variant in ("10:30", "10:15"):
                pair = pair_index.get((variant, date, selected_row["code"]))
                if pair is None:
                    selection_mismatches.append({"date": date, "code": selected_row["code"], "variant": variant})
                    continue
                if int(float(pair["rank"])) != rank or not close_enough(pair["baseline_entry_price"], selected_row["entry_price"]):
                    selection_mismatches.append({"date": date, "code": selected_row["code"], "variant": variant})
                rec = confirm(selected_row["code"], date, variant)
                if not rec["data_ok"]:
                    confirmation_mismatches.append({"date": date, "code": selected_row["code"], "variant": variant,
                                                    "issue": "raw_data_insufficient"})
                    continue
                if boolean(pair["confirmed"]) != rec["ok"] or text(pair.get("confirm_reason")) != rec["reason"] \
                        or not close_enough(pair["delayed_entry_price"], rec["entry_price"]):
                    confirmation_mismatches.append({"date": date, "code": selected_row["code"], "variant": variant,
                                                    "official": pair, "recalc": rec})
    check("delayed_baseline_selection_frozen", not selection_mismatches, selection_mismatches[:20], [])
    check("delayed_confirmation_all_match", not confirmation_mismatches, confirmation_mismatches[:3], [])

    delayed_cohort_recalc = []
    delayed_summaries = {}
    equity_mismatches = []
    for variant in ("10:30", "10:15"):
        variant_pairs = pairs[pairs["variant"] == variant]
        paired_dates = sorted(variant_pairs.loc[variant_pairs["in_paired_stats"].str.lower() == "true",
                                                "entry_date"].unique())
        deltas = []
        all_day_deltas = []
        for date in paired_dates:
            day_pairs = variant_pairs[variant_pairs["entry_date"] == date].sort_values("rank")
            confirmed = []
            for pair in day_pairs.to_dict("records"):
                if boolean(pair["confirmed"]):
                    confirmed.append({"code": pair["code"], "date": date, "entry_clock": variant,
                                      "entry_price": float(pair["delayed_entry_price"]),
                                      "dev20": float(cand_by_key[(date, pair["code"])]["dev20"]), "pair": pair})
            fills = allocate(confirmed)
            check_qty = len(fills) == int(day_pairs["confirmed"].str.lower().eq("true").sum())
            if not check_qty:
                equity_mismatches.append({"date": date, "variant": variant, "issue": "allocation_fill_count"})
            for fill in fills:
                pair = fill["pair"]
                if int(float(pair["delayed_qty"])) != fill["qty"]:
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "qty"})
                exit_result = expected_exit(fill["code"], date, fill["entry_price"], fill["dev20"])
                if exit_result.get("status") != "closed":
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "delayed_exit_open"})
                    continue
                fill["exit"] = exit_result
                fill["values"] = trade_values(fill["entry_price"], fill["qty"], exit_result["exit_price"])
                for key in ("delayed_exit_date", "delayed_exit_reason"):
                    official_key = key.replace("delayed_", "")
                    if str(pair[key]) != str(exit_result[official_key]):
                        equity_mismatches.append({"date": date, "code": fill["code"], "issue": key})
                if not close_enough(pair["delayed_net_return_pct"], fill["values"]["net_return_pct"], 1e-9):
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "delayed_net_return"})
                path = path_labels(fill["code"], date, variant, fill["entry_price"],
                                   exit_result["exit_date"], exit_result["exit_reason"])
                if path is None or boolean(pair["delayed_low_mfe"]) != path["low_mfe"] \
                        or not close_enough(pair["delayed_mfe"], path["mfe"], 1e-10):
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "delayed_path"})
                if boolean(pair["delayed_pop"]) != (exit_result["exit_reason"] == "pop_sell") \
                        or boolean(pair["delayed_sl5"]) != (exit_result["exit_reason"] == "sl5_deep"):
                    equity_mismatches.append({"date": date, "code": fill["code"], "issue": "delayed_exit_labels"})
            fills = [x for x in fills if "values" in x]
            delayed_equity = START + sum((x["values"]["net_pnl"] for x in fills), Decimal(0))
            delayed_return = float(delayed_equity / START - 1)
            base_day = hist_trades[(hist_trades["entry_date"] == date)
                                   & (hist_trades["arm"] == "gap_descending")]
            base_closed = base_day[base_day["round_trip_status"] == "closed_data_complete"]
            base_pnl = Decimal(0)
            base_turnover = Decimal(0)
            for trade in base_closed.to_dict("records"):
                values = trade_values(float(trade["entry_price"]), int(float(trade["qty"])),
                                      float(trade["exit_price"]))
                base_pnl += values["net_pnl"]
                base_turnover += values["buy_notional"] + values["sell_notional"]
                if not close_enough(trade["net_pnl"], values["net_pnl"], 1e-7):
                    equity_mismatches.append({"date": date, "code": trade["code"], "issue": "baseline_net_pnl"})
            base_equity = START + base_pnl
            base_return = float(base_equity / START - 1)
            official_cohort = cohorts[(cohorts["entry_date"] == date) & (cohorts["variant"] == variant)].iloc[0]
            if not close_enough(official_cohort["baseline_return"], base_return, 1e-11) \
                    or not close_enough(official_cohort["delayed_return"], delayed_return, 1e-11):
                equity_mismatches.append({"date": date, "variant": variant, "issue": "cohort_final_equity",
                                          "base_recalc": base_return, "delayed_recalc": delayed_return})
            delayed_turnover = sum((x["values"]["buy_notional"] + x["values"]["sell_notional"] for x in fills), Decimal(0))
            delta = delayed_return - base_return
            cost10 = float((delayed_equity - delayed_turnover * Decimal("0.001")) / START - 1) \
                - float((base_equity - base_turnover * Decimal("0.001")) / START - 1)
            cost20 = float((delayed_equity - delayed_turnover * Decimal("0.002")) / START - 1) \
                - float((base_equity - base_turnover * Decimal("0.002")) / START - 1)
            deltas.append(delta)
            base_eq_rows = hist_equity[(hist_equity["entry_date"] == date)
                                       & (hist_equity["arm"] == "gap_descending")]
            base_daily = {r["date"]: float(r["total_equity"]) for r in base_eq_rows.to_dict("records")
                          if num(r.get("total_equity")) is not None}
            delayed_daily = independent_daily_equity(date, fills)
            dates = sorted(set(base_daily) | set(delayed_daily))
            last_base = last_delayed = None
            official_days = {x["date"]: x for x in summary["delayed_summary"][variant]["cohorts"]
                             if x["entry_date"] == date for x in x["day_deltas"]}
            for day in dates:
                if day in base_daily:
                    last_base = base_daily[day]
                if day in delayed_daily:
                    last_delayed = delayed_daily[day]
                if last_base is not None and last_delayed is not None:
                    day_delta = last_delayed / float(START) - last_base / float(START)
                    all_day_deltas.append(day_delta)
                    official_day = official_days.get(day)
                    if official_day is None or not close_enough(official_day["delta_day"], day_delta, 1e-10):
                        equity_mismatches.append({"date": date, "variant": variant, "day": day,
                                                  "issue": "daily_equity_delta"})
            price_changes = [float(r["price_change_pct"]) for r in day_pairs.to_dict("records")
                             if boolean(r["confirmed"])]
            rec = {"entry_date": date, "variant": variant, "original_entries": len(day_pairs),
                   "confirmed_entries": int(day_pairs["confirmed"].str.lower().eq("true").sum()),
                   "skipped_entries": int(day_pairs["confirmed"].str.lower().eq("false").sum()),
                   "baseline_return": base_return, "delayed_return": delayed_return, "delta": delta,
                   "delta_10bp": cost10, "delta_20bp": cost20,
                   "avg_price_change_pct_day": mean(price_changes),
                   "baseline_low_mfe": sum(boolean(r["baseline_low_mfe"]) is True for r in day_pairs.to_dict("records")),
                   "baseline_pop": sum(boolean(r["baseline_pop"]) is True for r in day_pairs.to_dict("records")),
                   "baseline_sl5": sum(boolean(r["baseline_sl5"]) is True for r in day_pairs.to_dict("records")),
                   "delayed_low_mfe": sum(path_labels(x["code"], date, variant, x["entry_price"],
                                                      x["exit"]["exit_date"], x["exit"]["exit_reason"])["low_mfe"] for x in fills),
                   "delayed_pop": sum(x["exit"]["exit_reason"] == "pop_sell" for x in fills),
                   "delayed_sl5": sum(x["exit"]["exit_reason"] == "sl5_deep" for x in fills),
                   "skipped_baseline_pop": sum((not boolean(r["confirmed"])) and boolean(r["baseline_pop"]) is True
                                               for r in day_pairs.to_dict("records"))}
            delayed_cohort_recalc.append(rec)
        recs = [x for x in delayed_cohort_recalc if x["variant"] == variant]
        time_blocks = {name: {"days": sum(start <= x["entry_date"] <= end for x in recs),
                              "mean_delta": mean([x["delta"] for x in recs if start <= x["entry_date"] <= end])}
                       for name, start, end in BLOCKS}
        delayed_summaries[variant] = {
            "paired_days": len(recs), "original_entries": sum(x["original_entries"] for x in recs),
            "confirmed_entries": sum(x["confirmed_entries"] for x in recs),
            "skipped_entries": sum(x["skipped_entries"] for x in recs),
            "mean_delta_final": mean(deltas), "median_delta_final": median(deltas),
            "paired_t": paired_t(deltas), "worst_day_delta": min(all_day_deltas),
            "excl_max_delta_mean": mean(sorted(deltas)[:-1]),
            "mean_avg_price_change_pct_day_weighted": mean([x["avg_price_change_pct_day"] for x in recs]),
            "mean_avg_price_change_pct_trade_weighted": mean([
                float(r["price_change_pct"]) for r in variant_pairs.to_dict("records")
                if boolean(r["in_paired_stats"]) and boolean(r["confirmed"])]),
            "mean_delta_10bp": mean([x["delta_10bp"] for x in recs]),
            "mean_delta_20bp": mean([x["delta_20bp"] for x in recs]),
            "baseline_low_mfe": sum(x["baseline_low_mfe"] for x in recs),
            "delayed_low_mfe_entered": sum(x["delayed_low_mfe"] for x in recs),
            "baseline_pop": sum(x["baseline_pop"] for x in recs),
            "delayed_pop_entered": sum(x["delayed_pop"] for x in recs),
            "skipped_baseline_pop": sum(x["skipped_baseline_pop"] for x in recs),
            "baseline_sl5": sum(x["baseline_sl5"] for x in recs),
            "delayed_sl5_entered": sum(x["delayed_sl5"] for x in recs),
            "time_blocks": time_blocks}
        official = summary["delayed_summary"][variant]
        metrics = ("paired_days", "original_entries", "confirmed_entries", "skipped_entries",
                   "mean_delta_final", "median_delta_final", "paired_t", "worst_day_delta",
                   "excl_max_delta_mean", "mean_delta_10bp", "mean_delta_20bp", "baseline_low_mfe",
                   "delayed_low_mfe_entered", "baseline_pop", "delayed_pop_entered", "skipped_baseline_pop",
                   "baseline_sl5", "delayed_sl5_entered")
        for metric in metrics:
            official_metric = "mean_avg_price_change_pct" if metric == "mean_avg_price_change_pct_day_weighted" else metric
            if metric not in official:
                continue
            expected = official[metric]
            observed = delayed_summaries[variant][metric]
            match = int(expected) == observed if metric in ("paired_days", "original_entries", "confirmed_entries",
                    "skipped_entries", "baseline_low_mfe", "delayed_low_mfe_entered", "baseline_pop",
                    "delayed_pop_entered", "skipped_baseline_pop", "baseline_sl5", "delayed_sl5_entered") \
                else close_enough(expected, observed, 1e-10)
            check(f"delayed_{variant}_{metric}", match, observed, expected)
        check(f"delayed_{variant}_day_weighted_price", close_enough(
            official["mean_avg_price_change_pct"], delayed_summaries[variant]["mean_avg_price_change_pct_day_weighted"]),
            delayed_summaries[variant]["mean_avg_price_change_pct_day_weighted"], official["mean_avg_price_change_pct"])
        for block in BLOCKS:
            for metric in ("days", "mean_delta"):
                observed = time_blocks[block[0]][metric]
                expected = official["time_blocks"][block[0]][metric]
                match = int(expected) == observed if metric == "days" else close_enough(expected, observed, 1e-10)
                check(f"delayed_{variant}_{block[0]}_{metric}", match, observed, expected)
    check("delayed_trade_and_equity_reconciliation", not equity_mismatches, equity_mismatches[:20], [])

    pd.DataFrame(factor_daily_rows).to_csv(OUT / "factor_daily_recalc.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame([{k: v for k, v in row.items() if k != "block_summary"} for row in factor_recalc_rows]) \
        .to_csv(OUT / "factor_recalc.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(factor_comparisons).to_csv(OUT / "factor_comparisons.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(delayed_cohort_recalc).to_csv(OUT / "delayed_cohort_recalc.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(checks).to_csv(OUT / "checks.csv", index=False, encoding="utf-8-sig")
    write_json(OUT / "raw_feature_audit.json", {"coverage": feature_coverage,
                                               "mismatch_count": len(feature_mismatches),
                                               "mismatch_examples": feature_mismatches[:50]})
    write_json(OUT / "outcome_audit.json", {"labeled": labeled_n,
                                           "mismatch_count": len(outcome_mismatches),
                                           "mismatch_examples": outcome_mismatches[:50]})
    write_json(OUT / "delayed_recalc.json", delayed_summaries)
    critical_failures = [x for x in checks if x["severity"] == "critical" and not x["passed"]]
    acceptance = {"independent_recalculation_pass": not critical_failures,
                  "critical_failure_count": len(critical_failures),
                  "critical_failures": critical_failures,
                  "label_complete_days": len(complete_dates),
                  "strict_pit_eligible_complete_days": len(clean_complete),
                  "strict_excluded_complete_dates": sorted(set(complete_dates) - set(clean_complete)),
                  "proposed_disposition": "ACCEPT_EXPLORATION_DISPOSITION" if not critical_failures else "RETURN_FOR_FIX",
                  "formal_challenger_authorized": False,
                  "production_change_authorized": False,
                  "notes": ["range_position_30m 仅为不完整候选级辅助样本观察，不是有效因子。",
                            "B 的价格变化报告值为逐日均值的日等权平均，另披露交易等权值。",
                            "探索验收不等于正式晋级、模拟盘或实盘放行。"]}
    write_json(OUT / "acceptance_summary.json", acceptance)
    print(json.dumps(json_safe({"out": str(OUT), "checks": len(checks),
                                "critical_failures": len(critical_failures),
                                "strict_pit_complete_days": len(clean_complete),
                                "delayed": delayed_summaries,
                                "disposition": acceptance["proposed_disposition"]}),
                     ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if critical_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
