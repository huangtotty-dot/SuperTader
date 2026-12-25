# -*- coding: utf-8 -*-
"""K 线预下载的独立审计投影；不写交易状态，不参与 GUI 调用线程。"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path

from core.data_kernel.store import atomic_json


def status_path(root, day: str) -> Path:
    return Path(root) / "t_io" / "logs" / f"chart_prefetch_status_{day}.json"


def load_status(root, day: str) -> dict:
    fp = status_path(root, day)
    try:
        payload = json.loads(fp.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) and payload.get("date") == day else {}
    except (OSError, ValueError, TypeError):
        return {}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _result_summary(result) -> dict:
    if not isinstance(result, dict):
        return {"payload_type": type(result).__name__, "stages": {}, "failed_codes": []}
    stages = {}
    failed = {}
    for name, value in result.items():
        if name == "lock_owner":
            continue
        if not isinstance(value, dict):
            stages[name] = {"value": value}
            continue
        row = {k: value.get(k) for k in (
            "requested", "got", "skipped", "failed", "skipped_current",
            "skip_reason_counts", "provider_errors") if k in value}
        codes = value.get("failed_codes") or []
        if isinstance(codes, list):
            row["failed_codes"] = codes
            for item in codes:
                if isinstance(item, dict) and item.get("code"):
                    failed[str(item["code"])] = str(item.get("reason") or "unknown")
                elif item:
                    failed[str(item)] = "unknown"
        stages[str(name)] = row
    return {"stages": stages,
            "failed_codes": [{"code": code, "reason": reason}
                             for code, reason in sorted(failed.items())]}


def _status_for_rc(rc, result=None, watcher_error=None) -> tuple[str, str, str | None]:
    if watcher_error:
        return "watcher_error", "unknown", "watcher_wait_failed"
    if rc == 0:
        return "succeeded", "succeeded", None
    if rc == 3:
        return "deferred_locked", "pending", "active_lock_merge_defer_backfill"
    return "failed", "failed", None


def _base(root, day):
    old = load_status(root, day)
    return old or {"schema": 1, "date": day, "attempts": [], "watcher_events": [],
                   "status": "idle", "final_backfill_status": "unknown",
                   "failed_codes": [], "next_try": None, "next_try_at": None,
                   "lock_owner": None, "lock_semantics": None}


def _save(root, day, payload):
    payload["updated_at"] = _now()
    atomic_json(status_path(root, day), payload)
    return payload


def record_launch(root, day: str, pid: int, log_path: str) -> dict:
    payload = _base(root, day)
    payload.update({"status": "running", "last_launch": {
        "pid": int(pid), "started_at": _now(), "log_path": str(log_path)}})
    return _save(root, day, payload)


def record_attempt(root, day: str, rc: int, result=None, *, pid=None,
                   next_try=None, retrospective=False, observed_at=None) -> dict:
    """每个子进程结果追加一条；历史日志重建明确标 retrospective，不补猜时刻。"""
    payload = _base(root, day)
    attempts = list(payload.get("attempts") or [])
    status, final_status, semantics = _status_for_rc(rc, result)
    summary = _result_summary(result)
    lock_owner = result.get("lock_owner") if isinstance(result, dict) else None
    if not isinstance(lock_owner, dict):
        lock_owner = None
    row = {"attempt": len(attempts) + 1, "recorded_at": _now(), "observed_at": observed_at,
           "pid": int(pid) if pid is not None else None, "rc": int(rc),
           "status": status, "lock_semantics": semantics, "lock_owner": lock_owner,
           "next_try": next_try, "result": summary,
           "retrospective_repair": bool(retrospective),
           "evidence_source": "historical_log_reconstruction" if retrospective else "child_result"}
    attempts.append(row)
    payload.update({"status": status, "final_backfill_status": final_status,
                    "attempts": attempts, "failed_codes": summary["failed_codes"],
                    "next_try": next_try, "lock_owner": lock_owner,
                    "lock_semantics": semantics})
    if isinstance(next_try, (int, float)):
        payload["next_try_at"] = datetime.fromtimestamp(next_try).isoformat(timespec="seconds")
    else:
        payload["next_try_at"] = None
    return _save(root, day, payload)


def record_watcher(root, day: str, rc: int, *, pid=None, next_try=None,
                   watcher_error=None) -> dict:
    payload = _base(root, day)
    events = list(payload.get("watcher_events") or [])
    status, final_status, semantics = _status_for_rc(rc, watcher_error=watcher_error)
    events.append({"recorded_at": _now(), "pid": int(pid) if pid is not None else None,
                   "rc": int(rc), "status": status,
                   "watcher_error": str(watcher_error)[:300] if watcher_error else None,
                   "next_try": next_try})
    payload.update({"status": status, "final_backfill_status": final_status,
                    "watcher_events": events, "next_try": next_try,
                    "lock_semantics": semantics or payload.get("lock_semantics")})
    if isinstance(next_try, (int, float)):
        payload["next_try_at"] = datetime.fromtimestamp(next_try).isoformat(timespec="seconds")
    else:
        payload["next_try_at"] = None
    return _save(root, day, payload)
