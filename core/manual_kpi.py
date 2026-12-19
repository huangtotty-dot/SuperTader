# -*- coding: utf-8 -*-
"""W51 P2 G：manual 快照统一适配与 K2/K3 NA 语义。

优先读取已验证当日 EOD 真源 holdings_daily_{date}.json；历史缺文件时只读
holdings_{date}.json。缺文件/过旧/字段不完整/非 EOD 时 K2/K3 输出 input_* 与 null，
不得按零持仓或零成本计算漂移；真实零持仓与快照缺失严格区分。
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _fnum(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def load_manual_snapshot(state_dir, date):
    """返回统一快照：{status,path,sha256,source_schema,holdings,holdings_count,...}."""
    state_dir = Path(state_dir)
    daily_fp = state_dir / f"holdings_daily_{date}.json"
    legacy_fp = state_dir / f"holdings_{date}.json"
    date = str(date)
    if daily_fp.exists():
        fp = daily_fp
        schema = "holdings_daily_v1"
    elif legacy_fp.exists():
        fp = legacy_fp
        schema = "legacy_holdings_map"
    else:
        return {"status": "input_missing", "path": None, "sha256": None,
                "source_schema": None, "holdings": {}, "holdings_count": 0,
                "zero_holdings": False, "reason": "snapshot_file_missing"}
    try:
        payload = _read_json(fp)
        sha = _sha256(fp)
    except Exception as exc:
        return {"status": "input_incomplete", "path": str(fp), "sha256": None,
                "source_schema": schema, "holdings": {}, "holdings_count": 0,
                "zero_holdings": False,
                "reason": f"invalid_json:{type(exc).__name__}"}
    if schema == "holdings_daily_v1":
        if not isinstance(payload, dict):
            return {"status": "input_incomplete", "path": str(fp), "sha256": sha,
                    "source_schema": schema, "holdings": {}, "holdings_count": 0,
                    "zero_holdings": False, "reason": "snapshot_not_mapping"}
        if str(payload.get("date") or "") and str(payload.get("date")) != date:
            return {"status": "input_stale", "path": str(fp), "sha256": sha,
                    "source_schema": schema, "holdings": {}, "holdings_count": 0,
                    "zero_holdings": False,
                    "reason": f"snapshot_date_mismatch:{payload.get('date')}!={date}"}
        if payload.get("eod") is not True:
            return {"status": "input_stale", "path": str(fp), "sha256": sha,
                    "source_schema": schema, "holdings": {}, "holdings_count": 0,
                    "zero_holdings": False, "reason": "snapshot_not_eod"}
        rows = payload.get("holdings")
        if not isinstance(rows, list):
            return {"status": "input_incomplete", "path": str(fp), "sha256": sha,
                    "source_schema": schema, "holdings": {}, "holdings_count": 0,
                    "zero_holdings": False, "reason": "holdings_field_not_list"}
        holdings = {}
        incomplete = []
        for row in rows:
            if not isinstance(row, dict):
                incomplete.append("row_not_dict")
                continue
            code = str(row.get("code") or "")
            if not code:
                incomplete.append("code_missing")
                continue
            qty = _fnum(row.get("qty"))
            if qty is None or qty < 0:
                incomplete.append(f"{code}:qty_invalid")
                continue
            if qty == 0:
                continue
            cost = _fnum(row.get("cost"))
            if cost is None:
                incomplete.append(f"{code}:cost_missing")
                continue
            holdings[code] = {
                "code": code, "name": str(row.get("name") or code),
                "qty": int(qty), "cost": cost,
                "t_qty": int(qty),
            }
        updated = str(payload.get("updated_at") or "")
        if updated and len(updated) >= 10 and updated[:10] != date:
            return {"status": "input_stale", "path": str(fp), "sha256": sha,
                    "source_schema": schema, "holdings": {}, "holdings_count": 0,
                    "zero_holdings": False,
                    "reason": f"snapshot_updated_date_mismatch:{updated[:10]}!={date}"}
        if incomplete:
            return {"status": "input_incomplete", "path": str(fp), "sha256": sha,
                    "source_schema": schema, "holdings": {}, "holdings_count": 0,
                    "zero_holdings": False,
                    "reason": "incomplete_rows:" + ";".join(incomplete[:8])}
        return {"status": "ok", "path": str(fp), "sha256": sha,
                "source_schema": schema, "holdings": holdings,
                "holdings_count": len(holdings),
                "zero_holdings": len(holdings) == 0,
                "reason": "", "eod": True, "updated_at": updated}
    # legacy map
    if not isinstance(payload, dict):
        return {"status": "input_incomplete", "path": str(fp), "sha256": sha,
                "source_schema": schema, "holdings": {}, "holdings_count": 0,
                "zero_holdings": False, "reason": "snapshot_not_mapping"}
    holdings = {}
    incomplete = []
    for code, row in payload.items():
        if not isinstance(row, dict):
            incomplete.append(f"{code}:row_not_dict")
            continue
        qty = _fnum(row.get("qty"))
        if qty is None or qty < 0:
            incomplete.append(f"{code}:qty_invalid")
            continue
        if qty == 0:
            continue
        cost = _fnum(row.get("cost"))
        if cost is None:
            incomplete.append(f"{code}:cost_missing")
            continue
        holdings[str(code)] = {
            "code": str(code), "name": str(row.get("name") or code),
            "qty": int(qty), "cost": cost,
            "t_qty": int(_fnum(row.get("t_qty")) or qty),
        }
    if incomplete:
        return {"status": "input_incomplete", "path": str(fp), "sha256": sha,
                "source_schema": schema, "holdings": {}, "holdings_count": 0,
                "zero_holdings": False,
                "reason": "incomplete_rows:" + ";".join(incomplete[:8])}
    return {"status": "ok", "path": str(fp), "sha256": sha,
            "source_schema": schema, "holdings": holdings,
            "holdings_count": len(holdings),
            "zero_holdings": len(holdings) == 0,
            "reason": "", "eod": None, "updated_at": None}


def find_previous_snapshot_date(state_dir, date, trading_calendar=None):
    state_dir = Path(state_dir)
    date = str(date)
    if trading_calendar:
        prior = [str(d)[:10] for d in trading_calendar if str(d)[:10] < date]
        prev_cal = max(prior) if prior else None
        if prev_cal:
            return prev_cal, "calendar"
    dates = set()
    for pat in ("holdings_daily_*.json", "holdings_*.json"):
        for fp in state_dir.glob(pat):
            stem = fp.stem
            d = stem.replace("holdings_daily_", "").replace("holdings_", "")
            if len(d) == 10 and d[4] == "-" and d[7] == "-":
                dates.add(d)
    prior = sorted(d for d in dates if d < date)
    return (prior[-1], "state_files") if prior else (None, "none")


def _calendar_from_root(root):
    if root is None:
        return None
    fp = Path(root) / "t_io" / "cache" / "daily_kline" / "index_sh000001.json"
    if not fp.exists():
        return None
    try:
        payload = _read_json(fp)
        return sorted({str(r.get("date"))[:10] for r in (payload.get("rows") or [])
                       if r.get("date")})
    except Exception:
        return None


def compute_manual_kpi(date, state_dir, root=None, codes=None, trading_calendar=None):
    """生成 K2/K3；任何输入缺失/过旧/不完整时输出 null 与 input_* 状态。"""
    cur = load_manual_snapshot(state_dir, date)
    cal = trading_calendar if trading_calendar is not None else _calendar_from_root(root)
    prev_date, prev_src = find_previous_snapshot_date(state_dir, date, cal)
    prev = (load_manual_snapshot(state_dir, prev_date) if prev_date
            else {"status": "input_missing", "path": None, "sha256": None,
                  "holdings": {}, "holdings_count": 0, "zero_holdings": False,
                  "reason": "no_previous_snapshot"})
    overall_status = "ok"
    missing_reason = ""
    if cur.get("status") != "ok":
        overall_status = cur.get("status")
        missing_reason = cur.get("reason") or ""
    elif prev.get("status") != "ok":
        overall_status = prev.get("status")
        missing_reason = "previous_" + (prev.get("reason") or prev.get("status") or "")
    codes_list = ([str(c) for c in codes] if codes is not None else
                  sorted(set(cur.get("holdings") or {}) | set(prev.get("holdings") or {})))
    if overall_status != "ok":
        k2_by = {c: {"cost_now": None, "cost_prev": None, "delta": None}
                 for c in sorted(set(codes_list) | set(cur.get("holdings") or {}) |
                                 set(prev.get("holdings") or {}))}
        k3_by = {c: {"t_qty_now": None, "t_qty_prev": None, "drift": None,
                     "attribution": overall_status, "audit": None, "source": "input_guard"}
                 for c in sorted(set(codes_list) | set(cur.get("holdings") or {}) |
                                 set(prev.get("holdings") or {}))}
        k2 = {"status": overall_status, "baseline": False, "reason": missing_reason,
              "note": f"{overall_status}:{missing_reason}",
              "by_code": k2_by,
              "snapshot": {"file": cur.get("path"), "prev": prev.get("path"),
                           "current_status": cur.get("status"),
                           "previous_status": prev.get("status"),
                           "current_sha256": cur.get("sha256"),
                           "previous_sha256": prev.get("sha256"),
                           "source_schema": cur.get("source_schema"),
                           "holdings_count": cur.get("holdings_count"),
                           "zero_holdings": cur.get("zero_holdings"),
                           "previous_date": prev_date, "previous_date_source": prev_src}}
        k3 = {"status": overall_status, "baseline": False, "reason": missing_reason,
              "by_code": k3_by, "drift_total": None}
        return {"date": str(date), "status": overall_status, "reason": missing_reason,
                "K2_cost_change": k2, "K3_base_drift": k3,
                "snapshot": k2["snapshot"]}
    cur_h, prev_h = cur["holdings"], prev["holdings"]
    k2_by = {}
    for c in codes_list:
        cost_now = (cur_h.get(c) or {}).get("cost")
        cost_prev = (prev_h.get(c) or {}).get("cost")
        delta = (round(cost_now - cost_prev, 4)
                 if (cost_now is not None and cost_prev is not None) else None)
        k2_by[c] = {"cost_now": cost_now, "cost_prev": cost_prev, "delta": delta}
    k2 = {"status": "ok", "baseline": False, "reason": "",
          "note": f"对照 {Path(prev['path']).stem if prev.get('path') else prev_date}",
          "by_code": k2_by,
          "snapshot": {"file": cur.get("path"), "prev": prev.get("path"),
                       "current_status": cur.get("status"),
                       "previous_status": prev.get("status"),
                       "current_sha256": cur.get("sha256"),
                       "previous_sha256": prev.get("sha256"),
                       "source_schema": cur.get("source_schema"),
                       "holdings_count": cur.get("holdings_count"),
                       "zero_holdings": cur.get("zero_holdings"),
                       "previous_date": prev_date, "previous_date_source": prev_src}}
    k3_by = {}
    for c in codes_list:
        now_q = int((cur_h.get(c) or {}).get("t_qty") or (cur_h.get(c) or {}).get("qty") or 0)
        prev_q = int((prev_h.get(c) or {}).get("t_qty") or (prev_h.get(c) or {}).get("qty") or 0)
        drift = now_q - prev_q
        if drift == 0:
            attribution = "无漂移"
        elif drift > 0:
            attribution = f"净增加{drift}股"
        else:
            attribution = f"净减少{-drift}股"
        k3_by[c] = {"t_qty_now": now_q, "t_qty_prev": prev_q, "drift": drift,
                    "attribution": attribution, "audit": None, "source": "snapshot_diff"}
    k3 = {"status": "ok", "baseline": False, "reason": "", "by_code": k3_by,
          "drift_total": sum(v["drift"] for v in k3_by.values())}
    return {"date": str(date), "status": "ok", "reason": "",
            "K2_cost_change": k2, "K3_base_drift": k3,
            "snapshot": k2["snapshot"]}
