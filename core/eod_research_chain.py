# -*- coding: utf-8 -*-
"""EOD 研究 DAG：已修复日线 → breadth → composite → 假说 → 可选板块入库。

breadth 完成回调和人工缓存校验都只是 DAG 触发器。节点显式声明依赖与关键性；
freshness 闸失败时阻断全部下游，composite 故障只阻断其依赖节点，独立影子审计仍可完成。
目标日分项缺失保留 NA，绝不拿上一日温度或旧假说结论补齐。板块简图是外部输入，
未提供 ``recap_file`` 时明确记为 not_requested，不自动改 watchlist。

所有报告写入 ``t_io/validation/eod_research_chain/``；本模块不发委托、不推飞书。
"""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime
import json
import math
from numbers import Real
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
OUT_REL = Path("t_io") / "validation" / "eod_research_chain"

# 指纹只覆盖真实上游，不把本链输出（composite、影子记录、最终报告）重新当输入。
# 日线与分钟缓存是宽度/合成温度等真实上游，不能只 hash breadth 就声称闭包完整。
_EOD_STATIC_INPUTS = (
    "t_io/cache/breadth_daily.json",
    "t_io/index_regime/e5_ths_cache.json",
    "t_io/cache/sentiment_local.json",
    "t_io/tdx/tdx_daily.parquet",
    "stock_hunter/watchlist_concept.json",
    "t_io/rotation/industry_map.csv",
    "t_io/state/sector_rotation_ma5/slot_ledger.json",
    "t_io/state/sector_rotation_ma5/scan_latest.json",
    "t_io/state/sector_rotation_ma5/pending.json",
)
_EOD_DAY_INPUTS = ()
_EOD_CODE_FILES = (
    "core/eod_research_chain.py",
    "core/data_kernel/dag.py",
    "scripts/ops/rebuild_composite_temp.py",
    "scripts/experiment/h_hypothesis_daily.py",
    "core/sector_rotation_tp20_shadow.py",
    "core/sector_rotation_strong_weak40_shadow.py",
)


def eod_dag():
    """核心主链与只读旁路的真实依赖；回调只是触发器，不再充当隐式编排器。"""
    from core.data_kernel.dag import DagNode, validate_dag
    return validate_dag((
        DagNode("eod_cache"),
        DagNode("breadth", ("eod_cache",)),
        DagNode("composite", ("breadth",)),
        DagNode("sector_rotation_tp20_shadow", ("breadth",), critical=False, group="shadow"),
        DagNode("sector_rotation_strong_weak40_shadow", ("breadth",), critical=False, group="shadow"),
        DagNode("hypothesis", ("composite",)),
        DagNode("sector_ingest", ("hypothesis",)),
    ))


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _read_json(fp: Path):
    with fp.open("r", encoding="utf-8") as f:
        return json.load(f)


def _eod_code_version() -> str:
    """代码根固定为实际工作区；临时数据 root 不会把代码版本洗成空版本。"""
    from core.data_kernel.contracts import canonical_json, sha256_bytes
    files = []
    for rel in _EOD_CODE_FILES:
        fp = ROOT / rel
        files.append({"path": rel, "present": fp.is_file(),
                      "sha256": sha256_bytes(fp.read_bytes()) if fp.is_file() else None})
    return sha256_bytes(canonical_json(files).encode("utf-8"))


def _eod_input_paths(day: str, root: Path, extra_paths=()) -> list[Path]:
    paths = {root / rel for rel in _EOD_STATIC_INPUTS}
    paths.update(root / rel.format(day=day) for rel in _EOD_DAY_INPUTS)
    for pattern in (
            "t_io/cache/daily_kline/*.json",
            "t_io/cache/tushare_mins/**/*",
            "t_io/cache/fundamental/eastmoney_yjbb/raw_*.json",
            "t_io/cache/fundamental/eastmoney_yjbb/yjbb_*.csv",
            "t_io/cache/fundamental/eastmoney_dividend/raw_*.json"):
        paths.update(fp for fp in root.glob(pattern) if fp.is_file())
    for fp in extra_paths:
        candidate = Path(fp).resolve()
        try:
            candidate.relative_to(root.resolve())
        except ValueError as exc:
            raise ValueError(f"eod_input_outside_workspace:{candidate}") from exc
        paths.add(candidate)
    return sorted(paths, key=lambda fp: fp.relative_to(root).as_posix())


def _eod_file_fingerprint(fp: Path, rel: str, bulk_index=None) -> dict:
    from core.data_kernel.contracts import canonical_json, sha256_bytes, sha256_file
    from core.data_kernel.fingerprint_cache import is_bulk_cache_path
    base = {"path": rel, "present": fp.is_file()}
    if not fp.is_file():
        return {**base, "sha256": None, "size_bytes": None, "normalization": None}
    # bulk 只允许原始字节哈希；其他输入始终完整读取。size/mtime 只用于索引定位，
    # 不参与版本摘要：纯时间字段变化不能凭空产生新 revision。
    if bulk_index is not None and is_bulk_cache_path(rel):
        digest, stat = bulk_index.hash_file(fp, rel)
        return {**base, "sha256": digest, "size_bytes": stat["size_bytes"],
                "normalization": None}
    before = fp.stat()
    # breadth 的 built_at 是构建/回调时间，不是市场数据；重建同一内容不得制造新输入版本。
    if rel == "t_io/cache/breadth_daily.json":
        payload = _read_json(fp)
        if isinstance(payload, dict):
            payload = {k: v for k, v in payload.items() if k != "built_at"}
        result = {**base, "sha256": sha256_bytes(canonical_json(payload).encode("utf-8")),
                  "normalization": "drop_top_level_built_at"}
    else:
        result = {**base, "sha256": sha256_file(fp), "normalization": None}
    after = fp.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError(f"fingerprint_input_changed_during_hash:{rel}")
    result["size_bytes"] = after.st_size
    return result


def eod_input_fingerprint(as_of: str, root=ROOT, extra_paths=(), exclude_paths=()) -> dict:
    """输入内容 + 代码版本的确定性指纹；trigger/run_id/回调状态均不参与。

    `exclude_paths`：可选相对路径/前缀排除（供双策略扫描门禁排除彼此的策略状态产物；
    EOD 研究链本身默认不排除）。
    """
    from core.data_kernel.contracts import canonical_json, sha256_bytes
    from core.data_kernel.fingerprint_cache import FileHashIndex
    root, day = Path(root).resolve(), str(as_of or "")[:10]
    paths = _eod_input_paths(day, root, extra_paths)
    excl = tuple(str(x).replace("\\", "/").strip("/") for x in (exclude_paths or ()) if str(x).strip())
    if excl:
        def _excluded(rel):
            return any(rel == e or rel.startswith(e + "/") for e in excl)
        paths = [fp for fp in paths
                 if not _excluded(fp.relative_to(root).as_posix())]
    # 性能索引损坏绝不影响真实数据判定；任何读取中的变化则 fail-closed。
    try:
        bulk_index = FileHashIndex(root)
    except Exception:
        bulk_index = None
    files = [_eod_file_fingerprint(fp, fp.relative_to(root).as_posix(), bulk_index)
             for fp in paths]
    if bulk_index is not None:
        bulk_index.flush(fp.relative_to(root).as_posix() for fp in paths)
    code_version = _eod_code_version()
    # 明确排除 size/mtime/索引统计；文件语义摘要与代码才是版本真源。
    versioned_files = [{k: row.get(k) for k in ("path", "present", "sha256", "normalization")}
                       for row in files]
    digest = sha256_bytes(canonical_json({"files": versioned_files, "code_version": code_version})
                          .encode("utf-8"))
    return {"sha256": digest, "code_version": code_version, "file_count": len(files),
            "files": files,
            "hash_index": ({"status": bulk_index.cache_status, **bulk_index.stats}
                           if bulk_index is not None else {"status": "unavailable"})}


def _public_input_fingerprint(snapshot: dict) -> dict:
    return {k: snapshot.get(k) for k in ("sha256", "code_version", "file_count")}


def breadth_freshness(as_of: str, root=ROOT) -> dict:
    """目标日必须与这次 EOD 构建完全对齐；旧序列/未来尾巴都不合格。"""
    root = Path(root)
    day = str(as_of or "")[:10]
    fp = root / "t_io" / "cache" / "breadth_daily.json"
    out = {"status": "stale", "data_status": "stale", "as_of": day,
           "path": str(fp), "reasons": [], "includes_as_of": None}
    reasons = out["reasons"]
    if len(day) != 10:
        reasons.append("invalid_as_of")
        return out
    try:
        payload = _read_json(fp)
    except (OSError, ValueError, TypeError) as e:
        reasons.append(f"cache_unreadable:{type(e).__name__}")
        return out
    series = payload.get("series") if isinstance(payload, dict) else None
    if not isinstance(series, dict):
        reasons.append("series_missing")
        return out
    if int(payload.get("schema") or 0) != 1:
        reasons.append("schema_mismatch")
    if str(payload.get("as_of") or "")[:10] != day:
        reasons.append("as_of_mismatch")
    if payload.get("includes_as_of") is not True:
        reasons.append("eod_include_flag_missing")
    dates = sorted(str(d)[:10] for d in series)
    end = dates[-1] if dates else None
    if end != day:
        reasons.append("series_end_mismatch")
    row = series.get(day)
    try:
        coverage = int(row[3])
        if coverage < 2000:
            reasons.append("coverage_below_2000")
    except (TypeError, ValueError, IndexError):
        coverage = None
        reasons.append("target_row_invalid")
    out.update({"built_at": payload.get("built_at"), "series_end": end,
                "coverage": coverage, "n_days": len(series)})
    out["includes_as_of"] = bool(payload.get("includes_as_of"))
    if not reasons:
        out.update({"status": "ready", "data_status": "ready"})
    return out


def _composite(as_of: str, root: Path):
    from scripts.ops import rebuild_composite_temp as rebuild
    return rebuild.rebuild(as_of=as_of, root=root, backup=False)


def _sector_rotation_tp20_shadow(as_of: str, root: Path):
    """板块轮动主策略 TP20 止盈前向影子（2026-12-28 起）。只读旁路，不改生产。"""
    from core import sector_rotation_tp20_shadow as shadow
    return shadow.record_day(as_of, root=root)


def _sector_rotation_strong_weak40_shadow(as_of: str, root: Path):
    """板块轮动强势区恢复弱过滤 strong_weak40 前向影子（2026-12-28 起）。只读旁路。"""
    from core import sector_rotation_strong_weak40_shadow as shadow
    return shadow.record_day(as_of, root=root)


def _hypothesis(as_of: str, root: Path):
    """先完成 composite，再运行原 MA5 假说臂；控制台证据和结构化结果同时落盘。"""
    from scripts.experiment import h_hypothesis_daily as H
    from scripts.ops.rebuild_composite_temp import atomic_json, file_version
    out_dir = root / "t_io" / "validation" / "hypothesis_daily"
    out_dir.mkdir(parents=True, exist_ok=True)
    log_fp = out_dir / f"h_hypothesis_{as_of}.log"
    with log_fp.open("w", encoding="utf-8") as log, redirect_stdout(log):
        result = H.run(as_of, root)
    if not isinstance(result, dict):
        raise RuntimeError("h_hypothesis_daily.run 未返回结构化结果")
    result["generated_at"] = _now()
    result["provenance"] = {
        "code": file_version(Path(H.__file__).resolve(), root),
        "inputs": {
            "ths_limit": file_version(root / "t_io" / "index_regime" / "e5_ths_cache.json", root),
            "local_limit": file_version(root / "t_io" / "cache" / "sentiment_local.json", root),
            "composite_meta": file_version(root / "t_io" / "index_regime" / "composite_temp.meta.json", root),
        },
        "as_of_rule": "sent/K线/收益均硬截断到 as_of；forming 排除；缺数保持 NA",
        "production_signal": False,
    }
    result_fp = out_dir / f"h_hypothesis_{as_of}.json"
    atomic_json(result_fp, result)
    return {"status": "ready", "as_of": as_of,
            "target_status": (result.get("sentiment") or {}).get("target_status", "unknown"),
            "series_end": (result.get("sentiment") or {}).get("series_end"),
            "result_path": str(result_fp), "log_path": str(log_fp)}


def _sector_ingest(as_of: str, root: Path, recap_file: str, apply_board: bool):
    """显式提供当日简图时才执行既有入库器；默认不改股票标签。"""
    source = Path(recap_file)
    raw = _read_json(source)
    source_date = str((raw or {}).get("date") or "")[:10]
    if source_date != as_of:
        raise RuntimeError(f"板块简图日期 {source_date or 'missing'} != {as_of}")
    script = root / "scripts" / "daily_recap_ingest.py"
    cmd = [sys.executable, str(script), "--file", str(source)]
    if apply_board:
        cmd.append("--apply")
    proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"daily_recap_ingest rc={proc.returncode}: {(proc.stderr or '')[-300:]}")
    return {"status": "ingested", "date": source_date, "apply_board": bool(apply_board),
            "source": str(source), "stdout_tail": (proc.stdout or "")[-500:]}


def _json_safe_failure_payload(value, path="$", paths=None):
    """非有限数只在失败审计载荷中转 null，并记录精确路径。"""
    if paths is None:
        paths = []
    if isinstance(value, Real) and not isinstance(value, (bool, int)):
        if not math.isfinite(float(value)):
            paths.append(path)
            return None
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe_failure_payload(v, f"{path}.{k}", paths)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_failure_payload(v, f"{path}[{i}]", paths)
                for i, v in enumerate(value)]
    return value


def _strict_final_report(report: dict) -> dict:
    """成功结果含 NaN/Inf 时降级为 failed，绝不清洗后冒充成功。"""
    paths = []
    payload = _json_safe_failure_payload(report, paths=paths)
    if not paths:
        return payload
    payload["json_audit"] = {"non_finite_paths": paths,
                             "encoding": "null_for_failure_audit"}
    if report.get("status") in ("succeeded", "partial_na"):
        payload["requested_status"] = report.get("status")
        payload["requested_data_status"] = report.get("data_status")
        payload["status"] = "failed"
        payload["data_status"] = "failed"
        payload["error"] = "non_finite_json_payload"
    return payload


def _persist_report(root: Path, report: dict) -> None:
    """兼容视图；不可变历史在 versions/，本文件不属于版本 Manifest 的产物。"""
    from scripts.ops.rebuild_composite_temp import atomic_json
    out_dir = root / OUT_REL
    atomic_json(out_dir / f"chain_{report['as_of']}.json", report)
    atomic_json(out_dir / "latest.json", report)


def _observe_parallel(root: Path, day: str) -> dict:
    from core.data_kernel.parallel import record_eod_parallel
    return record_eod_parallel(root, day)


def _observe_parallel_safely(root: Path, day: str) -> dict:
    """并行审计独立于官方 EOD 状态；失败必须留下审计错误并撤销当日资格。"""
    try:
        comparison = _observe_parallel(root, day)
        return {"status": "recorded", "comparison_id": comparison["comparison_id"],
                "disposition": comparison["disposition"]}
    except Exception as exc:
        try:
            from core.data_kernel.parallel import ParallelStore
            ParallelStore(root).record_failure("eod.research", day, exc)
        except Exception as audit_exc:
            import logging
            logging.getLogger(__name__).error(
                "EOD 并行审计及其失败留痕均失败：%s；%s", exc, audit_exc)
            return {"status": "failed", "error": str(exc)[:300],
                    "audit_error": str(audit_exc)[:300]}
        import logging
        logging.getLogger(__name__).warning("EOD 并行审计失败（官方状态不变）：%s", exc)
        return {"status": "failed", "error": str(exc)[:300]}


def _version_dir(root: Path, day: str, run_id: str) -> Path:
    return root / OUT_REL / "versions" / str(day) / str(run_id)


def _input_snapshot_diff(initial: dict, final: dict | None, error=None) -> dict:
    """按路径对齐前后文件；最终快照不可用时绝不拿初始值补齐。"""
    result = {"schema": 1, "status": "unavailable" if final is None else "captured",
              "error": error, "added": [], "removed": [], "hash_changed": [],
              "unchanged_count": 0, "change_count": None,
              "code_version_changed": None}
    if final is None:
        return result
    before = {row.get("path"): row for row in initial.get("files") or []
              if isinstance(row, dict) and row.get("path")}
    after = {row.get("path"): row for row in final.get("files") or []
             if isinstance(row, dict) and row.get("path")}
    for path in sorted(set(before) | set(after)):
        old, new = before.get(path), after.get(path)
        old_present = bool(old and old.get("present"))
        new_present = bool(new and new.get("present"))
        if new_present and not old_present:
            result["added"].append({"path": path, "before_sha256": None,
                                    "after_sha256": new.get("sha256")})
        elif old_present and not new_present:
            result["removed"].append({"path": path, "before_sha256": old.get("sha256"),
                                      "after_sha256": None})
        elif old_present and new_present and old.get("sha256") != new.get("sha256"):
            result["hash_changed"].append({"path": path, "before_sha256": old.get("sha256"),
                                           "after_sha256": new.get("sha256")})
        else:
            result["unchanged_count"] += 1
    result["change_count"] = sum(len(result[k]) for k in ("added", "removed", "hash_changed"))
    result["code_version_changed"] = initial.get("code_version") != final.get("code_version")
    return result


def _publish_versioned_report(root: Path, report: dict, input_snapshot: dict,
                              final_snapshot: dict | None):
    """先固化双输入快照、差异和报告，再切换 current；崩溃不破坏上一份完整版本。"""
    from core.data_kernel.contracts import NAReason, PartitionIssue, QualityStatus
    from core.data_kernel.store import SnapshotStore, atomic_json
    root = Path(root)
    version_dir = _version_dir(root, report["as_of"], report["run_id"])
    inputs_fp = version_dir / "inputs.json"
    final_inputs_fp = version_dir / "inputs_final.json"
    input_diff_fp = version_dir / "input_diff.json"
    report_fp = version_dir / "report.json"
    fingerprint_error = report.get("input_fingerprint_error")
    final_status = "unavailable" if final_snapshot is None else "captured"
    input_diff = _input_snapshot_diff(input_snapshot, final_snapshot, fingerprint_error)
    atomic_json(inputs_fp, {"as_of": report["as_of"], "status": "captured",
                            "snapshot_stage": "initial", "input": input_snapshot})
    atomic_json(final_inputs_fp, {"as_of": report["as_of"], "status": final_status,
                                  "snapshot_stage": "final", "input": final_snapshot,
                                  "error": fingerprint_error})
    atomic_json(input_diff_fp, {"as_of": report["as_of"], **input_diff})
    atomic_json(report_fp, report)

    status = report.get("status")
    breadth_ready = (report.get("breadth") or {}).get("status") == "ready"
    hypothesis = next((s for s in report.get("steps") or []
                       if s.get("name") == "hypothesis"), {})
    hypothesis_ready = (hypothesis.get("status") == "ready"
                        and (hypothesis.get("detail") or {}).get("target_status") == "ready")
    checks = {"breadth_ready": bool(breadth_ready),
              "hypothesis_ready": bool(hypothesis_ready),
              "inputs_stable": report.get("inputs_stable") is True,
              "strict_json_valid": not bool((report.get("json_audit") or {})
                                            .get("non_finite_paths"))}
    if status == "succeeded":
        quality = QualityStatus.READY
    elif status == "partial_na":
        quality = QualityStatus.PARTIAL
    elif status == "blocked_stale":
        quality = QualityStatus.STALE
    else:
        quality = QualityStatus.INVALID
    issues = ()
    if status == "partial_na":
        issues = (PartitionIssue(report["as_of"], NAReason.INSUFFICIENT_DATA,
                                 "partial_na", retryable=True),)
    elif status == "blocked_stale":
        issues = (PartitionIssue(report["as_of"], NAReason.STALE,
                                 str(report.get("error") or status), retryable=True),)
    elif status != "succeeded":
        issues = (PartitionIssue(report["as_of"], NAReason.INTERNAL_ERROR,
                                 str(report.get("error") or status), retryable=True),)
    fingerprint = report.get("input_fingerprint") or {}
    final_fingerprint = report.get("final_input_fingerprint") or {}
    store = SnapshotStore(root)
    manifest = store.build_manifest(
        dataset_id="eod.research", trade_date=report["as_of"],
        data_end=report["as_of"], run_id=report["run_id"], source="derived",
        artifact_paths=(inputs_fp, final_inputs_fp, input_diff_fp, report_fp),
        quality_status=quality, coverage=1.0 if breadth_ready else 0.0,
        checks=checks, issues=issues,
        params={"pipeline": "eod_research/v2",
                "input_sha256": fingerprint.get("sha256"),
                "final_input_sha256": final_fingerprint.get("sha256"),
                "run_params": report.get("run_params") or {}},
        code_version=str(fingerprint.get("code_version") or "unknown"))
    store.publish(manifest)
    return manifest


def _attempt_path(root: Path, day: str, run_id: str) -> Path:
    return root / OUT_REL / "attempts" / str(day) / f"{run_id}.json"


def _write_attempt(root: Path, report: dict) -> None:
    """每次尝试独立落盘；序列化/写盘失败必须显式暴露，不能静默抹掉故障。"""
    from scripts.ops.rebuild_composite_temp import atomic_json
    payload = dict(report)
    payload.setdefault("error", None)
    atomic_json(_attempt_path(root, report["as_of"], report["run_id"]), payload)


def _chain_lock_path(root: Path, day: str) -> Path:
    return root / OUT_REL / "locks" / f"{day}.lock"


def _chain_oslock_path(root: Path, day: str) -> Path:
    return root / OUT_REL / "locks" / f"{day}.oslock"


_CHAIN_LOCK_HEARTBEAT_SEC = 30.0
_CHAIN_LOCK_STALE_SEC = 180.0


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        import psutil
        return bool(psutil.pid_exists(pid))
    except Exception:
        if os.name == "nt":
            return False
        try:
            os.kill(pid, 0)
            return True
        except Exception:
            return False


def _read_lock_payload(fp: Path) -> dict:
    try:
        d = json.loads(Path(fp).read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    try:
        parts = Path(fp).read_text(encoding="utf-8").strip().split()
        if parts:
            return {"pid": int(parts[0]) if parts[0].isdigit() else None,
                    "run_id": parts[1] if len(parts) > 1 else None,
                    "heartbeat": float(parts[2]) if len(parts) > 2 else None}
    except Exception:
        pass
    return {}


def _write_json_atomic(path: Path, payload: dict) -> None:
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _acquire_chain_lock(root: Path, day: str, run_id: str, now=None):
    """返回持锁 token 或 None（OS 级文件锁 fail-closed）。

    活跃进程持锁（即使锁龄超过旧 600s 阈值、或心跳暂未更新）绝不抢占；
    pid 已死时两个进程并发回收也只有一个能拿到 OS 锁：绝不在拿 OS 锁前 unlink 逻辑锁。
    """
    import time as _time
    from core.os_file_lock import OSFileLock
    fp = _chain_lock_path(root, day)
    fp.parent.mkdir(parents=True, exist_ok=True)
    now = float(now if now is not None else _time.time())
    info = _read_lock_payload(fp)
    pid = info.get("pid") if info else None
    if pid and _pid_alive(pid):
        return None
    if not pid and fp.exists():
        try:
            if _time.time() - fp.stat().st_mtime <= _CHAIN_LOCK_STALE_SEC:
                return None
        except Exception:
            return None
    oslock = OSFileLock(_chain_oslock_path(root, day), timeout=0.0)
    if not oslock.acquire(0.0):
        return None
    try:
        info = _read_lock_payload(fp)
        pid = info.get("pid") if info else None
        if pid and _pid_alive(pid):
            oslock.release()
            return None
        if not pid and fp.exists():
            try:
                if _time.time() - fp.stat().st_mtime <= _CHAIN_LOCK_STALE_SEC:
                    oslock.release()
                    return None
            except Exception:
                oslock.release()
                return None
        payload = {"pid": os.getpid(), "run_id": run_id,
                   "created_at": now, "heartbeat": now}
        _write_json_atomic(fp, payload)
        return {"path": str(fp), "pid": os.getpid(), "run_id": run_id,
                "oslock": oslock}
    except Exception:
        try:
            oslock.release()
        except Exception:
            pass
        return None


def _start_chain_heartbeat(token: dict, interval=None):
    stop = threading.Event()
    iv = float(interval if interval is not None else _CHAIN_LOCK_HEARTBEAT_SEC)
    fp = Path(token["path"])

    def _loop():
        while not stop.wait(max(0.2, iv)):
            info = _read_lock_payload(fp)
            if (info.get("pid") != token["pid"]
                    or info.get("run_id") != token["run_id"]):
                break
            info["heartbeat"] = time.time()
            try:
                _write_json_atomic(fp, info)
            except Exception:
                pass

    th = threading.Thread(target=_loop, daemon=True, name="eod-chain-lock-hb")
    th.start()
    return stop, th


def _stop_chain_heartbeat(hb) -> None:
    if not hb:
        return
    stop, th = hb
    stop.set()
    try:
        th.join(timeout=1.0)
    except Exception:
        pass


def _release_chain_lock(token) -> None:
    """校验 pid+run_id 后释放逻辑锁，并释放 OS 级文件锁；兼容旧签名。"""
    try:
        if isinstance(token, (str, Path)):
            Path(token).unlink(missing_ok=True)
            return
        if not isinstance(token, dict):
            return
        fp = Path(token.get("path") or "")
        try:
            info = _read_lock_payload(fp)
            if info.get("pid") == token.get("pid") and info.get("run_id") == token.get("run_id"):
                fp.unlink(missing_ok=True)
        finally:
            oslock = token.get("oslock")
            if oslock is not None:
                try:
                    oslock.release()
                except Exception:
                    pass
    except Exception:
        pass


def waiting_state(as_of: str, root=ROOT) -> dict | None:
    """人工 CLI 用的只读等待判定：今日行修复或 breadth EOD 构建仍在跑时返回等待原因。"""
    import time as _time
    root = Path(root)
    day = str(as_of or "")[:10]
    try:
        from core.eod_tasks import _today_bar_repair_state
        if (_today_bar_repair_state.get("date") == day
                and _today_bar_repair_state.get("status") == "running"):
            return {"reason": "today_bar_repair_running", "date": day}
    except Exception:
        pass
    try:
        from core import breadth_daily as _bd
        if _bd._state.get("running") or _bd._state.get("eod_callbacks"):
            return {"reason": "breadth_eod_running", "date": day}
    except Exception:
        pass
    # 跨进程运行标记（eod_tasks / breadth_daily 写入，完成即删）
    try:
        rp = root / "t_io" / "logs" / f"repair_today_bar_{day.replace('-', '')}.running.json"
        if rp.exists() and _time.time() - rp.stat().st_mtime < 3600:
            return {"reason": "today_bar_repair_running_cross_process", "date": day}
    except Exception:
        pass
    try:
        fp = root / "t_io" / "cache" / "breadth_daily.json.running"
        if fp.exists() and _time.time() - fp.stat().st_mtime < 3600:
            return {"reason": "breadth_eod_running_cross_process", "date": day}
    except Exception:
        pass
    return None


def run_after_breadth(as_of: str, breadth_result=None, root=ROOT,
                      composite_runner=None, hypothesis_runner=None,
                      recap_file=None, apply_board=False,
                      sector_rotation_tp20_shadow_runner=None,
                      sector_rotation_strong_weak40_shadow_runner=None,
                      trigger=None, force=False) -> dict:
    """按显式 DAG 执行；任何异常都形成可审计报告，不把旧产物冒称为本轮成功。

    2026-12-24：只有全部真实上游与代码指纹相同才复用成功；晚到 decision、
    日线/分钟/财务缓存或代码变化都会形成新不可变版本。每次真实尝试仍追加 attempts。
    核心节点失败只阻断其下游，独立影子臂保留审计；自然样本不得被晚到输入回写。"""
    root = Path(root)
    day = str(as_of or "")[:10]
    callback_status = str((breadth_result or {}).get("status") or "manual_cache_validation")
    trigger = str(trigger or "manual_cache_validation")
    run_id = f"{datetime.now().strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:8]}"
    extra_inputs = (recap_file,) if recap_file else ()
    input_snapshot = eod_input_fingerprint(day, root, extra_paths=extra_inputs)

    # 同日同输入才跳过；旧格式没有指纹，必须升级重算，不能靠 status 永久垄断后续补数。
    existing_fp = root / OUT_REL / f"chain_{day}.json"
    try:
        if ((not force) and existing_fp.exists()
                and callback_status in ("ready", "manual_cache_validation")):
            existing = _read_json(existing_fp)
            old_input = existing.get("input_fingerprint") if isinstance(existing, dict) else {}
            old_input = old_input or {}
            same_input = (old_input.get("sha256") == input_snapshot["sha256"]
                          and old_input.get("code_version") == input_snapshot["code_version"])
            # current 可能已切到新 revision、兼容视图尚未落盘；此时 old_input 恰能
            # 等于新输入，但 existing 仍是旧报告，绝不能 duplicate 返回旧版本。
            from core.data_kernel.contracts import params_fingerprint
            from core.data_kernel.store import SnapshotStore
            current = SnapshotStore(root).load_current("eod.research", day)
            final_input = (existing.get("final_input_fingerprint") or old_input) if isinstance(existing, dict) else {}
            expected_params = params_fingerprint({
                "pipeline": "eod_research/v2",
                "input_sha256": old_input.get("sha256"),
                "final_input_sha256": final_input.get("sha256"),
                "run_params": existing.get("run_params") or {}})
            same_current = (current.revision == existing.get("data_revision")
                            and current.code_version == input_snapshot["code_version"]
                            and current.params_hash == expected_params) if isinstance(existing, dict) else False
            if (same_input and same_current
                    and existing.get("status") in ("succeeded", "partial_na")):
                dup = {"schema": 1, "run_id": run_id, "trigger": trigger,
                       "callback_status": callback_status, "as_of": day,
                       "started_at": _now(), "finished_at": _now(),
                       "status": "duplicate_skipped", "data_status": existing.get("data_status"),
                       "reused_run_id": existing.get("run_id"),
                       "input_fingerprint": _public_input_fingerprint(input_snapshot),
                       "steps": [], "sequence": []}
                _write_attempt(root, dup)
                out = dict(existing)
                out["reused_existing_success"] = True
                return out
    except Exception:
        # 损坏的兼容视图/current 指针不能阻断恢复；发布与最终写入仍严格报错。
        pass

    lock_token = _acquire_chain_lock(root, day, run_id)
    if lock_token is None:
        busy = {"schema": 1, "run_id": run_id, "trigger": trigger,
                "callback_status": callback_status, "as_of": day,
                "started_at": _now(), "finished_at": _now(),
                "status": "busy_concurrent_skipped", "data_status": "busy",
                "error": "chain_lock_busy", "steps": [], "sequence": []}
        _write_attempt(root, busy)
        return busy
    hb = _start_chain_heartbeat(lock_token)

    fresh0 = breadth_freshness(day, root)
    dag = eod_dag()
    report = {"schema": 2, "dag_schema": 1, "run_id": run_id, "trigger": trigger,
              "callback_status": callback_status, "as_of": day,
              "started_at": _now(), "finished_at": None,
              "status": "running", "data_status": "pending",
              "input_fingerprint": _public_input_fingerprint(input_snapshot),
              "input_snapshot_path": (_version_dir(root, day, run_id) / "inputs.json")
                                     .relative_to(root).as_posix(),
              "final_input_snapshot_path": (_version_dir(root, day, run_id) / "inputs_final.json")
                                           .relative_to(root).as_posix(),
              "input_diff_path": (_version_dir(root, day, run_id) / "input_diff.json")
                                 .relative_to(root).as_posix(),
              "run_params": {"apply_board": bool(apply_board),
                             "recap_provided": bool(recap_file)},
              "breadth": {"series_end": fresh0.get("series_end"),
                          "includes_as_of": fresh0.get("includes_as_of"),
                          "coverage": fresh0.get("coverage"),
                          "status": fresh0.get("status"),
                          "callback_status": callback_status},
              "steps": [],
              "sequence": [node.name for node in dag],
              "dag": [node.to_dict() for node in dag]}
    steps = report["steps"]

    def finish(status):
        nonlocal report
        try:
            report["status"] = status
            report["finished_at"] = _now()
            final_snapshot = None
            try:
                final_snapshot = eod_input_fingerprint(day, root, extra_paths=extra_inputs)
                stable = final_snapshot["sha256"] == input_snapshot["sha256"]
                report["final_input_snapshot_status"] = "captured"
            except Exception as exc:
                stable = False
                report["final_input_snapshot_status"] = "unavailable"
                report["input_fingerprint_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            report["final_input_fingerprint"] = _public_input_fingerprint(final_snapshot or {})
            report["inputs_stable"] = bool(stable)
            if not stable:
                report["requested_status"] = status
                report["requested_data_status"] = report.get("data_status")
                status = "failed"
                report["error"] = ("final_input_fingerprint_unavailable"
                                   if final_snapshot is None else "inputs_changed_during_run")
            report["status"] = status
            if status == "blocked_stale":
                report["data_status"] = "blocked_stale"
            elif status == "failed":
                report["data_status"] = "failed"
            report = _strict_final_report(report)
            unpublished = dict(report)
            unpublished["publication_status"] = "computed_unpublished"
            _write_attempt(root, unpublished)
            manifest = _publish_versioned_report(root, report, input_snapshot, final_snapshot)
            report["publication_status"] = "published"
            report["data_revision"] = manifest.revision
            _write_attempt(root, report)
            _persist_report(root, report)
            # 只在兼容视图与版本 Manifest 均已落盘后对比；审计不写回 report/artifact。
            _observe_parallel_safely(root, day)
            return report
        finally:
            _stop_chain_heartbeat(hb)
            _release_chain_lock(lock_token)

    def _sector():
        if recap_file:
            return _sector_ingest(day, root, recap_file, apply_board)
        return {"status": "not_requested",
                "detail": "未提供当日简图；不虚构入库，不改 watchlist"}

    handlers = {
        "eod_cache": lambda: {
            "status": "succeeded",
            "detail": "breadth 仅可由今日行修复成功钩子包含当日；随后再核验落盘内容"},
        "breadth": lambda: breadth_freshness(day, root),
        "composite": lambda: (composite_runner or _composite)(day, root),
        "sector_rotation_tp20_shadow": lambda: (
            sector_rotation_tp20_shadow_runner or _sector_rotation_tp20_shadow)(day, root),
        "sector_rotation_strong_weak40_shadow": lambda: (
            sector_rotation_strong_weak40_shadow_runner
            or _sector_rotation_strong_weak40_shadow)(day, root),
        "hypothesis": lambda: (hypothesis_runner or _hypothesis)(day, root),
        "sector_ingest": _sector,
    }
    from core.data_kernel.dag import dependency_blockers
    node_results = {}
    completed = set()
    terminal_status = None
    core_error_names = {"composite": "composite_failed",
                        "hypothesis": "hypothesis_failed",
                        "sector_ingest": "sector_ingest_failed"}

    for node in dag:
        name = node.name
        blockers = dependency_blockers(node, completed)
        if blockers:
            steps.append({"name": name, "status": "not_run", "at": _now(),
                          "reason": "dependency_not_ready", "blocked_by": list(blockers),
                          "critical": node.critical, "group": node.group})
            continue
        try:
            raw = handlers[name]()
            if raw is None:
                raw = {}
            if not isinstance(raw, dict):
                raise TypeError(f"{name}_runner_must_return_dict")
            node_results[name] = raw

            if name == "breadth":
                report["breadth"] = {"series_end": raw.get("series_end"),
                                     "includes_as_of": raw.get("includes_as_of"),
                                     "coverage": raw.get("coverage"),
                                     "status": raw.get("status"),
                                     "callback_status": callback_status}
                status = str(raw.get("status") or "stale")
                steps.append({"name": name, "status": status, "at": _now(),
                              "callback_status": callback_status, "detail": raw,
                              "critical": True, "group": node.group})
                callback_ready = callback_status in ("ready", "manual_cache_validation")
                if not callback_ready or status != "ready":
                    terminal_status = "blocked_stale"
                    report["error"] = "breadth_not_fresh"
                else:
                    completed.add(name)
                continue

            if name == "composite":
                status = str(raw.get("status") or "ready")
                detail = {k: raw.get(k) for k in
                          ("as_of", "target_status", "n_rows", "last", "series_sha256",
                           "series_path", "meta_path")}
            elif name == "sector_ingest":
                status = str(raw.get("status") or "not_requested")
                detail = raw if recap_file else raw.get("detail")
            else:
                status = str(raw.get("status") or
                             ("succeeded" if name == "eod_cache" else
                              "ready" if node.critical else "no_action"))
                detail = raw.get("detail") if name == "eod_cache" else raw

            if node.critical and status in ("failed", "error", "invalid"):
                raise RuntimeError(f"{name}_status:{status}")
            steps.append({"name": name, "status": status, "at": _now(), "detail": detail,
                          "critical": node.critical, "group": node.group})
            completed.add(name)
        except Exception as e:
            steps.append({"name": name, "status": "failed", "at": _now(),
                          "error": f"{type(e).__name__}: {str(e)[:500]}",
                          "detail": ("核心节点失败；仅阻断其下游" if node.critical else
                                     "只读旁路失败仅留痕；不触交易/通知，不改主链结论"),
                          "critical": node.critical, "group": node.group})
            if node.critical:
                if terminal_status is None:
                    terminal_status = "failed"
                if "error" not in report:
                    report["error"] = core_error_names.get(name, f"{name}_failed")

    if terminal_status is not None:
        return finish(terminal_status)

    comp = node_results["composite"]
    hyp = node_results["hypothesis"]
    target_states = [comp.get("target_status"), hyp.get("target_status")]
    has_na = any(v not in ("ready", "not_requested") for v in target_states)
    report["data_status"] = "partial_na" if has_na else "ready"
    return finish("partial_na" if has_na else "succeeded")


EOD_RETRYABLE_ERRORS = ("inputs_changed_during_run", "final_input_fingerprint_unavailable")


def _eod_retryable(report: dict) -> bool:
    if not isinstance(report, dict):
        return False
    return (report.get("status") == "failed"
            and str(report.get("error") or "") in EOD_RETRYABLE_ERRORS)


def wait_for_inputs_quiet(as_of: str, root=ROOT, *, quiet_sec: float = 30.0,
                          poll_sec: float = 2.0, max_wait_sec: float = 600.0,
                          now_fn=None, sleep_fn=None, fingerprint_fn=None,
                          waiting_fn=None) -> dict:
    """等待 EOD 输入写入静默：无 running 依赖任务，且输入指纹连续 quiet_sec 不变。"""
    root = Path(root)
    day = str(as_of or "")[:10]
    now_fn = now_fn or time.monotonic
    sleep_fn = sleep_fn or time.sleep
    fp_fn = fingerprint_fn or eod_input_fingerprint
    wait_fn = waiting_fn or waiting_state
    t0 = now_fn()
    last_hash = None
    quiet_since = None
    last_wait = None
    # F3 保守冷却：运行中依赖出现后，须连续 2 个干净轮询确认依赖消失，才允许重新取证；
    # 之后仍必须从第一张有效指纹起完整累计 quiet_sec（不放宽 running/quiet 语义）。
    settle_polls = 0
    while True:
        wait = wait_fn(day, root)
        if wait is not None:
            # F3：running 依赖出现即作废本轮全部静默证据（哈希与起点都清空）
            last_wait = wait
            last_hash = None
            quiet_since = None
            settle_polls = 2
        elif settle_polls > 0:
            settle_polls -= 1
        else:
            h = None
            fp_error = None
            try:
                snap = fp_fn(day, root, extra_paths=())
                if isinstance(snap, dict):
                    _h = snap.get("sha256")
                    if isinstance(_h, str) and _h:
                        h = _h
                    else:
                        fp_error = "fingerprint_missing_sha256"
                else:
                    fp_error = "fingerprint_result_not_dict"
            except Exception as exc:
                fp_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            if h is None:
                # F4：任何无有效指纹（异常/非 dict/缺 sha256）都让旧静默窗口失效
                last_hash = None
                quiet_since = None
                last_wait = {"reason": fp_error or "fingerprint_unavailable"}
            else:
                t = now_fn()
                if quiet_since is None or h != last_hash:
                    last_hash = h
                    quiet_since = t
                elif (t - quiet_since) >= float(quiet_sec):
                    return {"quiet": True, "as_of": day, "elapsed_sec": round(t - t0, 3),
                            "sha256": h, "wait_sec": float(quiet_sec)}
        now_t = now_fn()
        if now_t - t0 >= float(max_wait_sec):
            return {"quiet": False, "as_of": day, "reason": "max_wait_exceeded",
                    "elapsed_sec": round(now_t - t0, 3), "last_wait": last_wait,
                    "sha256": last_hash}
        sleep_fn(float(poll_sec))


def retry_after_failure(as_of: str, failed_report: dict, *, breadth_result=None,
                        root=ROOT, max_retries: int = 3, quiet_sec: float = 30.0,
                        poll_sec: float = 2.0, max_wait_sec: float = 600.0,
                        now_fn=None, sleep_fn=None, fingerprint_fn=None,
                        waiting_fn=None, **kwargs) -> dict:
    """失败（仅输入未稳定类）后等待写入静默并自然重试；重试必产生新 run_id。"""
    report = failed_report if isinstance(failed_report, dict) else {}
    attempts = [{"run_id": report.get("run_id"), "status": report.get("status"),
                 "error": report.get("error")}]
    retries = 0
    while _eod_retryable(report) and retries < int(max_retries):
        wait = wait_for_inputs_quiet(as_of, root, quiet_sec=quiet_sec, poll_sec=poll_sec,
                                     max_wait_sec=max_wait_sec, now_fn=now_fn,
                                     sleep_fn=sleep_fn, fingerprint_fn=fingerprint_fn,
                                     waiting_fn=waiting_fn)
        attempts.append({"wait": wait})
        if not wait.get("quiet"):
            break
        retries += 1
        trig = str(kwargs.pop("trigger", None) or report.get("trigger") or "manual_cache_validation")
        report = run_after_breadth(
            as_of, breadth_result=breadth_result, root=root,
            trigger=trig + ":quiet_retry_%d" % retries, **kwargs)
        attempts.append({"run_id": report.get("run_id"), "status": report.get("status"),
                         "data_status": report.get("data_status"),
                         "error": report.get("error")})
    out = dict(report)
    run_ids = [a.get("run_id") for a in attempts if isinstance(a, dict) and a.get("run_id")]
    out["retry_audit"] = {"attempts": attempts, "retries": retries,
                          "previous_failed_run_ids": run_ids[:-1] if len(run_ids) > 1 else []}
    return out


def run_after_breadth_with_quiet_retry(as_of: str, breadth_result=None, root=ROOT, *,
                                       max_retries: int = 3, quiet_sec: float = 30.0,
                                       poll_sec: float = 2.0, max_wait_sec: float = 600.0,
                                       now_fn=None, sleep_fn=None, fingerprint_fn=None,
                                       waiting_fn=None, **kwargs) -> dict:
    """自然回调/人工重试入口：先跑一次，若输入运行中变化则等静默后重试。"""
    report = run_after_breadth(as_of, breadth_result=breadth_result, root=root, **kwargs)
    if not _eod_retryable(report):
        if isinstance(report, dict):
            report = dict(report)
            report.setdefault("retry_audit", {"attempts": [
                {"run_id": report.get("run_id"), "status": report.get("status"),
                 "error": report.get("error")}], "retries": 0, "previous_failed_run_ids": []})
        return report
    retry_kwargs = dict(kwargs)
    retry_kwargs.pop("trigger", None)
    return retry_after_failure(
        as_of, report, breadth_result=breadth_result, root=root, max_retries=max_retries,
        quiet_sec=quiet_sec, poll_sec=poll_sec, max_wait_sec=max_wait_sec,
        now_fn=now_fn, sleep_fn=sleep_fn, fingerprint_fn=fingerprint_fn,
        waiting_fn=waiting_fn, trigger=kwargs.get("trigger"), **retry_kwargs)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", required=True)
    ap.add_argument("--recap-file", default=None, help="可选：当日板块简图 JSON，日期必须一致")
    ap.add_argument("--apply-board", action="store_true", help="显式允许既有入库器追加板块标签")
    args = ap.parse_args(argv)
    wait = waiting_state(args.date, ROOT)
    if wait is not None:
        print(json.dumps({"as_of": str(args.date)[:10], "status": "pending",
                          "waiting": True, **wait},
                         ensure_ascii=False, indent=1))
        return 0
    report = run_after_breadth(args.date, root=ROOT, recap_file=args.recap_file,
                               apply_board=args.apply_board, trigger="manual_cli")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report["status"] in ("succeeded", "partial_na") else 2


if __name__ == "__main__":
    raise SystemExit(main())
