# -*- coding: utf-8 -*-
"""S1 面板与 IC 日更 · 独立后台单飞调度器（2026-12-22）。

职责：
  · 独立后台进程入口（`scripts/s1_daily_runner.py`）：单飞锁 + 日志 + 状态文件，
    启动 `scripts/s1_data_update.py all` 子进程并等待真实退出；
  · 只有 **退出码==0 且最终 panel_end==预期交易日 且 IC monitor data_status==ready**
    才记成功——子进程启动不等于成功；
  · 失败时保持 IC 闭锁（production_weight_change_allowed=false）并进入退避重试；
  · 手工 `s1_data_update.py all` 与自动 runner 互斥（共享 `_incr/*.lock`）；
  · 主循环钩子 `maybe_start_daily_update(now)` 只做轻量检查 + 启动独立后台进程，
    绝不在 GUI / js_api / scan_once 调用线程同步执行全量 S1。

状态文件：`t_io/validation/xsection/panel/_incr/daily_runner_state.json`
日志：`t_io/logs/s1_daily_YYYYMMDD.log`
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INCR_REL = Path("t_io") / "validation" / "xsection" / "panel" / "_incr"
LOG_REL = Path("t_io") / "logs"
USER_PY = r"C:/Users/Lenovo/AppData/Local/Programs/Python/Python311/python.exe"
DEFAULT_BACKOFF = 1800
_lock = threading.Lock()
_last_spawn = {"date": "", "ts": 0.0}


def _incr(root):
    return Path(root) / INCR_REL


def _state_path(root):
    return _incr(root) / "daily_runner_state.json"


def _read_json(fp, default=None):
    try:
        p = json.loads(Path(fp).read_text(encoding="utf-8"))
        return p if isinstance(p, dict) else (default if default is not None else {})
    except Exception:
        return default if default is not None else {}


def _atomic_write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str),
                   encoding="utf-8")
    os.replace(tmp, path)


def _now_s():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def pid_alive(pid) -> bool:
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


def _lock_alive(fp):
    info = _read_json(fp, {})
    return info if (info and pid_alive(info.get("pid"))) else None


def expected_panel_end(root=ROOT, today=None) -> str:
    """最近已完成交易日：与 ic_monitor.resolve_as_of 同口径的本地指数日历。"""
    import pandas as pd
    d = pd.Timestamp(today).normalize() if today is not None else pd.Timestamp.now().normalize()
    today_s = str(d.date())
    base = Path(root) / "t_io" / "cache" / "daily_kline"
    candidates = []
    for idx in ("sh000300", "sh000001"):
        payload = _read_json(base / f"index_{idx}.json", {})
        rows = payload.get("rows") or []
        if not rows:
            continue
        forming = {str(x)[:10] for x in (payload.get("forming") or [])}
        vr = payload.get("eod_verified") or []
        if isinstance(vr, dict):
            verified = {str(k)[:10] for k, v in vr.items() if v}
        else:
            verified = {str(x)[:10] for x in vr}
        for r in reversed(rows):
            day = str((r or {}).get("date") or "")[:10]
            if not day:
                continue
            try:
                ts = pd.Timestamp(day)
            except Exception:
                continue
            if ts > d or day in forming:
                continue
            if day == today_s and day not in verified:
                continue
            try:
                if float((r or {}).get("close") or 0) <= 0:
                    continue
            except Exception:
                continue
            candidates.append(ts)
            break
    if candidates:
        return str(max(candidates).date())
    fb = d
    while fb.weekday() >= 5:
        fb -= pd.Timedelta(days=1)
    return str(fb.date())


def panel_end_date(root=ROOT):
    """读取实际 scores 面板最大日期；不可得返回 None（不得拿备份目录名冒充）。"""
    root = Path(root)
    import pandas as pd
    fp = root / "t_io" / "validation" / "factor_mining" / "s0_account" / "results" / "scores.parquet"
    try:
        if fp.exists():
            d = pd.read_parquet(fp, columns=["date"])["date"]
            if len(d):
                return str(pd.to_datetime(d.max()).date())
    except Exception:
        pass
    rep = _read_json(root / "t_io" / "validation" / "xsection" / "panel" / "_incr" /
                     "update_report.json", {})
    md = ((rep.get("factors") or {}).get("max_date") if isinstance(rep, dict) else None)
    if md:
        return str(md)[:10]
    return None


def ic_status(root=ROOT) -> dict:
    fp = Path(root) / "t_io" / "validation" / "factor_mining" / "results" / "ic_monitor" / "monitor_status.json"
    return _read_json(fp, {})


def block_ic(root=ROOT, reason="s1 日更失败", as_of=None):
    """失败时保持 IC 闭锁：禁止调权，清空 suggested_weight_mult。"""
    fp = Path(root) / "t_io" / "validation" / "factor_mining" / "results" / "ic_monitor" / "monitor_status.json"
    status = _read_json(fp, {})
    status["generated_at"] = _now_s()
    status["data_status"] = "s1_daily_failed"
    if as_of:
        status["as_of"] = str(as_of)[:10]
    for factor in (status.get("factors") or {}).values():
        if isinstance(factor, dict):
            factor["suggested_weight_mult"] = None
    overall = status.setdefault("overall", {})
    overall.update({"any_alarm": False, "alarm_factors": [], "warn_factors": [],
                    "production_weight_change_allowed": False,
                    "action": f"{reason}；禁止据此调整生产权重"})
    try:
        _atomic_write(fp, status)
    except Exception:
        pass
    return status


def _release_lock(fp):
    try:
        Path(fp).unlink(missing_ok=True)
    except Exception:
        pass


def _acquire_runner_lock(incr, day: str):
    """OS 级 runner 单飞锁（fail-closed）：活跃逻辑锁或 OS 锁被占则返回 None。"""
    from core.os_file_lock import OSFileLock
    incr = Path(incr)
    lock_fp = incr / "s1_daily_runner.lock"
    oslock_path = incr / "s1_daily_runner.oslock"
    alive = _lock_alive(lock_fp)
    if alive:
        return None
    if lock_fp.exists():
        info0 = _read_json(lock_fp, {})
        if info0 and not info0.get("pid"):
            try:
                if time.time() - lock_fp.stat().st_mtime <= 120.0:
                    return None
            except Exception:
                return None
    oslock = OSFileLock(oslock_path, timeout=0.0)
    if not oslock.acquire(0.0):
        return None
    try:
        info = _read_json(lock_fp, {}) if lock_fp.exists() else {}
        pid = info.get("pid") if isinstance(info, dict) else None
        if pid and pid_alive(pid):
            oslock.release()
            return None
        token = f"{os.getpid()}:{time.time_ns()}"
        _atomic_write(lock_fp, {"pid": os.getpid(), "date": str(day),
                                "started_at": _now_s(), "token": token})
        return {"path": str(lock_fp), "pid": os.getpid(), "token": token,
                "oslock": oslock}
    except Exception:
        try:
            oslock.release()
        except Exception:
            pass
        return None


def _release_runner_lock(token) -> None:
    if not isinstance(token, dict):
        return
    try:
        fp = Path(token.get("path") or "")
        info = _read_json(fp, {}) if fp.exists() else {}
        if isinstance(info, dict) and info.get("token") == token.get("token"):
            fp.unlink(missing_ok=True)
    except Exception:
        pass
    finally:
        try:
            if token.get("oslock") is not None:
                token["oslock"].release()
        except Exception:
            pass


def _default_popen(args, **kwargs):
    return subprocess.Popen(args, **kwargs)


def run_daily_update(root=ROOT, as_of=None, python_exe=None, backoff_sec=DEFAULT_BACKOFF,
                     now_ts=None, popen_fn=None, block_fn=None) -> dict:
    """单飞执行一次 S1 日更（脚本 `scripts/s1_daily_runner.py` 调用；阻塞等待子进程）。"""
    root = Path(root)
    now_ts = float(now_ts if now_ts is not None else time.time())
    day = str(as_of)[:10] if as_of else expected_panel_end(root)
    incr = _incr(root)
    incr.mkdir(parents=True, exist_ok=True)
    state = _read_json(_state_path(root), {})
    cur_panel = panel_end_date(root)
    ic0 = ic_status(root)
    if cur_panel and cur_panel >= day and ic0.get("data_status") == "ready" \
            and ic0.get("panel_end") == day:
        if state.get("date") != day or state.get("status") != "succeeded":
            state = {"schema": 1, "date": day, "status": "up_to_date",
                     "pid": os.getpid(), "child_pid": None, "exit_code": 0,
                     "panel_end": cur_panel, "expected_panel_end": day,
                     "started_at": _now_s(), "finished_at": _now_s(),
                     "error": None, "attempts": 0, "next_try": None,
                     "log_path": None, "ic_status": ic0.get("data_status")}
            _atomic_write(_state_path(root), state)
        return {"status": "up_to_date", "date": day, "panel_end": cur_panel}

    token = _acquire_runner_lock(incr, day)
    if token is None:
        alive = _lock_alive(incr / "s1_daily_runner.lock")
        return {"status": "already_running", "date": day,
                "pid": (alive or {}).get("pid")}

    try:
        upd = incr / "s1_update.lock"
        uinfo = _lock_alive(upd)
        if uinfo and int(uinfo.get("pid") or 0) != os.getpid():
            return {"status": "manual_update_running", "date": day, "pid": uinfo.get("pid")}
        if (state.get("date") == day and state.get("status") == "failed"
                and float(state.get("next_try") or 0) > now_ts):
            return {"status": "backoff", "date": day,
                    "next_try": state.get("next_try"),
                    "attempts": state.get("attempts", 0),
                    "error": state.get("error")}
        attempts = int(state.get("attempts") or 0) + 1 if state.get("date") == day else 1
        exe = python_exe or USER_PY
        log_dir = root / LOG_REL
        log_dir.mkdir(parents=True, exist_ok=True)
        log_fp = log_dir / f"s1_daily_{day.replace('-', '')}.log"
        state = {"schema": 1, "date": day, "status": "running", "pid": os.getpid(),
                 "child_pid": None, "exit_code": None, "panel_end": cur_panel,
                 "expected_panel_end": day, "started_at": _now_s(), "finished_at": None,
                 "error": None, "attempts": attempts, "next_try": None,
                 "log_path": str(log_fp), "ic_status": ic0.get("data_status")}
        _atomic_write(_state_path(root), state)
        env = os.environ.copy()
        env["S1_DAILY_AUTO"] = "1"
        cmd = [str(exe), str(root / "scripts" / "s1_data_update.py"), "all"]
        rc = -1
        err = None
        with log_fp.open("a", encoding="utf-8") as log_f:
            try:
                kwargs = {"cwd": str(root), "stdout": log_f, "stderr": subprocess.STDOUT,
                          "env": env}
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if flags:
                    kwargs["creationflags"] = flags
                proc = (popen_fn or _default_popen)(cmd, **kwargs)
                state["child_pid"] = getattr(proc, "pid", None)
                _atomic_write(_state_path(root), state)
                rc = int(proc.wait())
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:300]}"
                rc = -1
        new_panel = panel_end_date(root)
        ic1 = ic_status(root)
        ok = (rc == 0 and new_panel == day
              and ic1.get("data_status") == "ready"
              and ic1.get("panel_end") == day)
        if ok:
            state.update({"status": "succeeded", "exit_code": rc,
                          "panel_end": new_panel, "finished_at": _now_s(),
                          "error": None, "next_try": None,
                          "ic_status": ic1.get("data_status")})
        else:
            reasons = []
            if rc != 0:
                reasons.append(f"exit_code={rc}")
            if err:
                reasons.append(err)
            if new_panel != day:
                reasons.append(f"panel_end={new_panel}!=expected={day}")
            if ic1.get("data_status") != "ready" or ic1.get("panel_end") != day:
                reasons.append(f"ic_status={ic1.get('data_status')},ic_panel_end={ic1.get('panel_end')}")
            reason_txt = "; ".join(reasons)[:500]
            state.update({"status": "failed", "exit_code": rc,
                          "panel_end": new_panel, "finished_at": _now_s(),
                          "error": reason_txt, "next_try": now_ts + float(backoff_sec),
                          "ic_status": ic1.get("data_status")})
            try:
                if block_fn:
                    block_fn(root, f"S1 日更失败：{reason_txt}")
                else:
                    block_ic(root, f"S1 日更失败：{reason_txt}", day)
            except Exception:
                pass
        _atomic_write(_state_path(root), state)
        return state
    finally:
        _release_runner_lock(token)


def spawn_runner(root=ROOT, python_exe=None) -> dict:
    """非阻塞启动独立 runner 进程（主循环/GUI 只调用这个，不做全量 S1）。"""
    root = Path(root)
    exe = python_exe or USER_PY
    if not Path(exe).exists():
        exe = sys.executable
    log_dir = root / LOG_REL
    log_dir.mkdir(parents=True, exist_ok=True)
    log_fp = log_dir / f"s1_daily_runner_{time.strftime('%Y%m%d')}.log"
    env = os.environ.copy()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        log_f = log_fp.open("a", encoding="utf-8")
        kwargs = {"cwd": str(root), "env": env, "stdout": log_f,
                  "stderr": subprocess.STDOUT}
        if flags:
            kwargs["creationflags"] = flags
        proc = subprocess.Popen([str(exe), str(root / "scripts" / "s1_daily_runner.py")],
                                **kwargs)
        log_f.close()
        return {"status": "spawned", "pid": proc.pid, "log_path": str(log_fp)}
    except Exception as e:
        return {"status": "failed", "error": f"{type(e).__name__}: {str(e)[:200]}"}


def maybe_start_daily_update(now=None, root=ROOT) -> dict:
    """主循环轻量钩子：15:45 后、只在必要时启动独立后台 runner；绝不同步跑 S1。"""
    now = now or datetime.now()
    if now.weekday() >= 5 or now.strftime("%H:%M") < "15:45":
        return {"status": "no_action", "reason": "outside_window"}
    day = now.strftime("%Y-%m-%d")
    root = Path(root)
    with _lock:
        if _last_spawn["date"] == day and time.time() - _last_spawn["ts"] < 300:
            return {"status": "no_action", "reason": "throttled"}
        state = _read_json(_state_path(root), {})
        if state.get("date") == day and state.get("status") in ("running", "succeeded", "up_to_date"):
            return {"status": "no_action", "reason": f"state_{state.get('status')}"}
        if state.get("date") == day and state.get("status") == "failed" \
                and float(state.get("next_try") or 0) > time.time():
            return {"status": "no_action", "reason": "backoff"}
        if _lock_alive(_incr(root) / "s1_daily_runner.lock"):
            return {"status": "no_action", "reason": "runner_running"}
        if _lock_alive(_incr(root) / "s1_update.lock"):
            return {"status": "no_action", "reason": "update_running"}
        res = spawn_runner(root=root)
        if res.get("status") == "spawned":
            _last_spawn.update({"date": day, "ts": time.time()})
        return res
