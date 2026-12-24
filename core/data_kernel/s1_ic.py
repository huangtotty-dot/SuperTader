# -*- coding: utf-8 -*-
"""S1 panel → scores → nav → IC 的同版本发布与生产调权授权。"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .contracts import (DataRequirement, InputRef, NAReason, PartitionIssue,
                        QualityStatus, sha256_bytes)
from .readiness import project_ic_status
from .store import SnapshotStore, atomic_json

NAV_NAME = "nav_s1_eq_N4_M8_H1_A.csv"


def _code_version(root: Path) -> str:
    rels = (
        "scripts/s1_data_update.py",
        "t_io/validation/factor_mining/ic_monitor.py",
        "t_io/validation/factor_mining/daily_selection_screen.py",
        "t_io/validation/factor_mining/ic_layer.py",
        "t_io/validation/factor_mining/s0_account/s0_prep.py",
        "t_io/validation/factor_mining/s0_account/s1_prep.py",
        "t_io/validation/factor_mining/s0_account/s1_sim.py",
    )
    h = hashlib.sha256()
    for rel in rels:
        h.update(rel.encode("utf-8"))
        fp = root / rel
        if fp.is_file():
            h.update(fp.read_bytes())
    return h.hexdigest()


def _quality(checks: dict[str, bool], stale: bool = False) -> QualityStatus:
    if all(checks.values()):
        return QualityStatus.READY
    return QualityStatus.STALE if stale else QualityStatus.INVALID


def _issues(checks: dict[str, bool]):
    out = []
    for name, ok in checks.items():
        if ok:
            continue
        reason = (NAReason.CALENDAR_UNVERIFIED if name == "calendar_verified" else
                  NAReason.STALE if name in ("panel_fresh", "scores_fresh", "nav_fresh",
                                             "gm_target_available") else
                  NAReason.PARITY_FAILED if name in ("scores_baseline_rows", "nav_parity") else
                  NAReason.UPSTREAM_NOT_READY)
        out.append(PartitionIssue(partition="trade_date", reason=reason,
                                  detail=f"check_failed:{name}", retryable=True))
    return tuple(out)


def publish_s1_ic_snapshot(*, root: Path, report: dict, status: dict, run_id: str,
                           scores_end: str, nav_end: str, code_version: str | None = None,
                           control_dir: Path | None = None) -> dict[str, Any]:
    """发布完整版本闭包并返回唯一调权裁决。

    失败版本也可发布用于审计，但其质量为 stale／invalid，建议权重必为 null。
    任何缺失或 hash 异常均显式抛出，由调用方保持旧生产门禁闭锁。
    """
    root = Path(root).resolve()
    store = SnapshotStore(root, control_dir=control_dir)
    code = code_version or _code_version(root)
    expected = str(status.get("expected_panel_end") or status.get("as_of") or "")[:10]
    panel_end = str(status.get("panel_end") or "")[:10]
    factor_end = str((report.get("factors") or {}).get("max_date") or "")[:10]
    scores_end, nav_end = str(scores_end or "")[:10], str(nav_end or "")[:10]
    if not expected:
        raise ValueError("ic_expected_panel_end_missing")

    completion = (report.get("fetch") or {}).get("completion") or {}
    total = int(completion.get("total_symbols") or 0)
    completed = int(completion.get("completed_symbols") or 0)
    coverage = min(1.0, max(0.0, completed / total)) if total > 0 else 0.0
    gm_latest = str((report.get("probe") or {}).get("gm_latest_eob") or "")[:10]
    verdict = (report.get("verify") or {}).get("verdict") or {}
    calendar_ok = bool((status.get("calendar") or {}).get("verified"))
    fetch_closed = bool(completion.get("complete")) and total > 0 and completed == total \
        and not completion.get("failed_symbols") \
        and not completion.get("unverified_nodata_symbols")
    panel_fresh = bool(panel_end and panel_end == factor_end == expected)
    scores_fresh = scores_end == expected
    nav_fresh = nav_end == expected
    scores_rows = bool(((report.get("verify") or {}).get("scores_check") or {})
                       .get("row_count_match"))
    nav_parity = bool(verdict.get("exact_pass") or verdict.get("practical_pass"))
    gm_available = bool(gm_latest and gm_latest >= expected)

    panel_dir = root / "t_io" / "validation" / "xsection" / "panel"
    shards = sorted((panel_dir / "shards").glob("shard_*.parquet"))
    if not shards:
        raise FileNotFoundError("S1 面板分片不存在，拒绝发布")
    factor_snapshot = Path((report.get("factors") or {}).get("snapshot") or "")
    results = root / "t_io" / "validation" / "factor_mining" / "s0_account" / "results"
    ic_out = root / "t_io" / "validation" / "factor_mining" / "results" / "ic_monitor"
    status_fp = ic_out / "monitor_status.json"
    panel_artifacts = shards + [panel_dir / "universe.parquet", factor_snapshot]
    scores_artifacts = [results / "scores.parquet", results / "pivots.pkl",
                        results / "s1_hygiene_mask.pkl"]
    nav_artifacts = [results / "s1_nav" / NAV_NAME, results / "s1_hygiene_daily.csv"]
    ic_base_artifacts = [ic_out / "ic_daily_h5.csv", ic_out / "roll60_ic.csv"]
    params = {"source_adjustment": "ADJUST_PREV", "baseline": (report.get("backup") or {}).get("cutoff"),
              "ic_params": status.get("params") or {}, "pipeline": "s1_ic/v1"}

    panel_checks = {"calendar_verified": calendar_ok, "panel_fresh": panel_fresh,
                    "fetch_closed": fetch_closed, "gm_target_available": gm_available}
    panel = store.build_manifest(
        dataset_id="xsection.panel", trade_date=expected, data_end=factor_end or panel_end,
        run_id=run_id, source="gm", source_adjustment="ADJUST_PREV",
        artifact_paths=panel_artifacts, quality_status=_quality(panel_checks, not panel_fresh),
        coverage=coverage, checks=panel_checks, issues=_issues(panel_checks),
        params=params, code_version=code)
    store.publish(panel)

    scores_checks = {"panel_fresh": panel_fresh, "scores_baseline_rows": scores_rows,
                     "scores_fresh": scores_fresh}
    scores = store.build_manifest(
        dataset_id="xsection.scores", trade_date=expected, data_end=scores_end,
        run_id=run_id, source="derived", artifact_paths=scores_artifacts,
        quality_status=_quality(scores_checks, not scores_fresh), coverage=coverage,
        checks=scores_checks, issues=_issues(scores_checks),
        inputs=(InputRef.from_manifest(panel),), params=params, code_version=code)
    store.publish(scores)

    nav_checks = {"nav_parity": nav_parity, "nav_fresh": nav_fresh}
    nav = store.build_manifest(
        dataset_id="xsection.nav", trade_date=expected, data_end=nav_end,
        run_id=run_id, source="derived", artifact_paths=nav_artifacts,
        quality_status=_quality(nav_checks, not nav_fresh), coverage=coverage,
        checks=nav_checks, issues=_issues(nav_checks),
        inputs=(InputRef.from_manifest(scores),), params=params, code_version=code)
    store.publish(nav)

    inputs = tuple(InputRef.from_manifest(x) for x in (panel, scores, nav))
    ic_checks = {"calendar_verified": calendar_ok, "panel_fresh": panel_fresh,
                 "fetch_closed": fetch_closed, "scores_baseline_rows": scores_rows,
                 "nav_parity": nav_parity, "scores_fresh": scores_fresh,
                 "nav_fresh": nav_fresh, "gm_target_available": gm_available,
                 "ic_status_ready": status.get("data_status") == "ready",
                 "ic_panel_match": panel_end == factor_end}
    quality = _quality(ic_checks, not panel_fresh)
    common = dict(dataset_id="ic.monitor", trade_date=expected, data_end=panel_end,
                  run_id=run_id, source="derived", quality_status=quality,
                  coverage=coverage, checks=ic_checks, issues=_issues(ic_checks),
                  inputs=inputs, params=params, code_version=code)
    candidate = store.build_manifest(artifact_paths=ic_base_artifacts, **common)
    requirement = DataRequirement("ic.monitor", expected)
    decision = store.gate.evaluate(requirement, candidate)

    projected = project_ic_status(dict(status), decision,
                                  "S1／IC 同版本数据门禁未通过：" + "、".join(decision.reasons[:6]))
    if not decision.allowed and projected.get("data_status") == "ready":
        projected["data_status"] = "data_gate_blocked"
    atomic_json(status_fp, projected)

    final = store.build_manifest(artifact_paths=ic_base_artifacts + [status_fp], **common)
    store.publish(final)
    final_decision = store.resolve(requirement)
    if final_decision.allowed != decision.allowed:
        raise RuntimeError("IC 最终门禁与候选门禁不一致，禁止调权")
    return {"allowed": final_decision.allowed, "decision": final_decision.to_dict(),
            "status": projected, "manifest": final,
            "revisions": {"panel": panel.revision, "scores": scores.revision,
                          "nav": nav.revision, "ic": final.revision}}
