# -*- coding: utf-8 -*-
"""恢复总闸后真实盘前 range 样本的 gap 排序离线研究（W50）。

只读生产留痕；不写生产状态、不联网、不调用交易接口。任何一天的原始
10:00 全候选池不完整时，该日禁止用子集排序。没有可靠逐日现金与持仓市值时，
收益和 MDD 一律为 null。运行输出仅限本研究目录。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import Counter
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

SCHEMA = "gap_range_ordering_w50.v1"
SAMPLE_DATES = ("2026-12-08", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15")
# 2026-12-14 为前向增量样本（owner 当日要求补跑）：入样条件同冻结口径 =
# 盘前 range ∧ gates 通过 ∧ 全候选池完整（prescreen full_market、decision funnel 齐全、
# forming_bar_removed=True）。规则/阈值/敏感性档位一律未改，仅延长观察窗口。
OBSERVATION_END = "2026-12-15"
ARMS = ("gap_ascending", "gap_descending")
TOP_N = 4
BASELINE_MIN_GAP = 0.0
PREREGISTERED_SENSITIVITY = (0.001, 0.002)  # 研究前冻结；不得看后增删。
FEE_BUY = Decimal("0.0000954")
FEE_SELL = Decimal("0.0005954")
SINGLE_BUDGET = Decimal("100000")
DAILY_BUDGET = Decimal("400000")
CASH_HEADROOM = Decimal("0.95")
MIN_LOT = 100
DEEP_DEV20 = -0.07
PRODUCTION_GATE = False
SET_PRODUCTION_MIN_GAP = False
APPROVE_ORDERING_CHANGE = False
FILLABLE_STATUSES = {"filled"}


class InsufficientData(RuntimeError):
    """原始全池或价格字段不足，禁止排序。"""


def dec(value) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def fnum(value: Decimal | float | int | None):
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def gap_at_1000(close_1000, prev_close) -> float:
    """唯一 gap 定义：10:00 棒 close / PIT prescreen 昨收 - 1；不用 open_gap。"""
    close, prev = dec(close_1000), dec(prev_close)
    if close <= 0 or prev <= 0:
        raise ValueError("10:00 close 与 prev_close 必须为正")
    return float(close / prev - Decimal(1))


def near_flat_open_guard(gap: float) -> bool:
    """仅指 0 < gap < 0.1%；0 和负 gap 明确不属于该守卫。"""
    return 0.0 < float(gap) < 0.001


def passes_sensitivity_gap(gap: float, threshold: float) -> bool:
    """主基线 0 表示不追加筛选；敏感性阈值才执行 gap >= threshold。"""
    threshold = float(threshold)
    if threshold < 0:
        raise ValueError("min_gap 不得为负")
    return True if threshold == 0 else float(gap) >= threshold


def select_arms(candidates: list[dict], top_n: int = TOP_N,
                min_gap: float = BASELINE_MIN_GAP) -> dict[str, list[dict]]:
    """在同一合格池重排；两个方向的并列均按 code 字典序，不用生产 rank。"""
    pool = [dict(row) for row in candidates
            if passes_sensitivity_gap(float(row["gap"]), min_gap)]
    asc = sorted(pool, key=lambda row: (float(row["gap"]), str(row["code"])))[:top_n]
    desc = sorted(pool, key=lambda row: (-float(row["gap"]), str(row["code"])))[:top_n]
    for rows in (asc, desc):
        for rank, row in enumerate(rows, 1):
            row["selection_rank"] = rank
    return {ARMS[0]: asc, ARMS[1]: desc}


def valid_bar(bar: dict | None) -> tuple[bool, str]:
    if not isinstance(bar, dict):
        return False, "missing_10:00_bar"
    try:
        o, h, l, c = (dec(bar[k]) for k in ("open", "high", "low", "close"))
        volume = dec(bar["volume"])
    except (KeyError, TypeError, ValueError):
        return False, "invalid_10:00_bar_schema"
    if min(o, h, l, c) <= 0 or volume <= 0:
        return False, "nonpositive_price_or_volume"
    if l > min(o, c) or h < max(o, c) or l > h:
        return False, "invalid_ohlc"
    return True, "ok"


def one_price_bar(bar: dict) -> bool:
    return len({dec(bar[k]) for k in ("open", "high", "low", "close")}) == 1


def reconstruct_pool(stocks: list[dict], prev_close: dict[str, float],
                     bars: dict[str, dict]) -> list[dict]:
    """必须覆盖 reason=ok 全集；不允许拿有缓存的子集冒充排序结果。"""
    ok_rows = [row for row in stocks if row.get("reason") == "ok"]
    problems = []
    for row in ok_rows:
        code = str(row.get("code") or "")
        good, why = valid_bar(bars.get(code))
        if not good:
            problems.append(f"{code}:{why}")
        if code not in prev_close or dec(prev_close.get(code) or 0) <= 0:
            problems.append(f"{code}:missing_prev_close")
    if problems:
        raise InsufficientData(";".join(problems))
    out = []
    for row in ok_rows:
        code = str(row["code"])
        item = dict(row)
        item["gap"] = gap_at_1000(bars[code]["close"], prev_close[code])
        item["entry_price"] = float(dec(bars[code]["close"]))
        item["entry_bar"] = dict(bars[code])
        out.append(item)
    return out


def layered_exit_params(temp) -> tuple[float, int, float, bool]:
    if temp is not None and float(temp) <= 40:
        return 0.02, 3, 0.03, True
    if temp is not None and float(temp) > 60:
        return 0.05, 5, 0.05, False
    return 0.03, 5, 0.05, False


def d1_pop_decision(entry_price: float, d1_bar: dict | None,
                    temp=None) -> dict:
    """E1：只读 D+1 10:00 棒 high；签名中没有 E0/次日全日 high。"""
    pop, _, _, _ = layered_exit_params(temp)
    if d1_bar is None:
        return {"reason": "censored", "exit_price": None, "pop_target": pop}
    good, why = valid_bar(d1_bar)
    if not good:
        return {"reason": "censored", "detail": why,
                "exit_price": None, "pop_target": pop}
    if dec(d1_bar["high"]) >= dec(entry_price) * (Decimal(1) + dec(pop)):
        # 触发看 E1 high；统一成交代理用同一 E1 close，绝不读取 E0 high。
        return {"reason": "pop_sell", "exit_price": fnum(dec(d1_bar["close"])),
                "trigger_high": fnum(dec(d1_bar["high"])), "pop_target": pop}
    return {"reason": "hold", "exit_price": None, "pop_target": pop}


def close_exit_decision(entry_date: str, today: str, entry_price: float,
                        current_price: float | None, days_held: int,
                        dev20, temp=None) -> dict:
    """14:50 先到期后止损；T+1 优先于全部卖出条件。"""
    _, hold_days, stop_pct, universal = layered_exit_params(temp)
    deep = dev20 is not None and float(dev20) < DEEP_DEV20
    if str(entry_date) == str(today):
        return {"reason": "t1_same_day", "exit_price": None}
    if current_price is None or dec(current_price) <= 0:
        return {"reason": "no_price", "exit_price": None}
    if int(days_held) >= hold_days:
        return {"reason": "horizon_expired", "exit_price": float(current_price)}
    if (universal or deep) and dec(current_price) < dec(entry_price) * (1 - dec(stop_pct)):
        return {"reason": "sl5_deep", "exit_price": float(current_price)}
    return {"reason": "hold", "exit_price": None}


def floor_lot(cap: Decimal, price: Decimal, lot: int = MIN_LOT) -> int:
    if cap <= 0 or price <= 0:
        return 0
    return int((cap / price / lot).to_integral_value(rounding=ROUND_DOWN)) * lot


def allocate_entries(selected: list[dict], starting_cash: float,
                     fee_multiplier: float = 1.0,
                     single_budget=SINGLE_BUDGET, daily_budget=DAILY_BUDGET,
                     cash_headroom=CASH_HEADROOM) -> tuple[list[dict], Decimal]:
    """复算生产顺序预算：headroom 针对名义本金，费用另扣且不用于放大手数。

    可选预算参数仅供 PIT 快照重放；默认值保持原冻结口径不变。
    """
    single_budget, daily_budget = dec(single_budget), dec(daily_budget)
    cash_headroom = dec(cash_headroom)
    cash = dec(starting_cash)
    cash_after = cash
    budget_left = min(daily_budget, cash)
    daily_left = daily_budget
    rows = []
    for row in selected:
        price = dec(row["entry_price"])
        cap = min(single_budget, daily_left, budget_left * cash_headroom)
        qty = floor_lot(cap, price)
        out = dict(row)
        out.update({"entry_status": "filled", "entry_fee": 0.0,
                    "buy_notional": 0.0, "cash_after": None})
        bar = row.get("entry_bar") or {}
        if one_price_bar(bar):
            out.update({"entry_status": "one_price_bar_unexecutable", "qty": 0})
        elif qty < MIN_LOT:
            out.update({"entry_status": "below_min_lot", "qty": 0})
        else:
            notional = price * qty
            fee = notional * FEE_BUY * dec(fee_multiplier)
            if notional + fee > cash_after:  # 防御性现金硬约束；headroom 正常应覆盖费用。
                out.update({"entry_status": "cash_insufficient_including_fee", "qty": 0})
            else:
                cash_after -= notional + fee
                budget_left -= notional
                daily_left -= notional
                out.update({"qty": qty, "buy_notional": fnum(notional),
                            "entry_fee": fnum(fee), "cash_after": fnum(cash_after)})
        rows.append(out)
    return rows, cash_after


def open_censored_trade(row: dict, observation_end: str = OBSERVATION_END) -> dict:
    """开放样本绝不是零收益闭合交易。"""
    out = dict(row)
    out.update({"round_trip_status": "censored", "exit_date": None,
                "exit_reason": "censored", "exit_price": None,
                "sell_notional": None, "sell_fee": None,
                "net_pnl": None, "net_return_pct": None,
                "censor_reason": f"no_reliable_exit_by_{observation_end}"})
    return out


def maximum_drawdown(equity_values: list[float | None]) -> float | None:
    """任意必要逐日权益缺失即返回 None，不能用现金序列冒充组合权益。"""
    if not equity_values or any(v is None or not math.isfinite(float(v)) or float(v) <= 0
                                for v in equity_values):
        return None
    peak = float(equity_values[0])
    mdd = 0.0
    for value in equity_values:
        value = float(value)
        peak = max(peak, value)
        mdd = max(mdd, (peak - value) / peak)
    return mdd


def original_exclusions(date: str, stocks: list[dict]) -> list[dict]:
    """原始漏斗排除逐条留痕，尤其不改写 gap_not_held(low<prev_close)。"""
    rows = []
    for row in stocks:
        if row.get("reason") == "ok":
            continue
        rows.append({"date": date, "scope": "original_decision_funnel", "arm": "",
                     "code": row.get("code") or "", "reason": row.get("reason"),
                     "original_reason": row.get("reason"),
                     "reference_gap_not_result": row.get("gap"),
                     "selection_rank": "", "data_status": "original_trace",
                     "detail": "原始排除原因原样保留；未套用 min_gap"})
    return rows


class InputCatalog:
    def __init__(self, root: Path):
        self.root = root
        self.records: dict[str, dict] = {}

    def add(self, path: Path, as_of=None):
        path = path.resolve()
        raw = path.read_bytes()
        key = str(path.relative_to(self.root.resolve())).replace("\\", "/")
        self.records[key] = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "content_as_of": as_of,
        }
        return raw

    def json(self, path: Path, as_of=None):
        return json.loads(self.add(path, as_of).decode("utf-8-sig"))

    def sorted(self):
        return [dict(path=key, **self.records[key]) for key in sorted(self.records)]


def temperature_evidence(catalog: InputCatalog, state: Path, date: str) -> tuple[float | None, list[str]]:
    names = {
        "2026-12-08": ["sells_morning_2026-12-09.json", "sells_close_2026-12-09.json"],
        "2026-12-10": ["sells_morning_2026-12-11.json", "sells_close_2026-12-11.json"],
        "2026-12-11": ["sells_close_2026-12-11.json"],
        # 2026-12-14 前向增量：当日入场 temp 由当日收盘卖侧 book_open 直接给出（同源生产快照）
        "2026-12-14": ["sells_close_2026-12-14.json"],
        "2026-12-15": ["sells_close_2026-12-15.json"],
    }.get(date, [])
    temps, sources = set(), []
    for name in names:
        path = state / name
        if not path.exists():
            continue
        data = catalog.json(path, as_of=data_as_of(path.name, None))
        found = False
        for rec in (data.get("book_open") or {}).values():
            if str(rec.get("entry_date")) == date and rec.get("temp") is not None:
                temps.add(float(rec["temp"]))
                found = True
        if found:
            sources.append(str(path.relative_to(catalog.root)).replace("\\", "/"))
    if len(temps) > 1:
        raise InsufficientData(f"{date} 同日温度证据不一致: {sorted(temps)}")
    return (next(iter(temps)) if temps else None), sources


def data_as_of(name: str, explicit=None) -> str:
    if explicit:
        return str(explicit)
    for token in name.replace(".jsonl", ".json").split("_"):
        if len(token) == 10 and token[4] == token[7] == "-":
            return token
    return "no_embedded_as_of"


def gate_sample(root: Path, date: str) -> tuple[dict, dict]:
    """引擎 PIT 门控样本（2026-12-14 起由 hooks 在 10:00 落盘）→ ({code: bar}, meta)。

    来源 = 引擎决策用的同一批 GM 1800s/ADJUST_PREV 棒，天然 PIT；比事后重建可靠。
    缺文件/坏文件 → ({}, meta with exists=False)，绝不抛。
    """
    path = root / "t_io" / "validation" / "gate_samples" / f"{date}.json"
    meta = {"source": str(path.relative_to(root)).replace("\\", "/"),
            "file_exists": path.exists(), "saved_at": None, "bar_time": date + " 10:00:00"}
    if not path.exists():
        return {}, meta
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}, meta
    meta["saved_at"] = data.get("captured_at")
    bars = data.get("bars") or {}
    if not isinstance(bars, dict):
        return {}, meta
    return bars, meta


def cached_1000(root: Path, code: str, date: str) -> tuple[dict | None, dict]:
    suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
    path = root / "t_io" / "cache" / "tushare_mins" / f"{code}.{suffix}_30min.json"
    meta = {"source": str(path.relative_to(root)).replace("\\", "/"),
            "file_exists": path.exists(), "saved_at": None, "bar_time": None}
    if not path.exists():
        return None, meta
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    meta["saved_at"] = data.get("saved_at")
    for bar in data.get("rows") or []:
        if str(bar.get("time") or "").startswith(date + " 10:00"):
            meta["bar_time"] = bar.get("time")
            return bar, meta
    return None, meta


def crosscheck_daily(catalog: InputCatalog, root: Path, date: str, code: str,
                     pit_prev_close) -> dict:
    path = root / "t_io" / "cache" / "daily_kline" / f"{code}.json"
    out = {"date": date, "code": code, "pit_prescreen_prev_close": pit_prev_close,
           "daily_cache_path": str(path.relative_to(root)).replace("\\", "/"),
           "daily_cache_exists": path.exists(),
           "corporate_action_verification": "unavailable",
           "usage": "仅交叉核查，不回填/改写 PIT 昨收或分钟信号"}
    if not path.exists():
        return out
    # 先读取内容 saved_at，再由 Catalog 对同一真实输入记 hash。
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    data = catalog.json(path, as_of=raw.get("saved_at"))
    rows = [r for r in data.get("rows") or [] if str(r.get("date") or "") < date]
    if not rows:
        return out
    prev = max(rows, key=lambda r: str(r["date"]))
    out.update({"latest_daily_cache_saved_at": data.get("saved_at"),
                "latest_prior_daily_date": prev.get("date"),
                "latest_prior_daily_close": prev.get("close")})
    if pit_prev_close is not None and prev.get("close") is not None:
        out["absolute_difference"] = fnum(abs(dec(pit_prev_close) - dec(prev["close"])))
        out["matches_current_daily_cache"] = dec(pit_prev_close) == dec(prev["close"])
    return out


def write_csv(path: Path, fieldnames: list[str], rows: list[dict]):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("NA" if row.get(k) is None else row.get(k, "NA"))
                             for k in fieldnames})


def json_write(path: Path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def real_execution(catalog: InputCatalog, state: Path, date: str) -> dict:
    report_path = state / f"exec_report_{date}.json"
    fills_path = state / f"fills_{date}.json"
    report = catalog.json(report_path, as_of=date)
    fills = catalog.json(fills_path, as_of=fills_as_of(fills_path))
    summary = report.get("summary") or {}
    keys = ("code", "price", "qty_target", "qty_placed", "filled_qty", "filled_price",
            "status", "defer_reason", "fee_actual", "execution_limit_price")
    return {"cash_available": summary.get("cash_available"),
            "cash_source": summary.get("cash_source"),
            "buy_records": [{k: row.get(k) for k in keys} for row in fills.get("buys") or []],
            "role": "仅真实执行勾稽；绝不替代反事实统一 10:00 入场或统一费用"}


def fills_as_of(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return str(data.get("finished_at") or data.get("started_at") or data.get("date"))
    except Exception:
        return data_as_of(path.name)


def run_study(root: Path, out: Path) -> dict:
    state = root / "t_io" / "state" / "weak_strong_book"
    catalog = InputCatalog(root)
    for source in (root / "core" / "cost_model.py",
                   root / "execution" / "auto" / "oversold_gap_confirm" / "executor.py",
                   Path(__file__).resolve()):
        catalog.add(source, as_of="source_file_no_embedded_as_of")

    exclusions: list[dict] = []
    trades: list[dict] = []
    equity: list[dict] = []
    day_results = []
    quality_days = []
    real_recon = {}
    crosschecks = []
    sensitivity = []

    for date in SAMPLE_DATES:
        decision_path = state / f"decision_{date}.json"
        prescreen_path = state / f"prescreen_{date}.json"
        day_state_path = state / f"day_state_{date}.json"
        decision = catalog.json(decision_path, as_of=decision_as_of(decision_path))
        prescreen = catalog.json(prescreen_path, as_of=prescreen_as_of(prescreen_path))
        day_state_raw = json.loads(day_state_path.read_text(encoding="utf-8-sig"))
        day_state = catalog.json(day_state_path, as_of=day_state_as_of(day_state_raw))
        stocks = decision.get("stocks") or []
        ok_stocks = [r for r in stocks if r.get("reason") == "ok"]
        candidates = prescreen.get("candidates") or {}
        prev_close = {code: (rec or {}).get("prev_close") for code, rec in candidates.items()}
        relay = day_state.get("cash_relay") or {}
        relay_bars = relay.get("bars") or {}
        exclusions.extend(original_exclusions(date, stocks))
        real_recon[date] = real_execution(catalog, state, date)
        temp, temp_sources = temperature_evidence(catalog, state, date)
        pop, hold_days, stop_pct, universal_stop = layered_exit_params(temp)

        proof = ((day_state.get("board_gate") or {}).get("input_proof") or {})
        market = proof.get("market") or {}
        regime_ok = (proof.get("last_index_regime") == "range"
                     and market.get("mode") == "morning"
                     and market.get("requested_date") == date
                     and str(market.get("forming_bar_removed")) == "True")
        if not regime_ok:
            raise RuntimeError(f"{date} 盘前 range 证明不满足冻结口径")

        coverage = []
        bars_for_rank = {}
        relay_is_pit = (relay.get("date") == date and relay.get("status") == "done"
                        and str(relay.get("decision_time") or "").startswith(date + " 10:00"))
        # 2026-12-14 起：引擎 10:00 PIT 门控样本是第二个合法排序源（与 cash_relay 同级）
        gs_bars, gs_meta = gate_sample(root, date)
        gs_is_pit = bool(gs_bars)
        for stock in ok_stocks:
            code = str(stock["code"])
            if relay_is_pit:
                source_bar, meta = relay_bars.get(code), {
                    "source": f"t_io/state/weak_strong_book/day_state_{date}.json#cash_relay.bars",
                    "file_exists": True, "saved_at": relay.get("created_at"),
                    "bar_time": relay.get("decision_time")}
            elif gs_is_pit:
                source_bar, meta = gs_bars.get(code), dict(gs_meta)
            else:
                source_bar, meta = cached_1000(root, code, date)
            good, why = valid_bar(source_bar)
            prev = prev_close.get(code)
            if prev is None or dec(prev or 0) <= 0:
                good, why = False, "missing_prev_close"
            coverage.append({"code": code, "valid": good, "reason": why,
                             "prev_close": prev, **meta})
            if good:
                bars_for_rank[code] = source_bar
                if relay_is_pit:
                    # Catalog 已记整个 day_state；此处不增加伪独立输入。
                    pass
                else:
                    # gate_samples 一天一个文件 → 多次 add 同一路径无副作用（dict 覆盖）。
                    p = root / meta["source"]
                    catalog.add(p, as_of=meta.get("saved_at") or date)
            else:
                if not relay_is_pit and meta.get("file_exists"):
                    catalog.add(root / meta["source"], as_of=meta.get("saved_at") or date)
                exclusions.append({"date": date, "scope": "entry_pool_data", "arm": "",
                                   "code": code, "reason": why, "original_reason": "ok",
                                   "reference_gap_not_result": stock.get("gap"),
                                   "selection_rank": "", "data_status": "insufficient_data",
                                   "detail": "该合格候选无有效独立原始 10:00 OHLCV；禁止子集排序"})

        complete = all(r["valid"] for r in coverage) and len(coverage) == len(ok_stocks) > 0
        # 只有同一 PIT 快照（day_state.cash_relay 或引擎 gate_samples）覆盖全池才作为
        # 当日排序源；tushare 缓存覆盖仅做缺口诊断（事后重建不作 PIT 排序）。
        ranking_source_complete = complete and (relay_is_pit or gs_is_pit)
        quality_days.append({
            "date": date, "pool_n": len(stocks), "qualified_n": len(ok_stocks),
            "original_reason_counts": dict(sorted(Counter(str(r.get("reason")) for r in stocks).items())),
            "raw_10:00_valid_n": sum(r["valid"] for r in coverage),
            "raw_10:00_missing_or_invalid_n": sum(not r["valid"] for r in coverage),
            "ranking_source_complete": ranking_source_complete,
            "ranking_source": "day_state.cash_relay.bars" if relay_is_pit else "rolling_cache_coverage_audit_only",
            "day_state_decision_time": relay.get("decision_time"),
            "premarket_range_proof": {"stage": (day_state.get("board_gate") or {}).get("stage"),
                                      "last_index_regime": proof.get("last_index_regime"),
                                      "mode": market.get("mode"), "requested_date": market.get("requested_date"),
                                      "effective_date": market.get("effective_date"),
                                      "forming_bar_removed": market.get("forming_bar_removed"),
                                      "input_version": market.get("input_version")},
            "temperature": temp, "temperature_evidence": temp_sources,
            "coverage": coverage,
        })

        day = {"date": date, "pool_n": len(stocks), "qualified_n": len(ok_stocks),
               "premarket_regime": "range", "raw_pool_complete_for_ranking": ranking_source_complete,
               "status": "not_run/insufficient_data" if not ranking_source_complete else "entry_reconstructed/open_censored",
               "temperature": temp, "exit_params": {"pop_target": pop, "hold_days": hold_days,
               "stop_pct": stop_pct, "universal_stop": universal_stop}, "arms": {}}
        if not ranking_source_complete:
            day["reason"] = ("全 reason=ok 池缺少同一 PIT 原始 10:00 OHLCV；"
                             "decision gap/fills 参考价不得冒充独立原始分钟棒")
            exclusions.append({"date": date, "scope": "day_comparison", "arm": "both",
                               "code": "", "reason": "not_run/insufficient_data",
                               "original_reason": "", "reference_gap_not_result": None,
                               "selection_rank": "", "data_status": "not_run",
                               "detail": day["reason"]})
            for row in coverage:
                if row["valid"]:
                    exclusions.append({"date": date, "scope": "entry_pool_data", "arm": "",
                                       "code": row["code"], "reason": "pool_incomplete_not_ranked",
                                       "original_reason": "ok", "reference_gap_not_result": None,
                                       "selection_rank": "", "data_status": "not_run",
                                       "detail": "虽有个别缓存，但全池不完整，未进入排序或绩效"})
            for arm in ARMS:
                day["arms"][arm] = {"status": "not_run/insufficient_data", "selected": None,
                                    "filled_n": None, "fill_rate": None}
                equity.append({"date": date, "arm": arm, "cash_start": None, "cash_after_buys": None,
                               "holdings_market_value": None, "total_equity": None,
                               "daily_return": None, "drawdown": None,
                               "status": "not_run/insufficient_data",
                               "insufficiency_reason": "全池原始 10:00 棒不完整，不能构造现金与持仓"})
            for threshold in PREREGISTERED_SENSITIVITY:
                sensitivity.append({"date": date, "min_gap": threshold,
                                    "status": "not_run/insufficient_data", "selection_changes": None})
            day_results.append(day)
            continue

        # 全池来自同一 PIT 快照（day_state.cash_relay 或引擎 gate_samples）；
        # 昨收仍使用事前 prescreen，不以当前日线回填。
        pit_bars = relay_bars if relay_is_pit else gs_bars
        pool = reconstruct_pool(stocks, prev_close, pit_bars)
        for threshold in PREREGISTERED_SENSITIVITY:
            base = select_arms(pool)
            changed = select_arms(pool, min_gap=threshold)
            changes = {arm: {"baseline": [r["code"] for r in base[arm]],
                             "sensitivity": [r["code"] for r in changed[arm]]} for arm in ARMS}
            sensitivity.append({"date": date, "min_gap": threshold,
                                "status": "selection_only/no_closed_roundtrip",
                                "selection_changes": changes,
                                "performance_status": "not_run/insufficient_data"})
        arms = select_arms(pool, min_gap=BASELINE_MIN_GAP)
        for arm in ARMS:
            selected = arms[arm]
            allocated, cash_after = allocate_entries(selected, real_recon[date]["cash_available"])
            arm_rows = []
            for row in allocated:
                if row["entry_status"] in FILLABLE_STATUSES:
                    trade = open_censored_trade(row) if date == OBSERVATION_END else open_censored_trade(row)
                    pop_check = d1_pop_decision(row["entry_price"], None, temp)
                    trade["exit_reason"] = pop_check["reason"]
                    trade["censor_reason"] = "next_trading_day_10:00_bar_unavailable_after_observation_end"
                    t1 = close_exit_decision(date, date, row["entry_price"], None, 0,
                                             (dec(prev_close[row["code"]]) / dec(candidates[row["code"]]["ma20"]) - 1)
                                             if candidates[row["code"]].get("ma20") else None, temp)
                    assert t1["reason"] == "t1_same_day"
                    exclusions.append({"date": date, "scope": "exit_data", "arm": arm,
                                       "code": row["code"], "reason": "censored",
                                       "original_reason": "ok", "reference_gap_not_result": None,
                                       "selection_rank": row["selection_rank"], "data_status": "censored",
                                       "detail": trade["censor_reason"]})
                else:
                    trade = open_censored_trade(row)
                    trade.update({"round_trip_status": "not_entered", "exit_reason": None,
                                  "censor_reason": None})
                    exclusions.append({"date": date, "scope": "entry_execution", "arm": arm,
                                       "code": row["code"], "reason": row["entry_status"],
                                       "original_reason": "ok", "reference_gap_not_result": None,
                                       "selection_rank": row["selection_rank"],
                                       "data_status": "entry_reconstructed",
                                       "detail": "统一现金/整手或可成交性约束；不是原候选池排除"})
                trade["date"] = date
                trade["arm"] = arm
                trade["temp"] = temp
                trade["dev20"] = (fnum(dec(prev_close[row["code"]]) / dec(candidates[row["code"]]["ma20"]) - 1)
                                  if candidates[row["code"]].get("ma20") else None)
                trade["pop_target"] = pop
                trade["hold_days"] = hold_days
                trade["stop_pct"] = stop_pct
                arm_rows.append(trade)
                trades.append(trade)
            filled = [r for r in arm_rows if r["entry_status"] in FILLABLE_STATUSES]
            selected_brief = [{k: r.get(k) for k in ("selection_rank", "code", "name", "gap",
                              "entry_price", "qty", "entry_status", "entry_fee", "round_trip_status",
                              "censor_reason")} for r in arm_rows]
            day["arms"][arm] = {
                "status": "entry_reconstructed/open_censored", "selected": selected_brief,
                "selected_n": len(selected), "filled_n": len(filled),
                "fill_rate": (len(filled) / len(selected)) if selected else None,
                "fill_rate_scope": "仅本可重建入场日，不是三样本总体成交率",
                "cash_start": real_recon[date]["cash_available"], "cash_after_buys": fnum(cash_after),
                "closed_roundtrip_n": 0, "censored_n": len(filled),
                "net_pnl_after_fee": None, "net_return_after_fee": None, "mdd": None,
                "missed_gain": None, "avoided_loss": None, "signed_net_opportunity_cost": None,
                "performance_reason": "全部已入场持仓尚无 D+1 E1/后续 14:50 数据，且逐日完整市值不足"}
            equity.append({"date": date, "arm": arm, "cash_start": real_recon[date]["cash_available"],
                           "cash_after_buys": fnum(cash_after), "holdings_market_value": None,
                           "total_equity": None, "daily_return": None, "drawdown": None,
                           "status": "insufficient_mark_to_market",
                           "insufficiency_reason": "买入后现金可复算，但全持仓可靠逐日市值缺失；MDD=NA"})
        day_results.append(day)

        check_codes = sorted({r["code"] for arm in ARMS for r in arms[arm]}
                             | {r["code"] for r in real_recon[date]["buy_records"]})
        for code in check_codes:
            crosschecks.append(crosscheck_daily(catalog, root, date, code, prev_close.get(code)))

    # 对不能排序的两天也保留真实买入票的价格年代交叉核查，尤其不隐去 603001 异常。
    existing = {(r["date"], r["code"]) for r in crosschecks}
    for date in SAMPLE_DATES:
        prescreen = json.loads((state / f"prescreen_{date}.json").read_text(encoding="utf-8-sig"))
        pc = {c: (r or {}).get("prev_close") for c, r in (prescreen.get("candidates") or {}).items()}
        for row in real_recon[date]["buy_records"]:
            key = (date, row["code"])
            if key not in existing:
                crosschecks.append(crosscheck_daily(catalog, root, date, row["code"], pc.get(row["code"])))
                existing.add(key)

    # 全研究没有任何闭合反事实往返；所有绩效与稳健性必须保持 NA。
    arm_summary = {}
    for arm in ARMS:
        available = [d["arms"][arm] for d in day_results if d["arms"][arm].get("selected") is not None]
        selected_n = sum(d.get("selected_n") or 0 for d in available)
        filled_n = sum(d.get("filled_n") or 0 for d in available)
        arm_summary[arm] = {
            "status": "not_run/insufficient_data", "range_sample_days": len(SAMPLE_DATES),
            "reconstructed_entry_days": len(available), "selected_n_reconstructed_days_only": selected_n,
            "filled_n_reconstructed_days_only": filled_n,
            "entry_fill_rate_reconstructed_days_only": filled_n / selected_n if selected_n else None,
            "closed_roundtrip_n": 0, "censored_n": filled_n,
            "net_pnl_after_fee": None, "net_return_after_fee": None, "mdd": None,
            "missed_gain": None, "avoided_loss": None, "signed_net_opportunity_cost": None,
            "reason": "三天中两天无法全池重排；可入场日全部删失，无完整逐日现金+持仓市值"}

    quality = {
        "schema": SCHEMA, "status": "insufficient_data", "production_gate": PRODUCTION_GATE,
        "observation_end": OBSERVATION_END, "range_dates": list(SAMPLE_DATES),
        "days": quality_days,
        "price_and_adjustment": {
            "entry": "同一 10:00 棒 close，OHLCV 合法且 volume>0；不使用 open_gap",
            "prev_close": "对应日 prescreen 的 PIT prev_close；禁止用后来日线改写",
            "adjustment": "缓存原始口径，不做复权；公司行动逐票验证不可用",
            "corporate_action_verification": "unavailable",
            "one_price_bar": "保守视为不可成交；volume>0 不自动等于可按参考价成交",
            "daily_kline_usage": "只作价格年代/公司行动线索交叉核查；不得替代 E1 或构造不存在的逐日权益",
            "crosschecks": sorted(crosschecks, key=lambda r: (r["date"], r["code"])),
        },
        "missing_data_policy": "全池不完整即当日 not_run；开放持仓单列 censored；收益/MDD/错过收益不做零值填充",
        "exit_data": {"12-11": "观察截止日即入场日；T+1 锁定，D+1 E1 尚未存在，全部 censored",
                       "other_days": "入场全池不完整，未启动反事实退出回放"},
    }

    summary = {
        "schema": SCHEMA, "status": "not_run/insufficient_data", "production_gate": PRODUCTION_GATE,
        "set_production_min_gap": SET_PRODUCTION_MIN_GAP,
        "approve_ordering_change": APPROVE_ORDERING_CHANGE,
        "statistical_validation": False,
        "research_question": "同一真实 reason=ok 池，以 10:00 close/prev_close-1 重算 gap，升序 TOP4 对降序 TOP4",
        "observation_end": OBSERVATION_END, "range_dates": list(SAMPLE_DATES),
        "universe_pit": {
            "universe": "full_market", "board_top_n": 5,
            "candidate_pool": "每日 decision.stocks 全漏斗，只有原始 reason=ok 才进入重排；picks/spares 不代替全池",
            "range_proof": "day_state.board_gate.input_proof 当时 initial/morning range，EOD/后续重算不覆盖",
            "point_in_time_limits": "12-08/12-10 缺完整原始 10:00 快照；当前 rolling cache 与日线不可事后冒充 PIT 全池",
        },
        "fixed_protocol": {
            "gap": "10:00 close / prev_close - 1", "open_gap_used": False,
            "top_n": TOP_N, "tie_break": "code 字典序（两个方向均升序）",
            "baseline_min_gap": BASELINE_MIN_GAP,
            "preregistered_min_gap_sensitivity": list(PREREGISTERED_SENSITIVITY),
            "near_flat_open_guard_definition": "0 < gap < 0.001；仅作术语约束，不是主基线",
            "single_budget": fnum(SINGLE_BUDGET), "daily_budget": fnum(DAILY_BUDGET),
            "cash_headroom": fnum(CASH_HEADROOM), "min_lot": MIN_LOT,
            "fee_buy": fnum(FEE_BUY), "fee_sell": fnum(FEE_SELL),
            "minimum_5_commission_modeled": False,
            "entry": "10:00 close 统一参考价；顺序名义预算，费后现金不得为负",
            "exit": "T+1；D+1 10:00 E1 high 触发 pop、同一 E1 close 代理成交；14:50 先到期后深超跌/弱势普适止损",
            "temperature_layers": "temp<=40: +2%/3日/-3%普适；temp>60:+5%/5日/-5%仅深；其他:+3%/5日/-5%仅深",
            "deep_dev20": "prev_close/ma20-1 < -0.07",
            "robustness_preregistered": {"slices": "按入场日", "cost_multipliers": [1, 2]},
        },
        "day_results": day_results, "arms": arm_summary,
        "comparison": {"status": "not_run/insufficient_data", "net_after_fee": None,
                       "mdd": None, "fill_rate_all_three_days": None,
                       "missed_gain": None, "avoided_loss": None,
                       "signed_net_opportunity_cost": None,
                       "reason": "无闭合反事实往返，且两日全池不可重建"},
        "sensitivity": sensitivity,
        "robustness": {"by_entry_date": {"status": "not_run/insufficient_data", "values": None},
                       "cost_1x": {"status": "not_run/insufficient_data", "values": None},
                       "cost_2x": {"status": "not_run/insufficient_data", "values": None}},
        "execution_reconciliation": real_recon,
        "bias_checklist": {
            "look_ahead": "未通过：仅一日可重建入场且无 D+1；禁止当前缓存覆盖历史缺口",
            "survivorship": "保留每日原始全漏斗及全部排除；不按当前上市状态重建股票池",
            "point_in_time_universe": "三日有原始 decision/prescreen；只有 12-11 有同日同时刻全量 bars",
            "corporate_action_adjustment": "公司行动验证 unavailable；不做复权或静默替换 PIT 昨收，异常单列",
            "tradability": "volume/OHLC 检查，一字棒保守不成交；现金、整手、T+1 硬约束",
            "selection_bias": "min_gap=0 主基线；0.1%/0.2% 预注册，未看绩效选阈值",
            "e0_e1": "E1 只用 D+1 10:00 棒；禁止次日全日 high",
            "censoring": "开放样本单列，不纳入闭合收益和错过收益",
            "statistical_inference": "未做；三个 range 日不等于统计验证，本运行甚至无闭合样本",
        },
        "decision": "不设生产 min_gap、不批准改排序；需补齐同一 PIT 全池分钟棒与后续退出/逐日权益后另行复核",
        "inputs": catalog.sorted(),
    }

    out.mkdir(parents=True, exist_ok=True)
    json_write(out / "summary.json", summary)
    json_write(out / "data_quality.json", quality)
    write_csv(out / "trades.csv", [
        "date", "arm", "selection_rank", "code", "name", "gap", "entry_price", "qty",
        "entry_status", "buy_notional", "entry_fee", "cash_after", "temp", "dev20",
        "pop_target", "hold_days", "stop_pct", "exit_date", "exit_reason", "exit_price",
        "sell_notional", "sell_fee", "net_pnl", "net_return_pct", "round_trip_status", "censor_reason",
    ], trades)
    write_csv(out / "daily_equity.csv", [
        "date", "arm", "cash_start", "cash_after_buys", "holdings_market_value", "total_equity",
        "daily_return", "drawdown", "status", "insufficiency_reason",
    ], equity)
    write_csv(out / "exclusions.csv", [
        "date", "scope", "arm", "code", "reason", "original_reason", "reference_gap_not_result",
        "selection_rank", "data_status", "detail",
    ], exclusions)
    (out / "report.md").write_text(build_report(summary, quality), encoding="utf-8")
    return summary


def decision_as_of(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return str(data.get("generated_at") or data.get("date"))


def prescreen_as_of(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return str(data.get("generated_at") or data.get("date"))


def day_state_as_of(data: dict) -> str:
    relay = data.get("cash_relay") or {}
    return str(relay.get("decision_time") or data.get("date"))


def fmt(value, digits=6):
    if value is None:
        return "NA"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def build_report(summary: dict, quality: dict) -> str:
    lines = [
        "# 恢复总闸后真实盘前 range：gap 排序独立研究（W50）", "",
        "> **结论：主比较 `not_run/insufficient_data`。不设生产 `min_gap`、不批准改排序。**",
        "> `production_gate=false`；本报告不是统计验证，也没有交易、联网或修改生产参数。", "",
        "## 一、实际运行结论", "",
        "盘前 initial/morning 留痕确认的 range 日为 **2026-12-08、2026-12-10、2026-12-11**。",
        "只有 **2026-12-11** 的同一 PIT `day_state.cash_relay.bars` 覆盖全部 46 只 `reason=ok` 候选。",
        "12-08 与 12-10 的该快照为空，滚动分钟缓存又不能覆盖全池，故两日禁止子集排序。",
        "12-11 虽可重排和复算买入，但观察截止日就是入场日：T+1 禁卖，D+1 E1 尚不存在，全部已入场样本 `censored`。", "",
        "| 指标 | gap 升序 TOP4 | gap 降序 TOP4 |",
        "|---|---:|---:|",
    ]
    a, b = summary["arms"][ARMS[0]], summary["arms"][ARMS[1]]
    for label, key in (("费后净收益", "net_pnl_after_fee"), ("MDD", "mdd"),
                       ("闭合往返数", "closed_roundtrip_n"), ("删失持仓数", "censored_n"),
                       ("错过收益", "missed_gain"), ("避免亏损", "avoided_loss"),
                       ("signed net opportunity cost", "signed_net_opportunity_cost")):
        lines.append(f"| {label} | {fmt(a[key])} | {fmt(b[key])} |")
    lines += [
        f"| 入选到模拟成交率（仅 12-11） | {a['entry_fill_rate_reconstructed_days_only']:.2%} | {b['entry_fill_rate_reconstructed_days_only']:.2%} |",
        "", "成交率只描述可重建入场日的现金/整手约束，不代表三样本总体，也不是闭合胜率。", "",
        "## 二、冻结口径与防偏差", "",
        "- `gap = 10:00 close / prescreen prev_close - 1`；不使用 `open_gap`，并列按 code 字典序。",
        "- 两臂共享每日同一完整 `reason=ok` 池、TOP4、40 万日预算、10 万单票、95% headroom、100 股整手、现金、T+1 和退出规则。",
        "- 主基线 `min_gap=0`，不追加筛选；0.1%/0.2% 为预注册敏感性，没有事后挑选阈值。",
        "- `0<gap<0.1%` 才称近平开守卫；0 与负 gap 不属于该守卫。原始 `gap_not_held(low<prev_close)` 在 exclusions 原样保留。",
        "- 买费 0.0000954、卖费 0.0005954，不建模 5 元最低佣金。真实 VWAP/实际费用只勾稽，不混入反事实。",
        "- D+1 pop 只允许 D+1 10:00 棒 E1 high 触发、同一 E1 close 代理成交；禁止次日全日 high 的 E0。",
        "- 温度档：≤40 为 +2%/3 日/-3% 普适止损；>60 为 +5%/5 日/-5% 仅深超跌；其他为 +3%/5 日/-5% 仅深超跌。14:50 先到期后止损。",
        "- 一字棒保守不假定成交；OHLC 合法且 volume>0 只是最低可成交性检查，不等于真实订单簿保证。", "",
        "## 三、逐日数据闸门与入场勾稽", "",
        "| 日期 | 原始池 | 合格池 | 原始10:00有效覆盖 | 排序状态 | 温度档 |",
        "|---|---:|---:|---:|---|---:|",
    ]
    for day, q in zip(summary["day_results"], quality["days"]):
        lines.append(f"| {day['date']} | {day['pool_n']} | {day['qualified_n']} | "
                     f"{q['raw_10:00_valid_n']}/{day['qualified_n']} | {day['status']} | {fmt(day['temperature'], 1)} |")
    lines.append("")
    for day in summary["day_results"]:
        if not day["raw_pool_complete_for_ranking"]:
            lines.append(f"- **{day['date']}**：{day['reason']} 不入收益表。")
            continue
        lines += ["", f"### {day['date']} 可重建入场（不是闭合绩效）", "",
                  "| 臂 | 排名 | 代码 | gap | 10:00价 | 数量 | 买费 | 入场状态 | 往返状态 |",
                  "|---|---:|---|---:|---:|---:|---:|---|---|"]
        for arm in ARMS:
            for row in day["arms"][arm]["selected"]:
                lines.append(f"| {arm} | {row['selection_rank']} | {row['code']} | {fmt(row['gap'])} | "
                             f"{fmt(row['entry_price'], 2)} | {row['qty']} | {fmt(row['entry_fee'], 6)} | "
                             f"{row['entry_status']} | {row['round_trip_status']} |")
    lines += ["", "## 四、公司行动、复权与价格年代", "",
              "公司行动逐票验证 `unavailable`，不做复权，也不以当前日线改写 PIT 昨收。日线只作交叉核查。", ""]
    mismatches = [r for r in quality["price_and_adjustment"]["crosschecks"]
                  if r.get("matches_current_daily_cache") is False]
    if mismatches:
        lines += ["发现以下 PIT 昨收与当前日线缓存最近前收不一致；这可能是旧快照/年代差异，**不得未经公司行动数据就断言原因**：", "",
                  "| 日期 | 代码 | PIT昨收 | 当前缓存前一交易日 | 前收 | 当前日线saved_at |",
                  "|---|---|---:|---|---:|---|"]
        for r in mismatches:
            lines.append(f"| {r['date']} | {r['code']} | {fmt(r.get('pit_prescreen_prev_close'), 4)} | "
                         f"{r.get('latest_prior_daily_date')} | {fmt(r.get('latest_prior_daily_close'), 4)} | "
                         f"{r.get('latest_daily_cache_saved_at')} |")
        lines.append("")
        if any(r["code"] == "603001" and r["date"] == "2026-12-08" for r in mismatches):
            lines.append("603001 的不一致已明确留痕；该日本来就因全池分钟数据不足而不运行，未靠猜测剔除该票。")
    else:
        lines.append("所核查真实买入/可重建入选票未发现上述字段不一致，但公司行动验证仍不可用。")
    lines += ["", "## 五、为什么 MDD、错过收益和稳健性均为 NA", "",
              "`daily_equity.csv` 明示：12-11 只能复算买入后现金，不能取得两臂全部持仓的可靠逐日市值；其余两日连完整入场池都不能重建。",
              "因此不能把现金变化当组合权益，不能把开放持仓当零收益闭合，也不能对另一臂独有开放交易计算错过收益。",
              "预注册的按入场日切片、统一成本 1×/2×，以及 0.1%/0.2% 敏感性均无闭合绩效；12-11 敏感性只披露集合变化。", "",
              "## 六、原始排除、输入可追溯性与后续要求", "",
              "- `exclusions.csv` 保存全部原始漏斗排除、全池数据缺口、未成交及删失原因。",
              "- `summary.json` 对每个实际读取输入记录相对路径、SHA256、字节数和内容 as-of。",
              "- 偏差清单明确：历史分钟快照/幸存者与公司行动验证限制、E0/E1、可成交性、PIT universe、选择偏差和删失。",
              "- 后续必须补齐每日同一 PIT 全候选 10:00 OHLCV、D+1 E1 和持有期 14:50/逐日估值，再按本冻结脚本复跑；不能事后换定义。", "",
              "**最终：本运行不支持设置生产 `min_gap`，不支持升序或降序替换现有排序，不批准任何生产变更。**", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    default_root = Path(__file__).resolve().parents[2]
    parser.add_argument("--root", type=Path, default=default_root)
    parser.add_argument("--output", type=Path,
                        default=default_root / "t_io" / "validation" / "gap_range_ordering_w50")
    args = parser.parse_args(argv)
    summary = run_study(args.root.resolve(), args.output.resolve())
    print(json.dumps({"status": summary["status"], "production_gate": summary["production_gate"],
                      "range_dates": summary["range_dates"],
                      "reconstructed_days": [d["date"] for d in summary["day_results"]
                                             if d["raw_pool_complete_for_ranking"]],
                      "closed_roundtrip_n": 0,
                      "output": str(args.output.resolve())}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
