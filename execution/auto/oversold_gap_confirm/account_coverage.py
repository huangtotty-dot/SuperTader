# -*- coding: utf-8 -*-
"""OSC 账户持仓—账本—卖侧覆盖硬闸（W51 P0）。

纯函数优先：账户与账本必须逐票对账；无法证明归属的账户仓不自动卖出但不得静默忽略；
未对账时禁止新 BUY，已识别的受管仓卖侧仍继续运行。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
from collections import Counter


def _code(value) -> str:
    return str(value or "").split(".")[-1].split("_")[0]


def _qty(value) -> int:
    try:
        q = int(value)
        return q if q > 0 else 0
    except (TypeError, ValueError):
        return 0


def _parse_time(value):
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return _dt.datetime.fromtimestamp(float(value)).astimezone().replace(tzinfo=None)
        except Exception:
            return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = _dt.datetime.fromisoformat(text)
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except Exception:
        return None


def normalize_positions(raw) -> dict:
    out = {}
    for k, v in (raw or {}).items() if isinstance(raw, dict) else []:
        code = _code(k)
        if not code:
            continue
        q = _qty((v or {}).get("qty") if isinstance(v, dict) else v)
        if q > 0:
            out[code] = q
    return out


def normalize_exemptions(raw) -> dict:
    out = {}
    if isinstance(raw, dict):
        for code, value in raw.items():
            c = _code(code)
            if not c:
                continue
            if isinstance(value, dict):
                out[c] = dict(value)
            else:
                out[c] = {"reason": str(value or "explicit_exemption")}
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            if isinstance(item, dict):
                c = _code(item.get("code"))
                if c:
                    out[c] = {k: v for k, v in item.items() if k != "code"}
            else:
                c = _code(item)
                if c:
                    out[c] = {"reason": "explicit_exemption"}
    return out


def confirmed_osc_attribution(evidence) -> dict:
    """从 OSC 委托/成交/终态证据确认买方归属（同一订单多留痕只计一次）。"""
    out = {}
    seen = set()
    for rec in evidence or []:
        if not isinstance(rec, dict):
            continue
        side = str(rec.get("side") or "").upper()
        if side and side != "BUY":
            continue
        code = _code(rec.get("code"))
        if not code:
            continue
        filled = _qty(rec.get("filled_qty"))
        status = str(rec.get("status") or "").lower()
        if filled <= 0 and status not in ("filled", "filled_by_event", "filled_by_position"):
            continue
        if filled <= 0:
            filled = _qty(rec.get("qty_placed") or rec.get("qty"))
        if filled <= 0:
            continue
        oid = str(rec.get("order_id") or "")
        iid = str(rec.get("intent_id") or "")
        dedup_key = (code, oid or iid or
                     f"{rec.get('date')}|{filled}|{rec.get('filled_price')}")
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        item = out.setdefault(code, {
            "code": code, "evidence_filled_qty": 0,
            "evidence": [], "source": rec.get("source") or "",
        })
        item["evidence_filled_qty"] += filled
        item["evidence"].append({
            "date": rec.get("date"), "status": rec.get("status"),
            "filled_qty": filled, "filled_price": rec.get("filled_price"),
            "order_id": rec.get("order_id"), "intent_id": rec.get("intent_id"),
            "source": rec.get("source") or "",
        })
    return out


def evaluate_account_book_coverage(
    account_positions,
    book_open,
    evidence=None,
    exemptions=None,
    snapshot_at=None,
    latest_order_terminal_at=None,
    today=None,
    snapshot_ok=True,
    snapshot_error="",
):
    """账户—账本—卖窗统一覆盖口径。

    返回至少包含 account_only / book_only / quantity_mismatch /
    unclassified_account_positions / covered_sell_codes / exempted_codes /
    coverage_status / buy_side_allowed / alerts。
    """
    acct = normalize_positions(account_positions)
    book = normalize_positions((book_open or {}).get("open")
                               if isinstance(book_open, dict) and "open" in book_open
                               else book_open)
    exm = normalize_exemptions(exemptions)
    attributed = confirmed_osc_attribution(evidence)
    snap_dt = _parse_time(snapshot_at)
    term_dt = _parse_time(latest_order_terminal_at)
    today_str = str(today) if today else None

    alerts = []
    snapshot_issues = []
    if not snapshot_ok:
        snapshot_issues.append("account_snapshot_unavailable" + (f":{snapshot_error}" if snapshot_error else ""))
    elif snap_dt is None:
        snapshot_issues.append("account_snapshot_at_missing_or_invalid")
    else:
        if today_str and snap_dt.strftime("%Y-%m-%d") != today_str:
            snapshot_issues.append(f"account_snapshot_date_mismatch:{snap_dt.strftime('%Y-%m-%d')}!={today_str}")
        if term_dt is not None and snap_dt < term_dt:
            snapshot_issues.append("account_snapshot_before_latest_order_terminal")
    snapshot_status = "ok" if not snapshot_issues else "unverified"
    for why in snapshot_issues:
        alerts.append({"severity": "P0", "kind": "snapshot_unverified",
                       "code": "", "message": why})

    account_only = {}
    book_only = {}
    quantity_mismatch = {}
    unclassified = []
    covered_sell_codes = []
    exempted_codes = sorted(exm)
    exempted_detail = {c: exm[c] for c in exempted_codes}

    for code in sorted(set(acct) | set(book)):
        if code in exm:
            continue
        aq, bq = acct.get(code, 0), book.get(code, 0)
        if aq > 0 and bq <= 0:
            ev = attributed.get(code)
            if ev is not None:
                account_only[code] = {
                    "qty": aq,
                    "attribution": "osc_confirmed_evidence",
                    "evidence_filled_qty": ev["evidence_filled_qty"],
                    "evidence": ev["evidence"],
                    "recovery_required": True,
                }
                alerts.append({
                    "severity": "P0", "kind": "account_only_osc_attributed",
                    "code": code, "qty": aq,
                    "message": f"账户持有{qcode(code)} {aq}股、账本缺失；OSC证据成交{ev['evidence_filled_qty']}股确认归属，必须恢复账本/卖侧覆盖",
                })
            else:
                unclassified.append(code)
                alerts.append({
                    "severity": "P0", "kind": "unclassified_account_position",
                    "code": code, "qty": aq,
                    "message": f"账户持有{qcode(code)} {aq}股、账本无且无OSC归属证据；禁止自动卖出，须显式豁免或人工处置",
                })
        elif bq > 0 and aq <= 0:
            book_only[code] = {"qty": bq}
            alerts.append({
                "severity": "P0", "kind": "book_only_missing_in_account",
                "code": code, "qty": bq,
                "message": f"账本持有{qcode(code)} {bq}股但账户无仓；禁止照账本盲卖，须对账",
            })
        elif aq > 0 and bq > 0:
            if aq != bq:
                quantity_mismatch[code] = {"book_qty": bq, "account_qty": aq,
                                           "diff": bq - aq}
                alerts.append({
                    "severity": "P0", "kind": "quantity_mismatch",
                    "code": code, "book_qty": bq, "account_qty": aq,
                    "message": f"{qcode(code)} 账本{bq}股 != 账户{aq}股",
                })
            # 已知受管仓（含数量不一致）的卖侧保护继续运行；executor 仍以账户可卖量约束
            covered_sell_codes.append(code)

    if snapshot_status != "ok":
        coverage_status = "unverified_snapshot"
        # 快照不可验证时仍让账本中已知受管仓的卖侧继续（不因一票异常/快照失败整体跳过）
        covered_sell_codes = sorted(c for c in book if c not in exm)
        buy_side_allowed = False
    else:
        has_gap = bool(account_only or book_only or quantity_mismatch or unclassified)
        coverage_status = "incomplete" if has_gap else "complete"
        buy_side_allowed = coverage_status == "complete"
        covered_sell_codes = sorted(set(covered_sell_codes))

    return {
        "account_snapshot_at": snapshot_at,
        "latest_order_terminal_at": latest_order_terminal_at,
        "snapshot_status": snapshot_status,
        "snapshot_issues": snapshot_issues,
        "account_only": sorted(account_only),
        "account_only_detail": account_only,
        "book_only": sorted(book_only),
        "book_only_detail": book_only,
        "quantity_mismatch": quantity_mismatch,
        "unclassified_account_positions": sorted(unclassified),
        "covered_sell_codes": covered_sell_codes,
        "exempted_codes": exempted_codes,
        "exempted_detail": exempted_detail,
        "coverage_status": coverage_status,
        "buy_side_allowed": buy_side_allowed,
        "alerts": alerts,
        "account_positions_checked": len(acct),
        "book_positions_checked": len(book),
    }


def qcode(code) -> str:
    return str(code)


def collect_osc_evidence(book_dir, date, lookback_days=14):
    """只读收集 OSC 委托/成交留痕用于账户仓归属证明（不修改任何文件）。"""
    import glob
    date = str(date)
    try:
        target = _dt.date.fromisoformat(date[:10])
    except Exception:
        target = None
    records = []
    fps = sorted(glob.glob(os.path.join(str(book_dir), "fills_*.json"))
                 + glob.glob(os.path.join(str(book_dir), "order_intents_*.json")))
    for fp in fps:
        base = os.path.basename(fp)
        d = base.split("_", 1)[1].split(".")[0] if "_" in base else ""
        try:
            fd = _dt.date.fromisoformat(d[:10])
        except Exception:
            fd = None
        if target is not None and fd is not None:
            if fd > target or (target - fd).days > int(lookback_days):
                continue
        try:
            with open(fp, encoding="utf-8") as f:
                payload = json.load(f)
        except Exception:
            continue
        rows = []
        if isinstance(payload, dict):
            if isinstance(payload.get("buys"), list):
                rows.extend(payload.get("buys") or [])
            if isinstance(payload.get("intents"), list):
                rows.extend(payload.get("intents") or [])
        for r in rows:
            if not isinstance(r, dict):
                continue
            if str(r.get("side") or "BUY").upper() != "BUY":
                continue
            rec = dict(r)
            rec["date"] = rec.get("date") or d
            rec["source"] = base
            records.append(rec)
    return records


def read_account_snapshot_file(path, root=None):
    """读取账户快照（heartbeat jsonl 最后一行或 JSON 对象），返回统一快照。"""
    fp = str(path)
    raw = None
    try:
        if fp.endswith(".jsonl"):
            with open(fp, encoding="utf-8") as f:
                lines = [line for line in f if line.strip()]
            last = None
            for line in reversed(lines):
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict) and isinstance(obj.get("positions"), dict):
                    last = obj
                    break
            raw = last
        else:
            with open(fp, encoding="utf-8-sig") as f:
                raw = json.load(f)
    except Exception as exc:
        return {"ok": False, "positions": {}, "snapshot_at": None,
                "error": f"{type(exc).__name__}:{exc}", "path": fp}
    if not isinstance(raw, dict):
        return {"ok": False, "positions": {}, "snapshot_at": None,
                "error": "snapshot_not_mapping", "path": fp}
    positions = raw.get("positions")
    if isinstance(positions, list):  # holdings_daily style
        pos = {}
        for row in positions:
            if not isinstance(row, dict):
                continue
            code = _code(row.get("code"))
            q = _qty(row.get("qty"))
            if code and q > 0:
                pos[code] = {"qty": q, "cost": row.get("cost")}
        snapshot_at = raw.get("updated_at") or raw.get("date")
    elif isinstance(positions, dict):
        pos = positions
        snapshot_at = raw.get("account_snapshot_at") or raw.get("time") or raw.get("_ts")
    else:
        return {"ok": False, "positions": {}, "snapshot_at": raw.get("account_snapshot_at") or raw.get("time"),
                "error": "positions_field_missing", "path": fp}
    return {"ok": True, "positions": pos, "snapshot_at": snapshot_at,
            "cash": raw.get("cash"), "error": "", "path": fp}
