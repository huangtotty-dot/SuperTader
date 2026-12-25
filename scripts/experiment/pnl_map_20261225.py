"""OSC 正式模拟账户截至 2026-12-25 的只读盈亏地图。

口径：
1. 官方账户：t_io/metrics/equity_daily_*.json 的当前文件，不覆盖、不修正。
2. 完整往返：bridge fill 事件为优先真源，fills 实际成交仅在事件缺失时回退；
   买卖数量不等、费用缺失或旧仓无法闭合时记 NA，不把缺失费用当 0。
3. 开放仓：真实买入金额与已付买费，按 12-25 完整日 K 收盘重估，不预扣未来卖费。
4. W52 精确净值桥与全历史描述性往返分开；跨版本分组不用于参数寻优。

只写研究 JSON，不写生产状态、订单、账本、现金、持仓或官方净值。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
METRICS = ROOT / "t_io/metrics"
BOOK = ROOT / "t_io/state/weak_strong_book"
BRIDGE = ROOT / "t_io/bridge"
KLINE = ROOT / "t_io/cache/daily_kline"
OUT = ROOT / "doc/review/dailyReview/2026-12-25/evidence/pnl_map.json"
W52_AUDIT = ROOT / "t_io/validation/weekly_review/audit_2026W52.json"
W51_AUDIT = ROOT / "t_io/validation/weekly_review/audit_2026W51.json"
SENTIMENT_SHADOW = ROOT / "t_io/validation/osc_sentiment_entry_shadow/summary.json"
COMPOSITE = ROOT / "t_io/index_regime/composite_temp.json"
AS_OF = "2026-12-25"
D0 = Decimal("0")
D1 = Decimal("1")
TOL = Decimal("0.00001")


def dec(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line, parse_float=Decimal) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def json_ready(value: Any) -> Any:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite Decimal")
        if abs(value) < Decimal("1e-18"):
            return 0.0
        return float(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite float")
        return value
    if isinstance(value, dict):
        return {str(k): json_ready(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_ready(v) for v in value]
    return value


def total(values: list[Decimal] | tuple[Decimal, ...]) -> Decimal:
    return sum(values, D0)


def geo(values: list[Decimal]) -> Decimal:
    result = D1
    for value in values:
        result *= D1 + value
    return result - D1


def mean(values: list[Decimal]) -> Decimal | None:
    return total(values) / Decimal(len(values)) if values else None


def median(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    rows = sorted(values)
    n = len(rows)
    if n % 2:
        return rows[n // 2]
    return (rows[n // 2 - 1] + rows[n // 2]) / Decimal("2")


def notional(row: dict[str, Any]) -> Decimal:
    return dec(row["price"]) * Decimal(int(row["qty"]))


def fee_value(row: dict[str, Any]) -> Decimal | None:
    return None if row.get("fee") is None else dec(row["fee"])


def fee_sum(rows: list[dict[str, Any]]) -> Decimal | None:
    fees = [fee_value(row) for row in rows]
    return None if any(value is None for value in fees) else total([value for value in fees if value is not None])


def file_version(path: Path) -> dict[str, Any]:
    return {
        "path": str(path.relative_to(ROOT)).replace("\\", "/"),
        "bytes": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def aggregate(rows: list[dict[str, Any]], key_fn: Callable[[dict[str, Any]], str]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[key_fn(row)].append(row)
    result = []
    for key, items in groups.items():
        pnls = [row["net_pnl"] for row in items]
        costs = [row["buy_cost"] for row in items]
        wins = [value for value in pnls if value > 0]
        losses = [value for value in pnls if value < 0]
        result.append({
            "group": key,
            "n": len(items),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": Decimal(len(wins)) / Decimal(len(items)),
            "net_pnl": total(pnls),
            "gross_pnl_before_fees": total([row["gross_pnl"] for row in items]),
            "fees": total([row["fees"] for row in items]),
            "buy_cost": total(costs),
            "net_return_on_cost": total(pnls) / total(costs) if total(costs) else None,
            "average_net_pnl": mean(pnls),
            "median_net_pnl": median(pnls),
            "average_win": mean(wins),
            "average_loss": mean(losses),
        })
    return sorted(result, key=lambda row: row["net_pnl"])


def close_on(code: str, date: str) -> tuple[Decimal, str]:
    path = KLINE / f"{code}.json"
    payload = load_json(path)
    rows = [row for row in payload.get("rows", []) if str(row.get("date")) == date]
    forming = {str(value)[:10] for value in payload.get("forming") or []}
    if len(rows) != 1 or date in forming:
        raise ValueError(f"{code} {date}: close rows={len(rows)}, forming={date in forming}")
    close = dec(rows[0]["close"])
    if not close.is_finite() or close <= 0:
        raise ValueError(f"{code} {date}: invalid close")
    return close, str(path.relative_to(ROOT)).replace("\\", "/")


def main() -> None:
    # ---------- 官方净值：保留观测日期，不把缺日补成 0 ----------
    equity_paths = sorted(
        [p for p in METRICS.glob("equity_daily_*.json") if re.fullmatch(r"equity_daily_\d{4}-\d{2}-\d{2}\.json", p.name)],
        key=lambda p: p.name,
    )
    raw_equity_recs = [load_json(path) for path in equity_paths]
    raw_equity_recs = [rec for rec in raw_equity_recs if rec["date"] <= AS_OF]
    raw_equity_recs.sort(key=lambda rec: rec["date"])
    invalid_equity_files = [
        {"date": rec["date"], "reason": "equity_null", "data_status": rec.get("data_status", "legacy_unversioned")}
        for rec in raw_equity_recs if rec.get("equity") is None
    ]
    equity_recs = [rec for rec in raw_equity_recs if rec.get("equity") is not None]
    if not equity_recs or equity_recs[-1]["date"] != AS_OF:
        raise ValueError("缺少截至日官方净值")
    flows = [dec(rec.get("flow_adjust") or 0) for rec in equity_recs]
    if any(value != 0 for value in flows):
        raise ValueError("存在非零 flow_adjust，必须先显式处理资金事件")

    daily: list[dict[str, Any]] = []
    continuity_issues: list[dict[str, Any]] = []
    for index, rec in enumerate(equity_recs):
        equity = dec(rec["equity"])
        cash = dec(rec["cash"])
        market_value = dec(rec["market_value"])
        prev = equity_recs[index - 1] if index else None
        prev_observed_equity = dec(prev["equity"]) if prev else None
        recorded_prev = None if rec.get("prev_equity") is None else dec(rec["prev_equity"])
        account_ret = None if rec.get("account_ret") is None else dec(rec["account_ret"])
        benchmark_ret = dec(rec["benchmark_ret"])
        chain_match = None
        ret_residual = None
        if prev_observed_equity is not None and recorded_prev is not None:
            chain_match = abs(recorded_prev - prev_observed_equity) <= TOL
            if not chain_match:
                continuity_issues.append({
                    "date": rec["date"], "previous_observed_date": prev["date"],
                    "previous_observed_equity": prev_observed_equity, "recorded_prev_equity": recorded_prev,
                })
        if recorded_prev not in (None, D0) and account_ret is not None:
            ret_residual = equity / recorded_prev - D1 - account_ret
        observed_delta = None if prev_observed_equity is None else equity - prev_observed_equity
        observed_ret = None if prev_observed_equity in (None, D0) else equity / prev_observed_equity - D1
        daily.append({
            "date": rec["date"], "equity": equity, "cash": cash, "market_value": market_value,
            "equity_identity_residual": equity - cash - market_value,
            "previous_observed_date": None if prev is None else prev["date"],
            "recorded_prev_equity": recorded_prev,
            "chain_matches_previous_observation": chain_match,
            "observed_delta": observed_delta, "observed_return": observed_ret,
            "account_ret_recorded": account_ret, "account_ret_recalc_residual": ret_residual,
            "benchmark_ret": benchmark_ret,
            "alpha_recorded": None if rec.get("alpha") is None else dec(rec["alpha"]),
            "market_exposure": market_value / equity if equity else None,
            "data_status": rec.get("data_status", "legacy_unversioned"),
            "prev_chain_verified": rec.get("prev_chain_verified"),
        })
    if any(abs(row["equity_identity_residual"]) > TOL for row in daily):
        raise ValueError("官方 equity != cash + market_value")

    first_date = equity_recs[0]["date"]
    first_equity = dec(equity_recs[0]["equity"])
    last_equity = dec(equity_recs[-1]["equity"])
    valid_intervals = [row for row in daily[1:] if row["chain_matches_previous_observation"] and abs(row["account_ret_recalc_residual"] or D0) <= TOL]
    benchmark_cum = geo([row["benchmark_ret"] for row in daily[1:]])
    account_interval_geo = geo([row["observed_return"] for row in daily[1:]])
    alpha_interval_geo = geo([row["observed_return"] - row["benchmark_ret"] for row in daily[1:]])

    peak_equity = first_equity
    peak_date = first_date
    max_drawdown = D0
    max_drawdown_peak_date = first_date
    max_drawdown_trough_date = first_date
    for row in daily:
        if row["equity"] > peak_equity:
            peak_equity = row["equity"]
            peak_date = row["date"]
        drawdown = row["equity"] / peak_equity - D1
        if drawdown < max_drawdown:
            max_drawdown = drawdown
            max_drawdown_peak_date = peak_date
            max_drawdown_trough_date = row["date"]
    current_peak = max(row["equity"] for row in daily)
    current_peak_date = next(row["date"] for row in daily if row["equity"] == current_peak)

    def period_rows(label_fn: Callable[[str], str]) -> list[dict[str, Any]]:
        grouped: dict[str, list[int]] = defaultdict(list)
        for index in range(1, len(daily)):
            grouped[label_fn(daily[index]["date"])].append(index)
        output = []
        for label, indices in sorted(grouped.items()):
            baseline = daily[indices[0] - 1]["equity"]
            ending = daily[indices[-1]]["equity"]
            returns = [daily[index]["observed_return"] for index in indices]
            betas = [daily[index]["benchmark_ret"] for index in indices]
            output.append({
                "period": label, "baseline_date": daily[indices[0] - 1]["date"],
                "start_date": daily[indices[0]]["date"], "end_date": daily[indices[-1]]["date"],
                "observations": len(indices), "baseline_equity": baseline, "end_equity": ending,
                "pnl": ending - baseline, "return": ending / baseline - D1,
                "benchmark_return": geo(betas),
                "alpha_interval_geo": geo([r - b for r, b in zip(returns, betas)]),
                "positive_intervals": sum(value > 0 for value in returns),
                "negative_intervals": sum(value < 0 for value in returns),
            })
        return output

    monthly = period_rows(lambda date: date[:7])
    def iso_week(date: str) -> str:
        iso = datetime.fromisoformat(date).isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    weekly = period_rows(iso_week)

    # ---------- 实际成交：事件优先，fills 回退；不使用 fee=0 填补缺失 ----------
    book_path = BOOK / "positions.json"
    book = load_json(book_path)
    book_codes = set(book.get("open", {})) | set(book.get("closed", {}))
    events: list[dict[str, Any]] = []
    seen_events = set()
    for path in sorted(BRIDGE.glob("events_*.jsonl")):
        for event in load_jsonl(path):
            if event.get("event") != "fill" or event.get("code") not in book_codes:
                continue
            date = str(event.get("time", ""))[:10]
            if not date or date > AS_OF:
                continue
            key = (
                event.get("time"), event.get("code"), event.get("side"), int(event.get("qty") or 0),
                str(event.get("price")), event.get("order_id"), str(event.get("fee")),
            )
            if key in seen_events:
                continue
            seen_events.add(key)
            row = dict(event)
            row["date"] = date
            events.append(row)
    events.sort(key=lambda row: (row["date"], str(row.get("time", "")), row["code"], row["side"]))
    events_by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        events_by_code[event["code"]].append(event)

    fills_payloads: dict[str, dict[str, Any]] = {}
    fallback_buys: list[dict[str, Any]] = []
    for path in sorted(BOOK.glob("fills_2026-*.json")):
        date = path.name.removeprefix("fills_").removesuffix(".json")
        if date > AS_OF:
            continue
        payload = load_json(path)
        fills_payloads[date] = payload
        for buy in payload.get("buys", []):
            if int(buy.get("filled_qty") or 0) <= 0 or buy.get("filled_price") is None:
                continue
            if buy.get("fee_actual") is not None:
                fee = dec(buy["fee_actual"])
                fee_source = "fills_fee_actual"
            elif buy.get("fee") is not None:
                fee = dec(buy["fee"])
                fee_source = "fills_fee"
            else:
                fee = None
                fee_source = "missing"
            fallback_buys.append({
                "date": date, "time": buy.get("fill_confirmed_at"), "code": buy["code"], "side": "BUY",
                "qty": int(buy["filled_qty"]), "price": dec(buy["filled_price"]), "fee": fee,
                "fee_source": fee_source, "order_id": buy.get("order_id"), "source": "fills_fallback",
            })

    def actual_buys(code: str, entry_date: str, end_date: str) -> tuple[list[dict[str, Any]], str]:
        rows = [row for row in events_by_code.get(code, []) if row["side"] == "BUY" and entry_date <= row["date"] <= end_date]
        if rows:
            return rows, "bridge_fill_events_entry_to_exit"
        return [row for row in fallback_buys if row["code"] == code and entry_date <= row["date"] <= end_date], "fills_actual_fallback_entry_to_exit"

    equity_dates = [rec["date"] for rec in equity_recs]
    roundtrips: list[dict[str, Any]] = []
    incomplete_roundtrips: list[dict[str, Any]] = []
    for code, position in sorted(book.get("closed", {}).items()):
        entry_date = position.get("entry_date")
        if not entry_date:
            incomplete_roundtrips.append({"code": code, "reason": "missing_entry_date"})
            continue
        buy_rows, buy_source = actual_buys(code, entry_date, position.get("exit_date") or AS_OF)
        exit_date = position.get("exit_date")
        sell_candidates = [row for row in events_by_code.get(code, []) if row["side"] == "SELL" and row["date"] >= entry_date]
        if exit_date:
            sell_rows = [row for row in sell_candidates if row["date"] <= exit_date]
        else:
            sell_rows = sell_candidates
            exit_date = max((row["date"] for row in sell_rows), default=None)
        buy_qty = sum(int(row["qty"]) for row in buy_rows)
        sell_qty = sum(int(row["qty"]) for row in sell_rows)
        reasons = []
        if not buy_rows:
            reasons.append("missing_actual_buy")
        if not sell_rows:
            reasons.append("missing_actual_sell")
        if buy_rows and sell_rows and buy_qty != sell_qty:
            reasons.append(f"quantity_mismatch_buy_{buy_qty}_sell_{sell_qty}")
        buy_fee = fee_sum(buy_rows) if buy_rows else None
        sell_fee = fee_sum(sell_rows) if sell_rows else None
        if buy_rows and buy_fee is None:
            reasons.append("missing_buy_fee")
        if sell_rows and sell_fee is None:
            reasons.append("missing_sell_fee")
        if reasons:
            incomplete_roundtrips.append({
                "code": code, "entry_date": entry_date, "exit_date": exit_date,
                "buy_qty": buy_qty, "sell_qty": sell_qty, "buy_source": buy_source,
                "reasons": reasons, "book_entry_price": position.get("entry_price"),
                "event_buy_vwap": (total([notional(row) for row in buy_rows]) / Decimal(buy_qty)) if buy_qty else None,
            })
            continue
        buy_notional = total([notional(row) for row in buy_rows])
        sell_notional = total([notional(row) for row in sell_rows])
        fees = buy_fee + sell_fee
        gross_pnl = sell_notional - buy_notional
        net_pnl = gross_pnl - fees
        holding_sessions = sum(entry_date < date <= exit_date for date in equity_dates)
        fills_params = (fills_payloads.get(entry_date) or {}).get("params") or {}
        config_signature = "|".join([
            f"hold={fills_params.get('hold_days', 'NA')}",
            f"pop={fills_params.get('pop_target_pct', 'NA')}",
            f"weak={fills_params.get('pop_target_weak', 'NA')}",
            f"mid={fills_params.get('pop_target_mid', 'NA')}",
            f"hot={fills_params.get('pop_target_hot', 'NA')}",
            f"gap_cap={fills_params.get('gap_cap', 'NA')}",
            f"tcombo={fills_params.get('tcombo', 'NA')}",
        ])
        roundtrips.append({
            "code": code, "board": position.get("board") or "未分类", "entry_date": entry_date,
            "exit_date": exit_date, "exit_reason": position.get("exit_reason") or "legacy_unstructured",
            "buy_qty": buy_qty, "sell_qty": sell_qty, "buy_source": buy_source,
            "buy_fill_count": len(buy_rows), "sell_fill_count": len(sell_rows),
            "buy_dates": sorted({row["date"] for row in buy_rows}), "sell_dates": sorted({row["date"] for row in sell_rows}),
            "buy_notional": buy_notional, "sell_notional": sell_notional,
            "buy_fee": buy_fee, "sell_fee": sell_fee, "fees": fees,
            "buy_cost": buy_notional + buy_fee, "gross_pnl": gross_pnl, "net_pnl": net_pnl,
            "net_return_on_cost": net_pnl / (buy_notional + buy_fee),
            "holding_sessions_observed": holding_sessions,
            "gap": None if position.get("gap") is None else dec(position["gap"]),
            "dev20": None if position.get("dev20") is None else dec(position["dev20"]),
            "temp": None if position.get("temp") is None else dec(position["temp"]),
            "entry_config_signature": config_signature,
            "entry_price_book": position.get("entry_price"),
            "entry_vwap_actual": buy_notional / Decimal(buy_qty),
            "exit_vwap_actual": sell_notional / Decimal(sell_qty),
        })

    # 当前开放仓：只扣已付买费，不预扣未来卖费。
    open_positions: list[dict[str, Any]] = []
    open_issues: list[dict[str, Any]] = []
    for code, position in sorted(book.get("open", {}).items()):
        entry_date = position["entry_date"]
        buy_rows, buy_source = actual_buys(code, entry_date, position.get("exit_date") or AS_OF)
        buy_qty = sum(int(row["qty"]) for row in buy_rows)
        book_qty = int(position["qty"])
        buy_fee = fee_sum(buy_rows) if buy_rows else None
        if not buy_rows or buy_qty != book_qty or buy_fee is None:
            open_issues.append({"code": code, "buy_qty": buy_qty, "book_qty": book_qty, "fee": buy_fee})
            continue
        close, close_source = close_on(code, AS_OF)
        buy_notional = total([notional(row) for row in buy_rows])
        buy_cost = buy_notional + buy_fee
        market_value = close * Decimal(book_qty)
        open_positions.append({
            "code": code, "board": position.get("board") or "未分类", "entry_date": entry_date,
            "qty": book_qty, "close": close, "close_source": close_source,
            "buy_notional": buy_notional, "buy_fee": buy_fee, "buy_cost": buy_cost,
            "market_value": market_value, "float_pnl": market_value - buy_cost,
            "float_return_on_cost": (market_value - buy_cost) / buy_cost,
            "gap": None if position.get("gap") is None else dec(position["gap"]),
            "dev20": None if position.get("dev20") is None else dec(position["dev20"]),
            "temp": None if position.get("temp") is None else dec(position["temp"]),
            "buy_source": buy_source,
        })
    if open_issues:
        raise ValueError(f"当前开放仓无法闭合: {open_issues}")
    open_float = total([row["float_pnl"] for row in open_positions])
    open_market_value = total([row["market_value"] for row in open_positions])
    if abs(open_market_value - dec(equity_recs[-1]["market_value"])) > TOL:
        raise ValueError("开放仓市值与官方净值不一致")

    # D-1 综合温度仅用于既定 ICE 条件的描述性分组，不做阈值扫描。
    composite = load_json(COMPOSITE)
    composite_dates = sorted(date for date in composite if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date))
    for row in roundtrips + open_positions:
        prior_dates = [date for date in composite_dates if date < row["entry_date"]]
        d1_date = prior_dates[-1] if prior_dates else None
        comp_value = composite.get(d1_date, {}).get("comp") if d1_date else None
        row["d_minus1_date"] = d1_date
        row["d_minus1_comp"] = None if comp_value is None else dec(comp_value)
        row["ice_band"] = "MISSING" if comp_value is None else ("LE_30" if dec(comp_value) <= 30 else "GT_30")

    # ---------- 完整往返聚合 ----------
    roundtrips.sort(key=lambda row: (row["exit_date"], row["code"]))
    pnls = [row["net_pnl"] for row in roundtrips]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    gross_loss_abs = -total(losses)
    worst = sorted(roundtrips, key=lambda row: row["net_pnl"])[:10]
    best = sorted(roundtrips, key=lambda row: row["net_pnl"], reverse=True)[:10]
    roundtrip_summary = {
        "coverage": "当前 positions.closed 中能由真实成交与费用闭合的周期；不代表 8-31 起全部官方账户损益",
        "n": len(roundtrips), "wins": len(wins), "losses": len(losses),
        "win_rate": Decimal(len(wins)) / Decimal(len(roundtrips)) if roundtrips else None,
        "net_pnl": total(pnls), "gross_pnl_before_fees": total([row["gross_pnl"] for row in roundtrips]),
        "fees": total([row["fees"] for row in roundtrips]),
        "average_net_pnl": mean(pnls), "median_net_pnl": median(pnls),
        "average_win": mean(wins), "average_loss": mean(losses),
        "profit_factor_net": total(wins) / gross_loss_abs if gross_loss_abs else None,
        "total_buy_cost": total([row["buy_cost"] for row in roundtrips]),
        "net_return_on_turnover_cost": total(pnls) / total([row["buy_cost"] for row in roundtrips]) if roundtrips else None,
        "gross_positive_net_negative_from_fees": sum(row["gross_pnl"] > 0 and row["net_pnl"] < 0 for row in roundtrips),
        "top5_loss_sum": total([row["net_pnl"] for row in worst[:5]]),
        "top5_loss_share_of_gross_losses": -total([row["net_pnl"] for row in worst[:5]]) / gross_loss_abs if gross_loss_abs else None,
    }
    groups = {
        "by_code": aggregate(roundtrips, lambda row: row["code"]),
        "by_board": aggregate(roundtrips, lambda row: row["board"]),
        "by_exit_reason": aggregate(roundtrips, lambda row: row["exit_reason"]),
        "by_holding_sessions": aggregate(roundtrips, lambda row: str(row["holding_sessions_observed"])),
        "by_entry_month": aggregate(roundtrips, lambda row: row["entry_date"][:7]),
        "by_entry_config": aggregate(roundtrips, lambda row: row["entry_config_signature"]),
        "by_ice_band": aggregate([row for row in roundtrips if row["ice_band"] != "MISSING"], lambda row: row["ice_band"]),
        "by_gap_band": aggregate(roundtrips, lambda row: "LE_5%" if row["gap"] is not None and row["gap"] <= Decimal("0.05") else ("PCT_5_8" if row["gap"] is not None and row["gap"] <= Decimal("0.08") else ("GT_8%" if row["gap"] is not None else "MISSING"))),
        "by_dev20_band": aggregate(roundtrips, lambda row: "LE_-7%" if row["dev20"] is not None and row["dev20"] <= Decimal("-0.07") else ("PCT_-7_-3" if row["dev20"] is not None and row["dev20"] <= Decimal("-0.03") else ("GT_-3%" if row["dev20"] is not None else "MISSING"))),
    }

    # ---------- 精确桥：W52 与最近两周；不把全历史残差隐藏为 0 ----------
    w52 = load_json(W52_AUDIT)
    w51 = load_json(W51_AUDIT)
    w52_roundtrips = [row for row in roundtrips if "2026-12-21" <= row["exit_date"] <= AS_OF]
    w52_rt_net = total([row["net_pnl"] for row in w52_roundtrips])
    w52_start_float = dec(w52["net_value_bridge"]["start_open_float"])
    w52_open_change = open_float - w52_start_float
    w52_actual_pnl = dec(w52["weekly"]["pnl"])
    w52_bridge = {
        "start_date": "2026-12-18", "end_date": AS_OF, "roundtrip_net_pnl": w52_rt_net,
        "start_open_float": w52_start_float, "end_open_float": open_float,
        "open_float_change": w52_open_change,
        "calculated_pnl": w52_rt_net + w52_open_change, "official_pnl": w52_actual_pnl,
        "residual": w52_rt_net + w52_open_change - w52_actual_pnl,
    }
    if abs(w52_bridge["residual"]) > TOL:
        raise ValueError(f"W52 独立净值桥未闭合: {w52_bridge}")
    if abs(w52_rt_net - dec(w52["roundtrip_total"])) > TOL:
        raise ValueError("W52 完整往返独立重算不一致")

    two_week_roundtrips = [row for row in roundtrips if "2026-12-14" <= row["exit_date"] <= AS_OF]
    two_week_start_float = total([dec(row["float_pnl"]) for row in w51["start_open"]])
    two_week_rt_net = total([row["net_pnl"] for row in two_week_roundtrips])
    baseline_1211 = next(dec(rec["equity"]) for rec in equity_recs if rec["date"] == "2026-12-11")
    two_week_actual = last_equity - baseline_1211
    two_week_bridge = {
        "start_date": "2026-12-11", "end_date": AS_OF, "roundtrip_net_pnl": two_week_rt_net,
        "start_open_float": two_week_start_float, "end_open_float": open_float,
        "open_float_change": open_float - two_week_start_float,
        "calculated_pnl": two_week_rt_net + open_float - two_week_start_float,
        "official_pnl": two_week_actual,
        "residual": two_week_rt_net + open_float - two_week_start_float - two_week_actual,
    }
    if abs(two_week_bridge["residual"]) > TOL:
        raise ValueError(f"最近两周净值桥未闭合: {two_week_bridge}")

    # ---------- 执行漏斗与 OSC-CASH-BUFFER-1 的 S0 描述性重建 ----------
    execution_daily: list[dict[str, Any]] = []
    for date, payload in sorted(fills_payloads.items()):
        summary = payload.get("summary") or {}
        picks = payload.get("picks") or []
        preferred_codes = {row["code"] for row in picks}
        event_buys = [row for row in events if row["side"] == "BUY" and row["date"] == date]
        actual_rows = event_buys or [row for row in fallback_buys if row["date"] == date]
        actual_codes = {row["code"] for row in actual_rows}
        orders = payload.get("buys") or []
        below_min_lot = [row for row in orders if str(row.get("defer_reason") or "").startswith("below_min_lot")]
        truncated = [row for row in orders if row.get("truncated") is True]
        buy_fee = fee_sum(actual_rows) if actual_rows else D0
        sell_rows = [row for row in events if row["side"] == "SELL" and row["date"] == date]
        sell_fee = fee_sum(sell_rows) if sell_rows else D0
        if buy_fee is None or sell_fee is None:
            raise ValueError(f"{date}: 执行费用缺失")
        equity_row = next((row for row in daily if row["date"] == date), None)
        cash_available = summary.get("cash_available", summary.get("cash_before"))
        buy_cost = total([notional(row) for row in actual_rows]) + buy_fee
        execution_daily.append({
            "date": date, "note": payload.get("note"), "strategy": payload.get("strategy"),
            "preferred_picks": len(picks), "orders_placed": sum(int(row.get("qty_placed") or 0) > 0 for row in orders),
            "actual_buy_codes": len(actual_codes), "preferred_fills": len(actual_codes & preferred_codes),
            "substitute_fills": len(actual_codes - preferred_codes),
            "unfilled_preferred_codes": sorted(preferred_codes - actual_codes),
            "below_min_lot_codes": [row["code"] for row in below_min_lot],
            "truncated_codes": [row["code"] for row in truncated],
            "cancelled": int(summary.get("cancelled_count") or 0), "expired": int(summary.get("expired_count") or 0),
            "rejected": int(summary.get("rejected_count") or 0), "deferred": int(summary.get("deferred_count") or 0),
            "sell_fill_events": len(sell_rows), "buy_fees": buy_fee, "sell_fees": sell_fee,
            "cash_available_before": None if cash_available is None else dec(cash_available),
            "actual_buy_cost": buy_cost,
            "cash_use_ratio": (buy_cost / dec(cash_available)) if cash_available not in (None, 0) else None,
            "eod_cash": None if equity_row is None else equity_row["cash"],
            "eod_market_exposure": None if equity_row is None else equity_row["market_exposure"],
            "data_blocked": payload.get("note") in ("data_invalid", "data_incomplete"),
        })
    execution_summary = {
        "fills_file_days": len(execution_daily),
        "preferred_picks": sum(row["preferred_picks"] for row in execution_daily),
        "orders_placed": sum(row["orders_placed"] for row in execution_daily),
        "actual_buy_codes": sum(row["actual_buy_codes"] for row in execution_daily),
        "preferred_fills": sum(row["preferred_fills"] for row in execution_daily),
        "substitute_fills": sum(row["substitute_fills"] for row in execution_daily),
        "below_min_lot_count": sum(len(row["below_min_lot_codes"]) for row in execution_daily),
        "truncated_count": sum(len(row["truncated_codes"]) for row in execution_daily),
        "cancelled": sum(row["cancelled"] for row in execution_daily),
        "expired": sum(row["expired"] for row in execution_daily),
        "rejected": sum(row["rejected"] for row in execution_daily),
        "deferred": sum(row["deferred"] for row in execution_daily),
        "data_blocked_days": sum(row["data_blocked"] for row in execution_daily),
        "buy_fees": total([row["buy_fees"] for row in execution_daily]),
        "sell_fees": total([row["sell_fees"] for row in execution_daily]),
        "note": "早期 fills 曾有委托回报缺字段；成交数优先采用事件，不能用旧 filled_qty=0 断言未成交。",
    }
    execution_summary["total_fees"] = execution_summary["buy_fees"] + execution_summary["sell_fees"]
    cash_s0 = {
        "experiment": "OSC-CASH-BUFFER-1", "stage": "S0_descriptive_only",
        "days_with_below_min_lot": sum(bool(row["below_min_lot_codes"]) for row in execution_daily),
        "preferred_picks_below_min_lot": sum(len(row["below_min_lot_codes"]) for row in execution_daily),
        "days_with_truncated_orders": sum(bool(row["truncated_codes"]) for row in execution_daily),
        "current_cash": dec(equity_recs[-1]["cash"]),
        "current_market_exposure": dec(equity_recs[-1]["market_value"]) / last_equity,
        "minimum_observed_eod_cash": min(row["eod_cash"] for row in execution_daily if row["eod_cash"] is not None),
        "opportunity_cost": "NA：未成交候选没有同口径真实闭合结果，不记 0，也不推断避免亏损。",
        "threshold_registered": False, "production_change_authorized": False,
    }

    # ---------- 既定 ICE 前向影子：只读样本状态 ----------
    sentiment_shadow = load_json(SENTIMENT_SHADOW)
    ice_forward = {
        "experiment": "OSC-ICE-ENTRY-THRESHOLD-1",
        "version": sentiment_shadow.get("version"),
        "sample": sentiment_shadow.get("sample"),
        "arm_definitions": sentiment_shadow.get("arm_definitions"),
        "arms": sentiment_shadow.get("arms"),
        "issues": sentiment_shadow.get("issues"), "pending": sentiment_shadow.get("pending"),
        "production_change_authorized": False,
        "interpretation": "历史分组只是跨版本描述；晋级只看冻结后的前向有效启用日、kept 闭合及 removed 机会成本。",
    }

    # ---------- manual 独立页：快照差不是官方账户收益 ----------
    manual_today_path = ROOT / f"t_io/state/holdings_daily_{AS_OF}.json"
    manual_prev_path = ROOT / "t_io/state/holdings_daily_2026-12-24.json"
    manual_today = load_json(manual_today_path)
    manual_prev = load_json(manual_prev_path)
    prev_by_code = {row["code"]: row for row in manual_prev.get("holdings", [])}
    manual_positions = []
    for row in manual_today.get("holdings", []):
        if int(row.get("qty") or 0) <= 0:
            continue
        qty = int(row["qty"])
        cost = dec(row["cost"]) * Decimal(qty)
        value = dec(row["price"]) * Decimal(qty)
        prev = prev_by_code.get(row["code"])
        snapshot_delta = None
        if prev and int(prev.get("qty") or 0) == qty and prev.get("price") is not None:
            snapshot_delta = (dec(row["price"]) - dec(prev["price"])) * Decimal(qty)
        manual_positions.append({
            "code": row["code"], "name": row.get("name"), "qty": qty,
            "cost": cost, "market_value": value, "float_pnl": value - cost,
            "float_pnl_pct": (value / cost - D1) if cost else None,
            "snapshot_delta_same_qty": snapshot_delta,
        })
    manual = {
        "positions": sorted(manual_positions, key=lambda row: row["float_pnl"]),
        "market_value": total([row["market_value"] for row in manual_positions]),
        "cost": total([row["cost"] for row in manual_positions]),
        "float_pnl": total([row["float_pnl"] for row in manual_positions]),
        "snapshot_delta_same_qty": total([row["snapshot_delta_same_qty"] for row in manual_positions if row["snapshot_delta_same_qty"] is not None]),
        "configured_cash": dec(manual_today["summary"]["cash"]),
        "snapshot_change_is_not_official_account_return": True,
        "merged_with_osc": False,
    }
    if abs(manual["float_pnl"] - dec(manual_today["summary"]["total_pnl"])) > TOL:
        raise ValueError("manual 浮动盈亏未闭合")

    # ---------- 输出 ----------
    source_files = [book_path, W52_AUDIT, W51_AUDIT, SENTIMENT_SHADOW, COMPOSITE,
                    manual_today_path, manual_prev_path, Path(equity_recs[-1].get("prev_equity_source", METRICS / "equity_daily_2026-12-24.json"))]
    # prev_equity_source 可能是绝对路径；显式保留在工作区内。
    clean_source_files = []
    for path in source_files:
        path = Path(path)
        if not path.is_absolute():
            path = ROOT / path
        if path.exists() and ROOT in path.parents:
            clean_source_files.append(path)
    clean_source_files.append(METRICS / f"equity_daily_{AS_OF}.json")
    clean_source_files.append(Path(__file__))
    input_versions = [file_version(path) for path in sorted(set(clean_source_files))]

    result = {
        "schema": "osc_pnl_map_v1", "as_of": AS_OF,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "read_only_production_inputs": True, "official_equity_modified": False,
        "production_change_authorized": False, "live_gate": "NO_GO",
        "methodology": {
            "official": "当前官方 equity_daily；资金调整为 0；缺观测日不补 0，跨日记录称观测区间。",
            "roundtrip": "卖出名义额−卖费−买入名义额−买费；事件优先，fills 实际成交回退；不完整样本 NA。",
            "daily_contribution": "W52 审计口径：旧仓=(收盘−昨收)×数量；新买=(收盘−真实买价)×数量−买费；卖出=(真实卖价−昨收)×数量−卖费。",
            "open": "12-25 收盘市值−真实买入名义额−已付买费；不是已实现结果，不预扣未来卖费。",
            "cross_version": "全历史个股/gap/dev20/情绪/退出分组均为描述性，不是同版回测或参数晋级证据。",
        },
        "official_equity": {
            "first_date": first_date, "last_date": AS_OF,
            "file_count": len(raw_equity_recs), "valid_observation_count": len(daily),
            "invalid_equity_files": invalid_equity_files,
            "valid_linked_intervals": len(valid_intervals), "continuity_issues": continuity_issues,
            "first_equity": first_equity, "last_equity": last_equity,
            "point_to_point_pnl": last_equity - first_equity,
            "point_to_point_return": last_equity / first_equity - D1,
            "account_interval_geo": account_interval_geo, "benchmark_cum_return": benchmark_cum,
            "account_minus_benchmark": last_equity / first_equity - D1 - benchmark_cum,
            "alpha_interval_geo": alpha_interval_geo,
            "max_drawdown": max_drawdown, "max_drawdown_peak_date": max_drawdown_peak_date,
            "max_drawdown_trough_date": max_drawdown_trough_date,
            "historical_peak_equity": current_peak, "historical_peak_date": current_peak_date,
            "current_drawdown_from_peak": last_equity / current_peak - D1,
            "positive_intervals": sum(row["observed_return"] > 0 for row in daily[1:]),
            "negative_intervals": sum(row["observed_return"] < 0 for row in daily[1:]),
            "flat_intervals": sum(row["observed_return"] == 0 for row in daily[1:]),
            "all_flow_adjust_zero": True,
        },
        "daily": daily, "weekly": weekly, "monthly": monthly,
        "worst_intervals": sorted(daily[1:], key=lambda row: row["observed_delta"])[:12],
        "best_intervals": sorted(daily[1:], key=lambda row: row["observed_delta"], reverse=True)[:12],
        "roundtrip_summary": roundtrip_summary, "roundtrips": roundtrips,
        "incomplete_roundtrips": incomplete_roundtrips,
        "worst_roundtrips": worst, "best_roundtrips": best, "groups": groups,
        "open_positions": sorted(open_positions, key=lambda row: row["float_pnl"]),
        "open_summary": {
            "count": len(open_positions), "market_value": open_market_value, "float_pnl": open_float,
            "buy_cost": total([row["buy_cost"] for row in open_positions]),
            "by_board": [
                {"board": board, "float_pnl": total([row["float_pnl"] for row in open_positions if row["board"] == board]),
                 "market_value": total([row["market_value"] for row in open_positions if row["board"] == board])}
                for board in sorted({row["board"] for row in open_positions})
            ],
        },
        "verified_bridges": {"W52": w52_bridge, "recent_two_weeks": two_week_bridge},
        "w52_daily_attribution": w52["daily_attribution"],
        "w52_by_code": w52["weekly_by_code"], "w52_by_board": w52["weekly_by_board"],
        "execution_summary": execution_summary, "execution_daily": execution_daily,
        "cash_buffer_s0": cash_s0, "ice_entry_forward": ice_forward,
        "manual_separate": manual,
        "optimization_matrix": [
            {
                "priority": 1, "experiment": "OSC-ICE-ENTRY-THRESHOLD-1", "stage": "S3_forward_shadow",
                "evidence": "综合温度连续走弱与入场后浮亏并存；历史跨版本分组只提供线索。",
                "mechanism_to_test": "D-1 comp<=30 时，浅超跌或大缺口候选是否缺乏足够风险补偿。",
                "opportunity_cost": "removed 必须与 baseline/kept 同口径结算，不能只统计避开的亏损。",
                "minimum_review": "每臂至少 15 个有效启用日、30 笔 kept 闭合；当前不可裁决。",
                "production_status": "禁止调参",
            },
            {
                "priority": 2, "experiment": "OSC-CASH-BUFFER-1", "stage": "S0_descriptive_rebuild",
                "evidence": "逐日买前现金、委托缩减、不足一手和买后现金已重建。",
                "mechanism_to_test": "现金耗尽是否改变后续可选交易与尾部风险，而非简单把少交易当改善。",
                "opportunity_cost": "未成交候选的未来结果为 NA；需预注册后记录被放弃交易的全持有期结果。",
                "minimum_review": "先完成 S0 数据质量核验，再预注册唯一缓冲规则及前向样本门槛。",
                "production_status": "未注册阈值，禁止上线",
            },
        ],
        "input_versions": input_versions,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(json_ready(result), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    summary = {
        "output": str(OUT), "official_equity": result["official_equity"],
        "monthly": monthly, "roundtrip_summary": roundtrip_summary,
        "open_summary": result["open_summary"], "verified_bridges": result["verified_bridges"],
        "incomplete_roundtrips": incomplete_roundtrips,
        "execution_summary": execution_summary, "cash_buffer_s0": cash_s0,
        "by_exit_reason": groups["by_exit_reason"], "by_board": groups["by_board"],
        "by_ice_band": groups["by_ice_band"], "worst_roundtrips": worst[:5],
    }
    print(json.dumps(json_ready(summary), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
