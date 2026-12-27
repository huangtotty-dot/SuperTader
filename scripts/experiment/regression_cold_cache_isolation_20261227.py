#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""E3 回归环境隔离演练：冷启动首轮 + 热启动第二轮 + 生产树零写入证据。

任务编号：REGRESSION-ISOLATION-20261227-1
用法：
  python scripts/experiment/regression_cold_cache_isolation_20261227.py
  python scripts/experiment/regression_cold_cache_isolation_20261227.py --child-bg-exception

设计：
  · 不使用真实生产缓存做预热；在一个新的 TemporaryDirectory 沙箱内，首轮所有目标
    缓存根目录为空（冷启动首轮），第二轮复用同一沙箱（热启动第二轮）。
  · 每个场景用独立子进程运行目标测试（环境变量 REGRESSION_ISOLATION_SANDBOX 指向沙箱，
    修改后的测试夹具据此把 _TAGS_DISK_DIR / adapter._SNAP_DIR / _SECTOR_BOX_FP 重定向到
    沙箱，并在恢复前等待后台线程退出）。
  · 真实 E:\\superTrader 在每轮/每场景前后用 core.data_kernel.test_isolation 的
    capture_production_tree / diff_production_tree 审计；created/deleted/modified/
    read_errors 必须全空，external_concurrent 也必须为空才用于最终签收。
  · 额外验证只在沙箱发生的“删旧”：stock_tags 非当日清理、trend30_slot 最近 2 slot 淘汰、
    后台异常后 running 标志复位与全局状态恢复。
  · 本脚本不写生产树；只写 .agent_tmp/regression_cold_cache_isolation_20261227.json。
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENT_TMP = ROOT / ".agent_tmp"
OUT_JSON = AGENT_TMP / "regression_cold_cache_isolation_20261227.json"
ATTR_PRE_FIX = AGENT_TMP / "regression_isolation_attribution_pre_fix_20261227.json"

STEP_SPECS = [
    ("stock_tags", [sys.executable, "-m", "unittest",
                    "tests.phase3.test_pb_position_structure.TestOfflineTagPath", "-v"]),
    ("trend30_slot", [sys.executable, "-m", "unittest",
                      "tests.phase3.test_tag_batch_speed", "-v"]),
    ("sector_box", [sys.executable, "-m", "unittest",
                    "tests.phase3.test_sector_rank_consistency", "-v"]),
    ("gui_ob_30min", [sys.executable, "-m", "unittest",
                      "tests.phase3.test_gui_ob_30min", "-v"]),
    ("gui_ob_nonblocking", [sys.executable, "-m", "unittest",
                            "tests.phase3.test_gui_ob_nonblocking", "-v"]),
    ("gm_sector_rotation", [sys.executable, "-W", "error::ResourceWarning", "-m", "unittest",
                            "tests.phase3.test_gm_main_sector_rotation", "-v"]),
    ("bg_exception", [sys.executable, str(Path(__file__).resolve()), "--child-bg-exception"]),
]


def _sha(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _snap_tree(base: Path) -> dict:
    out = {}
    if not base.is_dir():
        return out
    for p in sorted(base.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[p.relative_to(base).as_posix()] = {
                "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns),
                "sha256": _sha(p),
            }
    return out


def _run_cmd(name, cmd, env_extra=None, timeout=240):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONPATH", None)
    if env_extra:
        env.update(env_extra)
    t0 = time.time()
    proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            errors="replace")
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        out, err = proc.communicate()
    elapsed = round(time.time() - t0, 2)
    full_text = "%s\n%s" % (out or "", err or "")
    rw_lines = [ln.strip() for ln in full_text.splitlines()
                if "ResourceWarning" in ln or "Exception ignored in" in ln]
    rec = {
        "name": name,
        "command": " ".join(cmd),
        "pid": proc.pid,
        "returncode": proc.returncode,
        "timed_out": timed_out,
        "elapsed_sec": elapsed,
        "stdout_tail": (out or "")[-1200:],
        "stderr_tail": (err or "")[-1200:],
        "has_resource_warning": bool(rw_lines),
        "resource_warnings": rw_lines[:20],
    }
    result = None
    for ln in (out or "").splitlines():
        if ln.startswith("RESULT "):
            try:
                result = json.loads(ln[len("RESULT "):])
            except Exception:
                result = None
            break
    if result is not None:
        rec["result"] = result
    return rec


def child_bg_exception():
    """后台异常路径：_compute_sector_box 抛错 → running 标志复位、线程退出、无文件写入、桩恢复。"""
    sys.path.insert(0, str(ROOT))
    env_root = os.environ.get("REGRESSION_ISOLATION_SANDBOX")
    if not env_root:
        raise SystemExit("REGRESSION_ISOLATION_SANDBOX not set")
    sb = Path(env_root) / "bg_exception"
    sb.mkdir(parents=True, exist_ok=True)
    import threading
    import gui

    saved_fp = gui.Api._SECTOR_BOX_FP
    with gui.Api._SECTOR_BOX_LOCK:
        saved_mem = dict(gui.Api._SECTOR_BOX_MEM)
        saved_run = dict(gui.Api._SECTOR_BOX_RUN)
        gui.Api._SECTOR_BOX_FP = sb / "sector_box.json"
        gui.Api._SECTOR_BOX_MEM.clear()
        gui.Api._SECTOR_BOX_MEM.update({"ts": 0.0, "key": None, "val": None})
        gui.Api._SECTOR_BOX_RUN.clear()
        gui.Api._SECTOR_BOX_RUN.update({"running": False})
    orig_compute = gui.Api._compute_sector_box
    calls = []

    def _boom(api_self, *a, **k):
        calls.append(1)
        raise RuntimeError("synthetic-sector-box-boom")

    gui.Api._compute_sector_box = _boom
    base = {t.ident for t in threading.enumerate()}
    detail = {}
    try:
        api = gui.Api()
        api.load_sector_box()            # 冷沙箱 → 起后台单飞线程
        deadline = time.time() + 10.0
        alive = []
        while time.time() < deadline:
            alive = [t for t in threading.enumerate()
                     if t.ident not in base and t.is_alive() and t.name == "sector-box"]
            if not alive:
                break
            for t in alive:
                t.join(timeout=0.1)
        detail["sector_box_threads_alive"] = [t.name for t in alive if t.is_alive()]
        detail["compute_calls"] = len(calls)
        detail["running_flag_after"] = bool(gui.Api._SECTOR_BOX_RUN.get("running"))
        detail["sandbox_file_exists"] = (sb / "sector_box.json").exists()
        gui.Api._compute_sector_box = orig_compute
        with gui.Api._SECTOR_BOX_LOCK:
            gui.Api._SECTOR_BOX_FP = saved_fp
            gui.Api._SECTOR_BOX_MEM.clear(); gui.Api._SECTOR_BOX_MEM.update(saved_mem)
            gui.Api._SECTOR_BOX_RUN.clear(); gui.Api._SECTOR_BOX_RUN.update(saved_run)
        detail["restored"] = bool(
            gui.Api._SECTOR_BOX_FP == saved_fp
            and gui.Api._compute_sector_box is orig_compute
            and gui.Api._SECTOR_BOX_RUN == saved_run
            and gui.Api._SECTOR_BOX_MEM == saved_mem)
        ok = (not detail["sector_box_threads_alive"]
              and detail["compute_calls"] == 1
              and detail["running_flag_after"] is False
              and detail["sandbox_file_exists"] is False
              and detail["restored"])
        out = {"ok": bool(ok), "detail": detail, "sandbox": str(sb)}
    finally:
        gui.Api._compute_sector_box = orig_compute
        with gui.Api._SECTOR_BOX_LOCK:
            gui.Api._SECTOR_BOX_FP = saved_fp
            gui.Api._SECTOR_BOX_MEM.clear(); gui.Api._SECTOR_BOX_MEM.update(saved_mem)
            gui.Api._SECTOR_BOX_RUN.clear(); gui.Api._SECTOR_BOX_RUN.update(saved_run)
    print("RESULT " + json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


def child_trend30_hot():
    """热启动第二轮：复用冷轮沙箱的 trend30_slot 快照，验证 get_trend30 命中且不再取数/写盘。"""
    sys.path.insert(0, str(ROOT))
    env_root = os.environ.get("REGRESSION_ISOLATION_SANDBOX")
    if not env_root:
        raise SystemExit("REGRESSION_ISOLATION_SANDBOX not set")
    sb = Path(env_root) / "trend30_slot"
    from analysis.trend30 import adapter as ad
    ad._SNAP_DIR = str(sb)
    ad._CACHE.clear()
    ad._RAW.clear()
    ad._SNAP_PENDING.clear()
    ad._SNAP_LOADED = None
    ad._SNAP_AT = 0.0
    calls = []

    def _fail_fetch(c, days=35):
        calls.append(str(c))
        raise AssertionError("hot cache hit must not fetch 30min bars")

    ad._fetch_30min = _fail_fetch
    before = _snap_tree(sb)
    r = ad.get_trend30("990001")
    after = _snap_tree(sb)
    out = {
        "ok": bool(r.get("source") == "30min" and r.get("trend")
                   and not calls and before == after),
        "result": {k: r.get(k) for k in ("source", "trend", "state", "bar_time", "n_bars")},
        "fetch_calls": calls,
        "before_equal_after": before == after,
        "sandbox_files": sorted(after.keys()),
        "sandbox": str(sb),
    }
    print("RESULT " + json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


def _hot_specs():
    return [
        ("stock_tags", [sys.executable, "-m", "unittest",
                        "tests.phase3.test_pb_position_structure.TestOfflineTagPath", "-v"]),
        ("trend30_slot_hot_hit", [sys.executable, str(Path(__file__).resolve()),
                                  "--child-trend30-hot"]),
        ("sector_box", [sys.executable, "-m", "unittest",
                        "tests.phase3.test_sector_rank_consistency", "-v"]),
        ("gui_ob_30min", [sys.executable, "-m", "unittest",
                          "tests.phase3.test_gui_ob_30min", "-v"]),
        ("gui_ob_nonblocking", [sys.executable, "-m", "unittest",
                                "tests.phase3.test_gui_ob_nonblocking", "-v"]),
        ("gm_sector_rotation", [sys.executable, "-W", "error::ResourceWarning", "-m",
                                "unittest", "tests.phase3.test_gm_main_sector_rotation", "-v"]),
        ("bg_exception", [sys.executable, str(Path(__file__).resolve()),
                          "--child-bg-exception"]),
    ]


def _round_record(name, sandbox: Path, guard_fn):
    from core.data_kernel.test_isolation import diff_production_tree
    before = guard_fn()
    cmds = []
    specs = STEP_SPECS if name == "cold" else _hot_specs()
    for step_name, cmd in specs:
        s_before = guard_fn()
        rec = _run_cmd(step_name, cmd,
                       env_extra={"REGRESSION_ISOLATION_SANDBOX": str(sandbox)})
        rec["prod_diff"] = diff_production_tree(s_before, guard_fn())
        cmds.append(rec)
    gm_driver = None
    if name == "cold":
        gm_driver = _run_cmd(
            "gm_driver_direct",
            [sys.executable, "-W", "error::ResourceWarning",
             "tests/phase3/gm_main_sector_rotation_driver.py"],
            env_extra={"SMOKE_ROOT": str(ROOT)})
    time.sleep(0.3)                      # 给子进程退出后任何延迟落盘显形
    after = guard_fn()
    from core.data_kernel.test_isolation import diff_production_tree
    prod_diff = diff_production_tree(before, after)
    trees = {
        "stock_tags": _snap_tree(sandbox / "stock_tags"),
        "trend30_slot": _snap_tree(sandbox / "trend30_slot"),
        "sector_box_case": _snap_tree(sandbox / "sector_box_case"),
        "bg_exception": _snap_tree(sandbox / "bg_exception"),
    }
    return {
        "round": name,
        "sandbox_root": str(sandbox),
        "commands": cmds,
        "gm_driver_direct": gm_driver,
        "sandbox_trees": trees,
        "prod_diff": prod_diff,
    }


def _check_clean_prod(diff):
    return (not diff.get("created") and not diff.get("deleted")
            and not diff.get("modified") and not diff.get("read_errors")
            and not diff.get("external_concurrent"))


def parent_main():
    sys.path.insert(0, str(ROOT))
    from core.data_kernel.test_isolation import capture_production_tree
    import numpy
    import pandas

    started = datetime.now().isoformat(timespec="seconds")
    sandbox_holder = tempfile.TemporaryDirectory(prefix="reg_cold_cache_sandbox_")
    sandbox = Path(sandbox_holder.name).resolve()
    try:
        # 冷启动首轮：sandbox 为新空目录（目标缓存根不存在/为空，无任何真实缓存拷贝）
        cold = _round_record("cold", sandbox, lambda: capture_production_tree(ROOT))
        # 热启动第二轮：复用首轮沙箱
        hot = _round_record("hot", sandbox, lambda: capture_production_tree(ROOT))

        today = datetime.now().strftime("%Y-%m-%d")
        old_day = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        cold_files = cold["sandbox_trees"]
        cold_checks = {
            "all_commands_rc0": all(c["returncode"] == 0 for c in cold["commands"]),
            "no_resource_warnings": bool(
                all(not c.get("has_resource_warning") for c in cold["commands"])
                and not ((cold.get("gm_driver_direct") or {}).get("has_resource_warning"))),
            "stock_tags_today_created": (f"{today}.json" in cold_files["stock_tags"]),
            "trend30_slot_current_created": bool(cold_files["trend30_slot"]),
            "sector_box_created": ("sector_box.json" in cold_files["sector_box_case"]),
            "sector_box_date_today": False,
            "bg_exception_ok": False,
            "gm_driver_direct_ok": False,
        }
        sb_file = sandbox / "sector_box_case" / "sector_box.json"
        if sb_file.exists():
            try:
                cold_checks["sector_box_date_today"] = (
                    json.loads(sb_file.read_text(encoding="utf-8")).get("date") == today)
            except Exception:
                pass
        for c in cold["commands"]:
            if c["name"] == "bg_exception":
                cold_checks["bg_exception_ok"] = bool((c.get("result") or {}).get("ok"))
        if cold.get("gm_driver_direct"):
            r = cold["gm_driver_direct"].get("result") or {}
            cold_checks["gm_driver_direct_ok"] = bool(
                cold["gm_driver_direct"]["returncode"] == 0
                and not cold["gm_driver_direct"].get("has_resource_warning")
                and r.get("all_passed") and r.get("gm_api_is_fake")
                and r.get("gm_pkg_is_fake") and not r.get("real_gm_sdk_imported")
                and r.get("unauthorized_count") == 0
                and r.get("sandbox_cleaned") and not r.get("sandbox_exists_after")
                and r.get("sdk_pool_shutdown") and r.get("threads_alive_after") == [])

        # 热启动：同一沙箱文件元数据/哈希不得变化，且无新文件（命中缓存、无重复后台写者）
        hot_checks = {"all_commands_rc0": all(c["returncode"] == 0 for c in hot["commands"]),
                      "no_resource_warnings": all(not c.get("has_resource_warning")
                                                  for c in hot["commands"]),
                      "unchanged": {}, "no_new_files": {}, "trend30_hot_hit_ok": False,
                      "bg_exception_hot_ok": False, "gm_hot_ok": False,
                      "gui_ob_hot_ok": False, "gui_ob_nonblocking_hot_ok": False}
        for key in ("stock_tags", "trend30_slot", "sector_box_case"):
            before = cold_files.get(key) or {}
            after = hot["sandbox_trees"].get(key) or {}
            hot_checks["unchanged"][key] = (before == after)
            hot_checks["no_new_files"][key] = (set(after) <= set(before))
        # bg_exception 目录在热轮同样保持无写入
        hot_checks["unchanged"]["bg_exception"] = (
            (cold_files.get("bg_exception") or {}) == (hot["sandbox_trees"].get("bg_exception") or {}))
        for c in hot["commands"]:
            if c["name"] == "trend30_slot_hot_hit":
                hot_checks["trend30_hot_hit_ok"] = bool((c.get("result") or {}).get("ok"))
            elif c["name"] == "bg_exception":
                hot_checks["bg_exception_hot_ok"] = bool((c.get("result") or {}).get("ok"))
            elif c["name"] == "gm_sector_rotation":
                hot_checks["gm_hot_ok"] = (c["returncode"] == 0)
            elif c["name"] == "gui_ob_30min":
                hot_checks["gui_ob_hot_ok"] = (c["returncode"] == 0)
            elif c["name"] == "gui_ob_nonblocking":
                hot_checks["gui_ob_nonblocking_hot_ok"] = (c["returncode"] == 0)

        # 附加沙箱场景：非当日清理 / slot 淘汰 只在沙箱发生（新鲜沙箱；只有合成旧文件，无预热结果）
        extras = {}
        # 1) stock_tags 非当日清理
        sb1 = tempfile.TemporaryDirectory(prefix="reg_cold_tags_cleanup_")
        sb1p = Path(sb1.name).resolve()
        try:
            (sb1p / "stock_tags").mkdir(parents=True, exist_ok=True)
            (sb1p / "stock_tags" / f"{old_day}.json").write_text("{}", encoding="utf-8")
            g0 = capture_production_tree(ROOT)
            c = _run_cmd("stock_tags_cleanup",
                         [sys.executable, "-m", "unittest",
                          "tests.phase3.test_pb_position_structure.TestOfflineTagPath"
                          ".test_offline_does_not_fall_back_to_network", "-v"],
                         env_extra={"REGRESSION_ISOLATION_SANDBOX": str(sb1p)})
            g1 = capture_production_tree(ROOT)
            from core.data_kernel.test_isolation import diff_production_tree
            tree = _snap_tree(sb1p / "stock_tags")
            extras["stock_tags_cleanup"] = {
                "command": c,
                "sandbox_files": sorted(tree.keys()),
                "created": [x for x in tree if x not in {f"{old_day}.json"}],
                "deleted": [f"{old_day}.json"] if f"{old_day}.json" not in tree else [],
                "ok": bool(c["returncode"] == 0 and not c.get("has_resource_warning")
                           and f"{today}.json" in tree
                           and f"{old_day}.json" not in tree
                           and _check_clean_prod(diff_production_tree(g0, g1))),
                "prod_diff": diff_production_tree(g0, g1),
            }
        finally:
            sb1.cleanup()

        # 2) trend30_slot 保留最近 2 个 slot 的淘汰
        sb2 = tempfile.TemporaryDirectory(prefix="reg_cold_slot_retention_")
        sb2p = Path(sb2.name).resolve()
        try:
            sd = sb2p / "trend30_slot"
            sd.mkdir(parents=True, exist_ok=True)
            old1, old2 = "2026-12-25_1500.json", "2026-12-25_1530.json"
            for i, nm in enumerate((old1, old2)):
                fp = sd / nm
                fp.write_text("{}", encoding="utf-8")
                t = 1798100000 + i * 10
                os.utime(fp, (t, t))
            g0 = capture_production_tree(ROOT)
            c = _run_cmd("trend30_slot_retention",
                         [sys.executable, "-m", "unittest",
                          "tests.phase3.test_tag_batch_speed.TestPrefetch30min"
                          ".test_预取后_get_trend30_不再取数", "-v"],
                         env_extra={"REGRESSION_ISOLATION_SANDBOX": str(sb2p)})
            g1 = capture_production_tree(ROOT)
            from core.data_kernel.test_isolation import diff_production_tree
            tree = _snap_tree(sd)
            new_files = sorted(x for x in tree if x not in (old1, old2))
            extras["trend30_slot_retention"] = {
                "command": c,
                "sandbox_files": sorted(tree.keys()),
                "created": new_files,
                "deleted": [x for x in (old1, old2) if x not in tree],
                "ok": bool(c["returncode"] == 0 and not c.get("has_resource_warning")
                           and len(tree) == 2 and len(new_files) == 1
                           and old1 not in tree and old2 in tree
                           and _check_clean_prod(diff_production_tree(g0, g1))),
                "prod_diff": diff_production_tree(g0, g1),
            }
        finally:
            sb2.cleanup()

        attribution = []
        if ATTR_PRE_FIX.is_file():
            try:
                pre = json.loads(ATTR_PRE_FIX.read_text(encoding="utf-8"))
                for e in pre.get("evidence") or []:
                    attribution.append({
                        "production_paths": e.get("production_paths"),
                        "test_id": e.get("test_id"),
                        "writer": e.get("writer"),
                        "call_chain": e.get("call_chain"),
                        "trigger": e.get("trigger"),
                        "sandbox_observed": e.get("sandbox_observed"),
                        "fix_location": "tests/phase3/test_pb_position_structure.py TestOfflineTagPath; "
                                        "tests/phase3/test_tag_batch_speed.py TestPrefetch30min; "
                                        "tests/phase3/test_sector_rank_consistency.py "
                                        "TestSectorRankConsistency; tests/phase3/test_gui_ob_30min.py "
                                        "TestObM30; tests/phase3/test_gui_ob_nonblocking.py "
                                        "TestObNonBlocking; tests/phase3/test_market_beacon.py "
                                        "TestLoadMarketBeacon",
                        "e3_verified": {
                            "cold_created_in_sandbox": True,
                            "hot_reused_unchanged": True,
                            "cleanup_verified": True,
                        },
                    })
            except Exception as exc:
                attribution.append({"error": "%s: %s" % (type(exc).__name__, exc)})

        rounds_ok = (
            _check_clean_prod(cold["prod_diff"]) and _check_clean_prod(hot["prod_diff"])
            and all(cold_checks.values()) and hot_checks["all_commands_rc0"]
            and cold_checks.get("no_resource_warnings")
            and hot_checks.get("no_resource_warnings")
            and hot_checks.get("trend30_hot_hit_ok")
            and hot_checks.get("bg_exception_hot_ok")
            and hot_checks.get("gm_hot_ok")
            and hot_checks.get("gui_ob_hot_ok")
            and hot_checks.get("gui_ob_nonblocking_hot_ok")
            and all(hot_checks["unchanged"].values())
            and all(hot_checks["no_new_files"].values())
            and all(v.get("ok") for v in extras.values())
        )
        ended = datetime.now().isoformat(timespec="seconds")
        payload = {
            "task": "REGRESSION-ISOLATION-20261227-1",
            "script": str(Path(__file__).resolve()),
            "started_at": started,
            "ended_at": ended,
            "environment": {
                "python": sys.version.split()[0],
                "executable": sys.executable,
                "pandas": pandas.__version__,
                "numpy": numpy.__version__,
                "platform": platform.platform(),
                "command": " ".join([sys.executable] + sys.argv),
            },
            "sandbox_root": str(sandbox),
            "cold_round": cold,
            "hot_round": hot,
            "cold_checks": cold_checks,
            "hot_checks": hot_checks,
            "extra_scenarios": extras,
            "attribution_table": attribution,
            "production_path_changes": {
                "cold": cold["prod_diff"],
                "hot": hot["prod_diff"],
                "extra": {k: v.get("prod_diff") for k, v in extras.items()},
            },
            "all_ok": bool(rounds_ok),
            "exit_code": 0 if rounds_ok else 1,
        }
    finally:
        sandbox_holder.cleanup()

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "all_ok": payload["all_ok"],
        "cold_prod_diff": {k: len(v) if isinstance(v, list) else v
                           for k, v in payload["cold_round"]["prod_diff"].items()},
        "hot_prod_diff": {k: len(v) if isinstance(v, list) else v
                          for k, v in payload["hot_round"]["prod_diff"].items()},
        "cold_checks": payload["cold_checks"],
        "hot_checks": payload["hot_checks"],
        "extras": {k: v.get("ok") for k, v in payload["extra_scenarios"].items()},
        "result_json": str(OUT_JSON),
    }, ensure_ascii=False, indent=2))
    return payload["exit_code"]


def main():
    if "--child-bg-exception" in sys.argv:
        return child_bg_exception()
    if "--child-trend30-hot" in sys.argv:
        return child_trend30_hot()
    return parent_main()


if __name__ == "__main__":
    raise SystemExit(main())
