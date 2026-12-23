# -*- coding: utf-8 -*-
"""最近真实生产周期的 PIT_DOWN2 交易留痕，不与近似重建混合。"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOOK = ROOT / "t_io/state/weak_strong_book"
OUT = ROOT / "t_io/validation/osc_sent_down_shallow_1"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    comp = load(ROOT / "t_io/index_regime/composite_temp.json")
    idx = load(ROOT / "t_io/cache/daily_kline/index_sh000300.json")["rows"]
    cal = sorted({r["date"] for r in idx if r.get("date")})
    calendar_pos = {d: i for i, d in enumerate(cal)}

    def cv(d):
        return (comp.get(d) or {}).get("comp")

    def pit_down2(d):
        i = calendar_pos.get(d)
        if i is None or i < 3:
            return False
        a, b, c = (cv(cal[i - k]) for k in (1, 2, 3))
        return None not in (a, b, c) and a < 40 and a < b < c

    positions = load(BOOK / "positions.json")
    closed = positions.get("closed") or {}
    open_rows = positions.get("open") or {}
    trades = []
    for fp in sorted(BOOK.glob("fills_2026-*.json")):
        date = fp.stem[-10:]
        if not ("2026-09-01" <= date < "2026-12-22") or not pit_down2(date):
            continue
        payload = load(fp)
        picks = {r["code"]: r for r in payload.get("picks") or []}
        for b in payload.get("buys") or []:
            if not b.get("filled_qty") or b.get("filled_price") is None:
                continue
            code = b["code"]
            position = closed.get(code) or open_rows.get(code) or {}
            if position.get("entry_date") != date:
                position = {}
            dev20 = position.get("dev20")
            gap = b.get("gap", (picks.get(code) or {}).get("gap"))
            exit_price = position.get("exit_price")
            exit_fee = position.get("exit_fee")
            net = None
            if exit_price is not None and exit_fee is not None:
                net = ((exit_price - b["filled_price"]) * b["filled_qty"]
                       - (b.get("fee_actual") or 0) - exit_fee)
            trades.append({
                "date": date, "code": code, "board": (picks.get(code) or {}).get("board"),
                "gap": gap, "dev20": dev20,
                "shallow_main": dev20 is not None and gap is not None and -0.03 <= dev20 < 0 and 0 < gap <= 0.015,
                "qty": b["filled_qty"], "entry": b["filled_price"],
                "exit_date": position.get("exit_date"), "exit_price": exit_price,
                "exit_reason": position.get("exit_reason"), "net_after_fees": net,
                "open": not bool(position.get("exit_date")),
            })
    episodes = {
        "2026-09-28/30": [t for t in trades if t["date"] in {"2026-09-29", "2026-09-30", "2026-10-09"}],
        "2026-10-15/16": [t for t in trades if t["date"] in {"2026-10-16", "2026-10-19"}],
        "2026-10-22": [t for t in trades if t["date"] == "2026-10-23"],
        "2026-11-16/20": [t for t in trades if "2026-11-17" <= t["date"] <= "2026-11-23"],
        "2026-12-16/18": [t for t in trades if "2026-12-17" <= t["date"] <= "2026-12-21"],
    }
    summary = {"groups": {}, "trades": trades,
               "boundary": "真实成交版本随日期变化；只作周期事实回顾，不与当前-0.5%仿真混合。"}
    for name, rows in episodes.items():
        settled = [r["net_after_fees"] for r in rows if r["net_after_fees"] is not None]
        summary["groups"][name] = {
            "actual_filled": len(rows),
            "shallow_main": sum(r["shallow_main"] for r in rows),
            "settled": len(settled), "open": sum(r["open"] for r in rows),
            "mean_net_yuan": statistics.mean(settled) if settled else None,
            "codes": [r["code"] for r in rows],
        }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "actual_recent_cycles.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
