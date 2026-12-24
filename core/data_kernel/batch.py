# -*- coding: utf-8 -*-
"""带质量元数据的数据批次与通用分区隔离协议。

``DataBatch.values`` 可以保留陈旧兜底值，但陈旧／缺失分区绝不会因此进入
``eligible_values``。生产消费必须再经 :func:`resolve_partitions`；默认整批闭锁，
只有调用方显式允许部分批次、登记原因且隔离证明充分时才返回健康分区。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
from typing import Any

from .contracts import (Consumption, ContractError, NAReason, PartitionIssue,
                        QualityStatus, canonical_json)
from .registry import require_dataset_spec

BATCH_PARTITION = "__batch__"
DATA_BATCH_SCHEMA = "data-batch/v1"


@dataclass(frozen=True)
class DataBatch:
    """一次同源、同快照读取；缺失分区自动补 ``missing_partition`` 异常。"""

    dataset_id: str
    requested: tuple[str, ...]
    values: dict[str, Any]
    source: str
    issues: tuple[PartitionIssue, ...] = ()
    observed_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    schema: str = DATA_BATCH_SCHEMA

    def __post_init__(self):
        spec = require_dataset_spec(self.dataset_id)
        if self.source not in spec.source_policy.allowed_sources:
            raise ContractError(f"batch_source_not_allowed:{self.dataset_id}:{self.source}")
        if self.schema != DATA_BATCH_SCHEMA:
            raise ContractError(f"unsupported_batch_schema:{self.schema}")
        requested = tuple(str(x).strip() for x in (self.requested or ()))
        if any(not x or x == BATCH_PARTITION for x in requested):
            raise ContractError("batch_partition_invalid")
        if len(set(requested)) != len(requested):
            raise ContractError("batch_requested_contains_duplicates")
        try:
            values = dict(self.values or {})
        except Exception as exc:
            raise ContractError("batch_values_not_mapping") from exc
        if any(str(k) not in requested for k in values):
            raise ContractError("batch_contains_unrequested_values")
        values = {str(k): v for k, v in values.items()}
        issues = tuple(self.issues or ())
        if not all(isinstance(x, PartitionIssue) for x in issues):
            raise ContractError("batch_issues_must_be_PartitionIssue")
        known = set(requested) | {BATCH_PARTITION}
        if any(x.partition not in known for x in issues):
            raise ContractError("batch_issue_partition_not_requested")
        # 缺值不得无声消失；调用方若已知更精确原因，应先登记该分区异常。
        issued = {x.partition for x in issues}
        missing = tuple(PartitionIssue(
            partition=x, reason=NAReason.MISSING_PARTITION,
            detail="value_absent", source=self.source, retryable=True)
            for x in requested if x not in values and x not in issued)
        object.__setattr__(self, "requested", requested)
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "issues", issues + missing)
        object.__setattr__(self, "metadata", dict(self.metadata or {}))
        if not self.observed_at:
            object.__setattr__(self, "observed_at", datetime.now(timezone.utc).isoformat())
        try:
            canonical_json(self.metadata)  # NaN／Infinity 和不可序列化元数据在边界拒绝。
        except (TypeError, ValueError) as exc:
            raise ContractError("batch_metadata_not_strict_json") from exc

    @property
    def global_issues(self) -> tuple[PartitionIssue, ...]:
        return tuple(x for x in self.issues if x.partition == BATCH_PARTITION)

    def _issue_free_values(self) -> dict[str, Any]:
        blocked = {x.partition for x in self.issues if x.partition != BATCH_PARTITION}
        return {k: v for k, v in self.values.items() if k not in blocked}

    @property
    def eligible_values(self) -> dict[str, Any]:
        """仅作质量描述；生产放行仍以 ``resolve_partitions`` 为准。"""
        return {} if self.global_issues else self._issue_free_values()

    @property
    def coverage(self) -> float:
        if not self.requested:
            return 0.0 if self.global_issues else 1.0
        return len(self.eligible_values) / len(self.requested)

    @property
    def value_coverage(self) -> float:
        """原始值覆盖率；陈旧兜底也计入，绝不能冒充生产可用覆盖率。"""
        if not self.requested:
            return 0.0 if self.global_issues else 1.0
        return len(self.values) / len(self.requested)

    @property
    def quality_status(self) -> QualityStatus:
        if self.global_issues:
            return QualityStatus.INVALID
        if self.requested and not self.values:
            return QualityStatus.MISSING
        if self.issues:
            return QualityStatus.PARTIAL
        return QualityStatus.READY

    @property
    def consumption(self) -> Consumption:
        if self.quality_status == QualityStatus.READY:
            return Consumption.ALLOW
        return Consumption.DISPLAY_ONLY if self.values else Consumption.BLOCK

    def to_dict(self) -> dict:
        """质量留痕默认不复制大体积 values，只记录值所在分区。"""
        return {
            "schema": self.schema, "dataset_id": self.dataset_id,
            "source": self.source, "observed_at": self.observed_at,
            "requested": list(self.requested),
            "value_partitions": list(self.values),
            "eligible_partitions": list(self.eligible_values),
            "quality_status": self.quality_status.value,
            "consumption": self.consumption.value,
            "coverage": float(self.coverage),
            "value_coverage": float(self.value_coverage),
            "issues": [x.to_dict() for x in self.issues],
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class PartitionPolicy:
    """消费者隔离许可；``isolation_proofs=None`` 表示原因本身即协议证明。

    买侧这类需要独立重试／唯一目标行等额外证据的场景，必须传入已证明分区
    元组（空元组表示任何分区都不得隔离），不能仅靠原因白名单放行。
    """

    allow_partial: bool = False
    isolatable_reasons: tuple[NAReason, ...] = ()
    isolation_proofs: tuple[str, ...] | None = None
    min_coverage: float = 0.0
    min_eligible: int = 0

    def __post_init__(self):
        if type(self.allow_partial) is not bool:
            raise ContractError("partition_allow_partial_must_be_boolean")
        reasons = tuple(x if isinstance(x, NAReason) else NAReason(str(x))
                        for x in (self.isolatable_reasons or ()))
        object.__setattr__(self, "isolatable_reasons", reasons)
        if self.isolation_proofs is not None:
            proofs = tuple(str(x) for x in self.isolation_proofs)
            if len(set(proofs)) != len(proofs):
                raise ContractError("partition_isolation_proofs_contain_duplicates")
            object.__setattr__(self, "isolation_proofs", proofs)
        if not math.isfinite(float(self.min_coverage)) or not 0 <= float(self.min_coverage) <= 1:
            raise ContractError("partition_min_coverage_invalid")
        if isinstance(self.min_eligible, bool) or int(self.min_eligible) < 0:
            raise ContractError("partition_min_eligible_invalid")
        object.__setattr__(self, "min_eligible", int(self.min_eligible))


@dataclass(frozen=True)
class PartitionDecision:
    consumption: Consumption
    values: dict[str, Any]
    isolated: dict[str, tuple[PartitionIssue, ...]]
    blockers: tuple[str, ...]
    coverage: float
    complete: bool

    @property
    def allowed(self) -> bool:
        return self.consumption == Consumption.ALLOW

    @property
    def disposition(self) -> str:
        if not self.allowed:
            return "block"
        return "continue_complete" if self.complete else "continue_with_isolation"

    def to_dict(self) -> dict:
        return {
            "consumption": self.consumption.value, "allowed": self.allowed,
            "disposition": self.disposition,
            "eligible_partitions": sorted(self.values),
            "isolated": {k: [x.to_dict() for x in v]
                         for k, v in sorted(self.isolated.items())},
            "blockers": list(self.blockers), "coverage": float(self.coverage),
            "complete": bool(self.complete),
        }


def resolve_partitions(batch: DataBatch, policy: PartitionPolicy | None = None) -> PartitionDecision:
    """统一 fail-closed 分区裁决；任一分区失败不会掩盖其他阻断证据。"""
    if not isinstance(batch, DataBatch):
        raise ContractError("resolve_partitions_requires_DataBatch")
    policy = policy or PartitionPolicy()
    reasons = set(policy.isolatable_reasons)
    proofs = None if policy.isolation_proofs is None else set(policy.isolation_proofs)
    blockers, isolated = [], {}
    for issue in batch.issues:
        partition = issue.partition
        if partition == BATCH_PARTITION:
            blockers.append(f"batch:{issue.reason.value}:{issue.detail}")
        elif not policy.allow_partial:
            blockers.append(f"partial_not_allowed:{partition}:{issue.reason.value}")
        elif issue.reason not in reasons:
            blockers.append(f"isolation_not_allowed:{partition}:{issue.reason.value}")
        elif proofs is not None and partition not in proofs:
            blockers.append(f"isolation_unproven:{partition}:{issue.reason.value}")
        else:
            isolated.setdefault(partition, []).append(issue)
    blockers = list(dict.fromkeys(blockers))
    eligible = batch._issue_free_values()
    coverage = (len(eligible) / len(batch.requested)) if batch.requested else 1.0
    if not blockers:
        if batch.requested and not eligible:
            blockers.append("no_eligible_partitions")
        if coverage < float(policy.min_coverage):
            blockers.append(f"coverage_below_required:{coverage}<{policy.min_coverage}")
        if len(eligible) < policy.min_eligible:
            blockers.append(f"eligible_below_required:{len(eligible)}<{policy.min_eligible}")
    complete = not batch.issues and len(batch.values) == len(batch.requested)
    if blockers:
        return PartitionDecision(Consumption.BLOCK, {}, {}, tuple(blockers),
                                 float(coverage), complete)
    frozen = {k: tuple(v) for k, v in isolated.items()}
    return PartitionDecision(Consumption.ALLOW, dict(eligible), frozen, (),
                             float(coverage), complete)
