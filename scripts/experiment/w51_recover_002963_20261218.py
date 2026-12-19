# -*- coding: utf-8 -*-
"""W51 P0 A：002963 账本受控恢复工具（默认 dry-run；apply 需显式 --apply）。

只读账户快照/委托成交证据/原始 prescreen/decision；不补造历史 fill 事件、不补发 12-18
已错过的 D+1 卖单、不修改现金或官方净值。重复执行幂等。
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUTO = ROOT / "execution" / "auto"
for p in (ROOT, AUTO):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from oversold_gap_confirm import account_coverage as COV  # noqa: E402

CODE = "002963"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2,
                              allow_nan=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def atomic_copy(src, dst):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(dst) + ".tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def trading_days_between(root, entry_date, current_date):
    fp = root / "t_io" / "cache" / "daily_kline" / "index_sh000001.json"
    if not fp.exists():
        return None, "index_calendar_missing"
    try:
        payload = load_json(fp)
        dates = sorted({str(r.get("date"))[:10] for r in (payload.get("rows") or [])
                        if r.get("date")})
    except Exception as exc:
        return None, f"index_calendar_invalid:{type(exc).__name__}"
    if entry_date not in dates:
        return None, "entry_date_not_in_calendar"
    return sum(1 for d in dates if entry_date < d <= current_date), ""


def latest_terminal_time(book_dir, date):
    latest = None
    for fn in (f"sells_morning_{date}.json", f"sells_close_{date}.json",
               f"fills_{date}.json"):
        fp = Path(book_dir) / fn
        if not fp.exists():
            continue
        try:
            payload = load_json(fp)
        except Exception:
            continue
        rows = list(payload.get("buys") or []) + list(payload.get("sells") or [])
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("status") or "") not in (
                    "filled", "filled_by_event", "cancelled", "rejected", "expired", "error"):
                continue
            ts = (row.get("expire_confirmed_at") or row.get("cancel_confirmed_at")
                  or row.get("fill_confirmed_at") or payload.get("finished_at"))
            if ts and (latest is None or str(ts) > str(latest)):
                latest = str(ts)
    return latest


def find_entry_evidence(book_dir, date, code):
    records = COV.collect_osc_evidence(book_dir, date, lookback_days=30)
    hits = []
    for r in records:
        if str(r.get("code")) != str(code):
            continue
        try:
            filled = int(r.get("filled_qty") or 0)
        except (TypeError, ValueError):
            filled = 0
        if filled <= 0:
            continue
        d = str(r.get("date") or "")
        if not d:
            continue
        hits.append({
            "date": d[:10], "filled_qty": filled,
            "filled_price": r.get("filled_price"),
            "fee": r.get("fee_actual", r.get("fee")),
            "order_id": r.get("order_id"), "intent_id": r.get("intent_id"),
            "status": r.get("status"), "gap": r.get("gap"),
            "source": r.get("source"),
        })
    hits.sort(key=lambda x: (x["date"], str(x.get("order_id") or "")), reverse=True)
    return hits[0] if hits else None


def build_proposal(root, book_dir, account_snapshot, date, code=CODE):
    code = str(code)
    book_fp = Path(book_dir) / "positions.json"
    book = load_json(book_fp) if book_fp.exists() else {"open": {}, "closed": {}}
    open_pos = book.get("open") or {}
    snap = COV.read_account_snapshot_file(account_snapshot)
    acct = COV.normalize_positions(snap.get("positions") or {})
    acct_qty = int(acct.get(code) or 0)
    existing = open_pos.get(code)
    evidence = find_entry_evidence(book_dir, date, code)
    terminal = latest_terminal_time(book_dir, date)
    cov = COV.evaluate_account_book_coverage(
        snap.get("positions") or {}, book,
        evidence=COV.collect_osc_evidence(book_dir, date, lookback_days=30),
        exemptions={}, snapshot_at=snap.get("snapshot_at"),
        latest_order_terminal_at=terminal, today=str(date),
        snapshot_ok=bool(snap.get("ok")), snapshot_error=str(snap.get("error") or ""))
    base = {
        "schema": "w51-002963-recovery-plan.v1",
        "code": code, "date": str(date),
        "account_snapshot_path": str(account_snapshot),
        "account_snapshot_sha256": (sha256_file(account_snapshot)
                                     if Path(account_snapshot).exists() else None),
        "account_snapshot_at": snap.get("snapshot_at"),
        "account_snapshot_ok": bool(snap.get("ok")),
        "account_qty": acct_qty,
        "latest_order_terminal_at": terminal,
        "coverage_before": cov,
        "book_path": str(book_fp),
        "book_sha256_before": sha256_file(book_fp) if book_fp.exists() else None,
        "evidence": evidence,
        "history_fill_event_created": False,
        "history_sell_order_created": False,
        "formal_ledger_modified": False,
        "requires_kimi_apply_authorization": True,
        "warnings": [],
    }
    if not snap.get("ok"):
        base.update({"status": "BLOCKED_ACCOUNT_SNAPSHOT", "proposed_record": None,
                     "field_changes": []})
        return base
    if acct_qty <= 0:
        base.update({"status": "NO_RECOVERY_ACCOUNT_NOT_HOLDING",
                     "proposed_record": None, "field_changes": [],
                     "note": "执行时账户不持有该股；不得按12-18旧快照补回"})
        return base
    if existing is not None:
        same = (int(existing.get("qty") or 0) == acct_qty and
                str(existing.get("entry_date") or "") ==
                (str(evidence["date"]) if evidence else str(existing.get("entry_date") or "")))
        base.update({
            "status": "ALREADY_PRESENT_IDEMPOTENT_NOOP" if same
            else "EXISTING_RECORD_CONFLICT_REQUIRES_REVIEW",
            "existing_record": existing,
            "proposed_record": None, "field_changes": [],
        })
        return base
    if evidence is None:
        base.update({"status": "BLOCKED_NO_OSC_FILL_EVIDENCE",
                     "proposed_record": None, "field_changes": []})
        return base
    entry_date = str(evidence["date"])
    entry_price_raw = evidence.get("filled_price")
    try:
        entry_price = round(float(entry_price_raw), 4)
    except (TypeError, ValueError):
        base.update({"status": "BLOCKED_FILL_PRICE_MISSING",
                     "proposed_record": None, "field_changes": []})
        return base
    state = root / "t_io" / "state" / "weak_strong_book"
    pre_fp = state / f"prescreen_{entry_date}.json"
    dec_fp = state / f"decision_{entry_date}.json"
    prev_close = ma20 = dev20 = None
    field_reasons = {}
    board = ""
    gap = evidence.get("gap")
    if pre_fp.exists():
        pre = load_json(pre_fp)
        cand = (pre.get("candidates") or {}).get(code) or {}
        if cand.get("prev_close") is not None:
            prev_close = float(cand.get("prev_close"))
        if cand.get("ma20") is not None:
            ma20 = float(cand.get("ma20"))
        board = str(cand.get("board") or board)
        if prev_close and ma20 and prev_close > 0 and ma20 > 0:
            dev20 = round(prev_close / ma20 - 1.0, 6)
        else:
            field_reasons["dev20"] = "prescreen_prev_close_or_ma20_missing"
    else:
        field_reasons["prev_close/ma20/dev20"] = "prescreen_missing"
    if dec_fp.exists():
        dec = load_json(dec_fp)
        hit = next((x for x in (dec.get("stocks") or []) if str(x.get("code")) == code), None)
        if hit:
            board = str(hit.get("board") or board)
            if gap is None:
                gap = hit.get("gap")
    else:
        field_reasons["decision"] = "decision_missing"
    days_held, d_reason = trading_days_between(root, entry_date, str(date))
    if days_held is None:
        field_reasons["days_held"] = d_reason
    buy_fee = evidence.get("fee")
    try:
        buy_fee = round(float(buy_fee), 2) if buy_fee is not None else None
    except (TypeError, ValueError):
        buy_fee = None
    if buy_fee is None:
        field_reasons["buy_fee"] = "fee_not_in_evidence"
    proposed = {
        "entry_date": entry_date,
        "entry_price": entry_price,
        "entry_price_exact": float(entry_price_raw),
        "entry_price_source": "fills_filled_price",
        "qty": acct_qty,
        "prev_close": prev_close,
        "ma20": ma20,
        "dev20": dev20,
        "gap": gap,
        "board": board,
        "temp": None,
        "temp_missing_reason": "historical_sent_ma_not_archived_no_fabrication",
        "days_held": days_held,
        "last_check_date": str(date),
        "buy_fee": buy_fee,
        "buy_fee_source": "fills_fee",
        "order_id": evidence.get("order_id"),
        "entry_evidence": {
            "date": entry_date, "filled_qty": evidence.get("filled_qty"),
            "filled_price": evidence.get("filled_price"), "fee": evidence.get("fee"),
            "order_id": evidence.get("order_id"), "intent_id": evidence.get("intent_id"),
            "source": evidence.get("source"),
        },
        "recovered_by": "w51_recover_002963_20261218",
        "recovery_note": ("从真实账户持仓与12-17 OSC成交证据恢复；不补造历史fill事件，"
                          "不补发12-18已错过D+1委托；事故日期2026-12-18漏检记录保留，"
                          "后续卖窗按真实entry_date重新计算"),
        "missed_sell_window": "2026-12-18 D+1已漏检（仅记录，不补发历史卖单）",
        "risk_field_missing": sorted(field_reasons) if field_reasons else None,
    }
    if proposed["dev20"] is None:
        proposed["risk_field_missing"] = sorted(set(
            (proposed.get("risk_field_missing") or []) + ["dev20"]))
    changes = [{"path": f"open.{code}.{k}", "old": None, "new": v}
               for k, v in proposed.items()]
    base.update({
        "status": "PROPOSED_RECOVERY",
        "proposed_record": proposed,
        "field_changes": changes,
        "missing_reasons": field_reasons,
        "notes": [
            "数量以执行时账户实际持仓为准，不使用计划量2400股",
            "真实买入费原样保留在buy_fee，不修改现金或官方净值",
            "prev_close/ma20来自原入场日prescreen；无法可靠恢复的字段标risk_field_missing",
        ],
    })
    return base


def apply_plan(plan, account_snapshot, out_dir, book_dir, date):
    if plan.get("status") != "PROPOSED_RECOVERY":
        return {"status": "REFUSED_NOT_PROPOSED", "plan_status": plan.get("status"),
                "formal_ledger_modified": False}
    book_fp = Path(book_dir) / "positions.json"
    snapshot = COV.read_account_snapshot_file(account_snapshot)
    if not snapshot.get("ok"):
        return {"status": "REFUSED_ACCOUNT_SNAPSHOT_INVALID",
                "formal_ledger_modified": False}
    code = plan["code"]
    acct_qty = int(COV.normalize_positions(snapshot.get("positions") or {}).get(code) or 0)
    if acct_qty <= 0 or acct_qty != int(plan["account_qty"]):
        return {"status": "REFUSED_ACCOUNT_CHANGED",
                "account_qty_now": acct_qty, "plan_qty": plan.get("account_qty"),
                "formal_ledger_modified": False}
    book = load_json(book_fp)
    if code in (book.get("open") or {}):
        return {"status": "ALREADY_PRESENT_NOOP", "formal_ledger_modified": False}
    backup_dir = Path(out_dir) / "apply_backups" / f"{date}_{_dt.datetime.now().strftime('%H%M%S')}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    book_backup = backup_dir / "positions.json.bak"
    atomic_copy(book_fp, book_backup)
    evidence_backup = backup_dir / "account_snapshot.jsonl"
    atomic_copy(account_snapshot, evidence_backup)
    before_sha = sha256_file(book_fp)
    book.setdefault("open", {})[code] = plan["proposed_record"]
    book["updated_at"] = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tmp = Path(str(book_fp) + ".tmp")
    tmp.write_text(json.dumps(book, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, book_fp)
    after_sha = sha256_file(book_fp)
    record = {
        "schema": "w51-002963-recovery-apply-record.v1",
        "status": "APPLIED",
        "code": code, "date": str(date),
        "operator": os.environ.get("USERNAME") or os.environ.get("USER") or "unknown",
        "applied_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "backup_path": str(book_backup),
        "backup_sha256": sha256_file(book_backup),
        "evidence_backup": str(evidence_backup),
        "account_snapshot_sha256": (sha256_file(account_snapshot)
                                     if Path(account_snapshot).exists() else None),
        "input_hashes": {"positions_before_sha256": before_sha},
        "change_list": plan.get("field_changes") or [],
        "output_hashes": {"positions_after_sha256": after_sha},
        "rollback_command": (f"python {Path(__file__).resolve()} --rollback {book_backup} "
                             f"--book-dir {Path(book_dir)}"),
        "formal_ledger_modified": True,
    }
    write_json(backup_dir / "change_record.json", record)
    return record


def rollback(backup_path, book_dir):
    backup = Path(backup_path)
    if not backup.exists():
        return {"status": "ROLLBACK_BACKUP_MISSING", "formal_ledger_modified": False}
    book_fp = Path(book_dir) / "positions.json"
    before = sha256_file(book_fp) if book_fp.exists() else None
    atomic_copy(backup, book_fp)
    return {"status": "ROLLED_BACK", "book_path": str(book_fp),
            "before_sha256": before, "after_sha256": sha256_file(book_fp),
            "backup_sha256": sha256_file(backup),
            "formal_ledger_modified": True}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--date", default="2026-12-18")
    ap.add_argument("--code", default=CODE)
    ap.add_argument("--book-dir", default=None)
    ap.add_argument("--account-snapshot", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    book_dir = Path(args.book_dir) if args.book_dir else (
        root / "t_io" / "state" / "weak_strong_book")
    account_snapshot = Path(args.account_snapshot) if args.account_snapshot else (
        root / "t_io" / "bridge" / f"heartbeat_{args.date}.jsonl")
    out_dir = Path(args.out_dir) if args.out_dir else (
        root / "t_io" / "validation" / "w51_engineering_repair_20261218" /
        "A_002963_recovery_dry_run")
    if args.rollback:
        res = rollback(args.rollback, str(book_dir))
        print(json.dumps(res, ensure_ascii=False, sort_keys=True))
        return 0
    if args.apply and args.dry_run:
        ap.error("--apply 与 --dry-run 互斥")
    plan = build_proposal(root, str(book_dir), str(account_snapshot),
                          str(args.date), args.code)
    if args.apply:
        res = apply_plan(plan, str(account_snapshot), str(out_dir), str(book_dir), args.date)
        if res.get("status") == "APPLIED":
            write_json(Path(out_dir) / "recovery_plan.json", plan)
        print(json.dumps(res, ensure_ascii=False, sort_keys=True))
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "recovery_plan.json", plan)
    fields = ["path", "old", "new"]
    with (out_dir / "field_changes.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for ch in plan.get("field_changes") or []:
            w.writerow({k: json.dumps(ch.get(k), ensure_ascii=False) if isinstance(ch.get(k), (dict, list)) else ch.get(k) for k in fields})
    print(json.dumps({"out_dir": str(out_dir), "status": plan.get("status"),
                      "account_qty": plan.get("account_qty"),
                      "formal_ledger_modified": False}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
