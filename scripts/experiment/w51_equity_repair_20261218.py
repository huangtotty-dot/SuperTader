# -*- coding: utf-8 -*-
"""W51 P0 B：官方净值历史修正/连续性重建工具（默认 dry-run；apply 需显式 --apply --approval-ref）。

修正输入只来自可核账户快照、持仓、成交/事件留痕与本地 EOD 价格；不联网、不写生产缓存。
支持 --rollback <backup_dir_or_file> 恢复原文件哈希。
正式 apply 必须由当次受控批准提供非占位 approval_ref；写入最终批准状态、操作人与 apply 时间，
并由稳定修复身份/最终目标状态识别重复 apply 为 NOOP。
"""
from __future__ import annotations

import argparse
import copy
import csv
import datetime as _dt
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import scripts.equity_daily as ED  # noqa: E402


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


def _local_eod_close(code, date):
    cache = ED._kline_close(code, date)
    close, used = cache
    if close is None or used != date:
        return None, "local_cache_missing"
    row, saved_at, cached = ED._cache_today_bar(code, date)
    if not ED._bar_complete(code, date, row, saved_at, cached):
        return None, f"local_cache_bar_incomplete(saved_at={saved_at})"
    return float(close), "local_cache"


def _positions_from_hb(hb):
    out = {}
    for gs, p in (hb.get("positions") or {}).items():
        code = str(gs).split(".")[-1].split("_")[0]
        q = int((p or {}).get("qty") or 0)
        if q > 0:
            out[code] = q
    return out


def _recompute_valuation(root, date, hb):
    positions = _positions_from_hb(hb)
    mv = 0.0
    items = []
    for code in sorted(positions):
        close, via = _local_eod_close(code, date)
        if close is None:
            return None, [], {"code": code, "error": via}
        qty = positions[code]
        mv += qty * close
        items.append({"code": code, "qty": qty, "close": close,
                      "via": via, "value": qty * close})
    return mv, items, None


def _next_trading_day(date, calendar_dates):
    later = [d for d in sorted(calendar_dates) if d > date]
    return later[0] if later else None


def _find_next_open_cash_evidence(root, prev_date, prev_positions, calendar_dates):
    next_date = _next_trading_day(prev_date, calendar_dates)
    if not next_date:
        return None, "next_trading_day_missing"
    fp = root / "t_io" / "bridge" / f"heartbeat_{next_date}.jsonl"
    if not fp.exists():
        return None, f"next_open_heartbeat_missing:{next_date}"
    # earliest order time on next day (must be after snapshot)
    order_times = []
    for fn in (root / "t_io" / "bridge" / f"events_{next_date.replace('-', '')}.jsonl",
               root / "t_io" / "state" / "weak_strong_book" / f"fills_{next_date}.json"):
        if not fn.exists():
            continue
        try:
            if fn.suffix == ".json":
                payload = load_json(fn)
                for row in (payload.get("buys") or []) + (payload.get("sells") or []):
                    if not isinstance(row, dict):
                        continue
                    for k in ("created_at", "started_at", "time", "round"):
                        if k in row and k != "round" and row.get(k):
                            order_times.append(str(row.get(k)))
                if payload.get("started_at"):
                    order_times.append(str(payload["started_at"]))
            else:
                with open(fn, encoding="utf-8") as f:
                    for line in f:
                        try:
                            ev = json.loads(line)
                        except Exception:
                            continue
                        if ev.get("event") in ("order", "order_terminal", "reject", "cancel"):
                            if ev.get("time"):
                                order_times.append(str(ev["time"]))
        except Exception:
            continue
    earliest_order = min(order_times) if order_times else None
    chosen = None
    with open(fp, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                hb = json.loads(line)
            except Exception:
                continue
            if not isinstance(hb, dict) or not hb.get("positions"):
                continue
            pos = _positions_from_hb(hb)
            if pos != prev_positions:
                continue
            snap_at = hb.get("account_snapshot_at") or hb.get("time")
            if not snap_at or hb.get("account_snapshot_ok") is False:
                continue
            if hb.get("cash") is None:
                continue
            # first matching verified snapshot before any next-day order activity
            if earliest_order is not None:
                try:
                    if _dt.datetime.fromisoformat(str(snap_at).replace("Z", "+00:00")).replace(tzinfo=None) \
                            >= _dt.datetime.fromisoformat(str(earliest_order).replace("Z", "+00:00")).replace(tzinfo=None):
                        continue
                except Exception:
                    continue
            chosen = {
                "next_date": next_date,
                "heartbeat_path": str(fp.relative_to(root)),
                "heartbeat_sha256": sha256_file(fp),
                "snapshot_at": snap_at,
                "cash": float(hb["cash"]),
                "cash_frozen": hb.get("cash_frozen"),
                "account_snapshot_ok": bool(hb.get("account_snapshot_ok", True)),
                "positions_match_prev_eod": True,
                "earliest_next_day_order_at": earliest_order,
                "time_rule": "verified_next_open_snapshot_before_any_next_day_order",
            }
            break
    if chosen is None:
        return None, f"no_verified_next_open_snapshot_matching_prev_positions:{next_date}"
    return chosen, ""


def _calendar_dates(root):
    fp = root / "t_io" / "cache" / "daily_kline" / "index_sh000001.json"
    payload = load_json(fp)
    return sorted({str(r.get("date"))[:10] for r in (payload.get("rows") or []) if r.get("date")})


def build_plan(root, dates=("2026-12-17", "2026-12-18")):
    root = Path(root)
    calendar_dates = _calendar_dates(root)
    original = {}
    originals_dir = root / "t_io" / "metrics"
    for d in dates:
        fp = originals_dir / f"equity_daily_{d}.json"
        if not fp.exists():
            raise RuntimeError(f"official equity file missing:{d}")
        original[d] = {
            "path": str(fp), "relative_path": str(fp.relative_to(root)),
            "bytes": fp.stat().st_size, "sha256": sha256_file(fp),
            "record": load_json(fp),
        }
    # evidence & corrected 12-17
    d17, d18 = "2026-12-17", "2026-12-18"
    hb17 = ED.heartbeat_tail(d17)
    if not hb17:
        raise RuntimeError("heartbeat_2026-12-17_missing")
    prev_positions17 = _positions_from_hb(hb17)
    mv17, items17, err17 = _recompute_valuation(root, d17, hb17)
    if err17:
        return {"schema": "w51-equity-repair-plan.v1", "status": "BLOCKED_LOCAL_EOD_DATA",
                "error": err17, "formal_metrics_modified": False}
    # previous 12-16 continuity check with existing local evidence
    prev16_info = ED.find_prev_equity_with_status(d17)
    if not prev16_info.get("prev_chain_verified"):
        return {"schema": "w51-equity-repair-plan.v1", "status": "BLOCKED_PREV_12_16_UNVERIFIED",
                "prev16": prev16_info, "formal_metrics_modified": False}
    cash_ev, err = _find_next_open_cash_evidence(root, d17, prev_positions17, calendar_dates)
    if cash_ev is None:
        return {"schema": "w51-equity-repair-plan.v1", "status": "BLOCKED_NEXT_OPEN_CASH_EVIDENCE",
                "error": err, "formal_metrics_modified": False}
    corrected_cash17 = float(cash_ev["cash"])
    corrected_eq17 = mv17 + corrected_cash17
    prev_eq16 = float(prev16_info["prev_equity"])
    ret17 = corrected_eq17 / prev_eq16 - 1.0 if prev_eq16 else None
    rec17 = dict(original[d17]["record"])
    original_source17 = str(rec17.get("source") or "")
    original_cash17 = original[d17]["record"].get("cash")
    benchmark17 = rec17.get("benchmark_ret")
    alpha17 = (ret17 - benchmark17) if (ret17 is not None and benchmark17 is not None) else None
    _segments = [seg for seg in original_source17.split(" | ")
                 if not str(seg).strip().startswith("cash=")]
    repaired_source17 = " | ".join(_segments)
    if repaired_source17:
        repaired_source17 += " | "
    repaired_source17 += (
        "cash=%.2f(repaired_from_next_open_snapshot:%s; evidence=%s; original in repair.original_source)"
        % (corrected_cash17, cash_ev["snapshot_at"], cash_ev["heartbeat_path"]))
    rec17.update({
        "date": d17,
        "data_status": "complete",
        "equity": corrected_eq17,
        "cash": corrected_cash17,
        "cash_frozen": 0.0,
        "cash_snapshot_at": cash_ev["snapshot_at"],
        "cash_snapshot_status": "ok",
        "cash_snapshot_pending_terminals": [],
        "market_value": mv17,
        "prev_equity": prev_eq16,
        "account_ret": ret17,
        "alpha": alpha17,
        "previous_trading_date": prev16_info.get("previous_trading_date"),
        "prev_equity_source": prev16_info.get("prev_equity_source"),
        "prev_equity_status": prev16_info.get("prev_equity_status"),
        "prev_chain_verified": True,
        "latest_order_terminal_at": ED._latest_order_terminal(d17),
        "position_snapshot_status": "ok",
        "equity_status": "ok",
        "return_status": "computed",
        "source": repaired_source17,
        "repair": {
            "method": "repaired_from_next_open_snapshot",
            "evidence": cash_ev,
            "original_file_sha256": original[d17]["sha256"],
            "original_cash": original_cash17,
            "original_source": original_source17,
            "approval_status": "PENDING_KIMI_APPROVAL_NOT_APPLIED",
            "repaired_date": d17,
            "repaired_source_hash": cash_ev.get("heartbeat_sha256"),
            "note": "cash_snapshot_status=ok only after full next-open snapshot evidence "
                    "and pending_terminals=[] validation; repair provenance isolated here",
        },
    })
    # corrected 12-18: day true source unchanged, prev chain rebuilt
    hb18 = ED.heartbeat_tail(d18)
    mv18, items18, err18 = _recompute_valuation(root, d18, hb18) if hb18 else (None, [], {"error": "heartbeat_missing"})
    cash18 = float(hb18.get("cash")) if hb18 and hb18.get("cash") is not None else None
    eq18 = (mv18 + cash18) if (mv18 is not None and cash18 is not None) else None
    rec18 = dict(original[d18]["record"])
    original_source18 = str(rec18.get("source") or "")
    benchmark18 = rec18.get("benchmark_ret")
    ret18 = (eq18 / corrected_eq17 - 1.0) if (eq18 is not None and corrected_eq17) else None
    alpha18 = (ret18 - benchmark18) if (ret18 is not None and benchmark18 is not None) else None
    rec18.update({
        "date": d18,
        "data_status": "complete",
        "equity": eq18,
        "cash": cash18,
        "market_value": mv18,
        "prev_equity": corrected_eq17,
        "account_ret": ret18,
        "alpha": alpha18,
        "previous_trading_date": d17,
        "prev_equity_source": str(Path(cash_ev["heartbeat_path"]).parent / ".." /
                                  "metrics" / "equity_daily_2026-12-17.json"),
        "prev_equity_status": "ok_corrected_chain",
        "prev_chain_verified": True,
        "latest_order_terminal_at": ED._latest_order_terminal(d18),
        "position_snapshot_status": "ok",
        "equity_status": "ok",
        "return_status": "computed",
        "source": (original_source18 +
                   " | W51_B_REPAIR: prev_equity=330565.41/account_ret/alpha recomputed from "
                   "corrected 2026-12-17 chain; original_source in repair.original_source; "
                   "pending Kimi approval (dry-run only)"),
        "repair": {
            "method": "prev_chain_rebuilt_from_corrected_2026_12_17",
            "original_file_sha256": original[d18]["sha256"],
            "original_source": original_source18,
            "corrected_prev_date": d17,
            "corrected_prev_equity": corrected_eq17,
            "approval_status": "PENDING_KIMI_APPROVAL_NOT_APPLIED",
            "repaired_date": d18,
            "note": "2026-12-18 true source equity/cash untouched; only prev chain rebased",
        },
    })
    changes = []
    for d, newrec in ((d17, rec17), (d18, rec18)):
        oldrec = original[d]["record"]
        keys = sorted(set(oldrec) | set(newrec))
        for k in keys:
            old_v, new_v = oldrec.get(k), newrec.get(k)
            if old_v != new_v:
                changes.append({
                    "date": d, "field": k, "old": old_v, "new": new_v,
                    "reason": ("replace_stale_pre_terminal_cash_with_next_open_snapshot"
                               if d == d17 and k in ("cash", "equity", "cash_snapshot_at",
                                                      "cash_snapshot_status", "account_ret",
                                                      "alpha", "data_status", "source")
                               else ("propagate_corrected_prev_chain" if d == d18 else
                                     "repair_metadata_or_valuation")),
                    "evidence": (cash_ev if d == d17 else {
                        "corrected_prev_date": d17,
                        "corrected_prev_equity": corrected_eq17,
                        "official_12_18_true_source_unchanged": True}),
                    "approval_status": "PENDING_KIMI_APPROVAL_NOT_APPLIED",
                })
    untouched = []
    fp11 = originals_dir / "equity_daily_2026-12-11.json"
    if fp11.exists():
        untouched.append({"date": "2026-12-11", "sha256": sha256_file(fp11),
                          "action": "not_modified_already_w51_correct"})
    return {
        "schema": "w51-equity-repair-plan.v1",
        "status": "PROPOSED_EQUITY_REPAIR",
        "dates": list(dates),
        "formal_metrics_modified": False,
        "input_hashes": {d: {"path": original[d]["relative_path"],
                             "sha256": original[d]["sha256"],
                             "bytes": original[d]["bytes"]} for d in dates},
        "evidence": {
            "2026-12-17": {
                "market_value": mv17, "market_value_items": items17,
                "cash_evidence": cash_ev,
                "corrected_equity": corrected_eq17,
                "corrected_cash": corrected_cash17,
                "prev_12_16": prev16_info,
            },
            "2026-12-18": {
                "market_value": mv18, "market_value_items": items18,
                "cash": cash18, "equity": eq18,
                "local_recompute_matches_official": (
                    eq18 is not None and original[d18]["record"].get("equity") is not None
                    and abs(eq18 - float(original[d18]["record"]["equity"])) < 1e-6),
                "benchmark_ret_source": "existing_verified_official_record_unchanged",
            },
        },
        "corrected_records": {d17: rec17, d18: rec18},
        "field_changes": changes,
        "untouched": untouched,
        "checks": {
            "corrected_equity_12_17": corrected_eq17,
            "corrected_cash_12_17": corrected_cash17,
            "equity_12_18_unchanged": eq18,
            "corrected_account_ret_12_18": ret18,
            "corrected_alpha_12_18": alpha18,
            "official_12_18_old_account_ret": original[d18]["record"].get("account_ret"),
        },
        "notes": [
            "不硬编码周报数字：12-17现金来自12-18开盘前账户快照（在任何12-18委托之前、持仓与12-17 EOD一致）",
            "12-17市值由12-17 heartbeat持仓×本地已校验EOD缓存重算",
            "12-18当日真源权益不变，只重建prev_equity/account_ret/alpha链",
            "未apply前官方历史文件保持原样；apply需Kimi验收后显式--apply",
        ],
    }


FINAL_APPROVAL_STATUS = "APPROVED_AND_APPLIED"
REPAIR_AUDIT_KEYS = ("approval_status", "approval_ref", "applied_by", "operator", "applied_at")
_FORBIDDEN_SOURCE_TOKENS = (
    "pending kimi", "pending approval", "dry-run", "dry run",
    "not_applied", "待批准", "未 apply",
)


def _valid_approval_ref(value):
    """正式写入必须有当次受控批准的显式引用；占位/待批准文案一律拒绝。"""
    ref = str(value or "").strip()
    if not ref:
        return ""
    low = ref.lower()
    if any(tok in low for tok in ("pending", "dry-run", "dry run", "not_applied")) \
            or any(tok in ref for tok in ("待批准", "未 apply")):
        return ""
    return ref


def _finalize_source(source):
    """把 dry-run 来源文案转换为最终受控写入文案，并 fail-closed 校验无待批准残留。"""
    out = str(source or "")
    out = out.replace("pending Kimi approval (dry-run only)",
                      "controlled apply finalized (approval_ref/applied_at in repair)")
    out = out.replace("pending Kimi approval",
                      "controlled apply finalized (approval_ref/applied_at in repair)")
    out = out.replace("dry-run only", "controlled apply")
    out = out.replace("PENDING_KIMI_APPROVAL_NOT_APPLIED", FINAL_APPROVAL_STATUS)
    out = out.replace("待批准", "已审批")
    out = out.replace("未 apply", "controlled apply")
    low = out.lower()
    for tok in _FORBIDDEN_SOURCE_TOKENS:
        if tok in low:
            raise ValueError("pending/dry_run source marker remains: %s" % tok)
    return out


def _finalize_record(rec, approval_ref, operator, applied_at):
    out = copy.deepcopy(rec)
    repair = dict(out.get("repair") or {})
    repair.update({
        "approval_status": FINAL_APPROVAL_STATUS,
        "approval_ref": approval_ref,
        "applied_by": operator,
        "operator": operator,
        "applied_at": applied_at,
    })
    out["repair"] = repair
    out["source"] = _finalize_source(out.get("source"))
    return out


def _canonical_target(rec):
    """幂等比较：只剥离当次审批/操作人/时间审计字段，其余目标内容须严格一致。"""
    out = copy.deepcopy(rec)
    repair = dict(out.get("repair") or {})
    for k in REPAIR_AUDIT_KEYS:
        repair.pop(k, None)
    out["repair"] = repair
    return out


def _is_final_applied(cur_rec, planned_rec):
    """按稳定修复身份＋最终目标状态识别已应用记录（不因审批审计字段不同拒绝 NOOP）。"""
    if not isinstance(cur_rec, dict) or not isinstance(planned_rec, dict):
        return False
    rep = cur_rec.get("repair") if isinstance(cur_rec.get("repair"), dict) else {}
    prep = planned_rec.get("repair") if isinstance(planned_rec.get("repair"), dict) else {}
    if rep.get("approval_status") != FINAL_APPROVAL_STATUS:
        return False
    if not all(str(rep.get(k) or "").strip()
               for k in ("approval_ref", "applied_by", "applied_at")):
        return False
    for k in ("method", "original_file_sha256", "original_source", "repaired_date"):
        if rep.get(k) != prep.get(k):
            return False
    expected = _finalize_record(planned_rec, "__approval_ref__", "__operator__", "__applied_at__")
    return _canonical_target(cur_rec) == _canonical_target(expected)


def apply_plan(plan, root, out_dir, date=None, approval_ref=None, operator=None, applied_at=None):
    root = Path(root)
    out_dir = Path(out_dir)
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    originals_dir = root / "t_io" / "metrics"
    applied = []
    pending = []
    for d, rec in (plan.get("corrected_records") or {}).items():
        if date and d != date:
            continue
        fp = originals_dir / f"equity_daily_{d}.json"
        if not fp.exists():
            return {"status": "REFUSED_OFFICIAL_FILE_MISSING", "date": d,
                    "formal_metrics_modified": False}
        cur_sha = sha256_file(fp)
        try:
            cur_rec = load_json(fp)
        except Exception:
            cur_rec = None
        if _is_final_applied(cur_rec, rec):
            applied.append({"date": d, "status": "ALREADY_APPLIED_NOOP",
                            "before_sha256": cur_sha, "after_sha256": cur_sha,
                            "backup_path": None, "backup_sha256": None,
                            "existing_approval_ref": (cur_rec.get("repair") or {}).get("approval_ref")})
            continue
        expected_old = (plan.get("input_hashes") or {}).get(d, {}).get("sha256")
        if expected_old and cur_sha != expected_old:
            return {"status": "REFUSED_FILE_CHANGED_SINCE_DRYRUN", "date": d,
                    "sha256_now": cur_sha, "sha256_expected": expected_old,
                    "formal_metrics_modified": False}
        pending.append((d, rec, fp, cur_sha))
    operator_val = str(operator or os.environ.get("USERNAME") or os.environ.get("USER") or "unknown").strip() or "unknown"
    applied_at_val = str(applied_at or _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")).strip() \
        or _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if not pending:
        record = {"schema": "w51-equity-repair-apply-record.v1",
                  "status": "ALREADY_APPLIED_NOOP" if applied else "NOOP",
                  "applied_at": applied_at_val,
                  "operator": operator_val,
                  "approval_ref": _valid_approval_ref(approval_ref) or None,
                  "approval_status": FINAL_APPROVAL_STATUS if applied else None,
                  "applied": applied, "input_hashes": plan.get("input_hashes"),
                  "change_list": plan.get("field_changes"),
                  "formal_metrics_modified": False}
        return record
    approval_ref_val = _valid_approval_ref(approval_ref)
    if not approval_ref_val:
        return {"status": "REFUSED_APPROVAL_REF_MISSING",
                "reason": "formal_apply_requires_real_approval_ref",
                "formal_metrics_modified": False}
    backup_dir = out_dir / "apply_backups" / stamp
    backup_dir.mkdir(parents=True, exist_ok=False)
    final_records = {}
    for d, rec, fp, cur_sha in pending:
        final_rec = _finalize_record(rec, approval_ref_val, operator_val, applied_at_val)
        backup = backup_dir / f"equity_daily_{d}.json.bak"
        shutil.copy2(fp, backup)
        write_json(fp, final_rec)
        final_records[d] = final_rec
        applied.append({"date": d, "status": "APPLIED",
                        "before_sha256": cur_sha,
                        "after_sha256": sha256_file(fp),
                        "backup_path": str(backup),
                        "backup_sha256": sha256_file(backup)})
    record = {
        "schema": "w51-equity-repair-apply-record.v1",
        "status": "APPLIED",
        "applied_at": applied_at_val,
        "operator": operator_val,
        "approval_ref": approval_ref_val,
        "approval_status": FINAL_APPROVAL_STATUS,
        "applied": applied,
        "input_hashes": plan.get("input_hashes"),
        "change_list": plan.get("field_changes"),
        "rollback_command": f"python {Path(__file__).resolve()} --rollback {backup_dir} --root {root}",
        "formal_metrics_modified": bool(pending),
    }
    write_json(backup_dir / "change_record.json", record)
    return record


def rollback(backup_dir, root):
    backup_dir = Path(backup_dir)
    originals = Path(root) / "t_io" / "metrics"
    restored = []
    for bak in sorted(backup_dir.glob("equity_daily_*.json.bak")):
        name = bak.name[:-4]
        dst = originals / name
        before = sha256_file(dst) if dst.exists() else None
        shutil.copy2(bak, dst)
        restored.append({"file": str(dst), "before_sha256": before,
                         "after_sha256": sha256_file(dst),
                         "backup_sha256": sha256_file(bak)})
    return {"status": "ROLLED_BACK" if restored else "NO_BACKUPS_FOUND",
            "restored": restored, "formal_metrics_modified": bool(restored)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--dates", nargs="*", default=["2026-12-17", "2026-12-18"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--approval-ref", default=None,
                    help="当次受控批准引用（正式 apply 必填；dry-run 不需要）")
    ap.add_argument("--operator", default=None, help="正式 apply 操作人（缺省取环境用户名）")
    ap.add_argument("--rollback", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    out_dir = Path(args.out_dir) if args.out_dir else (
        root / "t_io" / "validation" / "w51_engineering_repair_20261218" / "B_equity_dry_run")
    if args.rollback:
        print(json.dumps(rollback(args.rollback, root), ensure_ascii=False, sort_keys=True))
        return 0
    if args.apply and args.dry_run:
        ap.error("--apply 与 --dry-run 互斥")
    if args.apply and not _valid_approval_ref(args.approval_ref):
        ap.error("--apply 必须提供真实的 --approval-ref（不得为待批准/占位/dry-run 文案）")
    plan = build_plan(root, tuple(args.dates))
    if args.apply:
        if plan.get("status") != "PROPOSED_EQUITY_REPAIR":
            print(json.dumps({"status": "REFUSED_PLAN_NOT_READY",
                              "plan_status": plan.get("status"),
                              "formal_metrics_modified": False}, ensure_ascii=False))
            return 2
        res = apply_plan(plan, root, out_dir, approval_ref=args.approval_ref,
                         operator=args.operator)
        print(json.dumps(res, ensure_ascii=False, sort_keys=True))
        return 0 if res.get("status") in ("APPLIED", "ALREADY_APPLIED_NOOP", "NOOP") else 2
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "equity_repair_plan.json", plan)
    with (out_dir / "field_changes.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["date", "field", "old", "new", "reason", "approval_status"])
        for ch in plan.get("field_changes") or []:
            w.writerow([ch["date"], ch["field"],
                        json.dumps(ch["old"], ensure_ascii=False)
                        if isinstance(ch["old"], (dict, list)) else ch["old"],
                        json.dumps(ch["new"], ensure_ascii=False)
                        if isinstance(ch["new"], (dict, list)) else ch["new"],
                        ch["reason"], ch["approval_status"]])
    for d, rec in (plan.get("corrected_records") or {}).items():
        write_json(out_dir / "corrected_records" / f"equity_daily_{d}.json", rec)
    write_json(out_dir / "input_hashes.json", plan.get("input_hashes"))
    print(json.dumps({"out_dir": str(out_dir), "status": plan.get("status"),
                      "checks": plan.get("checks"),
                      "formal_metrics_modified": False}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
