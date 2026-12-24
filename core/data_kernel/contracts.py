# -*- coding: utf-8 -*-
"""数据产品、质量和版本的统一契约（零第三方依赖）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
from typing import Any

SCHEMA_VERSION = "data-manifest/v1"
_DATASET_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_REV_RE = re.compile(r"^[a-f0-9]{24}$")
_HEX_64_RE = re.compile(r"^[a-f0-9]{64}$")


class ContractError(ValueError):
    """数据契约不合法；调用方必须 fail-closed。"""


class Finality(str, Enum):
    FORMING = "forming"
    EOD_FINAL = "eod_final"
    REVISED = "revised"


class QualityStatus(str, Enum):
    READY = "ready"
    PARTIAL = "partial"
    STALE = "stale"
    MISSING = "missing"
    INVALID = "invalid"
    QUARANTINED = "quarantined"


class Consumption(str, Enum):
    ALLOW = "allow"
    DISPLAY_ONLY = "display_only"
    BLOCK = "block"


class NAReason(str, Enum):
    SOURCE_UNAVAILABLE = "source_unavailable"
    STALE = "stale"
    MISSING_PARTITION = "missing_partition"
    INVALID_SCHEMA = "invalid_schema"
    LOW_COVERAGE = "low_coverage"
    UPSTREAM_NOT_READY = "upstream_not_ready"
    NO_EVENT = "no_event"
    NOT_REQUESTED = "not_requested"
    NOT_RUN = "not_run"
    INSUFFICIENT_DATA = "insufficient_data"
    PARITY_FAILED = "parity_failed"
    CALENDAR_UNVERIFIED = "calendar_unverified"
    INTERNAL_ERROR = "internal_error"


def _day(value: Any, field_name: str = "trade_date") -> str:
    text = str(value or "")[:10]
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise ContractError(f"invalid_{field_name}:{value!r}") from exc
    return text


def _dataset(value: str) -> str:
    text = str(value or "")
    if not _DATASET_RE.fullmatch(text):
        raise ContractError(f"invalid_dataset_id:{text!r}")
    return text


def _enum(enum_type, value):
    return value if isinstance(value, enum_type) else enum_type(str(value))


def canonical_json(payload: Any) -> str:
    """跨进程稳定且严格的 JSON；NaN／Infinity 直接拒绝。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def params_fingerprint(params: Any) -> str:
    return sha256_bytes(canonical_json(params).encode("utf-8"))


@dataclass(frozen=True)
class SourcePolicy:
    allowed_sources: tuple[str, ...]
    allow_mixed: bool = False
    allow_stale_display: bool = True
    require_same_snapshot: bool = True

    def __post_init__(self):
        if not self.allowed_sources or not all(str(s).strip() for s in self.allowed_sources):
            raise ContractError("source_policy_requires_allowed_sources")


@dataclass(frozen=True)
class DatasetSpec:
    dataset_id: str
    partition_key: str
    source_policy: SourcePolicy
    finality: Finality = Finality.EOD_FINAL
    min_coverage: float = 1.0
    dependencies: tuple[str, ...] = ()
    required_checks: tuple[str, ...] = ()
    freshness_deadline: str | None = None

    def __post_init__(self):
        _dataset(self.dataset_id)
        object.__setattr__(self, "finality", _enum(Finality, self.finality))
        if not math.isfinite(float(self.min_coverage)) or not 0.0 <= float(self.min_coverage) <= 1.0:
            raise ContractError(f"invalid_min_coverage:{self.min_coverage}")
        for dep in self.dependencies:
            _dataset(dep)


@dataclass(frozen=True)
class DataRequirement:
    dataset_id: str
    trade_date: str
    finality: Finality = Finality.EOD_FINAL
    min_coverage: float = 1.0
    allow_partial: bool = False
    allowed_sources: tuple[str, ...] = ()
    required_checks: tuple[str, ...] = ()
    expected_revision: str | None = None

    def __post_init__(self):
        _dataset(self.dataset_id)
        object.__setattr__(self, "trade_date", _day(self.trade_date))
        object.__setattr__(self, "finality", _enum(Finality, self.finality))
        if not math.isfinite(float(self.min_coverage)) or not 0.0 <= float(self.min_coverage) <= 1.0:
            raise ContractError(f"invalid_required_coverage:{self.min_coverage}")


@dataclass(frozen=True)
class PartitionIssue:
    partition: str
    reason: NAReason
    detail: str = ""
    source: str | None = None
    retryable: bool = False

    def __post_init__(self):
        if not str(self.partition).strip():
            raise ContractError("partition_issue_requires_partition")
        object.__setattr__(self, "reason", _enum(NAReason, self.reason))

    def to_dict(self) -> dict:
        return {"partition": self.partition, "reason": self.reason.value,
                "detail": self.detail, "source": self.source,
                "retryable": bool(self.retryable)}

    @classmethod
    def from_dict(cls, value: dict):
        return cls(partition=str(value["partition"]), reason=NAReason(value["reason"]),
                   detail=str(value.get("detail") or ""), source=value.get("source"),
                   retryable=bool(value.get("retryable")))


@dataclass(frozen=True)
class Artifact:
    path: str
    sha256: str
    size_bytes: int

    def __post_init__(self):
        p = PurePosixPath(str(self.path).replace("\\", "/"))
        if p.is_absolute() or ".." in p.parts or not p.parts:
            raise ContractError(f"artifact_path_must_be_root_relative:{self.path}")
        object.__setattr__(self, "path", str(p))
        if not _HEX_64_RE.fullmatch(str(self.sha256)):
            raise ContractError(f"invalid_artifact_sha256:{self.path}")
        if int(self.size_bytes) < 0:
            raise ContractError(f"invalid_artifact_size:{self.path}")

    @classmethod
    def from_file(cls, root: Path, path: Path):
        root, path = Path(root).resolve(), Path(path).resolve()
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError as exc:
            raise ContractError(f"artifact_outside_workspace:{path}") from exc
        if not path.is_file():
            raise ContractError(f"artifact_missing:{rel}")
        return cls(path=rel, sha256=sha256_file(path), size_bytes=path.stat().st_size)

    def verify(self, root: Path) -> bool:
        path = Path(root).resolve() / self.path
        try:
            path.resolve().relative_to(Path(root).resolve())
            return (path.is_file() and path.stat().st_size == self.size_bytes
                    and sha256_file(path) == self.sha256)
        except (OSError, ValueError):
            return False

    def to_dict(self) -> dict:
        return {"path": self.path, "sha256": self.sha256,
                "size_bytes": int(self.size_bytes)}


@dataclass(frozen=True)
class InputRef:
    dataset_id: str
    trade_date: str
    revision: str
    manifest_sha256: str

    def __post_init__(self):
        _dataset(self.dataset_id)
        object.__setattr__(self, "trade_date", _day(self.trade_date))
        if not _REV_RE.fullmatch(self.revision) or not _HEX_64_RE.fullmatch(self.manifest_sha256):
            raise ContractError("invalid_input_reference")

    @classmethod
    def from_manifest(cls, manifest: "DataManifest"):
        return cls(dataset_id=manifest.dataset_id, trade_date=manifest.trade_date,
                   revision=manifest.revision, manifest_sha256=manifest.sha256())

    def to_dict(self) -> dict:
        return {"dataset_id": self.dataset_id, "trade_date": self.trade_date,
                "revision": self.revision, "manifest_sha256": self.manifest_sha256}


@dataclass(frozen=True)
class DataManifest:
    dataset_id: str
    trade_date: str
    data_end: str
    revision: str
    run_id: str
    run_key: str
    finality: Finality
    source: str
    source_adjustment: str | None
    params_hash: str
    code_version: str
    inputs: tuple[InputRef, ...] = ()
    artifacts: tuple[Artifact, ...] = ()
    quality_status: QualityStatus = QualityStatus.MISSING
    coverage: float = 0.0
    checks: dict[str, bool] = field(default_factory=dict)
    issues: tuple[PartitionIssue, ...] = ()
    created_at: str = ""
    schema: str = SCHEMA_VERSION

    def __post_init__(self):
        _dataset(self.dataset_id)
        object.__setattr__(self, "trade_date", _day(self.trade_date))
        object.__setattr__(self, "data_end", _day(self.data_end, "data_end"))
        object.__setattr__(self, "finality", _enum(Finality, self.finality))
        object.__setattr__(self, "quality_status", _enum(QualityStatus, self.quality_status))
        if self.schema != SCHEMA_VERSION:
            raise ContractError(f"unsupported_manifest_schema:{self.schema}")
        if not _REV_RE.fullmatch(self.revision) or not _HEX_64_RE.fullmatch(self.run_key):
            raise ContractError("invalid_revision_or_run_key")
        if not _HEX_64_RE.fullmatch(self.params_hash):
            raise ContractError("invalid_params_hash")
        if not self.run_id or not self.source or not self.code_version:
            raise ContractError("manifest_requires_run_source_and_code_version")
        if not math.isfinite(float(self.coverage)) or not 0.0 <= float(self.coverage) <= 1.0:
            raise ContractError(f"invalid_manifest_coverage:{self.coverage}")
        if not self.artifacts:
            raise ContractError("manifest_requires_artifacts")
        if not self.created_at:
            object.__setattr__(self, "created_at", datetime.now(timezone.utc).isoformat())
        for key, value in self.checks.items():
            if not str(key) or type(value) is not bool:
                raise ContractError(f"manifest_check_must_be_boolean:{key}")
        if self.quality_status == QualityStatus.READY:
            if not all(self.checks.values()):
                raise ContractError("ready_manifest_has_failed_check")
            blocking = [i for i in self.issues
                        if i.reason not in (NAReason.NO_EVENT, NAReason.NOT_REQUESTED)]
            if blocking:
                raise ContractError("ready_manifest_has_blocking_issues")

    def to_dict(self) -> dict:
        return {
            "schema": self.schema, "dataset_id": self.dataset_id,
            "trade_date": self.trade_date, "data_end": self.data_end,
            "revision": self.revision, "run_id": self.run_id, "run_key": self.run_key,
            "finality": self.finality.value, "source": self.source,
            "source_adjustment": self.source_adjustment,
            "params_hash": self.params_hash, "code_version": self.code_version,
            "inputs": [x.to_dict() for x in self.inputs],
            "artifacts": [x.to_dict() for x in self.artifacts],
            "quality_status": self.quality_status.value,
            "coverage": float(self.coverage), "checks": dict(self.checks),
            "issues": [x.to_dict() for x in self.issues], "created_at": self.created_at,
        }

    def sha256(self) -> str:
        return sha256_bytes(canonical_json(self.to_dict()).encode("utf-8"))

    @classmethod
    def from_dict(cls, value: dict):
        return cls(
            dataset_id=value["dataset_id"], trade_date=value["trade_date"],
            data_end=value["data_end"], revision=value["revision"],
            run_id=value["run_id"], run_key=value["run_key"],
            finality=Finality(value["finality"]), source=value["source"],
            source_adjustment=value.get("source_adjustment"),
            params_hash=value["params_hash"], code_version=value["code_version"],
            inputs=tuple(InputRef(**x) for x in value.get("inputs") or []),
            artifacts=tuple(Artifact(**x) for x in value.get("artifacts") or []),
            quality_status=QualityStatus(value["quality_status"]),
            coverage=float(value["coverage"]), checks=dict(value.get("checks") or {}),
            issues=tuple(PartitionIssue.from_dict(x) for x in value.get("issues") or []),
            created_at=str(value.get("created_at") or ""),
            schema=str(value.get("schema") or ""),
        )


def make_run_key(dataset_id: str, trade_date: str, params_hash: str,
                 code_version: str, inputs: tuple[InputRef, ...]) -> str:
    payload = {"dataset_id": dataset_id, "trade_date": _day(trade_date),
               "params_hash": params_hash, "code_version": code_version,
               "inputs": sorted((x.to_dict() for x in inputs),
                                key=lambda x: (x["dataset_id"], x["trade_date"], x["revision"]))}
    return sha256_bytes(canonical_json(payload).encode("utf-8"))


def make_revision(run_key: str, artifacts: tuple[Artifact, ...],
                  quality_status: QualityStatus, data_end: str) -> str:
    payload = {"run_key": run_key, "data_end": data_end,
               "quality_status": _enum(QualityStatus, quality_status).value,
               "artifacts": sorted((x.to_dict() for x in artifacts), key=lambda x: x["path"])}
    return sha256_bytes(canonical_json(payload).encode("utf-8"))[:24]
