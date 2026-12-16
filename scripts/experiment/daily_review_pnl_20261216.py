"""2026-12-16 auto 账户只读盈亏归因；不写交易状态、不联网。"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATE = "2026-12-16"
PREV_DATE = "2026-12-15"
BOOK = ROOT / "t_io/state/weak_strong_book"
CACHE = ROOT / "t_io/cache/daily_kline"
OUT = ROOT / "doc/review/dailyReview/2026-12-16/evidence/2026-12-16_pnl_attribution.json"


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def closes(code: str) -> dict[str, float]:
    payload = load(CACHE / f"{code}.json")
    return {row["date"]: float(row["close"]) for row in payload["rows"]}


def main() -> None:
    positions = load(BOOK / "positions.json")
    previous = load(BOOK / f"sells_close_{PREV_DATE}.json")["book_open"]
    sells_document = load(BOOK / f"sells_close_{DATE}.json")
    sells = {
        row["code"]: row
        for row in sells_document["sells"]
        if row.get("filled_qty", 0) > 0
    }
    codes = sorted(previous)
    rows = []
    for code in codes:
        old = previous[code]
        price = closes(code)
        if PREV_DATE not in price or DATE not in price:
            raise RuntimeError(f"{code} 缺少 {PREV_DATE} 或 {DATE} 收盘价")
        prev_close, close = price[PREV_DATE], price[DATE]
        qty = int(old["qty"])
        sold = sells.get(code)
        if sold:
            exit_price = float(sold["filled_price"])
            fee = float(sold["fee_actual"])
            day_pnl = qty * (exit_price - prev_close) - fee
            valuation_price = exit_price
            current_qty = 0
            status = "sold"
            reason = sold["reason"]
        else:
            current = positions["open"][code]
            if int(current["qty"]) != qty:
                raise RuntimeError(f"{code} 数量跨日不一致")
            fee = 0.0
            day_pnl = qty * (close - prev_close)
            valuation_price = close
            current_qty = qty
            status = "open"
            reason = "hold"
        rows.append({
            "code": code,
            "board": old.get("board"),
            "entry_date": old["entry_date"],
            "entry_price_book": old["entry_price"],
            "qty_prev": qty,
            "qty_close": current_qty,
            "prev_close": prev_close,
            "close": close,
            "valuation_price": valuation_price,
            "day_price_change_pct": valuation_price / prev_close - 1,
            "day_gross_pnl": qty * (valuation_price - prev_close),
            "day_sell_fee": fee,
            "day_contribution": day_pnl,
            "status": status,
            "exit_reason": reason,
            "entry_to_close_pnl_before_buy_fee": current_qty * (close - old["entry_price"]),
            "entry_to_close_return_before_buy_fee": (close / old["entry_price"] - 1) if current_qty else None,
        })

    equity = load(ROOT / f"t_io/metrics/equity_daily_{DATE}.json")
    delta = equity["equity"] - equity["prev_equity"]
    attribution_sum = sum(row["day_contribution"] for row in rows)

    # 终身实现损益按真实 BUY 成交与费用重算，不用账本加权均价代替实际成交。
    lifetime = []
    for code, sold in sorted(sells.items()):
        buy_fills = []
        for path in sorted(BOOK.glob("fills_*.json")):
            document_date = path.stem.removeprefix("fills_")
            if document_date > DATE:
                continue
            for row in load(path).get("buys", []):
                if row.get("code") == code and row.get("side") == "BUY" and row.get("filled_qty", 0) > 0:
                    buy_fills.append({
                        "date": document_date,
                        "qty": row["filled_qty"],
                        "price": row["filled_price"],
                        "fee": row.get("fee_actual", 0.0),
                    })
        buy_qty = sum(row["qty"] for row in buy_fills)
        sell_qty = sold["filled_qty"]
        if buy_qty != sell_qty:
            raise RuntimeError(f"{code} 买卖数量不一致：{buy_qty} vs {sell_qty}")
        buy_notional = sum(row["qty"] * row["price"] for row in buy_fills)
        buy_fee = sum(row["fee"] for row in buy_fills)
        sell_notional = sell_qty * sold["filled_price"]
        sell_fee = sold["fee_actual"]
        lifetime.append({
            "code": code,
            "buy_fills": buy_fills,
            "buy_notional": buy_notional,
            "buy_fee": buy_fee,
            "sell_notional": sell_notional,
            "sell_fee": sell_fee,
            "realized_net": sell_notional - buy_notional - buy_fee - sell_fee,
            "exit_reason": sold["reason"],
        })

    by_board = defaultdict(float)
    by_entry = defaultdict(float)
    for row in rows:
        by_board[row["board"] or "未标注"] += row["day_contribution"]
        by_entry[row["entry_date"]] += row["day_contribution"]

    open_rows = [row for row in rows if row["status"] == "open"]
    open_cost = sum(row["qty_close"] * row["entry_price_book"] for row in open_rows)
    open_value = sum(row["qty_close"] * row["close"] for row in open_rows)
    day_gross_sold = sum(row["day_gross_pnl"] for row in rows if row["status"] == "sold")
    day_sell_fees = sum(row["day_sell_fee"] for row in rows)
    largest = max(open_rows, key=lambda row: row["qty_close"] * row["close"])

    result = {
        "date": DATE,
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "method": {
            "open_position": "qty × (今收 − 昨收)",
            "sold_position": "qty × (实际卖价 − 昨收) − 当日实际卖出费",
            "lifetime_realized": "真实卖出成交额 − 真实买入成交额 − 全部实际买卖费；与当日账户变动分列",
            "source": "positions.json、sells_close/fills、日线缓存、equity_daily；只读",
        },
        "positions": rows,
        "daily": {
            "attribution_sum": attribution_sum,
            "account_equity_delta": delta,
            "reconciliation_residual": delta - attribution_sum,
            "by_board": dict(sorted(by_board.items())),
            "by_entry_date": dict(sorted(by_entry.items())),
            "sold_price_change_gross": day_gross_sold,
            "sold_fees": day_sell_fees,
            "sold_fee_to_gross_ratio": day_sell_fees / day_gross_sold if day_gross_sold > 0 else None,
            "open_cost_book": open_cost,
            "open_market_value": open_value,
            "open_unrealized_before_buy_fee": open_value - open_cost,
            "open_unrealized_return_before_buy_fee": open_value / open_cost - 1,
            "largest_open_position": {
                "code": largest["code"],
                "market_value": largest["qty_close"] * largest["close"],
                "equity_weight": largest["qty_close"] * largest["close"] / equity["equity"],
            },
            "equity": equity["equity"],
            "cash": equity["cash"],
            "invested_weight": equity["market_value"] / equity["equity"],
            "account_return": equity["account_ret"],
            "benchmark_return": equity["benchmark_ret"],
            "alpha": equity["alpha"],
            "change_since_2026_08_31": equity["equity"] - 500046.0,
            "return_since_2026_08_31": equity["equity"] / 500046.0 - 1,
        },
        "lifetime_realized_today_sells": lifetime,
        "lifetime_realized_total": sum(row["realized_net"] for row in lifetime),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["daily"], ensure_ascii=False, indent=2))
    print(json.dumps({"lifetime": lifetime, "total": result["lifetime_realized_total"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
