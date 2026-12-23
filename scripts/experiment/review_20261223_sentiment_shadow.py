"""只读核算 2026-12-23 综合情绪与 12-22 OSC 新仓的后续表现。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def main() -> None:
    composite = load("t_io/index_regime/composite_temp.json")
    fills = load("t_io/state/weak_strong_book/fills_2026-12-22.json")
    sells = load("t_io/state/weak_strong_book/sells_morning_2026-12-23.json")
    buys = {row["code"]: row for row in fills["buys"]}
    sell_rows = {row["code"]: row for row in sells["sells"]}

    # 收盘价与今日账户贡献已在 12-23 官方复盘现金桥中闭合。
    close_1222 = {"600518": 1.19, "000166": 4.26}
    close_1223 = {"600518": 1.16}
    entry_day_pnl = {}
    for code, close in close_1222.items():
        buy = buys[code]
        entry_day_pnl[code] = (
            (close - buy["filled_price"]) * buy["filled_qty"] - buy["fee_actual"]
        )

    sw = sell_rows["000166"]
    sw_roundtrip = (
        (sw["filled_price"] - buys["000166"]["filled_price"]) * sw["filled_qty"]
        - buys["000166"]["fee_actual"]
        - sw["fee_actual"]
    )
    km_open_after_buy_fee = (
        (close_1223["600518"] - buys["600518"]["filled_price"])
        * buys["600518"]["filled_qty"]
        - buys["600518"]["fee_actual"]
    )
    km_today = (close_1223["600518"] - close_1222["600518"]) * buys["600518"]["filled_qty"]
    sw_today = (
        (sw["filled_price"] - close_1222["000166"]) * sw["filled_qty"]
        - sw["fee_actual"]
    )
    cohort_cumulative = sw_roundtrip + km_open_after_buy_fee
    cohort_today = sw_today + km_today
    account_loss_today = 5518.05671084724

    dates = ["2026-12-21", "2026-12-22", "2026-12-23"]
    result = {
        "composite": {date: composite[date] for date in dates},
        "comp_changes": {
            "2026-12-22": round(composite[dates[1]]["comp"] - composite[dates[0]]["comp"], 1),
            "2026-12-23": round(composite[dates[2]]["comp"] - composite[dates[1]]["comp"], 1),
            "two_day": round(composite[dates[2]]["comp"] - composite[dates[0]]["comp"], 1),
        },
        "entry_day_pnl_1222": entry_day_pnl,
        "entry_day_total_1222": sum(entry_day_pnl.values()),
        "000166_roundtrip_after_fees": sw_roundtrip,
        "600518_open_after_buy_fee": km_open_after_buy_fee,
        "1222_cohort_cumulative_one_closed_one_open": cohort_cumulative,
        "1222_cohort_today_contribution": cohort_today,
        "1222_cohort_share_of_1223_account_loss": cohort_today / -account_loss_today,
        "sample_boundary": "两笔12-22入场：一笔已闭合、一笔仍开放；不是两笔完整闭合样本。",
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
