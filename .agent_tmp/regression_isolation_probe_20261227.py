# -*- coding: utf-8 -*-
"""E2 attribution probe (diagnostic only; results go to .agent_tmp).

Runs selected unittest specs in child processes while redirecting the three known
production cache roots to an isolated sandbox and recording writer call stacks +
sandbox file creates/deletes per test id. Real production tree is audited by
ProductionTreeGuard in the parent. No production cache is modified/purged.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / ".agent_tmp" / "regression_isolation_attribution_20261227.json"


def child(specs):
    import io
    import traceback
    import unittest

    sys.path.insert(0, str(ROOT))
    sandbox = Path(os.environ["PROBE_SANDBOX"])
    current = {"id": None}
    records = []
    today = datetime.now().strftime("%Y-%m-%d")
    old_day = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    import gui
    from analysis.trend30 import adapter as ad

    # ── redirect roots ──
    orig_tags_dir = str(gui._TAGS_DISK_DIR)
    tags_dir = sandbox / "stock_tags"
    tags_dir.mkdir(parents=True, exist_ok=True)
    # seed previous-day file to observe "keep only today" cleanup in sandbox
    (tags_dir / (old_day + ".json")).write_text("{}", encoding="utf-8")
    gui._TAGS_DISK_DIR = tags_dir
    gui._TAGS_DISK.clear()
    gui._TAGS_DISK.update({"date": None, "mtime": None, "map": {}, "dirty": 0, "last_flush": 0.0})

    orig_snap_dir = str(ad._SNAP_DIR)
    snap_dir = sandbox / "trend30_slot"
    snap_dir.mkdir(parents=True, exist_ok=True)
    for i, old_slot in enumerate(("2026-12-25_1500.json", "2026-12-25_1530.json")):
        fp = snap_dir / old_slot
        fp.write_text("{}", encoding="utf-8")
        t = 1798100000 + i * 10
        os.utime(fp, (t, t))
    ad._SNAP_DIR = str(snap_dir)
    ad._CACHE.clear()
    ad._RAW.clear()
    ad._SNAP_PENDING.clear()
    ad._SNAP_LOADED = None
    ad._SNAP_AT = 0.0

    orig_sector_fp = str(gui.Api._SECTOR_BOX_FP)
    sector_fp = sandbox / "sector_box.json"
    gui.Api._SECTOR_BOX_FP = sector_fp
    gui.Api._SECTOR_BOX_MEM.clear()
    gui.Api._SECTOR_BOX_MEM.update({"ts": 0.0, "key": None, "val": None})
    gui.Api._SECTOR_BOX_RUN["running"] = False

    # ── writer wrappers ──
    orig_tags_put = gui._tags_disk_put

    def tags_put_wrap(day, key, val):
        before = sorted(os.listdir(gui._TAGS_DISK_DIR))
        stack = traceback.extract_stack()[-10:]
        rec = {"writer": "gui._tags_disk_put", "test_id": current["id"],
               "day": day, "key": str(key),
               "stack": [[f.filename, f.lineno, f.name] for f in stack]}
        try:
            return orig_tags_put(day, key, val)
        finally:
            after = sorted(os.listdir(gui._TAGS_DISK_DIR))
            rec["sandbox_created"] = [x for x in after if x not in before]
            rec["sandbox_deleted"] = [x for x in before if x not in after]
            records.append(rec)

    gui._tags_disk_put = tags_put_wrap

    orig_snap_flush = ad._snap_flush

    def snap_flush_wrap():
        if not ad._SNAP_PENDING:
            return orig_snap_flush()
        before = sorted(os.listdir(ad._SNAP_DIR))
        stack = traceback.extract_stack()[-12:]
        rec = {"writer": "analysis.trend30.adapter._snap_flush",
               "test_id": current["id"],
               "slots_pending": sorted(ad._SNAP_PENDING.keys()),
               "stack": [[f.filename, f.lineno, f.name] for f in stack]}
        try:
            return orig_snap_flush()
        finally:
            after = sorted(os.listdir(ad._SNAP_DIR))
            rec["sandbox_created"] = [x for x in after if x not in before]
            rec["sandbox_deleted"] = [x for x in before if x not in after]
            records.append(rec)

    ad._snap_flush = snap_flush_wrap

    orig_compute = gui.Api._compute_sector_box

    def compute_wrap(self, *a, **k):
        stack = traceback.extract_stack()[-10:]
        rec = {"writer": "gui.Api.load_sector_box._bg -> _SECTOR_BOX_FP.write_text/os.replace",
               "test_id": current["id"],
               "compute_stack": [[f.filename, f.lineno, f.name] for f in stack]}
        res = orig_compute(self, *a, **k)
        rec["rows_n"] = len((res or {}).get("rows") or {})
        records.append(rec)
        return res

    gui.Api._compute_sector_box = compute_wrap

    class Result(unittest.TestResult):
        def __init__(self):
            super().__init__()
            self.outcomes = {}

        def startTest(self, test):
            super().startTest(test)
            current["id"] = test.id()

        def stopTest(self, test):
            super().stopTest(test)
            current["id"] = None

        def _mark(self, test, kind, detail=""):
            self.outcomes[test.id()] = {"status": kind, "detail": detail[:800]}

        def addSuccess(self, test):
            super().addSuccess(test)
            self._mark(test, "pass")

        def addFailure(self, test, err):
            super().addFailure(test, err)
            self._mark(test, "fail", self._exc_info_to_string(err, test))

        def addError(self, test, err):
            super().addError(test, err)
            self._mark(test, "error", self._exc_info_to_string(err, test))

        def addSkip(self, test, reason):
            super().addSkip(test, reason)
            self._mark(test, "skip", str(reason))

    import threading
    import time
    base_threads = {t.ident for t in threading.enumerate()}
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for s in specs:
        suite.addTests(loader.loadTestsFromName(s))
    res = Result()
    suite.run(res)

    # wait for background workers started by tests (sector-box/tags/beacon/etc.)
    # including daemon threads: "未捕获" before they end can miss delayed writers.
    deadline = time.time() + 60
    while time.time() < deadline:
        alive = [t for t in threading.enumerate()
                 if t.ident not in base_threads and t.is_alive()]
        if not alive:
            break
        for t in alive:
            t.join(timeout=0.2)
    alive = sorted({t.name for t in threading.enumerate()
                    if t.ident not in base_threads and t.is_alive()})
    threads_before_done = alive

    # deterministic final flush observation (if pending)
    if getattr(ad, "_SNAP_PENDING", None):
        try:
            ad._SNAP_AT = 0.0
            ad._snap_flush()
        except Exception:
            pass

    out = {
        "specs": specs,
        "outcomes": res.outcomes,
        "tests_run": res.testsRun,
        "records": records,
        "sandbox": {
            "root": str(sandbox),
            "stock_tags": sorted(os.listdir(sandbox / "stock_tags"))
            if (sandbox / "stock_tags").is_dir() else [],
            "trend30_slot": sorted(os.listdir(sandbox / "trend30_slot"))
            if (sandbox / "trend30_slot").is_dir() else [],
            "sector_box_exists": (sandbox / "sector_box.json").exists(),
            "sector_box_date": (json.loads((sandbox / "sector_box.json").read_text(encoding="utf-8")).get("date")
                                if (sandbox / "sector_box.json").exists() else None),
        },
        "orig_roots": {"stock_tags": orig_tags_dir, "trend30_slot": orig_snap_dir,
                       "sector_box": orig_sector_fp},
        "threads_alive_after": threads_before_done,
        "sector_box_run_flag": gui.Api._SECTOR_BOX_RUN.get("running"),
    }
    print("RESULT " + json.dumps(out, ensure_ascii=False, default=str))


def parent(specs):
    sys.path.insert(0, str(ROOT))
    from core.data_kernel.test_isolation import capture_production_tree, diff_production_tree
    results = []
    for spec in specs:
        sandbox = Path(tempfile.mkdtemp(prefix="probe_cache_", dir=str(ROOT / ".agent_tmp")))
        before = capture_production_tree(ROOT)
        env = dict(os.environ)
        env["PROBE_SANDBOX"] = str(sandbox)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            cp = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                                 "--child", spec],
                                cwd=str(ROOT), env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=240)
        except subprocess.TimeoutExpired:
            cp = None
        after = capture_production_tree(ROOT)
        diff = diff_production_tree(before, after)
        res = None
        if cp is not None:
            for ln in (cp.stdout or "").splitlines():
                if ln.startswith("RESULT "):
                    res = json.loads(ln[len("RESULT "):])
                    break
        entry = {"spec": spec, "returncode": None if cp is None else cp.returncode,
                 "resolved": res, "prod_diff": diff,
                 "stderr_tail": None if cp is None else (cp.stderr or "")[-800:]}
        results.append(entry)
        shutil.rmtree(sandbox, ignore_errors=True)
        print("PROBED", spec, "rc=", entry["returncode"],
              "records=", len((res or {}).get("records", [])),
              "prod_created/deleted/modified=",
              len(diff["created"]), len(diff["deleted"]), len(diff["modified"]),
              "external=", diff["external_concurrent"][:5], flush=True)
    OUT.write_text(json.dumps({"results": results}, ensure_ascii=False, indent=2,
                              default=str), encoding="utf-8")
    print("wrote", OUT)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--child")
    ap.add_argument("specs", nargs="*")
    args = ap.parse_args()
    if args.child:
        child([args.child])
    else:
        parent(args.specs)


if __name__ == "__main__":
    main()
