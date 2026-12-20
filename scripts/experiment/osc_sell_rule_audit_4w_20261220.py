# -*- coding: utf-8 -*-
"""复核最近4周（2026-11-23～2026-12-18）OSC 真实卖出是否符合现行卖侧规则。

只读生产账本/卖侧留痕，只写 t_io/validation/osc_sell_rule_audit_4w_20261220/。
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOOK = ROOT / "t_io" / "state" / "weak_strong_book"
OUT = ROOT / "t_io" / "validation" / "osc_sell_rule_audit_4w_20261220"
START, END = "2026-11-23", "2026-12-18"
COST = 0.0006908
DEFAULTS = {"pop_target_pct": 0.03, "hold_days": 5, "stop_pct": 0.05,
            "stop_deep_dev20": -0.07}


def read_json(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def layered(temp):
    if temp is not None:
        try:
            t = float(temp)
        except (TypeError, ValueError):
            t = None
        if t is not None:
            if t <= 40:
                return 0.02, 3, 0.03, True
            if t > 60:
                return 0.05, 5, 0.05, False
    return DEFAULTS["pop_target_pct"], DEFAULTS["hold_days"], DEFAULTS["stop_pct"], False


def expected_morning(row, today, temp_override=None):
    """按 build_morning_sell_plan 复算。row['price'] = 早盘最高价。"""
    temp_val = row.get("temp")
    if temp_val is None and temp_override is not None:
        temp_val = temp_override
    if row.get("pop_target") is not None:
        try:
            tp = float(row.get("pop_target"))
        except (TypeError, ValueError):
            tp = None
    else:
        tp = None
    ed = str(row.get("entry_date") or "")
    ep = float(row.get("entry_price") or 0)
    dh = int(row.get("days_held") or 0)
    hi = float(row.get("price") or 0)
    if tp is None:
        tp = DEFAULTS["pop_target_pct"]
        if temp_val is not None:
            tp = layered(temp_val)[0]
    if ed == today:
        return "t1_same_day"
    if dh != 0:
        return "not_next_day"
    if not (hi > 0 and ep > 0):
        return "no_price"
    if hi >= ep * (1.0 + tp):
        return "pop_sell"
    return "hold"


def expected_close(row, today, temp_override=None):
    """按 build_sell_plan（tcombo=True）复算。row['price'] = 14:50 快照价。"""
    temp_val = row.get("temp")
    if temp_val is None and temp_override is not None:
        temp_val = temp_override
    ed = str(row.get("entry_date") or "")
    ep = float(row.get("entry_price") or 0)
    dh = int(row.get("days_held") or 0)
    price = float(row.get("price") or 0)
    dev20 = row.get("dev20")
    deep = dev20 is not None and float(dev20) < DEFAULTS["stop_deep_dev20"]
    hd, sp, deep_eff = DEFAULTS["hold_days"], DEFAULTS["stop_pct"], deep
    if temp_val is not None:
        _tp, hd, sp, uni = layered(temp_val)
        if uni:
            deep_eff = True
    if ed == today:
        return "t1_same_day"
    if not (price > 0 and ep > 0):
        return "no_price"
    if dh >= hd:
        return "horizon_expired"
    if deep_eff and price < ep * (1.0 - sp):
        return "sl5_deep"
    return "hold"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    book = read_json(BOOK / "positions.json", {}) or {}
    temp_map = {}
    for code, rec in list((book.get("open") or {}).items()) + list((book.get("closed") or {}).items()):
        ed = str(rec.get("entry_date") or "")
        if ed and temp_map.get((str(code), ed)) is None:
            temp_map[(str(code), ed)] = rec.get("temp")
    rows = []
    sources = []
    for tag in ("morning", "close"):
        for fp in sorted(BOOK.glob(f"sells_{tag}_2026-*.json")):
            date = fp.stem.split("_")[-1]
            if not (START <= date <= END):
                continue
            payload = read_json(fp, {}) or {}
            sources.append({"file": fp.name, "date": date, "tag": tag,
                            "rows": len(payload.get("sells") or [])})
            for s in payload.get("sells") or []:
                r = dict(s)
                r["_date"] = date
                r["_tag"] = tag
                r["_file"] = fp.name
                t_ov = temp_map.get((str(r.get("code")), str(r.get("entry_date"))))
                exp = (expected_morning(r, date, t_ov) if tag == "morning"
                       else expected_close(r, date, t_ov))
                r["_expected"] = exp
                r["_match"] = (str(r.get("reason") or "") == exp)
                r["_placed"] = int(r.get("qty_placed") or 0) > 0
                rows.append(r)

    # 实际卖出（有委托量）与规则复算
    sold_rows = [r for r in rows if r["_placed"]]
    mismatches = [r for r in rows if not r["_match"]]
    missed = [r for r in rows if r["_expected"] in
              ("pop_sell", "sl5_deep", "horizon_expired") and not r["_placed"]]
    unexplained_orders = [r for r in sold_rows if r["_expected"] not in
                          ("pop_sell", "sl5_deep", "horizon_expired")]

    # 状态与成交价检查
    status_by_reason = defaultdict(Counter)
    for r in sold_rows:
        status_by_reason[str(r.get("reason") or "")][str(r.get("status") or "")] += 1

    # 与账本 closed 对照（按 exit_date/code/entry_date）
    closed_map = {}
    for code, rec in (book.get("closed") or {}).items():
        if str(rec.get("exit_date") or "") == "":
            continue
        closed_map[(str(rec.get("exit_date")), str(code), str(rec.get("entry_date")))] = rec
    sell_keys = {(r["_date"], str(r.get("code")), str(r.get("entry_date"))) for r in sold_rows}
    closed_in_range = {k: v for k, v in closed_map.items()
                       if START <= k[0] <= END}
    missing_in_book = sorted(sell_keys - set(closed_in_range))
    extra_in_book = sorted(set(closed_in_range) - sell_keys)
    # 记录账本 closed 的数量/exit_price 与卖单差异
    qty_price_notes = []
    for r in sold_rows:
        k = (r["_date"], str(r.get("code")), str(r.get("entry_date")))
        rec = closed_in_range.get(k)
        if not rec:
            continue
        if int(rec.get("exit_qty") or rec.get("qty") or 0) != int(r.get("filled_qty") or r.get("qty_placed") or 0):
            qty_price_notes.append({
                "key": k, "sell_qty_placed": r.get("qty_placed"),
                "sell_filled": r.get("filled_qty"), "book_qty": rec.get("qty"),
                "book_exit_qty": rec.get("exit_qty"),
                "partial_exits_n": len(rec.get("partial_exits") or []),
                "reason": r.get("reason")})

    # 按原因分类汇总
    by_reason = {}
    for reason in ("pop_sell", "sl5_deep", "horizon_expired"):
        sub = [r for r in sold_rows if r.get("reason") == reason]
        by_reason[reason] = {
            "n_orders": len(sub),
            "codes": sorted(str(r.get("code")) for r in sub),
            "all_match_rule": all(r["_match"] for r in sub),
            "statuses": dict(sum((Counter({str(r.get("status")): 1}) for r in sub), Counter())),
            "sum_qty_placed": sum(int(r.get("qty_placed") or 0) for r in sub),
            "sum_filled": sum(int(r.get("filled_qty") or 0) for r in sub),
        }

    summary = {
        "schema": "osc-sell-rule-audit-4w.v1",
        "range": [START, END],
        "sources": sources,
        "decision_rows": len(rows),
        "decision_row_matches": len(rows) - len(mismatches),
        "decision_row_mismatches": [{
            "date": r["_date"], "file": r["_file"], "code": r.get("code"),
            "tag": r["_tag"], "reason": r.get("reason"),
            "expected": r["_expected"], "entry_date": r.get("entry_date"),
            "entry_price": r.get("entry_price"), "price": r.get("price"),
            "days_held": r.get("days_held"), "temp": r.get("temp"),
            "dev20": r.get("dev20"), "qty_placed": r.get("qty_placed"),
        } for r in mismatches],
        "actual_sell_orders": len(sold_rows),
        "unexplained_orders": [{
            "date": r["_date"], "code": r.get("code"), "reason": r.get("reason"),
            "expected": r["_expected"]} for r in unexplained_orders],
        "missed_expected_sells": [{
            "date": r["_date"], "file": r["_file"], "code": r.get("code"),
            "expected": r["_expected"], "reason": r.get("reason"),
            "qty_placed": r.get("qty_placed"), "status": r.get("status")}
            for r in missed],
        "by_reason": by_reason,
        "statuses_by_reason": {k: dict(v) for k, v in status_by_reason.items()},
        "closed_in_book_count": len(closed_in_range),
        "sell_keys_not_in_book": [list(x) for x in missing_in_book],
        "book_keys_not_in_sells": [list(x) for x in extra_in_book],
        "qty_price_notes": qty_price_notes,
    }
    (OUT / "audit.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2,
                                                default=str), encoding="utf-8")
    lines = ["# OSC 最近4周卖出规则复核（2026-11-23～2026-12-18）", "",
             f"- 决策明细行 {len(rows)} 行；与现行规则逐行复算一致 "
             f"{len(rows)-len(mismatches)} / {len(rows)}",
             f"- 实际卖出委托 {len(sold_rows)} 笔；未解释订单 {len(unexplained_orders)}；"
             f"应卖未卖 {len(missed)}",
             f"- 账本 closed 区间记录 {len(closed_in_range)} 笔；卖单-账本对不上的键 "
             f"{len(missing_in_book)} / {len(extra_in_book)}",
             ""]
    for reason, s in by_reason.items():
        lines.append(f"- `{reason}`: {s['n_orders']} 笔，全部符合规则={s['all_match_rule']}，"
                     f"状态={s['statuses']}，委托量 {s['sum_qty_placed']} / 成交量 {s['sum_filled']}")
    if mismatches:
        lines += ["", "## 不一致", ""]
        for r in mismatches[:30]:
            lines.append(f"- {r['_date']} {r.get('code')} {r['_tag']} 记录={r.get('reason')} "
                         f"复算={r['_expected']} entry={r.get('entry_price')} price={r.get('price')} "
                         f"days={r.get('days_held')} temp={r.get('temp')} dev20={r.get('dev20')}")
    if missed:
        lines += ["", "## 应卖未卖", ""]
        for r in missed[:30]:
            lines.append(f"- {r['_date']} {r.get('code')} expected={r['_expected']} "
                         f"reason={r.get('reason')} placed={r.get('qty_placed')}")
    if qty_price_notes:
        lines += ["", "## 账本/卖单数量备注（fillbackfill 多段累计记录，不影响规则判定）", ""]
        for x in qty_price_notes:
            lines.append(f"- `{x['key']}` placed={x['sell_qty_placed']} filled={x['sell_filled']} "
                         f"book_qty={x['book_qty']} exit_qty={x['book_exit_qty']} "
                         f"partial_exits={x['partial_exits_n']} reason={x['reason']}")
    (OUT / "decision.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in (
        "decision_rows", "decision_row_matches", "actual_sell_orders",
        "unexplained_orders", "missed_expected_sells", "by_reason",
        "closed_in_book_count", "qty_price_notes")}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
