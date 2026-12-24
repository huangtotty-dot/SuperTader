# -*- coding: utf-8 -*-
"""Manifest 版本存储：先发布不可变描述，再原子切换 current 指针。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import uuid

from .contracts import (Artifact, ContractError, DataManifest, DataRequirement,
                        Finality, InputRef, QualityStatus, canonical_json,
                        make_revision, make_run_key, params_fingerprint)
from .readiness import ReadyGate, ReadinessDecision
from .registry import require_dataset_spec
from core.os_file_lock import OSFileLock


class ManifestError(RuntimeError):
    pass


def atomic_json(path: Path, payload: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as f:
            f.write(canonical_json(payload))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


class SnapshotStore:
    """保存版本 Manifest 并验证外部产物 hash。

    第一阶段兼容现有文件位置：产物无需每天复制，但任何绕开流程的内容变化都会使
    旧 Manifest 失效。后续不可变文件迁移可复用同一接口。
    """
    def __init__(self, root: Path, control_dir: Path | None = None):
        self.root = Path(root).resolve()
        self.control = Path(control_dir) if control_dir else self.root / "t_io" / "data_control"
        self.gate = ReadyGate()

    def build_manifest(self, *, dataset_id: str, trade_date: str, data_end: str | None = None,
                       run_id: str, source: str, artifact_paths,
                       quality_status=QualityStatus.MISSING, coverage: float = 0.0,
                       checks=None, issues=(), inputs=(), params=None,
                       params_hash: str | None = None, code_version: str = "working-tree",
                       source_adjustment: str | None = None,
                       finality: Finality | None = None) -> DataManifest:
        spec = require_dataset_spec(dataset_id)
        inputs = tuple(inputs)
        for ref in inputs:
            if not isinstance(ref, InputRef):
                raise ContractError("inputs_must_be_InputRef")
        ph = params_hash or params_fingerprint(params or {})
        run_key = make_run_key(dataset_id, trade_date, ph, code_version, inputs)
        artifacts = tuple(Artifact.from_file(self.root, Path(p)) for p in artifact_paths)
        quality = QualityStatus(quality_status)
        revision = make_revision(run_key, artifacts, quality, data_end or trade_date)
        return DataManifest(
            dataset_id=dataset_id, trade_date=trade_date, data_end=data_end or trade_date,
            revision=revision, run_id=str(run_id), run_key=run_key,
            finality=finality or spec.finality, source=source,
            source_adjustment=source_adjustment, params_hash=ph,
            code_version=code_version, inputs=inputs, artifacts=artifacts,
            quality_status=quality, coverage=float(coverage), checks=dict(checks or {}),
            issues=tuple(issues))

    def publish(self, manifest: DataManifest) -> DataManifest:
        self._verify_manifest_tree(manifest)
        lock_path = (self.control / "locks" /
                     f"{manifest.dataset_id}.{manifest.trade_date}.publish.oslock")
        lock = OSFileLock(lock_path, timeout=0.0)
        if not lock.acquire():
            raise ManifestError(f"publish_lock_busy:{manifest.dataset_id}:{manifest.trade_date}")
        try:
            manifest_fp = self._manifest_path(manifest)
            if manifest_fp.exists():
                old = self._read_manifest(manifest_fp)
                if old.sha256() != manifest.sha256():
                    raise ManifestError(f"revision_collision:{manifest.revision}")
            else:
                atomic_json(manifest_fp, manifest.to_dict())
            current_fp = self._current_path(manifest.dataset_id, manifest.trade_date)
            pointer = {"schema": 1, "dataset_id": manifest.dataset_id,
                       "trade_date": manifest.trade_date, "revision": manifest.revision,
                       "manifest_sha256": manifest.sha256(),
                       "manifest_path": manifest_fp.relative_to(self.root).as_posix()}
            if current_fp.exists():
                try:
                    if json.loads(current_fp.read_text(encoding="utf-8")) == pointer:
                        return manifest
                except (OSError, ValueError):
                    pass
            atomic_json(current_fp, pointer)
            return manifest
        finally:
            lock.release()

    def load_current(self, dataset_id: str, trade_date: str,
                     verify_artifacts: bool = True) -> DataManifest:
        current_fp = self._current_path(dataset_id, trade_date)
        try:
            pointer = json.loads(current_fp.read_text(encoding="utf-8"))
            manifest_fp = self.root / pointer["manifest_path"]
            manifest = self._read_manifest(manifest_fp)
            if pointer.get("manifest_sha256") != manifest.sha256():
                raise ManifestError("manifest_pointer_hash_mismatch")
            if manifest.dataset_id != dataset_id or manifest.trade_date != trade_date:
                raise ManifestError("manifest_pointer_identity_mismatch")
            if verify_artifacts:
                self._verify_manifest_tree(manifest)
            return manifest
        except ManifestError:
            raise
        except Exception as exc:
            raise ManifestError(f"current_manifest_unavailable:{dataset_id}:{trade_date}:{exc}") from exc

    def resolve(self, requirement: DataRequirement) -> ReadinessDecision:
        try:
            manifest = self.load_current(requirement.dataset_id, requirement.trade_date)
        except Exception as exc:
            return self.gate.blocked(requirement.dataset_id, requirement.trade_date,
                                     f"manifest_unavailable:{type(exc).__name__}")
        return self.gate.evaluate(requirement, manifest)

    def _read_manifest(self, path: Path) -> DataManifest:
        try:
            return DataManifest.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
        except Exception as exc:
            raise ManifestError(f"manifest_invalid:{path}:{exc}") from exc

    def _verify_artifacts(self, manifest: DataManifest) -> None:
        bad = [a.path for a in manifest.artifacts if not a.verify(self.root)]
        if bad:
            raise ManifestError("artifact_hash_mismatch:" + ",".join(bad[:10]))

    def _verify_manifest_tree(self, manifest: DataManifest, _seen=None) -> None:
        """递归验证输入闭包；上游被改写时，下游旧版本同样立即失效。"""
        seen = set() if _seen is None else _seen
        identity = (manifest.dataset_id, manifest.trade_date, manifest.revision)
        if identity in seen:
            raise ManifestError("manifest_input_cycle:" + str(identity))
        seen.add(identity)
        self._verify_artifacts(manifest)
        for ref in manifest.inputs:
            fp = (self.control / "manifests" / ref.dataset_id / ref.trade_date /
                  ref.revision / "manifest.json")
            parent = self._read_manifest(fp)
            if parent.sha256() != ref.manifest_sha256:
                raise ManifestError("input_manifest_hash_mismatch:" + ref.dataset_id)
            self._verify_manifest_tree(parent, seen)
        seen.remove(identity)

    def _manifest_path(self, manifest: DataManifest) -> Path:
        return (self.control / "manifests" / manifest.dataset_id /
                manifest.trade_date / manifest.revision / "manifest.json")

    def _current_path(self, dataset_id: str, trade_date: str) -> Path:
        return self.control / "current" / dataset_id / f"{trade_date}.json"
