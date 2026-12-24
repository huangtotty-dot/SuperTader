# -*- coding: utf-8 -*-
"""统一数据消费门禁；程序成功不自动等于允许交易或调权。"""
from __future__ import annotations

from dataclasses import dataclass

from .contracts import (Consumption, DataManifest, DataRequirement, Finality,
                        QualityStatus)
from .registry import require_dataset_spec


@dataclass(frozen=True)
class ReadinessDecision:
    consumption: Consumption
    reasons: tuple[str, ...]
    dataset_id: str
    trade_date: str
    revision: str | None = None

    @property
    def allowed(self) -> bool:
        return self.consumption == Consumption.ALLOW

    @property
    def production_allowed(self) -> bool:
        return self.allowed

    def to_dict(self) -> dict:
        return {"consumption": self.consumption.value,
                "allowed": self.allowed, "reasons": list(self.reasons),
                "dataset_id": self.dataset_id, "trade_date": self.trade_date,
                "revision": self.revision}


class ReadyGate:
    def evaluate(self, requirement: DataRequirement, manifest: DataManifest | None,
                 extra_reasons=()) -> ReadinessDecision:
        reasons = [str(x) for x in extra_reasons if x]
        if manifest is None:
            reasons.append("manifest_missing")
            return self._decision(requirement, None, reasons)
        spec = require_dataset_spec(requirement.dataset_id)
        if manifest.dataset_id != requirement.dataset_id:
            reasons.append("dataset_mismatch")
        if manifest.trade_date != requirement.trade_date:
            reasons.append(f"trade_date_mismatch:{manifest.trade_date}!={requirement.trade_date}")
        if manifest.data_end != requirement.trade_date:
            reasons.append(f"stale_data_end:{manifest.data_end}!={requirement.trade_date}")
        if manifest.finality != requirement.finality:
            reasons.append(f"finality_mismatch:{manifest.finality.value}")
        if requirement.expected_revision and manifest.revision != requirement.expected_revision:
            reasons.append("revision_mismatch")
        if manifest.source not in spec.source_policy.allowed_sources:
            reasons.append(f"source_not_allowed:{manifest.source}")
        if requirement.allowed_sources and manifest.source not in requirement.allowed_sources:
            reasons.append(f"consumer_source_not_allowed:{manifest.source}")
        minimum = max(float(spec.min_coverage), float(requirement.min_coverage))
        if manifest.coverage < minimum:
            reasons.append(f"coverage_below_required:{manifest.coverage}<{minimum}")
        if manifest.quality_status == QualityStatus.PARTIAL and not requirement.allow_partial:
            reasons.append("partial_not_allowed")
        elif manifest.quality_status != QualityStatus.READY and not (
                manifest.quality_status == QualityStatus.PARTIAL and requirement.allow_partial):
            reasons.append(f"quality_not_ready:{manifest.quality_status.value}")
        for check in sorted(set(spec.required_checks + tuple(requirement.required_checks))):
            if manifest.checks.get(check) is not True:
                reasons.append(f"check_failed:{check}")
        for key, passed in sorted(manifest.checks.items()):
            if not passed:
                reasons.append(f"declared_check_failed:{key}")
        return self._decision(requirement, manifest, reasons)

    @staticmethod
    def blocked(dataset_id: str, trade_date: str, *reasons: str) -> ReadinessDecision:
        return ReadinessDecision(Consumption.BLOCK, tuple(reasons) or ("blocked",),
                                 dataset_id, trade_date)

    @staticmethod
    def _decision(requirement, manifest, reasons):
        reasons = tuple(dict.fromkeys(str(x) for x in reasons if x))
        return ReadinessDecision(
            Consumption.ALLOW if not reasons else Consumption.BLOCK,
            reasons, requirement.dataset_id, requirement.trade_date,
            manifest.revision if manifest is not None else None)


def project_ic_status(status: dict, decision: ReadinessDecision,
                      reason: str | None = None) -> dict:
    """把统一门禁投影到旧 IC 状态；旧文件不再是独立裁决真源。"""
    overall = status.setdefault("overall", {})
    if decision.production_allowed:
        for factor in (status.get("factors") or {}).values():
            if isinstance(factor, dict) and "candidate_weight_mult" in factor:
                factor["suggested_weight_mult"] = factor["candidate_weight_mult"]
        overall["production_weight_change_allowed"] = True
        overall["data_gate"] = decision.to_dict()
        return status
    for factor in (status.get("factors") or {}).values():
        if isinstance(factor, dict):
            factor["suggested_weight_mult"] = None
    alarm_now = list(overall.get("alarm_factors") or [])
    warn_now = list(overall.get("warn_factors") or [])
    overall["historical_alarm_factors"] = sorted(set(
        list(overall.get("historical_alarm_factors") or []) + alarm_now))
    overall["historical_warn_factors"] = sorted(set(
        list(overall.get("historical_warn_factors") or []) + warn_now))
    overall.update({"any_alarm": False, "alarm_factors": [], "warn_factors": [],
                    "production_weight_change_allowed": False,
                    "data_gate": decision.to_dict(),
                    "action": (reason or "统一数据门禁未通过") + "；禁止据此调整生产权重"})
    return status
