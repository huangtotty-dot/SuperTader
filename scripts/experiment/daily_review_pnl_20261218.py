"""2026-12-18 auto 账户只读盈亏归因；不写交易状态、不联网。"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATE = "2026-12-18"
PREV_DATE = "2026-12-17"
BOOK = ROOT / "t_io/state/weak_strong_book"
CACHE = ROOT / "t_io/cache/daily_kline"
OUT = ROOT / "doc/review/dailyReview/2026-12-18/evidence/2026-12-18_pnl_attribution.json"


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def closes(code: str) -> dict[str, float]:
    payload = load(CACHE / f"{code}.json")
    return {row["date"]: float(row["close"]) for row in payload["rows"]}


def actual_buy(code: str, entry_date: str) -> dict:
    document = load(BOOK / f"fills_{entry_date}.json")
    matches = [
        row for row in document["buys"]
        if row.get("code") == code and row.get("side") == "BUY" and row.get("filled_qty", 0) > 0
    ]
    if len(matches) != 1:
        raise RuntimeError(f"{code} 在 {entry_date} 的真实买入记录数量为 {len(matches)}")
    return matches[0]


def main() -> None:
    positions = load(BOOK / "positions.json")
    previous_document = load(BOOK / f"sells_close_{PREV_DATE}.json")
    previous_sold = {
        row["code"] for row in previous_document["sells"] if row.get("filled_qty", 0) > 0
    }
    previous = {
        code: row for code, row in previous_document["book_open"].items()
        if code not in previous_sold
    }
    morning = load(BOOK / f"sells_morning_{DATE}.json")
    close_document = load(BOOK / f"sells_close_{DATE}.json")
    fills_document = load(BOOK / f"fills_{DATE}.json")
    day_state = load(BOOK / f"day_state_{DATE}.json")
    fills = {
        row["code"]: row for row in fills_document["buys"]
        if row.get("side") == "BUY" and row.get("filled_qty", 0) > 0
    }
    sells = {}
    for document in (morning, close_document):
        for row in document["sells"]:
            if row.get("filled_qty", 0) > 0:
                if row["code"] in sells:
                    raise RuntimeError(f"{row['code']} 出现多个卖出批次，需扩展聚合")
                sells[row["code"]] = row

    heartbeat_path = ROOT / f"t_io/bridge/heartbeat_{DATE}.jsonl"
    heartbeat_lines = [line for line in heartbeat_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    heartbeat = json.loads(heartbeat_lines[-1])
    account = {key.split(".")[-1]: int(value["qty"]) for key, value in heartbeat["positions"].items()}

    rows = []
    realized = []
    for code in sorted(set(previous) | set(fills) | set(account)):
        price = closes(code)
        if DATE not in price:
            raise RuntimeError(f"{code} 缺少 {DATE} 收盘价")
        close = price[DATE]
        old = previous.get(code)
        fill = fills.get(code)
        sale = sells.get(code)
        if old:
            if fill:
                raise RuntimeError(f"{code} 既有仓今日又有买入，需扩展加仓口径")
            qty = int(old["qty"])
            if PREV_DATE not in price:
                raise RuntimeError(f"{code} 缺少 {PREV_DATE} 收盘价")
            prev_close = price[PREV_DATE]
            entry_price = float(old["entry_price"])
            entry_date = old["entry_date"]
            buy_fee_today = 0.0
            if sale:
                if int(sale["filled_qty"]) != qty:
                    raise RuntimeError(f"{code} 不是全仓卖出，需扩展部分退出口径")
                exit_price = float(sale["filled_price"])
                sell_fee = float(sale.get("fee_actual", sale.get("fee", 0.0)))
                day_gross = qty * (exit_price - prev_close)
                day_contribution = day_gross - sell_fee
                basis = "existing_qty_x_actual_exit_vwap_minus_prev_close_minus_actual_sell_fee"
                status = "closed"
                buy = actual_buy(code, entry_date)
                buy_qty = int(buy["filled_qty"])
                if buy_qty != qty:
                    raise RuntimeError(f"{code} 买卖数量不一致：{buy_qty} vs {qty}")
                buy_price = float(buy["filled_price"])
                original_buy_fee = float(buy.get("fee_actual") or 0.0)
                gross_roundtrip = qty * (exit_price - buy_price)
                net_roundtrip = gross_roundtrip - original_buy_fee - sell_fee
                realized.append({
                    "code": code,
                    "board": old.get("board"),
                    "entry_date": entry_date,
                    "exit_date": DATE,
                    "exit_reason": sale.get("reason"),
                    "qty": qty,
                    "buy_price_actual": buy_price,
                    "sell_price_actual": exit_price,
                    "gross_roundtrip_pnl": gross_roundtrip,
                    "buy_fee": original_buy_fee,
                    "sell_fee": sell_fee,
                    "net_roundtrip_pnl": net_roundtrip,
                    "net_roundtrip_return_on_buy_notional": net_roundtrip / (qty * buy_price),
                })
            else:
                if code not in account:
                    raise RuntimeError(f"{code} 未卖出却不在账户持仓")
                if int(account[code]) != qty:
                    raise RuntimeError(f"{code} 跨日数量不一致")
                exit_price = None
                sell_fee = 0.0
                day_gross = qty * (close - prev_close)
                day_contribution = day_gross
                basis = "existing_qty_x_close_minus_prev_close"
                status = "open"
        else:
            if not fill or code not in account:
                raise RuntimeError(f"{code} 新增仓缺少真实成交或账户持仓")
            qty = int(fill["filled_qty"])
            if int(account[code]) != qty:
                raise RuntimeError(f"{code} 实际成交与账户数量不一致")
            prev_close = None
            entry_price = float(fill["filled_price"])
            entry_date = DATE
            buy_fee_today = float(fill.get("fee_actual", fill.get("fee", 0.0)))
            exit_price = None
            sell_fee = 0.0
            day_gross = qty * (close - entry_price)
            day_contribution = day_gross - buy_fee_today
            basis = "actual_fill_qty_x_close_minus_fill_price_minus_actual_buy_fee"
            status = "open_new"
        rows.append({
            "code": code,
            "board": (old or fill).get("board") or close_document["book_open"].get(code, {}).get("board"),
            "entry_date": entry_date,
            "entry_price_book": float(old["entry_price"]) if old else float(close_document["book_open"][code]["entry_price"]),
            "qty": qty,
            "prev_close": prev_close,
            "close": close,
            "actual_exit_price": exit_price,
            "valuation_basis": basis,
            "day_gross_pnl_before_today_fees": day_gross,
            "day_buy_fee": buy_fee_today,
            "day_sell_fee": sell_fee,
            "day_contribution": day_contribution,
            "status": status,
            "entry_to_close_pnl_before_buy_fee": qty * (close - entry_price) if status != "closed" else None,
            "entry_to_close_return_before_buy_fee": close / entry_price - 1 if status != "closed" else None,
            "in_current_positions_file": code in positions["open"],
            "in_heartbeat_account": code in account,
            "managed_by_today_close_sell_side": code in close_document["book_open"],
        })

    current_positions = {code: int(value["qty"]) for code, value in positions["open"].items()}
    close_book_qty = {code: int(value["qty"]) for code, value in close_document["book_open"].items()}
    equity_path = ROOT / f"t_io/metrics/equity_daily_{DATE}.json"
    equity = load(equity_path) if equity_path.is_file() else None
    previous_equity = load(ROOT / f"t_io/metrics/equity_daily_{PREV_DATE}.json")

    attribution_sum = sum(row["day_contribution"] for row in rows)
    account_market_value = sum(int(qty) * closes(code)[DATE] for code, qty in account.items())
    cash = float(heartbeat["cash_available"])
    reconstructed_equity = cash + account_market_value
    opening_cash_after_yesterday_terminal = float(day_state["morning_cash"]["baseline_available"])
    corrected_prev_equity = opening_cash_after_yesterday_terminal + float(previous_equity["market_value"])
    corrected_delta = reconstructed_equity - corrected_prev_equity
    corrected_residual = corrected_delta - attribution_sum
    corrected_reconciled = abs(corrected_residual) < 0.01
    raw_official_delta = equity["equity"] - equity["prev_equity"] if equity else None
    raw_official_residual = raw_official_delta - attribution_sum if equity else None

    by_board = defaultdict(float)
    by_entry = defaultdict(float)
    for row in rows:
        by_board[row["board"] or "未标注"] += row["day_contribution"]
        by_entry[row["entry_date"]] += row["day_contribution"]

    open_rows = [row for row in rows if row["status"] != "closed"]
    managed_open_rows = [row for row in open_rows if row["in_current_positions_file"]]
    open_cost = sum(row["qty"] * row["entry_price_book"] for row in open_rows)
    open_value = sum(row["qty"] * row["close"] for row in open_rows)
    managed_cost = sum(row["qty"] * row["entry_price_book"] for row in managed_open_rows)
    managed_value = sum(row["qty"] * row["close"] for row in managed_open_rows)
    largest = max(open_rows, key=lambda row: row["qty"] * row["close"])
    realized_net = sum(row["net_roundtrip_pnl"] for row in realized)

    result = {
        "date": DATE,
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "status": (
            "cash_chain_reconciled_official_return_baseline_still_invalid"
            if corrected_reconciled and equity
            else "cash_chain_reconciled_official_eod_pending"
            if corrected_reconciled
            else "cash_chain_reconciliation_failed"
        ),
        "method": {
            "existing_open": "qty × (今收 − 昨收)",
            "existing_sold": "qty × (实际卖出VWAP − 昨收) − 今日真实卖出费",
            "new_buy": "实际成交 qty × (今收 − 真实买价) − 真实买入费",
            "realized_roundtrip": "真实买卖VWAP差价 − 原始买入费 − 今日卖出费；与当日价格归因分开",
            "corrected_prev_equity": "今日10:00卖前基线现金（昨日终态解冻已完成）＋昨日9仓收盘市值；只用于研究对账，不回写官方历史",
            "source": "sells_close/book_open、fills、day_state、日线缓存、心跳、events对应成交；positions另作分叉核对；只读",
        },
        "positions": rows,
        "realized_roundtrips": realized,
        "daily": {
            "attribution_sum": attribution_sum,
            "realized_roundtrip_net": realized_net,
            "reconstructed_equity": reconstructed_equity,
            "reconstructed_cash": cash,
            "reconstructed_market_value": account_market_value,
            "corrected_previous_equity_research_baseline": corrected_prev_equity,
            "corrected_account_delta": corrected_delta,
            "corrected_reconciliation_residual": corrected_residual,
            "cash_chain_reconciled": corrected_reconciled,
            "corrected_account_return": corrected_delta / corrected_prev_equity,
            "raw_official_delta_if_present": raw_official_delta,
            "raw_official_residual_if_present": raw_official_residual,
            "raw_official_return_invalid_reason": "2026-12-17 official prev_equity沿用到期前现金，今日account_ret/alpha若沿用该值则继承错误基线",
            "by_board": dict(sorted(by_board.items())),
            "by_entry_date": dict(sorted(by_entry.items())),
            "actual_buy_notional": sum(float(row["filled_notional"]) for row in fills.values()),
            "actual_buy_fees": sum(float(row.get("fee_actual", row.get("fee", 0.0))) for row in fills.values()),
            "actual_sell_fees": sum(float(row.get("fee_actual", row.get("fee", 0.0))) for row in sells.values()),
            "account_open_cost": open_cost,
            "account_open_market_value": open_value,
            "account_open_unrealized_before_historical_buy_fee": open_value - open_cost,
            "account_open_unrealized_return_before_historical_buy_fee": open_value / open_cost - 1,
            "managed_open_cost": managed_cost,
            "managed_open_market_value": managed_value,
            "managed_open_unrealized_before_historical_buy_fee": managed_value - managed_cost,
            "managed_open_unrealized_return_before_historical_buy_fee": managed_value / managed_cost - 1,
            "largest_open_position": {"code": largest["code"], "market_value": largest["qty"] * largest["close"]},
            "official_equity": equity["equity"] if equity else None,
            "official_cash": equity["cash"] if equity else None,
            "official_market_value": equity["market_value"] if equity else None,
            "official_account_return_raw_invalid": equity["account_ret"] if equity else None,
            "official_benchmark_return": equity["benchmark_ret"] if equity else None,
            "official_alpha_raw_invalid": equity["alpha"] if equity else None,
            "corrected_alpha": (corrected_delta / corrected_prev_equity - equity["benchmark_ret"]) if equity else None,
        },
        "reconciliation": {
            "positions_file_qty": current_positions,
            "sells_close_book_open_qty": close_book_qty,
            "heartbeat_account_qty": account,
            "positions_file_count": len(current_positions),
            "sells_close_book_open_count": len(close_book_qty),
            "heartbeat_account_count": len(account),
            "only_in_account_vs_positions_file": sorted(set(account) - set(current_positions)),
            "only_in_positions_file_vs_account": sorted(set(current_positions) - set(account)),
            "unmanaged_by_today_close_sell_side": sorted(set(account) - set(close_book_qty)),
            "heartbeat_time": heartbeat["time"],
            "account_snapshot_at": heartbeat.get("account_snapshot_at"),
            "account_snapshot_ok": heartbeat.get("account_snapshot_ok"),
            "cash_available": heartbeat.get("cash_available"),
            "cash_frozen": heartbeat.get("cash_frozen"),
            "cash_snapshot_warning": "14:58心跳引用14:55:59账户快照，在14:50卖出和10:08撤单之后；本日无更晚BUY终态",
        },
        "official_eod_path": str(equity_path.relative_to(ROOT)),
        "official_eod_exists": equity is not None,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["daily"], ensure_ascii=False, indent=2))
    print(json.dumps(result["realized_roundtrips"], ensure_ascii=False, indent=2))
    print(json.dumps(result["reconciliation"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
