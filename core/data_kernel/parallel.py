# -*- coding: utf-8 -*-
"""阶段 4：新旧链并行对比、故障演练与退役验收。

比较记录不可变，日期 current 只指向该日最新输入版本。任何后续不一致或审计失败
都会撤销该日资格；历史成功记录不能替最新版本凑满五个交易日。本模块只登记证据，
不自动切换读端，也不删除旧写者或日期型幂等代码。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
import tempfile
import uuid

from core.os_file_lock import OSFileLock

from .batch import DataBatch, resolve_partitions
from .calendar import TradingCalendar, get_calendar
from .contracts import (DataRequirement, InputRef, QualityStatus, canonical_json,
                        sha256_bytes)
from .registry import require_dataset_spec
from .store import SnapshotStore, atomic_json


class ParallelError(RuntimeError):
    pass


_COMPARISON_SCHEMA = "parallel-comparison/v1"
_DRILL_SCHEMA = "parallel-fault-drill/v1"
_ERROR_SCHEMA = "parallel-audit-error/v1"
_COMPARE_DIMS = ("input_hash", "metrics", "signals", "gate")
_HEX_64 = re.compile(r"^[a-f0-9]{64}$")


def _strict_object(value, field: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{field}_must_be_object")
    # 同时完成深拷贝、元组转数组和 NaN/Infinity 拒绝。
    return json.loads(canonical_json(value))


def _trade_date(value) -> str:
    text = str(value or "")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"invalid_trade_date:{value!r}") from exc
    return text


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ParallelObservation:
    dataset_id: str
    trade_date: str
    input_hash: str
    metrics: dict
    signals: dict
    gate: dict
    revision: str

    def __post_init__(self):
        require_dataset_spec(self.dataset_id)
        object.__setattr__(self, "trade_date", _trade_date(self.trade_date))
        if not _HEX_64.fullmatch(str(self.input_hash)):
            raise ValueError("parallel_input_hash_must_be_sha256")
        if not str(self.revision).strip():
            raise ValueError("parallel_revision_required")
        object.__setattr__(self, "metrics", _strict_object(self.metrics, "metrics"))
        object.__setattr__(self, "signals", _strict_object(self.signals, "signals"))
        gate = _strict_object(self.gate, "gate")
        if type(gate.get("allowed")) is not bool:
            raise ValueError("parallel_gate_allowed_must_be_boolean")
        object.__setattr__(self, "gate", gate)
        canonical_json(self.to_dict())

    def to_dict(self) -> dict:
        return {
            "dataset_id": self.dataset_id,
            "trade_date": self.trade_date,
            "input_hash": self.input_hash,
            "metrics": self.metrics,
            "signals": self.signals,
            "gate": self.gate,
            "revision": self.revision,
        }

    @classmethod
    def from_dict(cls, value: dict):
        return cls(**{key: value[key] for key in (
            "dataset_id", "trade_date", "input_hash", "metrics", "signals", "gate", "revision")})


@dataclass(frozen=True)
class RetirementProof:
    """退役证据清单；键必须完整覆盖注册表，不能用笼统的“已切换”代替。"""

    dataset_id: str
    reader_evidence: dict
    legacy_writer_evidence: dict
    date_idempotency_removed: bool
    date_idempotency_evidence: str

    def __post_init__(self):
        require_dataset_spec(self.dataset_id)
        object.__setattr__(self, "reader_evidence",
                           _strict_object(self.reader_evidence, "reader_evidence"))
        object.__setattr__(self, "legacy_writer_evidence",
                           _strict_object(self.legacy_writer_evidence, "legacy_writer_evidence"))
        if type(self.date_idempotency_removed) is not bool:
            raise ValueError("date_idempotency_removed_must_be_boolean")
        if not str(self.date_idempotency_evidence).strip():
            raise ValueError("date_idempotency_evidence_required")
        for group in (self.reader_evidence, self.legacy_writer_evidence):
            for key, row in group.items():
                if not str(key).strip() or not isinstance(row, dict):
                    raise ValueError("retirement_evidence_must_be_structured")
                if not str(row.get("evidence") or "").strip():
                    raise ValueError("retirement_evidence_reference_required")

    def to_dict(self) -> dict:
        return {
            "dataset_id": self.dataset_id,
            "reader_evidence": self.reader_evidence,
            "legacy_writer_evidence": self.legacy_writer_evidence,
            "date_idempotency_removed": self.date_idempotency_removed,
            "date_idempotency_evidence": self.date_idempotency_evidence,
        }


def _comparison(old: ParallelObservation, new: ParallelObservation) -> dict:
    if old.dataset_id != new.dataset_id or old.trade_date != new.trade_date:
        raise ParallelError("parallel_observation_identity_mismatch")
    matches = {name: old.to_dict()[name] == new.to_dict()[name] for name in _COMPARE_DIMS}
    all_match = all(matches.values())
    both_open = old.gate["allowed"] and new.gate["allowed"]
    qualified = all_match and both_open
    disposition = "qualified" if qualified else "matched_blocked" if all_match else "mismatch"
    core = {
        "schema": _COMPARISON_SCHEMA,
        "dataset_id": old.dataset_id,
        "trade_date": old.trade_date,
        "old": old.to_dict(),
        "new": new.to_dict(),
        "matches": matches,
        "qualified": qualified,
        "disposition": disposition,
    }
    comparison_id = sha256_bytes(canonical_json(core).encode("utf-8"))
    return {**core, "comparison_id": comparison_id}


class ParallelStore:
    def __init__(self, root: Path, control_dir: Path | None = None,
                 calendar: TradingCalendar | None = None):
        self.root = Path(root).resolve()
        self.control = (Path(control_dir) if control_dir is not None
                        else self.root / "t_io" / "data_control" / "parallel")
        self.calendar = calendar or get_calendar()

    def record(self, old: ParallelObservation, new: ParallelObservation) -> dict:
        if not isinstance(old, ParallelObservation) or not isinstance(new, ParallelObservation):
            raise TypeError("parallel_record_requires_observations")
        # frozen dataclass 内的 dict 仍可能被调用方改写；落盘前重新过完整契约。
        old = ParallelObservation.from_dict(old.to_dict())
        new = ParallelObservation.from_dict(new.to_dict())
        payload = _comparison(old, new)
        day = self.calendar.require_trading_day(payload["trade_date"]).isoformat()
        dataset_id = payload["dataset_id"]
        lock = self._lock(dataset_id, day)
        if not lock.acquire():
            raise ParallelError(f"parallel_lock_busy:{dataset_id}:{day}")
        try:
            fp = self._comparison_path(dataset_id, day, payload["comparison_id"])
            if fp.exists():
                saved = self._read_comparison(fp)
                if canonical_json(saved) != canonical_json(payload):
                    raise ParallelError("parallel_comparison_collision")
            else:
                atomic_json(fp, payload)
            pointer = self._comparison_pointer(payload, fp)
            current = self._current_path(dataset_id, day)
            write_pointer = True
            if current.exists():
                try:
                    write_pointer = self._read_json(current) != pointer
                except ParallelError:
                    # 已固化的不可变 comparison 可修复损坏指针；修复前验收仍会闭锁。
                    write_pointer = True
            if write_pointer:
                atomic_json(current, pointer)
            return payload
        finally:
            lock.release()

    def record_failure(self, dataset_id: str, trade_date: str, error: BaseException | str) -> dict:
        """审计失败也切断该日旧资格，避免最新无法比较时沿用昨日成功结论。"""
        require_dataset_spec(dataset_id)
        day = self.calendar.require_trading_day(trade_date).isoformat()
        if isinstance(error, BaseException):
            message = f"{type(error).__name__}: {str(error)[:500]}"
        else:
            message = str(error)[:500]
        payload = {
            "schema": _ERROR_SCHEMA,
            "event_id": uuid.uuid4().hex,
            "dataset_id": dataset_id,
            "trade_date": day,
            "created_at": _now(),
            "error": message or "parallel_audit_failed",
        }
        lock = self._lock(dataset_id, day)
        if not lock.acquire():
            raise ParallelError(f"parallel_failure_lock_busy:{dataset_id}:{day}")
        try:
            fp = (self.control / "errors" / dataset_id / day / f"{payload['event_id']}.json")
            atomic_json(fp, payload)
            pointer = {"schema": 1, "kind": "audit_error", "dataset_id": dataset_id,
                       "trade_date": day, "event_id": payload["event_id"],
                       "path": self._relative(fp)}
            atomic_json(self._current_path(dataset_id, day), pointer)
            return payload
        finally:
            lock.release()

    def load_current(self, dataset_id: str, trade_date: str) -> dict:
        require_dataset_spec(dataset_id)
        day = _trade_date(trade_date)
        pointer = self._read_json(self._current_path(dataset_id, day))
        if (pointer.get("dataset_id") != dataset_id or pointer.get("trade_date") != day):
            raise ParallelError("parallel_pointer_identity_mismatch")
        kind = pointer.get("kind")
        if kind == "comparison":
            comparison_id = str(pointer.get("comparison_id") or "")
            fp = self._comparison_path(dataset_id, day, comparison_id)
            self._verify_pointer_path(pointer, fp)
            payload = self._read_comparison(fp)
            if payload["comparison_id"] != comparison_id:
                raise ParallelError("parallel_comparison_pointer_mismatch")
            return payload
        if kind == "audit_error":
            event_id = str(pointer.get("event_id") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", event_id):
                raise ParallelError("parallel_error_id_invalid")
            fp = self.control / "errors" / dataset_id / day / f"{event_id}.json"
            self._verify_pointer_path(pointer, fp)
            payload = self._read_json(fp)
            if (payload.get("schema") != _ERROR_SCHEMA
                    or payload.get("event_id") != event_id
                    or payload.get("dataset_id") != dataset_id
                    or payload.get("trade_date") != day):
                raise ParallelError("parallel_error_payload_mismatch")
            return {**payload, "kind": "audit_error", "disposition": "audit_error",
                    "qualified": False}
        raise ParallelError("parallel_pointer_kind_unknown")

    def evaluate_parallel(self, dataset_id: str, required_days: int = 5) -> dict:
        require_dataset_spec(dataset_id)
        required_days = int(required_days)
        if required_days < 5:
            raise ValueError("parallel_acceptance_requires_at_least_5_trading_days")
        current_dir = self.control / "current" / dataset_id
        qualified, blocked, mismatched, invalid, revoked, rows = [], [], [], [], [], {}
        for fp in sorted(current_dir.glob("*.json")) if current_dir.exists() else []:
            day = fp.stem
            try:
                self.calendar.require_trading_day(day)
                payload = self.load_current(dataset_id, day)
            except Exception as exc:
                invalid.append(day)
                rows[day] = {"disposition": "invalid", "qualified": False,
                             "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
                continue
            disposition = payload.get("disposition")
            rows[day] = {"disposition": disposition,
                         "qualified": payload.get("qualified") is True,
                         "comparison_id": payload.get("comparison_id"),
                         "matches": payload.get("matches")}
            if payload.get("qualified") is True:
                qualified.append(day)
            else:
                if disposition == "matched_blocked":
                    blocked.append(day)
                elif disposition == "audit_error":
                    invalid.append(day)
                else:
                    mismatched.append(day)
                if self._has_qualified_version(dataset_id, day):
                    revoked.append(day)
        reasons = []
        if len(qualified) < required_days:
            reasons.append(f"insufficient_qualified_days:{len(qualified)}/{required_days}")
        if mismatched:
            reasons.append("unresolved_mismatch_days:" + ",".join(mismatched))
        if invalid:
            reasons.append("invalid_parallel_days:" + ",".join(invalid))
        return {
            "schema": 1,
            "dataset_id": dataset_id,
            "required_trading_days": required_days,
            "qualified_days": qualified,
            "qualified_day_count": len(qualified),
            "matched_blocked_days": blocked,
            "mismatch_days": mismatched,
            "invalid_days": invalid,
            "revoked_days": revoked,
            "current_days": rows,
            "parallel_ready": not reasons,
            "reasons": reasons,
        }

    def evaluate_cutover(self, dataset_id: str, required_days: int = 5) -> dict:
        parallel = self.evaluate_parallel(dataset_id, required_days)
        try:
            drill = self.load_current_drill(dataset_id)
            drill_ok = drill.get("passed") is True and all(drill.get("checks", {}).values())
            drill_error = None
        except Exception as exc:
            drill, drill_ok = None, False
            drill_error = f"{type(exc).__name__}: {str(exc)[:300]}"
        reasons = list(parallel["reasons"])
        if not drill_ok:
            reasons.append("fault_drill_missing_or_failed"
                           + (f":{drill_error}" if drill_error else ""))
        return {"schema": 1, "dataset_id": dataset_id, "parallel": parallel,
                "fault_drill": drill, "cutover_ready": not reasons, "reasons": reasons}

    def evaluate_retirement(self, dataset_id: str, proof: RetirementProof | None,
                            required_days: int = 5) -> dict:
        cutover = self.evaluate_cutover(dataset_id, required_days)
        if proof is not None:
            if not isinstance(proof, RetirementProof):
                raise TypeError("retirement_proof_type_invalid")
            proof = RetirementProof(**proof.to_dict())
        reasons = list(cutover["reasons"])
        proof_errors = self._proof_errors(dataset_id, proof)
        reasons.extend(proof_errors)
        return {"schema": 1, "dataset_id": dataset_id, "cutover": cutover,
                "proof": proof.to_dict() if proof is not None else None,
                "proof_errors": proof_errors, "retirement_ready": not reasons,
                "reasons": reasons, "automatic_deletion_performed": False}

    def run_fault_drill(self, dataset_id: str, trade_date: str) -> dict:
        """在独立临时根目录用真实 SnapshotStore 演练；绝不接触生产数据根。"""
        require_dataset_spec(dataset_id)
        day = self.calendar.require_trading_day(trade_date).isoformat()
        try:
            checks, details = self._exercise_faults(day)
        except Exception as exc:
            checks = {"drill_completed": False}
            details = {"error": f"{type(exc).__name__}: {str(exc)[:500]}"}
        payload = {
            "schema": _DRILL_SCHEMA,
            "drill_id": uuid.uuid4().hex,
            "dataset_id": dataset_id,
            "trade_date": day,
            "created_at": _now(),
            "checks": checks,
            "details": details,
            "passed": bool(checks) and all(checks.values()),
            "isolated_temporary_root": True,
        }
        fp = self.control / "drills" / dataset_id / f"{payload['drill_id']}.json"
        atomic_json(fp, payload)
        pointer = {"schema": 1, "dataset_id": dataset_id, "drill_id": payload["drill_id"],
                   "sha256": sha256_bytes(canonical_json(payload).encode("utf-8")),
                   "path": self._relative(fp)}
        atomic_json(self.control / "current_drills" / f"{dataset_id}.json", pointer)
        return payload

    def load_current_drill(self, dataset_id: str) -> dict:
        require_dataset_spec(dataset_id)
        pointer = self._read_json(self.control / "current_drills" / f"{dataset_id}.json")
        drill_id = str(pointer.get("drill_id") or "")
        if pointer.get("dataset_id") != dataset_id or not re.fullmatch(r"[a-f0-9]{32}", drill_id):
            raise ParallelError("parallel_drill_pointer_invalid")
        fp = self.control / "drills" / dataset_id / f"{drill_id}.json"
        self._verify_pointer_path(pointer, fp)
        payload = self._read_json(fp)
        if (payload.get("schema") != _DRILL_SCHEMA or payload.get("drill_id") != drill_id
                or payload.get("dataset_id") != dataset_id
                or sha256_bytes(canonical_json(payload).encode("utf-8")) != pointer.get("sha256")):
            raise ParallelError("parallel_drill_payload_mismatch")
        return payload

    def _exercise_faults(self, day: str) -> tuple[dict, dict]:
        from unittest import mock
        import core.data_kernel.store as store_module

        work = self.control / "work"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="parallel-drill-", dir=work) as td:
            root = Path(td) / "workspace"
            root.mkdir()
            store = SnapshotStore(root)

            def parent_manifest(run_id: str, artifact: Path):
                return store.build_manifest(
                    dataset_id="market.index_eod", trade_date=day, run_id=run_id,
                    source="gm", artifact_paths=(artifact,),
                    quality_status=QualityStatus.READY, coverage=1.0,
                    checks={"target_date_valid": True}, params={"drill": run_id})

            fp1 = root / "data" / "input-v1.json"
            fp1.parent.mkdir(parents=True)
            fp1.write_text('{"value":1}', encoding="utf-8")
            v1 = store.publish(parent_manifest("input-v1", fp1))
            fp2 = root / "data" / "input-v2.json"
            fp2.write_text('{"value":2}', encoding="utf-8")
            v2 = store.publish(parent_manifest("input-v2", fp2))
            input_revision_changed = v1.revision != v2.revision
            current_before_crash = store.load_current("market.index_eod", day)

            fp3 = root / "data" / "input-v3.json"
            fp3.write_text('{"value":3}', encoding="utf-8")
            v3 = parent_manifest("input-v3", fp3)
            current_fp = store._current_path("market.index_eod", day)
            real_atomic = store_module.atomic_json

            def crash_at_pointer(path, payload):
                if Path(path) == current_fp:
                    raise OSError("drill_crash_before_current")
                return real_atomic(path, payload)

            crash_injected = False
            with mock.patch("core.data_kernel.store.atomic_json", side_effect=crash_at_pointer):
                try:
                    store.publish(v3)
                except OSError as exc:
                    crash_injected = "drill_crash_before_current" in str(exc)
            after_crash = store.load_current("market.index_eod", day)
            crash_preserved = (crash_injected
                               and after_crash.revision == current_before_crash.revision
                               and after_crash.sha256() == current_before_crash.sha256())

            child_fp = root / "data" / "derived.json"
            child_fp.write_text('{"derived":true}', encoding="utf-8")
            child = store.build_manifest(
                dataset_id="market.breadth", trade_date=day, run_id="derived-child",
                source="derived", artifact_paths=(child_fp,), inputs=(InputRef.from_manifest(v2),),
                quality_status=QualityStatus.READY, coverage=1.0,
                checks={"target_date_valid": True, "coverage_valid": True},
                params={"drill": "child"})
            store.publish(child)
            child_ready_before = store.resolve(DataRequirement("market.breadth", day)).allowed
            fp2.write_text('{"value":999}', encoding="utf-8")
            child_decision_after = store.resolve(DataRequirement("market.breadth", day))
            upstream_mutation_blocked = child_ready_before and not child_decision_after.allowed

            batch = DataBatch(dataset_id="market.quote.realtime",
                              requested=("600001", "600807"),
                              values={"600001": {"price": 11.0}}, source="tencent")
            partition = resolve_partitions(batch)
            partition_blocked = not partition.allowed and not partition.values

            checks = {
                "input_change_creates_revision": input_revision_changed,
                "crash_before_current_preserves_old": crash_preserved,
                "upstream_artifact_mutation_blocks": upstream_mutation_blocked,
                "partition_anomaly_default_blocks": partition_blocked,
            }
            details = {
                "old_revision": v1.revision,
                "new_revision": v2.revision,
                "current_after_crash": after_crash.revision,
                "unpublished_revision": v3.revision,
                "upstream_block_reasons": list(child_decision_after.reasons),
                "partition_blockers": list(partition.blockers),
                "isolated_partitions": sorted(partition.isolated),
            }
            return checks, details

    def _proof_errors(self, dataset_id: str, proof: RetirementProof | None) -> list[str]:
        if proof is None:
            return ["retirement_proof_missing"]
        if proof.dataset_id != dataset_id:
            return ["retirement_proof_dataset_mismatch"]
        from .access_registry import DATASET_ACCESS_REGISTRY
        access = DATASET_ACCESS_REGISTRY[dataset_id]
        errors = []
        expected_readers, actual_readers = set(access.consumers), set(proof.reader_evidence)
        expected_writers = set(access.legacy_write_paths)
        actual_writers = set(proof.legacy_writer_evidence)
        if expected_readers != actual_readers:
            errors.append("reader_evidence_coverage_mismatch:"
                          f"missing={sorted(expected_readers - actual_readers)},"
                          f"extra={sorted(actual_readers - expected_readers)}")
        if expected_writers != actual_writers:
            errors.append("legacy_writer_evidence_coverage_mismatch:"
                          f"missing={sorted(expected_writers - actual_writers)},"
                          f"extra={sorted(actual_writers - expected_writers)}")
        for name, row in sorted(proof.reader_evidence.items()):
            if row.get("switched") is not True:
                errors.append(f"production_reader_not_switched:{name}")
        for name, row in sorted(proof.legacy_writer_evidence.items()):
            if row.get("retired") is not True:
                errors.append(f"legacy_writer_not_retired:{name}")
        if not proof.date_idempotency_removed:
            errors.append("date_idempotency_not_removed")
        return errors

    def _has_qualified_version(self, dataset_id: str, day: str) -> bool:
        directory = self.control / "comparisons" / dataset_id / day
        for fp in directory.glob("*.json") if directory.exists() else []:
            try:
                if self._read_comparison(fp).get("qualified") is True:
                    return True
            except Exception:
                continue
        return False

    def _read_comparison(self, fp: Path) -> dict:
        payload = self._read_json(fp)
        try:
            expected = _comparison(ParallelObservation.from_dict(payload["old"]),
                                   ParallelObservation.from_dict(payload["new"]))
        except Exception as exc:
            raise ParallelError(f"parallel_comparison_contract_invalid:{exc}") from exc
        if canonical_json(payload) != canonical_json(expected):
            raise ParallelError("parallel_comparison_hash_or_content_mismatch")
        return payload

    def _comparison_pointer(self, payload: dict, fp: Path) -> dict:
        return {"schema": 1, "kind": "comparison",
                "dataset_id": payload["dataset_id"], "trade_date": payload["trade_date"],
                "comparison_id": payload["comparison_id"], "path": self._relative(fp)}

    def _comparison_path(self, dataset_id: str, day: str, comparison_id: str) -> Path:
        if not _HEX_64.fullmatch(comparison_id):
            raise ParallelError("parallel_comparison_id_invalid")
        return self.control / "comparisons" / dataset_id / day / f"{comparison_id}.json"

    def _current_path(self, dataset_id: str, day: str) -> Path:
        return self.control / "current" / dataset_id / f"{day}.json"

    def _lock(self, dataset_id: str, day: str) -> OSFileLock:
        return OSFileLock(self.control / "locks" / f"{dataset_id}.{day}.oslock", timeout=2.0)

    def _relative(self, fp: Path) -> str:
        return Path(fp).resolve().relative_to(self.root).as_posix()

    def _verify_pointer_path(self, pointer: dict, expected: Path) -> None:
        try:
            actual = (self.root / str(pointer["path"])).resolve()
            actual.relative_to(self.root)
        except Exception as exc:
            raise ParallelError("parallel_pointer_path_invalid") from exc
        if actual != Path(expected).resolve():
            raise ParallelError("parallel_pointer_path_mismatch")

    @staticmethod
    def _read_json(fp: Path) -> dict:
        try:
            payload = json.loads(Path(fp).read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("json_root_not_object")
            canonical_json(payload)
            return payload
        except Exception as exc:
            raise ParallelError(f"parallel_json_unavailable:{fp}:{exc}") from exc


def _eod_projection(report: dict) -> tuple[str, dict, dict, dict]:
    fingerprint = report.get("final_input_fingerprint") or report.get("input_fingerprint") or {}
    input_hash = str(fingerprint.get("sha256") or "")
    breadth = report.get("breadth") or {}
    metrics = {
        "run_id": report.get("run_id"),
        "status": report.get("status"),
        "data_status": report.get("data_status"),
        "inputs_stable": report.get("inputs_stable"),
        "breadth": {key: breadth.get(key) for key in
                    ("series_end", "includes_as_of", "coverage", "status")},
        "json_audit": report.get("json_audit") or {},
    }
    steps = report.get("steps") or []
    signals = {
        "sequence": list(report.get("sequence") or []),
        "step_status": {str(step.get("name")): step.get("status") for step in steps},
        "target_status": {str(step.get("name")): (step.get("detail") or {}).get("target_status")
                          for step in steps if isinstance(step.get("detail"), dict)
                          and "target_status" in step.get("detail", {})},
    }
    # 旧链 main 虽把 partial_na 当可展示结果，统一生产门禁并不放行；此处不得豁免。
    gate = {"allowed": report.get("status") == "succeeded",
            "status": report.get("status")}
    return input_hash, metrics, signals, gate


def record_eod_parallel(root: Path, trade_date: str) -> dict:
    """兼容报告与 current Manifest 的同 run 对比；不修改任何版本化产物。"""
    root, day = Path(root), _trade_date(trade_date)
    store = SnapshotStore(root)
    legacy = json.loads((root / "t_io" / "validation" / "eod_research_chain" /
                         f"chain_{day}.json").read_text(encoding="utf-8"))
    manifest = store.load_current("eod.research", day)
    report_artifacts = [a for a in manifest.artifacts if a.path.endswith("/report.json")]
    if len(report_artifacts) != 1:
        raise ParallelError("eod_manifest_report_artifact_not_unique")
    versioned = json.loads((root / report_artifacts[0].path).read_text(encoding="utf-8"))
    if legacy.get("data_revision") != manifest.revision:
        raise ParallelError("eod_legacy_current_revision_mismatch")
    old_hash, old_metrics, old_signals, old_gate = _eod_projection(legacy)
    new_hash, new_metrics, new_signals, _ = _eod_projection(versioned)
    decision = store.resolve(DataRequirement("eod.research", day))
    new_gate = {"allowed": decision.allowed, "status": versioned.get("status")}
    old = ParallelObservation("eod.research", day, old_hash, old_metrics,
                              old_signals, old_gate, str(legacy.get("data_revision") or ""))
    new = ParallelObservation("eod.research", day, new_hash, new_metrics,
                              new_signals, new_gate, manifest.revision)
    return ParallelStore(root).record(old, new)
