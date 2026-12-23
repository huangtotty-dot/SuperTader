# -*- coding: utf-8 -*-
"""EOD 研究数据链：已修复日线 → breadth → composite → 假说 → 可选板块入库。

只由今日行修复成功后的 breadth 完成回调自动触发。freshness 闸失败时停止后续步骤；
目标日分项缺失保留 NA，绝不拿上一日温度或旧假说结论补齐。板块简图是外部输入，
未提供 ``recap_file`` 时明确记为 not_requested，不自动改 watchlist。

所有报告写入 ``t_io/validation/eod_research_chain/``；本模块不发委托、不推飞书。
"""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
OUT_REL = Path("t_io") / "validation" / "eod_research_chain"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _read_json(fp: Path):
    with fp.open("r", encoding="utf-8") as f:
        return json.load(f)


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


def _shadow(as_of: str, root: Path):
    from core import h6_postpeak_shadow as shadow
    return shadow.create_eod_plans(as_of, root=root)


def _osc_accel_shadow(as_of: str, root: Path):
    from core import osc_accel_shadow as shadow
    return shadow.record_signal(as_of, root=root)


def _osc_fundamental_shadow(as_of: str, root: Path):
    """OSC 高候选日基本面过滤影子（2026-12-22 owner 批准，2026-12-23 起）。只读旁路。"""
    from core import osc_fundamental_shadow as shadow
    return shadow.record_and_settle(as_of, root=root)


def _osc_sentiment_entry_shadow(as_of: str, root: Path):
    """OSC 综合情绪冰点双臂及机会成本（2026-12-24 起）。只读旁路。"""
    from core import osc_sentiment_entry_shadow as shadow
    return shadow.record_and_settle(as_of, root=root)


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


def _osc_exit_eod(as_of: str, root: Path):
    """S0 盘后旁路补算；绝不覆盖 natural_bar 的正式自然样本。"""
    from core import osc_exit_shadow as shadow
    # 2026-12-23 工作包 C：按日期/版本进入独立目录；2026-12-21+ 写
    # eod_audit_prod_minus0p5，旧日期仍落 eod_audit（旧 legacy 归档不动）。
    out_dir = shadow.default_out_dir(str(root), trigger="eod_audit", date=as_of)
    return shadow.eod_audit(as_of, root=str(root), out_dir=str(out_dir))


def _osc_regime_eod(as_of: str, root: Path):
    """只读本地指数缓存，并继承同日真实 premarket 的 gate_enabled。"""
    from scripts import osc_decision_regime as regime
    return regime.run_eod(
        as_of, book_dir=str(root / "t_io" / "state" / "weak_strong_book"),
        gate_enabled=None, root=str(root))


def _persist_report(root: Path, report: dict) -> None:
    from scripts.ops.rebuild_composite_temp import atomic_json
    out_dir = root / OUT_REL
    atomic_json(out_dir / f"chain_{report['as_of']}.json", report)
    atomic_json(out_dir / "latest.json", report)


def _attempt_path(root: Path, day: str, run_id: str) -> Path:
    return root / OUT_REL / "attempts" / str(day) / f"{run_id}.json"


def _write_attempt(root: Path, report: dict) -> None:
    """每次尝试独立落盘，后续成功覆盖 chain/latest 后仍可还原此前阻断。"""
    from scripts.ops.rebuild_composite_temp import atomic_json
    try:
        payload = dict(report)
        payload.setdefault("error", None)
        atomic_json(_attempt_path(root, report["as_of"], report["run_id"]), payload)
    except Exception:
        pass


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
                      recap_file=None, apply_board=False, shadow_runner=None,
                      osc_exit_eod_runner=None, osc_regime_eod_runner=None,
                      osc_fundamental_shadow_runner=None,
                      osc_sentiment_entry_shadow_runner=None,
                      trigger=None, force=False) -> dict:
    """执行固定顺序链；任何异常都形成可审计报告，不把旧产物冒称为本轮成功。

    2026-12-22：同自然日已有成功产物时重复回调不再重跑/覆盖；每次真实尝试追加
    attempts/{date}/{run_id}.json；running 状态加日锁防并发覆盖。"""
    root = Path(root)
    day = str(as_of or "")[:10]
    callback_status = str((breadth_result or {}).get("status") or "manual_cache_validation")
    trigger = str(trigger or "manual_cache_validation")
    run_id = f"{datetime.now().strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:8]}"

    # 幂等：已成功/部分成功的当日最终产物直接复用；重复回调不重跑下游、不覆盖成新成功记录
    existing_fp = root / OUT_REL / f"chain_{day}.json"
    try:
        if (not force) and existing_fp.exists():
            existing = _read_json(existing_fp)
            if isinstance(existing, dict) and existing.get("status") in ("succeeded", "partial_na"):
                dup = {"schema": 1, "run_id": run_id, "trigger": trigger,
                       "callback_status": callback_status, "as_of": day,
                       "started_at": _now(), "finished_at": _now(),
                       "status": "duplicate_skipped", "data_status": existing.get("data_status"),
                       "reused_run_id": existing.get("run_id"),
                       "steps": [], "sequence": []}
                _write_attempt(root, dup)
                out = dict(existing)
                out["reused_existing_success"] = True
                return out
    except Exception:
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
    report = {"schema": 1, "run_id": run_id, "trigger": trigger,
              "callback_status": callback_status, "as_of": day,
              "started_at": _now(), "finished_at": None,
              "status": "running", "data_status": "pending",
              "breadth": {"series_end": fresh0.get("series_end"),
                          "includes_as_of": fresh0.get("includes_as_of"),
                          "coverage": fresh0.get("coverage"),
                          "status": fresh0.get("status"),
                          "callback_status": callback_status},
              "steps": [],
              "sequence": ["eod_cache", "breadth", "composite", "h6_shadow_plan",
                           "osc_accel_shadow", "osc_fundamental_shadow",
                           "osc_sentiment_entry_shadow", "osc_exit_eod_audit",
                           "osc_decision_regime_eod",
                           "hypothesis", "sector_ingest"]}
    steps = report["steps"]

    def finish(status):
        report["status"] = status
        report["finished_at"] = _now()
        if status == "blocked_stale":
            report["data_status"] = "blocked_stale"
        elif status == "failed":
            report["data_status"] = "failed"
        try:
            _write_attempt(root, report)
            _persist_report(root, report)
        finally:
            _stop_chain_heartbeat(hb)
            _release_chain_lock(lock_token)
        return report

    steps.append({"name": "eod_cache", "status": "succeeded", "at": _now(),
                  "detail": "breadth 仅可由今日行修复成功钩子包含当日；随后再核验落盘内容"})
    fresh = breadth_freshness(day, root)
    report["breadth"] = {"series_end": fresh.get("series_end"),
                         "includes_as_of": fresh.get("includes_as_of"),
                         "coverage": fresh.get("coverage"),
                         "status": fresh.get("status"),
                         "callback_status": callback_status}
    steps.append({"name": "breadth", "status": fresh["status"], "at": _now(),
                  "callback_status": callback_status, "detail": fresh})
    if callback_status not in ("ready", "manual_cache_validation") or fresh["status"] != "ready":
        report["error"] = "breadth_not_fresh"
        return finish("blocked_stale")

    try:
        comp = (composite_runner or _composite)(day, root)
        steps.append({"name": "composite", "status": comp.get("status", "ready"), "at": _now(),
                      "detail": {k: comp.get(k) for k in
                                 ("as_of", "target_status", "n_rows", "last", "series_sha256",
                                  "series_path", "meta_path")}})
    except Exception as e:
        steps.append({"name": "composite", "status": "failed", "at": _now(),
                      "error": f"{type(e).__name__}: {str(e)[:500]}"})
        report["error"] = "composite_failed"
        return finish("failed")

    # 只读旁路：no_action/异常均不改 composite/hypothesis 的既有最终状态。
    try:
        shadow = (shadow_runner or _shadow)(day, root)
        steps.append({"name": "h6_shadow_plan",
                      "status": str((shadow or {}).get("status") or "no_action"),
                      "at": _now(), "detail": shadow})
    except Exception as e:
        steps.append({"name": "h6_shadow_plan", "status": "failed", "at": _now(),
                      "error": f"{type(e).__name__}: {str(e)[:500]}",
                      "detail": "影子失败仅留痕，继续 hypothesis；不触交易/通知"})

    # 涨停家数加速影子（2026-12-08 owner）：只读旁路，同样失败仅留痕。
    try:
        accel = _osc_accel_shadow(day, root)
        steps.append({"name": "osc_accel_shadow",
                      "status": str((accel or {}).get("status") or "no_action"),
                      "at": _now(), "detail": accel})
    except Exception as e:
        steps.append({"name": "osc_accel_shadow", "status": "failed", "at": _now(),
                      "error": f"{type(e).__name__}: {str(e)[:500]}",
                      "detail": "涨停家数加速影子失败仅留痕，继续 hypothesis；不触交易/通知"})

    # 高候选日基本面过滤影子（2026-12-22 owner 批准，2026-12-23 起）：只读旁路。
    try:
        fund = (osc_fundamental_shadow_runner or _osc_fundamental_shadow)(day, root)
        steps.append({"name": "osc_fundamental_shadow",
                      "status": str((fund or {}).get("status") or "no_action"),
                      "at": _now(), "detail": fund})
    except Exception as e:
        steps.append({"name": "osc_fundamental_shadow", "status": "failed", "at": _now(),
                      "error": f"{type(e).__name__}: {str(e)[:500]}",
                      "detail": "基本面过滤影子失败仅留痕，继续 hypothesis；不触交易/通知"})

    # 综合情绪冰点双臂与机会成本（2026-12-24 起）：只读旁路，失败不改主链。
    try:
        sent = (osc_sentiment_entry_shadow_runner or _osc_sentiment_entry_shadow)(day, root)
        steps.append({"name": "osc_sentiment_entry_shadow",
                      "status": str((sent or {}).get("status") or "no_action"),
                      "at": _now(), "detail": sent})
    except Exception as e:
        steps.append({"name": "osc_sentiment_entry_shadow", "status": "failed", "at": _now(),
                      "error": f"{type(e).__name__}: {str(e)[:500]}",
                      "detail": "情绪冰点影子失败仅留痕，继续 hypothesis；不触交易/通知"})

    # S0 与 decision regime 均为盘后只读旁路；缺数/拒绝只留痕，不改主链状态。
    for name, runner, default_runner in (
            ("osc_exit_eod_audit", osc_exit_eod_runner, _osc_exit_eod),
            ("osc_decision_regime_eod", osc_regime_eod_runner, _osc_regime_eod)):
        try:
            result = (runner or default_runner)(day, root)
            status = str((result or {}).get("status") or "")
            if not status:
                status = "succeeded" if (result or {}).get("completed") else "no_action"
            steps.append({"name": name, "status": status,
                          "at": _now(), "detail": result})
        except Exception as e:
            steps.append({"name": name, "status": "failed", "at": _now(),
                          "error": f"{type(e).__name__}: {str(e)[:500]}",
                          "detail": "只读旁路失败仅留痕；不触交易/通知，不改主链结论"})

    try:
        hyp = (hypothesis_runner or _hypothesis)(day, root)
        steps.append({"name": "hypothesis", "status": hyp.get("status", "ready"), "at": _now(),
                      "detail": hyp})
    except Exception as e:
        steps.append({"name": "hypothesis", "status": "failed", "at": _now(),
                      "error": f"{type(e).__name__}: {str(e)[:500]}"})
        report["error"] = "hypothesis_failed"
        return finish("failed")

    if recap_file:
        try:
            sector = _sector_ingest(day, root, recap_file, apply_board)
            steps.append({"name": "sector_ingest", "status": sector["status"], "at": _now(),
                          "detail": sector})
        except Exception as e:
            steps.append({"name": "sector_ingest", "status": "failed", "at": _now(),
                          "error": f"{type(e).__name__}: {str(e)[:500]}"})
            report["error"] = "sector_ingest_failed"
            return finish("failed")
    else:
        steps.append({"name": "sector_ingest", "status": "not_requested", "at": _now(),
                      "detail": "未提供当日简图；不虚构入库，不改 watchlist"})

    target_states = [comp.get("target_status"), hyp.get("target_status")]
    has_na = any(v not in ("ready", "not_requested") for v in target_states)
    report["data_status"] = "partial_na" if has_na else "ready"
    return finish("partial_na" if has_na else "succeeded")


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
