"""2026-12-17 auto 账户只读盈亏归因；不写交易状态、不联网。"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATE = "2026-12-17"
PREV_DATE = "2026-12-16"
BOOK = ROOT / "t_io/state/weak_strong_book"
CACHE = ROOT / "t_io/cache/daily_kline"
OUT = ROOT / "doc/review/dailyReview/2026-12-17/evidence/2026-12-17_pnl_attribution.json"


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def closes(code: str) -> dict[str, float]:
    payload = load(CACHE / f"{code}.json")
    return {row["date"]: float(row["close"]) for row in payload["rows"]}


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
    sells_document = load(BOOK / f"sells_close_{DATE}.json")
    close_book = sells_document["book_open"]
    fills_document = load(BOOK / f"fills_{DATE}.json")
    fills = {
        row["code"]: row
        for row in fills_document["buys"]
        if row.get("side") == "BUY" and row.get("filled_qty", 0) > 0
    }
    sells = {
        row["code"]: row
        for row in sells_document["sells"]
        if row.get("filled_qty", 0) > 0
    }
    if sells:
        raise RuntimeError("本脚本按今日无卖出编写，出现卖出时需扩展口径")

    rows = []
    for code in sorted(set(previous) | set(close_book)):
        old = previous.get(code)
        current = close_book[code]
        price = closes(code)
        if DATE not in price:
            raise RuntimeError(f"{code} 缺少 {DATE} 收盘价")
        close = price[DATE]
        fill = fills.get(code)
        if old:
            if code in fills:
                raise RuntimeError(f"{code} 既有仓今日又有买入，需扩展加仓口径")
            qty = int(old["qty"])
            if int(current["qty"]) != qty:
                raise RuntimeError(f"{code} 数量跨日不一致")
            if PREV_DATE not in price:
                raise RuntimeError(f"{code} 缺少 {PREV_DATE} 收盘价")
            prev_close = price[PREV_DATE]
            fee = 0.0
            day_pnl = qty * (close - prev_close)
            basis = "existing_qty_x_close_minus_prev_close"
            entry_price = float(old["entry_price"])
            entry_date = old["entry_date"]
        else:
            if not fill:
                raise RuntimeError(f"{code} 新增仓缺少真实成交")
            qty = int(fill["filled_qty"])
            if int(current["qty"]) != qty:
                raise RuntimeError(f"{code} 实际成交与收盘数量不一致")
            prev_close = None
            entry_price = float(fill["filled_price"])
            entry_date = DATE
            fee = float(fill.get("fee_actual", fill.get("fee", 0.0)))
            day_pnl = qty * (close - entry_price) - fee
            basis = "actual_fill_qty_x_close_minus_fill_price_minus_actual_buy_fee"
        rows.append({
            "code": code,
            "board": current.get("board"),
            "entry_date": entry_date,
            "entry_price": entry_price,
            "qty": qty,
            "prev_close": prev_close,
            "close": close,
            "valuation_basis": basis,
            "day_price_change_pct": (close / prev_close - 1) if prev_close else (close / entry_price - 1),
            "day_gross_pnl": day_pnl + fee,
            "day_buy_fee": fee,
            "day_contribution": day_pnl,
            "status": "open",
            "entry_to_close_pnl_before_buy_fee": qty * (close - float(current["entry_price"])),
            "entry_to_close_return_before_buy_fee": close / float(current["entry_price"]) - 1,
            "in_current_positions_file": code in positions["open"],
            "order_status_today": fill.get("status") if fill else None,
        })

    heartbeat_path = ROOT / f"t_io/bridge/heartbeat_{DATE.replace('-', '')}.jsonl"
    if not heartbeat_path.is_file():
        heartbeat_path = ROOT / f"t_io/bridge/heartbeat_{DATE}.jsonl"
    heartbeat_lines = [line for line in heartbeat_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    heartbeat = json.loads(heartbeat_lines[-1])
    account = {key.split(".")[-1]: int(value["qty"]) for key, value in heartbeat["positions"].items()}
    current_positions = {code: int(value["qty"]) for code, value in positions["open"].items()}
    close_book_qty = {code: int(value["qty"]) for code, value in close_book.items()}

    equity_path = ROOT / f"t_io/metrics/equity_daily_{DATE}.json"
    equity = load(equity_path) if equity_path.is_file() else None
    previous_equity = load(ROOT / f"t_io/metrics/equity_daily_{PREV_DATE}.json")
    attribution_sum = sum(row["day_contribution"] for row in rows)
    delta = equity["equity"] - equity["prev_equity"] if equity else None
    residual = (delta - attribution_sum) if delta is not None else None
    reconciled = residual is not None and abs(residual) < 0.01

    by_board = defaultdict(float)
    by_entry = defaultdict(float)
    for row in rows:
        by_board[row["board"] or "未标注"] += row["day_contribution"]
        by_entry[row["entry_date"]] += row["day_contribution"]

    open_cost = sum(row["qty"] * float(close_book[row["code"]]["entry_price"]) for row in rows)
    open_value = sum(row["qty"] * row["close"] for row in rows)
    largest = max(rows, key=lambda row: row["qty"] * row["close"])
    result = {
        "date": DATE,
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "status": (
            "official_eod_reconciled" if reconciled
            else "official_eod_present_reconciliation_failed" if equity
            else "price_attribution_complete_official_eod_pending"
        ),
        "method": {
            "existing_position": "qty × (今收 − 昨收)",
            "new_buy": "实际成交 qty × (今收 − 真实买价) − 真实买入费；002963 只用实际 300 股",
            "official_account_delta": "仅照录自然 equity_daily；residual 非零即对账失败，不把官方文件直接视为真实经济损益",
            "source": "sells_close/book_open、fills、日线缓存、心跳；positions 另作分叉核对；只读",
        },
        "positions": rows,
        "daily": {
            "attribution_sum": attribution_sum,
            "account_equity_delta": delta,
            "reconciliation_residual": residual,
            "official_eod_reconciled": reconciled,
            "previous_equity_reference": previous_equity["equity"],
            "provisional_equity_estimate_not_official": previous_equity["equity"] + attribution_sum,
            "diagnostic_cash_shortfall_if_residual_is_release_not_official": (-residual if residual is not None and residual < 0 else None),
            "by_board": dict(sorted(by_board.items())),
            "by_entry_date": dict(sorted(by_entry.items())),
            "actual_buy_notional": sum(float(row["filled_notional"]) for row in fills.values()),
            "actual_buy_fees": sum(float(row.get("fee_actual", row.get("fee", 0.0))) for row in fills.values()),
            "open_cost_book": open_cost,
            "open_market_value": open_value,
            "open_unrealized_before_buy_fee": open_value - open_cost,
            "open_unrealized_return_before_buy_fee": open_value / open_cost - 1,
            "largest_open_position": {
                "code": largest["code"],
                "market_value": largest["qty"] * largest["close"],
            },
            "equity": equity["equity"] if equity else None,
            "cash": equity["cash"] if equity else None,
            "invested_weight": (equity["market_value"] / equity["equity"]) if equity else None,
            "account_return": equity["account_ret"] if equity else None,
            "benchmark_return": equity["benchmark_ret"] if equity else None,
            "alpha": equity["alpha"] if equity else None,
            "change_since_2026_08_31": (equity["equity"] - 500046.0) if equity else None,
            "return_since_2026_08_31": (equity["equity"] / 500046.0 - 1) if equity else None,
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
            "heartbeat_time": heartbeat["time"],
            "account_snapshot_at": heartbeat.get("account_snapshot_at"),
            "account_snapshot_ok": heartbeat.get("account_snapshot_ok"),
            "cash_available_pre_expiry_snapshot": heartbeat.get("cash_available"),
            "cash_frozen_pre_expiry_snapshot": heartbeat.get("cash_frozen"),
            "cash_snapshot_warning": "末次心跳为14:58，002963在15:00才expired；现金不可当最终EOD",
        },
        "official_eod_path": str(equity_path.relative_to(ROOT)),
        "official_eod_exists": equity is not None,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["daily"], ensure_ascii=False, indent=2))
    print(json.dumps(result["reconciliation"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
