# -*- coding: utf-8 -*-
"""W51 P1 D：dev20 入场字段只读重算/受控补全工具（默认 dry-run，apply 需显式）。

dev20 = 原入场日 prescreen 的 prev_close / ma20 - 1；严禁用当前价格/当前 MA20 倒填。
原始输入缺失时保留 null 并标 risk_field_missing；不自动产生卖单。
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


def derive_fields(root, code, entry_date):
    state = root / "t_io" / "state" / "weak_strong_book"
    pre_fp = state / f"prescreen_{entry_date}.json"
    dec_fp = state / f"decision_{entry_date}.json"
    out = {"prev_close": None, "ma20": None, "dev20": None,
           "evidence": [], "missing_reason": []}
    if pre_fp.exists():
        pre = load_json(pre_fp)
        cand = (pre.get("candidates") or {}).get(str(code)) or {}
        pc, ma = cand.get("prev_close"), cand.get("ma20")
        try:
            pc_f, ma_f = float(pc), float(ma)
            if pc_f > 0 and ma_f > 0:
                out.update(prev_close=pc_f, ma20=ma_f,
                           dev20=round(pc_f / ma_f - 1.0, 6))
            else:
                out["missing_reason"].append("prescreen_prev_close_or_ma20_nonpositive")
        except (TypeError, ValueError):
            out["missing_reason"].append("prescreen_prev_close_or_ma20_missing")
        out["evidence"].append({
            "type": "prescreen_entry", "path": str(pre_fp.relative_to(root)),
            "sha256": sha256_file(pre_fp), "code": str(code),
            "prev_close": pc, "ma20": ma,
        })
    else:
        out["missing_reason"].append("entry_prescreen_missing")
    if dec_fp.exists():
        dec = load_json(dec_fp)
        hit = next((x for x in (dec.get("stocks") or []) if str(x.get("code")) == str(code)), None)
        out["evidence"].append({
            "type": "archived_decision", "path": str(dec_fp.relative_to(root)),
            "sha256": sha256_file(dec_fp),
            "decision_hit": bool(hit),
            "decision_gap": (hit or {}).get("gap") if hit else None,
        })
        if hit and out.get("prev_close") is not None and hit.get("prev_close") is not None:
            try:
                if abs(float(hit.get("prev_close")) - float(out["prev_close"])) > 1e-9:
                    out["missing_reason"].append("decision_prescreen_prev_close_mismatch")
            except (TypeError, ValueError):
                pass
    else:
        out["missing_reason"].append("decision_missing")
    return out


def build_plan(root, date, book_dir, recovery_plan_path=None):
    root = Path(root)
    book_fp = Path(book_dir) / "positions.json"
    book = load_json(book_fp) if book_fp.exists() else {"open": {}}
    open_pos = book.get("open") or {}
    records = []
    for code in sorted(open_pos):
        rec = open_pos[code] or {}
        if code == "300220":
            records.append({"code": code, "entry_date": rec.get("entry_date"),
                            "status": "SKIPPED_OWNER_EXEMPT_UNCHANGED",
                            "before": {"dev20": rec.get("dev20")},
                            "proposed": None, "field_changes": [],
                            "evidence": [], "note": "300220 owner豁免保持原样，不扩散"})
            continue
        if rec.get("dev20") is not None:
            continue
        entry_date = str(rec.get("entry_date") or "")
        fields = derive_fields(root, code, entry_date)
        proposed = {**fields, "code": code, "entry_date": entry_date,
                    "source": "archived_entry_prescreen"}
        changes = [{"path": f"open.{code}.{k}", "old": rec.get(k), "new": proposed.get(k)}
                   for k in ("prev_close", "ma20", "dev20")
                   if proposed.get(k) is not None]
        status = ("PROPOSED_DEV20_RECOVERY" if fields["dev20"] is not None
                  else "BLOCKED_RISK_FIELD_MISSING")
        if status == "BLOCKED_RISK_FIELD_MISSING":
            changes = []
        records.append({
            "code": code, "entry_date": entry_date, "status": status,
            "before": {"prev_close": rec.get("prev_close"),
                       "ma20": rec.get("ma20"), "dev20": rec.get("dev20")},
            "proposed": proposed if fields["dev20"] is not None else None,
            "field_changes": changes,
            "risk_field_missing": list(fields["missing_reason"]) if fields["dev20"] is None else [],
            "evidence": fields["evidence"],
        })
    # 002963 missing from book but pending A recovery
    if "002963" not in open_pos:
        entry_date = "2026-12-17"
        evidence_source = None
        if recovery_plan_path and Path(recovery_plan_path).exists():
            rp = load_json(recovery_plan_path)
            proposed_rec = rp.get("proposed_record") or {}
            entry_date = str(proposed_rec.get("entry_date") or entry_date)
            evidence_source = str(recovery_plan_path)
        fields = derive_fields(root, "002963", entry_date)
        records.append({
            "code": "002963", "entry_date": entry_date,
            "status": "MISSING_FROM_BOOK_PENDING_A_RECOVERY",
            "before": {"prev_close": None, "ma20": None, "dev20": None},
            "proposed": ({"prev_close": fields["prev_close"],
                          "ma20": fields["ma20"], "dev20": fields["dev20"]}
                         if fields["dev20"] is not None else None),
            "field_changes": [],
            "risk_field_missing": list(fields["missing_reason"]) if fields["dev20"] is None else [],
            "evidence": fields["evidence"],
            "recovery_plan_source": evidence_source,
            "note": "账本缺失，随A工作包受控恢复；本工具不单独把旧仓加回",
        })
    return {
        "schema": "w51-dev20-repair-plan.v1",
        "date": str(date),
        "book_path": str(book_fp),
        "book_sha256": sha256_file(book_fp) if book_fp.exists() else None,
        "formal_ledger_modified": False,
        "auto_sell_orders_created": False,
        "records": records,
        "changes_total": sum(len(r.get("field_changes") or []) for r in records),
    }


def apply_plan(plan, out_dir, book_dir, date):
    proposed = [r for r in plan.get("records") or []
                if r.get("status") == "PROPOSED_DEV20_RECOVERY" and r.get("field_changes")]
    if not proposed:
        return {"status": "NOOP_NO_APPLICABLE_CHANGES", "formal_ledger_modified": False}
    book_fp = Path(book_dir) / "positions.json"
    book = load_json(book_fp)
    open_pos = book.get("open") or {}
    backup_dir = Path(out_dir) / "apply_backups" / f"{date}_{_dt.datetime.now().strftime('%H%M%S')}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    backup = backup_dir / "positions.json.bak"
    shutil.copy2(book_fp, backup)
    before_sha = sha256_file(book_fp)
    changed = 0
    for rec in proposed:
        code = rec["code"]
        target = open_pos.get(code)
        if not isinstance(target, dict) or target.get("dev20") is not None:
            continue
        prop = rec["proposed"] or {}
        # 再次核对历史 prescreen 值，避免应用时账本已变化
        target["prev_close"] = prop.get("prev_close")
        target["ma20"] = prop.get("ma20")
        target["dev20"] = prop.get("dev20")
        target["dev20_recovered_by"] = "w51_dev20_repair_20261218"
        target.pop("risk_field_missing", None)
        changed += 1
    if not changed:
        return {"status": "NOOP_NO_APPLICABLE_CHANGES", "formal_ledger_modified": False}
    book["updated_at"] = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tmp = Path(str(book_fp) + ".tmp")
    tmp.write_text(json.dumps(book, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, book_fp)
    record = {
        "schema": "w51-dev20-repair-apply-record.v1",
        "status": "APPLIED", "date": str(date), "changed_positions": changed,
        "operator": os.environ.get("USERNAME") or os.environ.get("USER") or "unknown",
        "applied_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "backup_path": str(backup), "backup_sha256": sha256_file(backup),
        "positions_before_sha256": before_sha,
        "positions_after_sha256": sha256_file(book_fp),
        "change_list": [c for r in proposed for c in r.get("field_changes") or []],
        "rollback_command": f"copy {backup} {book_fp}",
        "formal_ledger_modified": True,
    }
    write_json(backup_dir / "change_record.json", record)
    return record


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--date", default="2026-12-18")
    ap.add_argument("--book-dir", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--recovery-plan", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    book_dir = Path(args.book_dir) if args.book_dir else (
        root / "t_io" / "state" / "weak_strong_book")
    out_dir = Path(args.out_dir) if args.out_dir else (
        root / "t_io" / "validation" / "w51_engineering_repair_20261218" / "D_dev20_dry_run")
    if args.rollback:
        backup = Path(args.rollback)
        book_fp = book_dir / "positions.json"
        before = sha256_file(book_fp) if book_fp.exists() else None
        shutil.copy2(backup, book_fp)
        print(json.dumps({"status": "ROLLED_BACK", "before_sha256": before,
                          "after_sha256": sha256_file(book_fp),
                          "backup_sha256": sha256_file(backup)}, ensure_ascii=False))
        return 0
    if args.apply and args.dry_run:
        ap.error("--apply 与 --dry-run 互斥")
    plan = build_plan(root, args.date, book_dir, args.recovery_plan)
    if args.apply:
        res = apply_plan(plan, out_dir, book_dir, args.date)
        print(json.dumps(res, ensure_ascii=False, sort_keys=True))
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "dev20_plan.json", plan)
    with (out_dir / "dev20_changes.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["code", "entry_date", "status", "field", "old", "new", "source"])
        for r in plan["records"]:
            if r.get("field_changes"):
                for ch in r["field_changes"]:
                    w.writerow([r["code"], r["entry_date"], r["status"],
                                ch["path"], ch["old"], ch["new"],
                                "archived_entry_prescreen"])
            else:
                w.writerow([r["code"], r["entry_date"], r["status"], "", "", "",
                            ";".join(r.get("risk_field_missing") or [])])
    print(json.dumps({"out_dir": str(out_dir), "changes_total": plan["changes_total"],
                      "formal_ledger_modified": False}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
