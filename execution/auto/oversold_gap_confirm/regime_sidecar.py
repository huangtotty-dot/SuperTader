# -*- coding: utf-8 -*-
"""OSC decision 的盘前/EOD regime 旁路留痕（不修改旧 decision，不参与交易）。

文件为 ``{book_dir}/decision_regime_{date}.jsonl``，每个阶段每日最多一条。
相同 event_id 重复写相同内容幂等；内容冲突、旧日期补写、EOD 缺同日盘前记录
均拒绝追加。这里只整理现有 GM detect context，不实现 regime 判定算法。
"""
from __future__ import annotations

import datetime as _dt
import json
import os


SCHEMA_VERSION = 1
NA = "NA"
ENGINE = "execution/auto/_gm/analysis/index_regime.py:detect_index_regime"
_PHASES = ("premarket", "eod")


def sidecar_path(book_dir, date):
    return os.path.join(str(book_dir), "decision_regime_%s.jsonl" % str(date))


def _timestamp(now=None):
    value = now or _dt.datetime.now()
    if isinstance(value, str):
        value = _dt.datetime.fromisoformat(value)
    return value.isoformat(timespec="seconds")


def _string(value):
    if value is None:
        return NA
    text = str(value).strip()
    return text if text and text.lower() not in ("none", "nan", "nat") else NA


def _degraded(market):
    raw = (market or {}).get("degraded")
    if isinstance(raw, str):
        values = [raw] if raw.strip() else []
    elif isinstance(raw, (list, tuple, set)):
        values = [str(item).strip() for item in raw if str(item).strip()]
    else:
        values = []
    return values or [NA]


def make_record(date, phase, market, gate_enabled=False, now=None, engine=ENGINE):
    """从现有 market context/proof 生成 v1 行；缺数据显式写 NA。"""
    if phase not in _PHASES:
        raise ValueError("invalid_regime_phase:%s" % phase)
    date = _dt.date.fromisoformat(str(date)[:10]).isoformat()
    market = market if isinstance(market, dict) else {}
    regime = _string(market.get("regime"))
    degraded = _degraded(market)
    gate_enabled = bool(gate_enabled)
    if regime not in ("range", "uni_up", "uni_down") or degraded != [NA]:
        gate_result = NA
    elif gate_enabled and regime == "uni_down":
        gate_result = "blocked"
    else:
        gate_result = "allowed"
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": "decision_regime:%s:%s:v1" % (date, phase),
        "date": date,
        "phase": phase,
        "recorded_at": _timestamp(now),
        "regime": regime,
        "as_of": _string(market.get("effective_date")),
        "gate_enabled": gate_enabled,
        "gate_result": gate_result,
        "degraded": degraded,
        "input_version": _string(market.get("input_version")),
        "engine": _string(engine),
    }


def _read_existing(path):
    rows = []
    line_no = 0
    if not os.path.exists(path):
        return rows, ""
    try:
        with open(path, encoding="utf-8") as handle:
            for line_no, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("row_not_object")
                rows.append(row)
    except Exception as exc:
        return [], "invalid_existing_file:%s:%s:%s" % (
            line_no, type(exc).__name__, str(exc)[:200])
    return rows, ""


def _same_event_content(left, right):
    """重复观察可以改变 recorded_at，但不能改变同一时点的判定证据。"""
    ignore = {"recorded_at"}
    return ({k: v for k, v in left.items() if k not in ignore}
            == {k: v for k, v in right.items() if k not in ignore})


def _write_all_atomic(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, allow_nan=False,
                                    sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def append_record(book_dir, record, now=None):
    """按 event_id 幂等追加；返回可机读状态，永不替调用方补造历史。"""
    record = dict(record or {})
    path = sidecar_path(book_dir, record.get("date"))
    date = str(record.get("date") or "")
    phase = str(record.get("phase") or "")
    event_id = "decision_regime:%s:%s:v1" % (date, phase)
    base = {"status": "rejected", "path": path, "event_id": event_id,
            "date": date, "phase": phase}
    try:
        requested = _dt.date.fromisoformat(date).isoformat()
        if phase not in _PHASES or record.get("schema_version") != SCHEMA_VERSION \
                or record.get("event_id") != event_id or requested != date:
            return dict(base, status="invalid_record")
        current_date = _dt.date.fromisoformat(_timestamp(now)[:10]).isoformat()
    except (TypeError, ValueError):
        return dict(base, status="invalid_record")

    if date != current_date:
        return dict(base, status="rejected_old_date", current_date=current_date)

    rows, error = _read_existing(path)
    if error:
        return dict(base, status="invalid_existing_file", error=error)
    for old in rows:
        if str(old.get("event_id") or "") != event_id:
            continue
        if _same_event_content(old, record):
            return dict(base, status="duplicate_ok", record=old)
        return dict(base, status="duplicate_conflict")

    if phase == "eod":
        if date != current_date:
            return dict(base, status="rejected_old_date", current_date=current_date)
        premarket_id = "decision_regime:%s:premarket:v1" % date
        if not any(row.get("schema_version") == SCHEMA_VERSION
                   and str(row.get("date") or "") == date
                   and str(row.get("phase") or "") == "premarket"
                   and str(row.get("event_id") or "") == premarket_id for row in rows):
            return dict(base, status="premarket_missing")
    try:
        _write_all_atomic(path, rows + [record])
    except Exception as exc:
        return dict(base, status="write_failed",
                    error="%s:%s" % (type(exc).__name__, str(exc)[:200]))
    return dict(base, status="appended", record=record)


def record_premarket(book_dir, date, input_proof, gate_enabled=False,
                     now=None, engine=ENGINE):
    """只读取 _regime_input_proof 的 market 部分，不改变 proof 内层结构。"""
    proof = input_proof if isinstance(input_proof, dict) else {}
    market = proof.get("market") if isinstance(proof.get("market"), dict) else {}
    record = make_record(date, "premarket", market, gate_enabled=gate_enabled,
                         now=now, engine=engine)
    return append_record(book_dir, record, now=now)


def _premarket_gate_enabled(book_dir, date):
    """读取同日真实盘前闸状态；缺失/坏文件仍由 append_record 统一拒绝。"""
    rows, error = _read_existing(sidecar_path(book_dir, date))
    if error:
        return None
    event_id = "decision_regime:%s:premarket:v1" % date
    for row in reversed(rows):
        if row.get("schema_version") == SCHEMA_VERSION \
                and str(row.get("date") or "") == str(date) \
                and str(row.get("phase") or "") == "premarket" \
                and str(row.get("event_id") or "") == event_id:
            return bool(row.get("gate_enabled"))
    return None


def record_eod(book_dir, date, market, gate_enabled=None, now=None, engine=ENGINE):
    # EOD 默认继承同日盘前的真实配置，避免 CLI 默认值把生产撤闸口径写反。
    if gate_enabled is None:
        inherited = _premarket_gate_enabled(book_dir, date)
        gate_enabled = False if inherited is None else inherited
    record = make_record(date, "eod", market, gate_enabled=gate_enabled,
                         now=now, engine=engine)
    return append_record(book_dir, record, now=now)
