# -*- coding: utf-8 -*-
"""H6 峰后影子状态的只读诊断与单臂、显式授权恢复。

默认 dry-run：只读 state/plan，不写 state，也不创建备份。只有显式 --report
时才写诊断报告。apply 还必须提供单臂、原状态完整文件 SHA256、人工原因、
--allow-production-state 与 --report；本工具不会批量解锁。

计划按 core.h6_postpeak_shadow 当前语义校验。当前计划自洽不等于历史误锁：
若锁冲突时的 expected/actual 载荷没有保留，报告始终 manual_review_required。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import h6_postpeak_shadow as H6  # noqa: E402

ARMS = tuple(H6.ARM_BY_NAME)
PRODUCTION_STATE_DIR = (ROOT / H6.OUT_REL / "state").resolve()
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class RecoveryError(RuntimeError):
    """可预期的 fail-closed 恢复错误。"""

    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _now() -> datetime:
    return datetime.now().astimezone()


def _now_text() -> str:
    return _now().isoformat(timespec="seconds")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return _sha256_bytes(encoded)


def _pairs_no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise RecoveryError("duplicate_json_key", str(key))
        out[key] = value
    return out


def _bad_constant(value):
    raise RecoveryError("invalid_json_constant", str(value))


def _load_json_bytes(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs_no_duplicates,
                          parse_constant=_bad_constant)
    except RecoveryError:
        raise
    except (UnicodeError, ValueError, TypeError) as exc:
        raise RecoveryError("json_unreadable", type(exc).__name__) from exc


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _atomic_write_bytes(path: Path, raw: bytes) -> None:
    """同目录临时文件 + fsync + os.replace；失败清理临时文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                    dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _write_new_file(path: Path, raw: bytes) -> None:
    """备份只允许新建，绝不覆盖既有文件。"""
    with Path(path).open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def _is_within(path: Path, directory: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(directory).resolve())
        return True
    except (OSError, ValueError):
        return False


def _state_argument(state_arg: str | Path, arm: str | None) -> tuple[Path, bool, dict[str, Path]]:
    path = Path(state_arg).expanduser().resolve()
    is_file = path.suffix.lower() == ".json" or path.is_file()
    if is_file:
        if path.stem not in ARMS:
            raise RecoveryError("state_filename_must_identify_arm", path.name)
        if arm is not None and path.stem != arm:
            raise RecoveryError("state_file_arm_mismatch", f"{path.stem}!={arm}")
        return path, True, {path.stem: path}
    selected = (arm,) if arm is not None else ARMS
    return path, False, {name: path / f"{name}.json" for name in selected}


def _default_plan_dir(state_path: Path, is_file: bool) -> Path:
    state_dir = state_path.parent if is_file else state_path
    return (state_dir.parent / "plans").resolve()


def _state_schema_errors(state: Any, arm: str) -> list[str]:
    if not isinstance(state, dict):
        return ["state_not_object"]
    errors = []
    spec = H6.ARM_BY_NAME[arm]
    expected = {
        "schema": H6.SCHEMA,
        "arm": arm,
        "variant": spec["variant"],
        "zone": spec["zone"],
        "production_gate": False,
    }
    for key, value in expected.items():
        if state.get(key) != value:
            errors.append(f"invalid_{key}")
    if not isinstance(state.get("locked"), bool):
        errors.append("invalid_locked")
    if not isinstance(state.get("positions"), dict):
        errors.append("invalid_positions")
    if not isinstance(state.get("actions"), dict):
        errors.append("invalid_actions")
    return errors


def _history_payload_status(state: dict, locked: bool, lock_reason: str | None) -> dict:
    conflict = bool(locked and "conflict" in str(lock_reason or ""))
    if not conflict:
        return {"applicable": False, "status": "not_applicable",
                "expected_payload_retained": None, "actual_payload_retained": None}
    containers = [state]
    for key in ("lock_evidence", "conflict", "conflict_evidence"):
        value = state.get(key)
        if isinstance(value, dict):
            containers.append(value)
    expected_keys = ("expected_payload", "expected_plan_payload", "expected_plan",
                     "old_payload", "old_plan")
    actual_keys = ("actual_payload", "actual_plan_payload", "actual_plan",
                   "new_payload", "new_plan", "incoming_payload")
    expected = any(container.get(key) is not None
                   for container in containers for key in expected_keys)
    actual = any(container.get(key) is not None
                 for container in containers for key in actual_keys)
    status = "retained" if expected and actual else "partial" if expected or actual else "missing"
    return {"applicable": True, "status": status,
            "expected_payload_retained": expected, "actual_payload_retained": actual}


def _diagnose_plan(path: Path) -> dict:
    result = {"path": str(path.resolve()), "exists": path.is_file()}
    if not path.is_file():
        result.update({"error": "plan_missing", "current_semantics_self_consistent": False})
        return result
    try:
        raw = path.read_bytes()
        plan = _load_json_bytes(raw)
        result["sha256"] = _sha256_bytes(raw)
        if not isinstance(plan, dict):
            raise RecoveryError("plan_not_object")
        stable = {key: value for key, value in plan.items()
                  if key not in ("plan_key", "available_at", "inputs")}
        computed = _canonical_digest(stable)
        embedded = plan.get("plan_key")
        result["embedded_plan_key"] = embedded
        result["current_semantic_plan_key"] = computed
        result["plan_key_valid"] = isinstance(embedded, str) and hmac.compare_digest(
            embedded, computed)
        # 使用生产模块的当前严格校验器；仍只读，且不接受旧语义哈希作为证明。
        H6._read_plan(path)
        if path.read_bytes() != raw:
            raise RecoveryError("plan_changed_during_diagnosis")
        result["current_spec_valid"] = True
        result["current_semantics_self_consistent"] = bool(result["plan_key_valid"])
        result["source_date"] = plan.get("source_date")
        result["status"] = plan.get("status")
    except (OSError, RecoveryError, H6.ShadowInputError, ValueError, TypeError) as exc:
        result["error"] = str(exc)
        result["current_spec_valid"] = False
        result["current_semantics_self_consistent"] = False
    return result


def _diagnose_arm(path: Path, arm: str, plan_dir: Path) -> dict:
    result = {"path": str(path.resolve()), "exists": path.is_file(),
              "manual_review_required": True}
    if not path.is_file():
        result.update({"error": "state_missing", "locked": None,
                       "plans": [], "plan_count": 0,
                       "all_plans_current_semantics_self_consistent": None})
        return result
    try:
        raw = path.read_bytes()
        state = _load_json_bytes(raw)
        result["sha256"] = _sha256_bytes(raw)
        schema_errors = _state_schema_errors(state, arm)
        result["schema_errors"] = schema_errors
        if schema_errors:
            raise RecoveryError("state_schema_invalid", ",".join(schema_errors))
        locked = state["locked"]
        lock_reason = state.get("lock_reason")
        result.update({
            "locked": locked,
            "lock_reason": lock_reason,
            "updated_at": state.get("updated_at"),
            "lock_short_circuits_plan_validation": bool(locked),
        })
        history = _history_payload_status(state, locked, lock_reason)
        result["historical_conflict_payload"] = history
        plan_paths = sorted(plan_dir.glob(f"*.{arm}.json")) if plan_dir.is_dir() else []
        plans = [_diagnose_plan(plan_path) for plan_path in plan_paths]
        result["plan_directory"] = str(plan_dir)
        result["plan_directory_exists"] = plan_dir.is_dir()
        result["plans"] = plans
        result["plan_count"] = len(plans)
        self_consistent = (all(plan.get("current_semantics_self_consistent") is True
                               for plan in plans) if plans else None)
        result["all_plans_current_semantics_self_consistent"] = self_consistent
        result["manual_review_required"] = bool(
            locked or history["status"] in ("missing", "partial")
            or any(plan.get("error") for plan in plans))
        if locked and history["status"] in ("missing", "partial"):
            result["root_cause_determined"] = False
            result["automatic_false_lock_proof"] = False
            result["review_reason"] = "historical_expected_actual_payload_not_retained"
        elif locked:
            result["root_cause_determined"] = False
            result["automatic_false_lock_proof"] = False
            result["review_reason"] = "locked_state_requires_explicit_human_authorization"
        else:
            result["root_cause_determined"] = None
            result["automatic_false_lock_proof"] = False
        if locked and self_consistent is True:
            result["interpretation"] = (
                "current_plan_self_consistency_does_not_prove_historical_false_lock")
    except (OSError, RecoveryError, ValueError, TypeError) as exc:
        result["error"] = str(exc)
        result["locked"] = None
        result["manual_review_required"] = True
        result.setdefault("plans", [])
        result.setdefault("plan_count", 0)
        result.setdefault("all_plans_current_semantics_self_consistent", None)
    return result


def diagnose(state_arg: str | Path, plan_dir_arg: str | Path | None = None,
             arm: str | None = None) -> dict:
    """只读诊断；不创建目录、备份或状态文件。"""
    state_path, is_file, paths = _state_argument(state_arg, arm)
    plan_dir = (Path(plan_dir_arg).expanduser().resolve() if plan_dir_arg
                else _default_plan_dir(state_path, is_file))
    production = any(_is_within(path, PRODUCTION_STATE_DIR) for path in paths.values())
    report = {
        "schema": 1,
        "tool": "h6_postpeak_recovery",
        "generated_at": _now_text(),
        "state_argument": str(state_path),
        "state_argument_kind": "file" if is_file else "directory",
        "plan_directory": str(plan_dir),
        "production_state": production,
        "arms": {name: _diagnose_arm(path, name, plan_dir)
                 for name, path in paths.items()},
        "limitations": [
            "current_plan_self_consistency_is_not_evidence_of_historical_false_lock",
            "locked_arm_short_circuits_create_eod_plans_before_plan_validation",
        ],
    }
    report["manual_review_required"] = any(
        arm_report.get("manual_review_required") for arm_report in report["arms"].values())
    return report


def _validate_report_path(args: argparse.Namespace) -> None:
    """任何模式、包括失败报告，都不得把 report 写到任一臂 state。"""
    if not args.report:
        return
    state_path, is_file, _ = _state_argument(args.state, args.arm)
    state_dir = state_path.parent if is_file else state_path
    report_path = Path(args.report).expanduser().resolve()
    for name in ARMS:
        if report_path == (state_dir / f"{name}.json").resolve():
            raise RecoveryError("report_must_not_overwrite_state")


def _validate_apply_args(args: argparse.Namespace) -> None:
    if not args.arm:
        raise RecoveryError("arm_required")
    if not args.expected_state_sha256:
        raise RecoveryError("expected_state_sha256_required")
    args.expected_state_sha256 = args.expected_state_sha256.lower()
    if not SHA256_RE.fullmatch(args.expected_state_sha256):
        raise RecoveryError("expected_state_sha256_invalid")
    if args.reason is None or not args.reason.strip():
        raise RecoveryError("reason_required")
    args.reason = args.reason.strip()
    if not args.report:
        raise RecoveryError("report_required_for_apply")
    state_path, is_file, paths = _state_argument(args.state, args.arm)
    target = paths[args.arm]
    if _is_within(target, PRODUCTION_STATE_DIR) and not args.allow_production_state:
        raise RecoveryError("production_state_apply_refused")
    if not args.allow_production_state:
        raise RecoveryError("allow_production_state_required")
    report_path = Path(args.report).expanduser().resolve()
    # 即使 --arm 只选择一臂，report 也不得覆盖同目录另一臂的 state。
    state_dir = state_path.parent if is_file else state_path
    for name in ARMS:
        if report_path == (state_dir / f"{name}.json").resolve():
            raise RecoveryError("report_must_not_overwrite_state")


def _backup_original(path: Path, raw: bytes, args: argparse.Namespace,
                     expected_sha256: str) -> dict:
    report_path = Path(args.report).expanduser().resolve()
    stamp = _now().strftime("%Y%m%dT%H%M%S%f")
    backup_root = (Path(args.backup_dir).expanduser().resolve() if args.backup_dir
                   else report_path.parent / f"{report_path.stem}_backups")
    backup_dir = backup_root / f"{stamp}_{os.getpid()}_{path.stem}_{expected_sha256[:12]}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    backup_state = backup_dir / path.name
    _write_new_file(backup_state, raw)
    backup_hash = _sha256_bytes(backup_state.read_bytes())
    if not hmac.compare_digest(backup_hash, expected_sha256):
        raise RecoveryError("backup_verification_failed")
    stat = path.stat()
    manifest = {
        "schema": 1,
        "created_at": _now_text(),
        "arm": path.stem,
        "original": {
            "path": str(path.resolve()), "sha256": expected_sha256,
            "size_bytes": len(raw),
            "modified_at": datetime.fromtimestamp(
                stat.st_mtime, tz=_now().tzinfo).isoformat(timespec="seconds"),
        },
        "backup": {"path": str(backup_state.resolve()), "sha256": backup_hash,
                   "size_bytes": len(raw)},
        "reason": args.reason,
    }
    manifest_path = backup_dir / "manifest.json"
    _atomic_write_bytes(manifest_path, _json_bytes(manifest))
    manifest["manifest_path"] = str(manifest_path.resolve())
    return manifest


def _verify_recovered_state(path: Path, expected_hash: str, before: dict,
                            after_hash: str) -> dict:
    raw = path.read_bytes()
    actual_hash = _sha256_bytes(raw)
    if not hmac.compare_digest(actual_hash, after_hash):
        raise RecoveryError("post_write_sha256_mismatch")
    state = _load_json_bytes(raw)
    errors = _state_schema_errors(state, path.stem)
    if errors:
        raise RecoveryError("post_write_state_schema_invalid", ",".join(errors))
    if state.get("locked") is not False or state.get("lock_reason") is not None:
        raise RecoveryError("post_write_still_locked")
    for key in ("positions", "actions", "variant", "zone", "production_gate"):
        if state.get(key) != before.get(key):
            raise RecoveryError("post_write_unrelated_field_changed", key)
    return {"reloaded": True, "expected_sha256": expected_hash,
            "actual_sha256": actual_hash, "recovered_state_sha256": after_hash,
            "locked": False, "unrelated_fields_preserved": True}


def _rollback(path: Path, original_raw: bytes, original_hash: str) -> dict:
    _atomic_write_bytes(path, original_raw)
    restored_hash = _sha256_bytes(path.read_bytes())
    if not hmac.compare_digest(restored_hash, original_hash):
        raise RecoveryError("rollback_verification_failed")
    restored = _load_json_bytes(path.read_bytes())
    if restored.get("locked") is not True:
        raise RecoveryError("rollback_not_fail_closed")
    return {"attempted": True, "restored": True, "sha256": restored_hash}


def apply_recovery(args: argparse.Namespace, report: dict) -> tuple[Path, bytes, str]:
    """执行单臂恢复；异常时回滚已替换状态，并向上传递失败。"""
    arm = args.arm
    path = Path(report["arms"][arm]["path"]).resolve()
    expected = args.expected_state_sha256
    original_raw = path.read_bytes()
    actual = _sha256_bytes(original_raw)
    if not hmac.compare_digest(actual, expected):
        raise RecoveryError("expected_state_sha256_mismatch",
                            f"expected={expected};actual={actual}")
    before = _load_json_bytes(original_raw)
    schema_errors = _state_schema_errors(before, arm)
    if schema_errors:
        raise RecoveryError("state_schema_invalid", ",".join(schema_errors))
    if before.get("locked") is not True:
        raise RecoveryError("state_not_locked")
    report["manual_authorization"] = {
        "apply": True, "arm": arm, "reason": args.reason,
        "expected_state_sha256": expected,
        "allow_production_state": bool(args.allow_production_state),
    }
    backup = _backup_original(path, original_raw, args, expected)
    report["backup"] = backup
    # 备份后、替换前再次比较完整字节，关闭诊断/备份期间的 TOCTOU 窗口。
    if path.read_bytes() != original_raw:
        raise RecoveryError("state_changed_after_backup_before_replace")
    after = dict(before)
    after["locked"] = False
    after["lock_reason"] = None
    after["updated_at"] = _now_text()
    after_raw = _json_bytes(after)
    after_hash = _sha256_bytes(after_raw)
    replaced = False
    try:
        _atomic_write_bytes(path, after_raw)
        replaced = True
        report["post_write_verification"] = _verify_recovered_state(
            path, expected, before, after_hash)
    except Exception as exc:
        if replaced:
            report["rollback"] = _rollback(path, original_raw, actual)
        raise exc
    report["recovery"] = {"arm": arm, "status": "recovered",
                          "path": str(path), "before_sha256": actual,
                          "after_sha256": after_hash}
    return path, original_raw, actual


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default=str(PRODUCTION_STATE_DIR),
                        help="H6 state 目录，或 primary/reference 单臂 JSON")
    parser.add_argument("--plan-dir", help="计划目录；默认取 state 目录旁的 plans")
    parser.add_argument("--report", help="JSON 报告路径；仅显式指定时写报告")
    parser.add_argument("--backup-dir", help="备份根目录；默认在报告旁创建")
    parser.add_argument("--apply", action="store_true", help="显式执行单臂恢复；默认 dry-run")
    parser.add_argument("--arm", choices=ARMS, help="唯一允许恢复的臂")
    parser.add_argument("--expected-state-sha256", help="恢复前原状态完整文件 SHA256")
    parser.add_argument("--reason", help="人工复核与恢复原因（必填、非空）")
    parser.add_argument("--allow-production-state", action="store_true",
                        help="apply 必需的人工授权开关；不代表已验证历史根因")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    report = None
    rollback_source = None
    try:
        _validate_report_path(args)
        if args.apply:
            _validate_apply_args(args)
        report = diagnose(args.state, args.plan_dir, args.arm)
        report["mode"] = "apply" if args.apply else "dry-run"
        if args.apply:
            rollback_source = apply_recovery(args, report)
            report["status"] = "recovered"
        else:
            report["status"] = "dry_run"
            report["writes"] = {"state": False, "backup": False,
                                "report": bool(args.report)}
        exit_code = 0
    except Exception as exc:
        code = exc.code if isinstance(exc, RecoveryError) else f"internal_error_{type(exc).__name__}"
        if report is None:
            report = {"schema": 1, "tool": "h6_postpeak_recovery",
                      "generated_at": _now_text(),
                      "mode": "apply" if args.apply else "dry-run"}
        report["status"] = "failed"
        report["error"] = {"code": code, "message": str(exc)}
        exit_code = 2
    if args.report:
        try:
            # 失败分支也必须重验，绝不能把错误报告覆盖到 state 上。
            _validate_report_path(args)
            _atomic_write_bytes(Path(args.report).expanduser().resolve(), _json_bytes(report))
        except Exception as exc:
            # 若状态已恢复而审计报告落盘失败，恢复原锁定状态，保持 fail-closed。
            if rollback_source is not None:
                path, original_raw, original_hash = rollback_source
                try:
                    report["rollback"] = _rollback(path, original_raw, original_hash)
                    if isinstance(report.get("recovery"), dict):
                        report["recovery"]["status"] = "rolled_back"
                    report["status"] = "failed"
                except Exception as rollback_exc:
                    report["rollback"] = {"attempted": True, "restored": False,
                                          "error": str(rollback_exc)}
                    report["status"] = "failed"
            report["report_write_error"] = str(exc)
            exit_code = 2
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
