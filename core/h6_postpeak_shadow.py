# -*- coding: utf-8 -*-
"""H6 峰后降温的**生产旁路影子**计划、动作与事件级 MTM。

主臂固定 ``sent_ma + slope1 + [40, 60)``；参照臂固定
``sent_ma + slope5 + all``。两臂独立计划、状态和动作，绝不相加或择优。

本模块不 import GM、不联网、不发委托、不通知，也不复用会把损坏账本当空仓的
``executor.load_book``。所有生产输入只读；所有输出只落在
``t_io/validation/h6_postpeak_shadow/{plans,actions,state,marks}``。

没有可靠的未来交易日历，因此 EOD 计划的 ``action_date`` 固定为 None。盘中只有
真实当日 60 秒棒才能证明动作日；已完成日线最后一日必须仍是 source_date，且全部
早于 action_date。周末、旧计划、未来计划、缺价和 morning 未确定均 fail-closed。
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path

from core.cost_model import FEE_SELL_STOCK

ROOT = Path(__file__).resolve().parents[1]
OUT_REL = Path("t_io") / "validation" / "h6_postpeak_shadow"
BOOK_REL = Path("t_io") / "state" / "weak_strong_book"
CALENDAR_REL = Path("t_io") / "cache" / "daily_kline" / "index_sh000001.json"
COMPOSITE_REL = Path("t_io") / "index_regime" / "composite_temp.json"
META_REL = Path("t_io") / "index_regime" / "composite_temp.meta.json"
SCHEMA = 1
PENDING = "PENDING"
ARMS = (
    {"arm": "primary", "field": "sent_ma", "variant": "slope1", "zone": "mid60"},
    {"arm": "reference", "field": "sent_ma", "variant": "slope5", "zone": "all"},
)
ARM_BY_NAME = {a["arm"]: a for a in ARMS}


class ShadowInputError(ValueError):
    """输入缺失、损坏或时点不合格；调用方应记 no_action，而不是当成空仓。"""


def _day(value, field="date") -> str:
    text = str(value or "")[:10]
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ShadowInputError(f"invalid_{field}") from None
    if parsed.isoformat() != text:
        raise ShadowInputError(f"invalid_{field}")
    return text


def _now_text(value=None) -> str:
    if value is None:
        return datetime.now().isoformat(timespec="seconds")
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    return str(value)


def temperature(value):
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def positive_number(value):
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def zone_ok(value, zone: str) -> bool:
    v = temperature(value)
    if v is None:
        return False
    if zone == "all":
        return True
    if zone == "mid60":
        return 40.0 <= v < 60.0
    raise ValueError(f"unknown zone: {zone}")


def gate_states(rows, field: str, variant: str) -> dict:
    """与 Stage 24 同口径的逐日因果状态机；NA 不前填、不计峰后有效日。"""
    if variant not in ("slope1", "slope5"):
        raise ValueError(variant)
    out = {}
    history = []
    candidate = None
    candidate_date = None
    postpeak_days = 0
    for raw in rows:
        day = str(raw.get("date"))[:10]
        v = temperature(raw.get(field))
        rec = {"date": day, "field": field, "variant": variant, "value": v,
               "trigger": False, "in_postpeak": False, "postpeak_day": None,
               "confirmed_peak": None, "confirmed_peak_date": None,
               "slope1": None, "slope5": None, "status": "ok"}
        if v is None:
            rec["status"] = "na_no_fill"
            out[day] = rec
            continue
        if history:
            rec["slope1"] = v - history[-1]
        if len(history) >= 5:
            rec["slope5"] = (v - history[-5]) / 5.0
        prev_slope5 = ((history[-1] - history[-6]) / 5.0
                       if len(history) >= 6 else None)
        if v <= 25.0:
            candidate, candidate_date, postpeak_days = None, None, 0
            rec["status"] = "trough_reset"
        else:
            if candidate is None or v >= candidate:
                candidate, candidate_date, postpeak_days = v, day, 0
                rec["status"] = "new_peak_candidate"
            elif postpeak_days == 0:
                if candidate >= 70.0:
                    postpeak_days = 1
                    rec["status"] = "peak_confirmed"
                else:
                    rec["status"] = "below_peak_threshold"
            else:
                postpeak_days += 1
                rec["status"] = "postpeak"
            if postpeak_days > 0 and candidate is not None and candidate >= 70.0:
                rec["confirmed_peak"] = candidate
                rec["confirmed_peak_date"] = candidate_date
                if 1 <= postpeak_days <= 5:
                    rec["in_postpeak"] = True
                    rec["postpeak_day"] = postpeak_days
                else:
                    rec["status"] = "postpeak_expired"
        condition = False
        if rec["in_postpeak"]:
            if variant == "slope1":
                condition = rec["slope1"] is not None and rec["slope1"] < 0
            else:
                condition = (prev_slope5 is not None and prev_slope5 >= 0
                             and rec["slope5"] is not None and rec["slope5"] < 0)
        rec["trigger"] = bool(condition)
        history.append(v)
        out[day] = rec
    return out


def _pairs_no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ShadowInputError(f"duplicate_json_key:{key}")
        out[key] = value
    return out


def _bad_constant(value):
    raise ShadowInputError(f"invalid_json_constant:{value}")


def read_json_strict(path: Path):
    try:
        with Path(path).open("r", encoding="utf-8") as f:
            return json.load(f, object_pairs_hook=_pairs_no_duplicates,
                             parse_constant=_bad_constant)
    except ShadowInputError:
        raise
    except (OSError, ValueError, TypeError) as e:
        raise ShadowInputError(f"json_unreadable:{Path(path)}:{type(e).__name__}") from e


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _embedded_key_valid(payload, key_field: str, volatile=()) -> bool:
    if not isinstance(payload, dict):
        return False
    ignored = {key_field, *volatile}
    stable = {k: v for k, v in payload.items() if k not in ignored}
    return payload.get(key_field) == _digest(stable)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with Path(path).open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
    except OSError as e:
        raise ShadowInputError(f"file_unreadable:{Path(path)}:{type(e).__name__}") from e
    return h.hexdigest()


def _file_meta(path: Path) -> dict:
    path = Path(path).resolve()
    return {"path": str(path), "sha256": file_sha256(path)}


def atomic_write_json(path: Path, payload) -> None:
    """同目录 tmp + fsync + os.replace；失败清理 tmp，不留下半份 JSON。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def root_for_book_dir(book_dir) -> Path:
    """生产标准账本反推仓根；临时/异构账本强制落入其自身沙箱。"""
    book = Path(book_dir).resolve()
    if book.parent.name == "state" and book.parent.parent.name == "t_io":
        return book.parent.parent.parent
    return book / "_h6_shadow_root"


def _book_path(root: Path, book_dir=None) -> Path:
    return Path(book_dir) if book_dir is not None else Path(root) / BOOK_REL


def _code(value) -> str:
    code = str(value or "").strip().split(".")[-1]
    if len(code) != 6 or not code.isdigit():
        raise ShadowInputError(f"invalid_code:{value}")
    return code


def _qty(value, field="qty") -> int:
    if isinstance(value, bool) or value is None:
        raise ShadowInputError(f"invalid_{field}")
    try:
        qty = int(value)
        if float(value) != qty or qty < 0:
            raise ValueError
        return qty
    except (TypeError, ValueError, OverflowError):
        raise ShadowInputError(f"invalid_{field}") from None


def read_book_strict(root: Path, book_dir=None) -> dict:
    """缺文件、损坏、schema 错误都抛 ShadowInputError，绝不返回空账本。"""
    path = _book_path(Path(root), book_dir) / "positions.json"
    raw = read_json_strict(path)
    if not isinstance(raw, dict) or not isinstance(raw.get("open"), dict):
        raise ShadowInputError("book_schema_open_missing")
    out = {}
    for raw_code, rec in raw["open"].items():
        code = _code(raw_code)
        if code in out or not isinstance(rec, dict):
            raise ShadowInputError("book_schema_position_invalid")
        out[code] = {"qty": _qty(rec.get("qty"), "book_qty"),
                     "entry_date": _day(rec.get("entry_date"), "entry_date"),
                     "entry_price": rec.get("entry_price")}
    return out


def _completed_calendar(path: Path) -> tuple[list, dict]:
    raw = read_json_strict(path)
    if not isinstance(raw, dict) or not isinstance(raw.get("rows"), list):
        raise ShadowInputError("calendar_schema_invalid")
    forming = {str(x)[:10] for x in (raw.get("forming") or [])}
    dates, seen = [], set()
    for row in raw["rows"]:
        if not isinstance(row, dict):
            raise ShadowInputError("calendar_row_invalid")
        day = _day(row.get("date"), "calendar_date")
        if day in forming or day in seen:
            continue
        # 与 Stage 24 的 completed 日线口径一致：OHLC 全为合法正数。
        if any(positive_number(row.get(k)) is None for k in ("open", "high", "low", "close")):
            continue
        seen.add(day)
        dates.append(day)
    dates.sort()
    if not dates:
        raise ShadowInputError("calendar_empty")
    return dates, _file_meta(path)


def _composite_inputs(root: Path, source_date: str):
    composite_path = Path(root) / COMPOSITE_REL
    meta_path = Path(root) / META_REL
    raw = read_json_strict(composite_path)
    meta = read_json_strict(meta_path)
    if not isinstance(raw, dict) or not isinstance(meta, dict):
        raise ShadowInputError("composite_schema_invalid")
    if str(meta.get("as_of") or "") != source_date:
        raise ShadowInputError("composite_meta_as_of_mismatch")
    if meta.get("target_status") != "ready":
        raise ShadowInputError("composite_target_not_ready")
    if str((meta.get("rows") or {}).get("last") or "") != source_date:
        raise ShadowInputError("composite_meta_last_mismatch")
    series_sha = _digest(raw)
    if meta.get("series_sha256") != series_sha:
        raise ShadowInputError("composite_meta_series_sha_mismatch")
    if any(_day(k, "composite_date") > source_date for k in raw):
        raise ShadowInputError("composite_contains_future")
    if source_date not in raw or not isinstance(raw[source_date], dict):
        raise ShadowInputError("composite_source_missing")
    if temperature(raw[source_date].get("sent_ma")) is None:
        raise ShadowInputError("source_sent_ma_na")
    rows = []
    for day in sorted(raw):
        rec = raw[day]
        if not isinstance(rec, dict):
            raise ShadowInputError("composite_row_invalid")
        rows.append({"date": day, **rec})
    return rows, _file_meta(composite_path), _file_meta(meta_path)


def plan_event_id(spec: dict, source_date: str, code: str, action_date=None) -> str:
    return "|".join((spec["arm"], spec["variant"], spec["zone"], source_date,
                     str(action_date) if action_date else PENDING, code))


def _default_state(spec: dict) -> dict:
    return {"schema": SCHEMA, "arm": spec["arm"], "variant": spec["variant"],
            "zone": spec["zone"], "production_gate": False, "locked": False,
            "lock_reason": None, "positions": {}, "actions": {}}


def _state_path(root: Path, spec: dict) -> Path:
    return Path(root) / OUT_REL / "state" / f"{spec['arm']}.json"


def _load_state(root: Path, spec: dict) -> dict:
    path = _state_path(root, spec)
    if not path.exists():
        return _default_state(spec)
    state = read_json_strict(path)
    if (not isinstance(state, dict) or state.get("schema") != SCHEMA
            or state.get("arm") != spec["arm"]
            or not isinstance(state.get("positions"), dict)
            or not isinstance(state.get("actions"), dict)
            or not isinstance(state.get("locked"), bool)):
        raise ShadowInputError(f"state_schema_invalid:{spec['arm']}")
    return state


def _save_state(root: Path, spec: dict, state: dict, now=None) -> None:
    state["updated_at"] = _now_text(now)
    atomic_write_json(_state_path(root, spec), state)


def _lock_arm(root: Path, spec: dict, reason: str, now=None) -> None:
    state = _load_state(root, spec)
    state["locked"] = True
    state["lock_reason"] = str(reason)[:500]
    _save_state(root, spec, state, now)


def _action_path(root: Path, event_id: str) -> Path:
    name = hashlib.sha256(event_id.encode("utf-8")).hexdigest()[:24] + ".json"
    arm = event_id.split("|", 1)[0]
    return Path(root) / OUT_REL / "actions" / arm / name


def _plan_path(root: Path, spec: dict, source_date: str) -> Path:
    return Path(root) / OUT_REL / "plans" / f"{source_date}.{spec['arm']}.json"


def create_eod_plans(as_of: str, root=ROOT, book_dir=None, now=None) -> dict:
    """composite 成功后调用；输入陈旧/NA/不可读时 no_action，不生成动作。"""
    root = Path(root)
    result = {"schema": SCHEMA, "as_of": str(as_of or "")[:10],
              "status": "no_action", "production_gate": False, "arms": {}}
    try:
        source = _day(as_of, "as_of")
        result["as_of"] = source
        clock = _eob(_now_text(now))
        if clock is None:
            raise ShadowInputError("invalid_eod_now")
        if clock.date().isoformat() != source:
            result["reason"] = "eod_now_date_mismatch"
            return result
        if clock.hour < 15:
            result["reason"] = "outside_eod_window"
            return result
        rows, composite_meta, meta_meta = _composite_inputs(root, source)
        calendar_path = root / CALENDAR_REL
        completed, calendar_meta = _completed_calendar(calendar_path)
        if completed[-1] != source:
            raise ShadowInputError("calendar_end_not_source")
        book = read_book_strict(root, book_dir)
        book_meta = _file_meta(_book_path(root, book_dir) / "positions.json")
    except ShadowInputError as e:
        result["reason"] = str(e)
        return result

    states = {variant: gate_states(rows, "sent_ma", variant)
              for variant in ("slope1", "slope5")}
    any_ready = False
    for spec in ARMS:
        arm = spec["arm"]
        try:
            state = _load_state(root, spec)
            if state["locked"]:
                result["arms"][arm] = {"status": "no_action", "reason": "arm_locked",
                                       "locked": True}
                continue
            gate = states[spec["variant"]][source]
            eligible = (bool(gate.get("trigger"))
                        and zone_ok(gate.get("value"), spec["zone"]))
            events = []
            if eligible:
                for code in sorted(book):
                    pos = book[code]
                    if pos["qty"] <= 0:
                        continue
                    events.append({"plan_event_id": plan_event_id(spec, source, code),
                                   "code": code, "book_qty_at_plan": pos["qty"],
                                   "entry_date_at_plan": pos["entry_date"]})
            status = "ready" if events else "no_action"
            reason = (None if events else
                      "gate_not_triggered_or_zone_excluded" if not eligible
                      else "no_book_positions")
            stable = {"schema": SCHEMA, "plan_id": "|".join(
                          (arm, spec["variant"], spec["zone"], source, PENDING)),
                      "arm": arm, "field": spec["field"], "variant": spec["variant"],
                      "zone": spec["zone"], "source_date": source, "as_of": source,
                      "action_date": None,
                      "action_date_rule": "next_trading_day_requires_live_bar_proof",
                      "calendar_fallback_rule": "one_calendar_day_or_friday_to_monday_only",
                      "status": status, "reason": reason,
                      "production_gate": False, "gate": gate, "events": events,
                      "inputs": {"composite": composite_meta, "meta": meta_meta,
                                 "calendar": calendar_meta, "book": book_meta}}
            plan = dict(stable)
            # 2026-12-08：`inputs` 是文件级 sha256 溯源（composite/meta/calendar/book），
            # 但 EOD 期间这些文件会被重新生成/更新（timestamp/内容漂移），把它纳入 plan_key
            # 会让「同一天第二次跑」误判成 plan_payload_conflict 锁死（12-07 首日即发生）。
            # 幂等性只需依赖**语义内容**（gate + events + 固定字段）——输入真正变化时，
            # gate/events 必变；文件仅重写、语义不变时，plan 本就该保持不变。
            plan["plan_key"] = _digest({k: v for k, v in stable.items() if k != "inputs"})
            plan["available_at"] = _now_text(now)
            path = _plan_path(root, spec, source)
            if path.exists():
                old = read_json_strict(path)
                if (not _embedded_key_valid(old, "plan_key", ("available_at", "inputs"))
                        or old.get("plan_key") != plan["plan_key"]):
                    _lock_arm(root, spec, "plan_payload_conflict", now)
                    result["arms"][arm] = {"status": "no_action",
                                           "reason": "plan_payload_conflict_locked",
                                           "path": str(path)}
                    continue
                result["arms"][arm] = {"status": old.get("status", "no_action"),
                                       "reason": old.get("reason"), "idempotent": True,
                                       "path": str(path),
                                       "n_events": len(old.get("events") or [])}
                any_ready = any_ready or old.get("status") == "ready"
                continue
            atomic_write_json(path, plan)
            if not state["locked"]:
                # 状态文件按臂初始化；已有虚拟余量和动作历史原样保留。
                _save_state(root, spec, state, now)
            result["arms"][arm] = {"status": status, "reason": reason,
                                   "path": str(path), "n_events": len(events),
                                   "locked": state["locked"]}
            any_ready = any_ready or status == "ready"
        except ShadowInputError as e:
            result["arms"][arm] = {"status": "no_action", "reason": str(e)}
    result["status"] = "ready" if any_ready else "no_action"
    return result


def _plan_files(root: Path) -> list:
    directory = Path(root) / OUT_REL / "plans"
    if not directory.exists():
        return []
    return sorted(directory.glob("*.json"))


def _read_plan(path: Path) -> dict:
    path = Path(path)
    plan = read_json_strict(path)
    if (not isinstance(plan, dict) or plan.get("schema") != SCHEMA
            or plan.get("production_gate") is not False
            or plan.get("arm") not in ARM_BY_NAME
            or not isinstance(plan.get("events"), list)
            or plan.get("status") not in ("ready", "no_action")):
        raise ShadowInputError(f"plan_schema_invalid:{path}")
    source = _day(plan.get("source_date"), "plan_source_date")
    spec = ARM_BY_NAME[plan["arm"]]
    expected_id = "|".join((spec["arm"], spec["variant"], spec["zone"], source, PENDING))
    if (plan.get("field") != spec["field"] or plan.get("variant") != spec["variant"]
            or plan.get("zone") != spec["zone"] or plan.get("as_of") != source
            or plan.get("plan_id") != expected_id
            or plan.get("action_date_rule") != "next_trading_day_requires_live_bar_proof"
            or path.name != f"{source}.{spec['arm']}.json"
            or not _embedded_key_valid(plan, "plan_key", ("available_at", "inputs"))):
        raise ShadowInputError(f"plan_integrity_or_spec_mismatch:{path}")
    for event in plan["events"]:
        if not isinstance(event, dict):
            raise ShadowInputError("plan_event_schema_invalid")
        code = _code(event.get("code"))
        if event.get("plan_event_id") != plan_event_id(spec, source, code):
            raise ShadowInputError("plan_event_id_mismatch")
    return plan


def _plan_arm_from_path(path: Path):
    name = Path(path).name
    arm = name[:-5].rsplit(".", 1)[-1] if name.endswith(".json") else ""
    return arm if arm in ARM_BY_NAME else None


def _load_plan_or_lock(root: Path, path: Path, now=None):
    """计划损坏只闭锁文件名对应 arm；不得让另一臂跟着全局失败。"""
    try:
        return _read_plan(path), None
    except ShadowInputError as e:
        arm = _plan_arm_from_path(path)
        if arm is None:
            raise
        _lock_arm(root, ARM_BY_NAME[arm], f"invalid_plan:{str(e)}", now)
        return None, {"arm": arm, "reason": "invalid_plan_locked",
                      "detail": str(e), "path": str(path)}


def pending_action_codes(action_date: str, root=ROOT, now=None) -> list:
    """供 hooks 决定是否需要只读行情；不以此替代执行时的完整日历闸。"""
    root = Path(root)
    action_date = _day(action_date, "action_date")
    codes = set()
    for path in _plan_files(root):
        plan, _ = _load_plan_or_lock(root, path, now)
        if plan is None:
            continue
        if plan.get("status") != "ready" or plan["source_date"] >= action_date:
            continue
        if plan.get("action_date") not in (None, action_date):
            continue
        spec = ARM_BY_NAME[plan["arm"]]
        if _load_state(root, spec)["locked"]:
            continue
        for event in plan["events"]:
            code = _code(event.get("code"))
            event_id = plan_event_id(spec, plan["source_date"], code, action_date)
            if not _action_path(root, event_id).exists():
                codes.add(code)
    return sorted(codes)


def _records(response) -> list:
    if response is None:
        return []
    if hasattr(response, "to_dict"):
        try:
            return list(response.to_dict("records"))
        except (TypeError, ValueError):
            return []
    if isinstance(response, list):
        return response
    if isinstance(response, tuple):
        return list(response)
    return []


def _eob(value):
    if isinstance(value, datetime):
        return value
    if hasattr(value, "to_pydatetime"):
        try:
            return value.to_pydatetime()
        except (TypeError, ValueError):
            return None
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def history_open_bars(response, symbol_to_code: dict, action_date: str) -> dict:
    """每票只取当日真实首根 60 秒棒；Previous/昨收不在本适配器存在。"""
    action_date = _day(action_date, "action_date")
    selected = {}
    for row in _records(response):
        if not isinstance(row, dict):
            continue
        code = symbol_to_code.get(str(row.get("symbol") or ""))
        if not code:
            continue
        eob = _eob(row.get("eob"))
        if (eob is None or eob.date().isoformat() != action_date
                or eob.strftime("%H:%M:%S") != "09:31:00"):
            continue
        old = selected.get(code)
        if old is not None and _eob(old["eob"]) <= eob:
            continue
        selected[code] = {"open": row.get("open"), "eob": eob.isoformat(),
                          "date": action_date, "frequency": "60s",
                          "symbol": str(row.get("symbol") or "")}
    return selected


def _first_bar_eob(bar, action_date: str):
    if not isinstance(bar, dict) or bar.get("frequency") != "60s":
        return None
    eob = _eob(bar.get("eob"))
    if (eob is None or eob.date().isoformat() != action_date
            or eob.strftime("%H:%M:%S") != "09:31:00"):
        return None
    return eob


def _valid_live_proof(proof, action_date: str) -> bool:
    return bool(_first_bar_eob(proof, action_date) is not None
                and positive_number((proof or {}).get("open")) is not None)


def _price_for(code: str, action_date: str, bars: dict):
    """唯一影子成交价：当日 09:31 eob 的合法首根 60 秒棒 open。"""
    if code not in bars:
        return None, "missing_first_60s_bar_or_suspended"
    bar = bars[code]
    eob = _first_bar_eob(bar, action_date)
    if eob is None:
        return None, "invalid_or_not_first_live_bar"
    price = positive_number(bar.get("open"))
    if price is None:
        return None, "missing_nonpositive_or_suspended_open"
    return {"open": price, "source": "first_60s_bar_open",
            "observed_at": eob.isoformat()}, None


def _account_positions(raw) -> dict:
    if not isinstance(raw, dict):
        raise ShadowInputError("account_positions_unreadable")
    out = {}
    for raw_code, rec in raw.items():
        code = _code(raw_code)
        if code in out or not isinstance(rec, dict):
            raise ShadowInputError("account_position_invalid")
        out[code] = {"qty": _qty(rec.get("qty"), "account_qty"),
                     "available": _qty(rec.get("available"), "account_available"),
                     "cost": rec.get("cost")}
    return out


def _commit_action(root: Path, spec: dict, state: dict, action: dict,
                   qty_before: int, qty_after: int, entry_date, now=None) -> dict:
    event_id = action["event_id"]
    path = _action_path(root, event_id)
    action = dict(action)
    action["action_key"] = _digest(action)
    action["recorded_at"] = _now_text(now)
    existing = None
    if path.exists():
        existing = read_json_strict(path)
        if (not _embedded_key_valid(existing, "action_key", ("recorded_at",))
                or existing.get("action_key") != action["action_key"]):
            _lock_arm(root, spec, f"action_payload_conflict:{event_id}", now)
            return {"status": "no_action", "reason": "action_payload_conflict_locked",
                    "event_id": event_id, "path": str(path)}
    processed = state["actions"].get(event_id)
    if processed is not None:
        if (not isinstance(processed, dict) or processed.get("action_key") != action["action_key"]
                or existing is None):
            _lock_arm(root, spec, f"action_state_evidence_conflict:{event_id}", now)
            return {"status": "no_action", "reason": "action_state_evidence_conflict_locked",
                    "event_id": event_id}
        return {"status": action["status"], "reason": action.get("reason"),
                "event_id": event_id, "path": str(path), "idempotent": True,
                "half_qty": action.get("half_qty")}
    if existing is not None:
        # 崩溃可能发生在动作已落盘、状态尚未落盘之间。只有余量仍等于动作前
        # 才补状态；若已经等于动作后，也只补索引，绝不再次减量。
        current = ((state["positions"].get(action["code"]) or {})
                   .get("shadow_qty", qty_before))
        if current not in (qty_before, qty_after):
            _lock_arm(root, spec, f"action_recovery_qty_conflict:{event_id}", now)
            return {"status": "no_action", "reason": "action_recovery_qty_conflict_locked",
                    "event_id": event_id}
        state["positions"][action["code"]] = {"entry_date": entry_date,
                                               "shadow_qty": qty_after}
    else:
        atomic_write_json(path, action)
        state["positions"][action["code"]] = {"entry_date": entry_date,
                                               "shadow_qty": qty_after}
    state["actions"][event_id] = {
        "action_key": action["action_key"], "path": str(path),
        "status": action["status"], "qty_after": qty_after}
    _save_state(root, spec, state, now)
    return {"status": action["status"], "reason": action.get("reason"),
            "event_id": event_id, "path": str(path),
            "idempotent": existing is not None, "half_qty": action.get("half_qty")}


def run_actions(action_date: str, root=ROOT, book_dir=None, *, mode="live",
                account_positions=None, bars=None, live_bar=None, awaiting_codes=(),
                morning_status="completed", now=None) -> dict:
    """执行假想减半；只写 shadow 目录，不返回任何可下单指令。"""
    root = Path(root)
    action_date = str(action_date or "")[:10]
    result = {"schema": SCHEMA, "action_date": action_date, "status": "no_action",
              "production_gate": False, "arms": {a["arm"]: {"actions": [], "skips": []}
                                                 for a in ARMS}}
    if mode != "live":
        result["reason"] = "mode_not_live"
        return result
    try:
        action_date = _day(action_date, "action_date")
        result["action_date"] = action_date
        if datetime.strptime(action_date, "%Y-%m-%d").weekday() >= 5:
            result["reason"] = "weekend_requires_no_action"
            return result
        clock = _eob(_now_text(now))
        if clock is None or clock.date().isoformat() != action_date:
            result["reason"] = "action_date_is_not_current_live_day"
            return result
        if morning_status != "completed":
            result["reason"] = f"morning_{morning_status}_global_no_action"
            return result
        plans = []
        for path in _plan_files(root):
            plan, error = _load_plan_or_lock(root, path, now)
            if error is not None:
                result["arms"][error["arm"]]["skips"].append(error)
            elif plan is not None:
                plans.append(plan)
        if not any(p.get("status") == "ready" for p in plans):
            result["reason"] = "no_ready_plans"
            return result
        book = read_book_strict(root, book_dir)
        account = _account_positions(account_positions)
        live_proof = _valid_live_proof(live_bar, action_date)
        if not live_proof:
            result["reason"] = "live_60s_bar_proof_missing"
            return result
    except ShadowInputError as e:
        result["reason"] = str(e)
        return result

    bars = bars or {}
    awaiting = set(awaiting_codes or ())
    any_recorded = False
    for plan in plans:
        arm = plan["arm"]
        spec = ARM_BY_NAME[arm]
        arm_out = result["arms"][arm]
        try:
            state = _load_state(root, spec)
            if state["locked"]:
                arm_out["skips"].append({"reason": "arm_locked", "plan": plan.get("plan_id")})
                continue
            if plan.get("status") != "ready":
                continue
            source = plan["source_date"]
            if source >= action_date:
                arm_out["skips"].append({"reason": "future_or_same_day_plan",
                                         "source_date": source})
                continue
            if plan.get("action_date") not in (None, action_date):
                arm_out["skips"].append({"reason": "old_or_other_action_date_plan",
                                         "source_date": source})
                continue
            source_dt = datetime.strptime(source, "%Y-%m-%d").date()
            action_dt = datetime.strptime(action_date, "%Y-%m-%d").date()
            gap = (action_dt - source_dt).days
            # 无未来交易日历时只证明普通自然次日、周五→周一；长假和隔日补跑
            # 均不可可靠证明为 next trading day，宁可 no_action。
            if not (gap == 1 or (gap == 3 and source_dt.weekday() == 4
                                 and action_dt.weekday() == 0)):
                arm_out["skips"].append({"reason": "old_plan_or_uncertain_holiday_calendar",
                                         "source_date": source})
                continue
            inputs = plan.get("inputs") or {}
            calendar_path = Path((inputs.get("calendar") or {}).get("path") or "")
            completed, calendar_meta = _completed_calendar(calendar_path)
            if calendar_meta["sha256"] != (inputs.get("calendar") or {}).get("sha256"):
                raise ShadowInputError("calendar_changed_since_plan")
            if any(d >= action_date for d in completed) or completed[-1] != source:
                raise ShadowInputError("stale_plan_or_calendar_not_previous_day")
            for name in ("composite", "meta"):
                expected = (inputs.get(name) or {}).get("sha256")
                if file_sha256(Path((inputs.get(name) or {}).get("path") or "")) != expected:
                    raise ShadowInputError(f"{name}_changed_since_plan")
            for planned in plan["events"]:
                code = _code(planned.get("code"))
                event_id = plan_event_id(spec, source, code, action_date)
                pos = book.get(code)
                acct = account.get(code) or {"qty": 0, "available": 0, "cost": None}
                old_shadow = state["positions"].get(code) or {}
                entry_date = pos.get("entry_date") if pos else None
                prior_action = None
                if state["actions"].get(event_id) is not None:
                    prior_path = _action_path(root, event_id)
                    if not prior_path.exists():
                        _lock_arm(root, spec, f"action_state_evidence_conflict:{event_id}", now)
                        arm_out["skips"].append({
                            "reason": "action_state_evidence_conflict_locked",
                            "event_id": event_id})
                        break
                    prior_action = read_json_strict(prior_path)
                    if (not isinstance(prior_action, dict)
                            or prior_action.get("event_id") != event_id):
                        raise ShadowInputError("action_evidence_schema_invalid")
                # 已处理事件必须用原动作前的余量重建 payload；否则重入会把
                # 已扣减余量误当新输入，造成假冲突或第二次减量。
                shadow_before = (prior_action.get("shadow_qty_before")
                                 if prior_action is not None else
                                 (old_shadow.get("shadow_qty")
                                  if old_shadow.get("entry_date") == entry_date
                                  else (pos.get("qty") if pos else 0)))
                shadow_before = _qty(shadow_before, "shadow_qty_before")
                book_qty = pos["qty"] if pos else 0
                base = min(book_qty, acct["qty"], acct["available"], shadow_before)
                half = (base // 2 // 100) * 100
                action = {"schema": SCHEMA, "event_id": event_id,
                          "plan_event_id": planned.get("plan_event_id"),
                          "plan_id": plan.get("plan_id"), "arm": arm,
                          "variant": spec["variant"], "zone": spec["zone"],
                          "source_date": source, "action_date": action_date,
                          "code": code, "entry_date": entry_date,
                          "status": "recorded", "reason": None,
                          "production_gate": False, "book_qty": book_qty,
                          "account_qty": acct["qty"],
                          "account_available": acct["available"],
                          "shadow_qty_before": shadow_before, "base_qty": base,
                          "half_qty": half, "shadow_qty_after": shadow_before - half,
                          "price": None, "skip_reason": None,
                          "hypothetical_event": None, "incremental_fee": None,
                          "incremental_mtm": None}
                reason = None
                if code in awaiting:
                    reason = "morning_sell_awaiting_code"
                elif pos is None:
                    reason = "book_position_missing"
                elif entry_date >= action_date:
                    reason = "t_plus_1_or_same_day_buy"
                elif base <= 0:
                    reason = "account_or_shadow_quantity_zero"
                elif half < 100:
                    reason = "insufficient_round_lot"
                price, price_reason = _price_for(code, action_date, bars)
                if reason is None and price_reason is not None:
                    reason = price_reason
                if reason is not None:
                    action.update(status="skipped", reason=reason, skip_reason=reason,
                                  shadow_qty_after=shadow_before)
                else:
                    action["price"] = price
                    shadow_open = price["open"]
                    fee = half * shadow_open * FEE_SELL_STOCK
                    action["incremental_fee"] = fee
                    action["incremental_mtm"] = -fee
                    action["hypothetical_event"] = {
                        "side": "SELL", "qty": half, "open": shadow_open,
                        "kind": "shadow_half_reduce", "production_gate": False}
                committed = _commit_action(root, spec, state, action,
                                           shadow_before, action["shadow_qty_after"],
                                           entry_date, now)
                if committed.get("reason") and committed["status"] == "no_action":
                    arm_out["skips"].append(committed)
                    break
                arm_out["actions"].append(committed)
                any_recorded = any_recorded or committed["status"] == "recorded"
        except ShadowInputError as e:
            arm_out["skips"].append({"reason": str(e), "plan": plan.get("plan_id")})
    result["status"] = "recorded" if any_recorded else "no_action"
    return result


def mark_events(mark_date: str, root=ROOT, book_dir=None, current_marks=None,
                now=None) -> dict:
    """事件级增量 MTM；真实仓已退出或估值价缺失保持 NA，不生成组合 NAV/MDD。"""
    root = Path(root)
    mark_date = _day(mark_date, "mark_date")
    result = {"schema": SCHEMA, "mark_date": mark_date, "status": "no_action",
              "production_gate": False, "arms": {}}
    clock = _eob(_now_text(now))
    if clock is None:
        result["reason"] = "invalid_mark_now"
        return result
    if clock.date().isoformat() != mark_date:
        result["reason"] = "mark_now_date_mismatch"
        return result
    try:
        book = read_book_strict(root, book_dir)
    except ShadowInputError as e:
        result["reason"] = str(e)
        return result
    current_marks = current_marks or {}
    for spec in ARMS:
        arm = spec["arm"]
        records = []
        try:
            state = _load_state(root, spec)
        except ShadowInputError as e:
            result["arms"][arm] = [{"status": "no_action", "reason": str(e)}]
            continue
        if state["locked"]:
            result["arms"][arm] = [{"status": "no_action", "reason": "arm_locked"}]
            continue
        directory = root / OUT_REL / "actions" / arm
        for path in sorted(directory.glob("*.json")) if directory.exists() else []:
            action = read_json_strict(path)
            if not _embedded_key_valid(action, "action_key", ("recorded_at",)):
                _lock_arm(root, spec, "mark_action_evidence_invalid", now)
                records.append({"status": "no_action", "reason": "mark_action_evidence_invalid_locked"})
                break
            if action.get("status") != "recorded" or not action.get("hypothetical_event"):
                continue
            try:
                action_date = _day(action.get("action_date"), "mark_action_date")
            except ShadowInputError:
                _lock_arm(root, spec, "mark_action_date_invalid", now)
                records.append({"status": "no_action", "reason": "mark_action_date_invalid_locked"})
                break
            if mark_date < action_date:
                records.append({"event_id": action.get("event_id"), "status": "no_action",
                                "reason": "mark_before_action_date"})
                continue
            code = action["code"]
            real = book.get(code)
            mark = positive_number(current_marks.get(code))
            if real is None or real["qty"] <= 0 or real["entry_date"] != action.get("entry_date"):
                mtm, reason = None, "real_position_exited"
            elif mark is None:
                mtm, reason = None, "mark_unavailable"
            else:
                qty = action["half_qty"]
                mtm = qty * (action["price"]["open"] - mark) - action["incremental_fee"]
                reason = None
            stable = {"schema": SCHEMA, "mark_id": action["event_id"] + "|" + mark_date,
                      "event_id": action["event_id"], "arm": arm,
                      "mark_date": mark_date, "current_mark": mark,
                      "incremental_fee": action["incremental_fee"],
                      "incremental_mtm": mtm, "reason": reason,
                      "production_gate": False}
            payload = dict(stable, mark_key=_digest(stable), observed_at=clock.isoformat())
            out = root / OUT_REL / "marks" / arm / (
                hashlib.sha256(payload["mark_id"].encode("utf-8")).hexdigest()[:24] + ".json")
            if out.exists():
                old = read_json_strict(out)
                if (not _embedded_key_valid(old, "mark_key", ("observed_at",))
                        or old.get("mark_key") != payload["mark_key"]):
                    _lock_arm(root, spec, "mark_payload_conflict", now)
                    records.append({"event_id": action["event_id"], "status": "no_action",
                                    "reason": "mark_payload_conflict_locked"})
                    break
            else:
                atomic_write_json(out, payload)
            records.append({"event_id": action["event_id"], "path": str(out),
                            "incremental_mtm": mtm, "reason": reason})
        result["arms"][arm] = records
    if any(rec.get("path") for records in result["arms"].values() for rec in records):
        result["status"] = "marked"
    return result
