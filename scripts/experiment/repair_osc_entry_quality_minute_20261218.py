# -*- coding: utf-8 -*-
"""为 OSC 低 MFE 探索补齐历史 5 分钟棒（只写 validation 研究 overlay，不改生产缓存）。

来源：tushare pro.stk_mins(freq="5min")，事件时间范围 2026-09-01 ~ 2026-12-17。
只补齐 qualified_pool 全候选代码；保存 source、event_time、fetched_at、raw_sha256、
覆盖前后差异与冲突计数。可断点续传。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.index_regime_intraday import IRI_DEFAULT_PARAMS  # noqa: E402
from core import osc_gap_pit1_close as C  # noqa: E402

_TL = threading.local()


def _thread_pro():
    if not hasattr(_TL, "pro"):
        import tushare as ts
        token = (os.environ.get(IRI_DEFAULT_PARAMS["tushare_token_env"])
                 or IRI_DEFAULT_PARAMS["tushare_token_fallback"])
        _TL.pro = ts.pro_api(token, timeout=8)
    return _TL.pro

HIST_RUN_REL = Path("t_io/validation/osc_hist_replay1/hist1_20261218_005")
OUT_REL = Path("t_io/validation/osc_entry_quality_repair_20261218")
REQUEST_START = "2026-09-01 09:00:00"
REQUEST_END = "2026-12-17 19:00:00"


def _suffix(code: str) -> str:
    return "SH" if str(code).startswith(("5", "6", "9")) else "SZ"


def _ts_code(code: str) -> str:
    return f"{str(code).zfill(6)}.{_suffix(str(code).zfill(6))}"


def _write_json_atomic(path: Path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                              allow_nan=False), encoding="utf-8")
    os.replace(tmp, path)


def _load_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _candidate_codes(root: Path):
    codes = set()
    for p in sorted((root / HIST_RUN_REL / "qualified_pool").glob("*.csv")):
        with p.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                code = str(r.get("code") or "").strip().zfill(6)
                if code and code != "000000":
                    codes.add(code)
    return sorted(codes)


def _raw_sha256(df) -> str:
    records = []
    for rec in df.to_dict("records"):
        records.append({str(k): (None if rec.get(k) is None else str(rec.get(k)))
                        for k in sorted(rec)})
    raw = json.dumps(records, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize(df, code: str):
    rows = []
    invalid = []
    for rec in df.to_dict("records"):
        time_text = str(rec.get("trade_time") or rec.get("time") or "")
        if not time_text:
            continue
        try:
            vals = {
                "open": float(rec["open"]), "high": float(rec["high"]),
                "low": float(rec["low"]), "close": float(rec["close"]),
                "volume": float(rec.get("vol", rec.get("volume")) or 0.0),
                "amount": float(rec.get("amount") or 0.0),
            }
        except (KeyError, TypeError, ValueError, OverflowError):
            invalid.append({"time": time_text, "reason": "invalid_numbers"})
            continue
        if not all(math.isfinite(v) for v in vals.values()):
            invalid.append({"time": time_text, "reason": "non_finite"})
            continue
        bar = {"time": time_text, **vals}
        prob = C.bar_problem(bar)
        if prob:
            invalid.append({"time": time_text, "reason": prob})
            continue
        rows.append(bar)
    rows.sort(key=lambda r: r["time"])
    # 去重：保留最后一条（理论上无重复）
    dedup = {}
    for r in rows:
        dedup[r["time"]] = r
    return [dedup[k] for k in sorted(dedup)], invalid


def _cache_path(root: Path, code: str):
    return root / "t_io" / "cache" / "tushare_mins" / f"{code}.{_suffix(code)}_5min.json"


def _overlay_path(out: Path, code: str):
    return out / "minutes" / f"{code}.{_suffix(code)}_5min.json"


def _compare_cache(root: Path, code: str, rows):
    """统计与现有缓存的重叠值冲突；不修改缓存。"""
    base = _load_json(_cache_path(root, code))
    base_rows = base.get("rows") if isinstance(base.get("rows"), list) else []
    bmap = {str(r.get("time") or ""): r for r in base_rows if isinstance(r, dict)}
    added = replaced_invalid = conflicts = 0
    conflict_examples = []
    for r in rows:
        old = bmap.get(r["time"])
        if old is None:
            added += 1
            continue
        if C.bar_problem(old):
            replaced_invalid += 1
            continue
        try:
            diffs = [abs(float(old[k]) - float(r[k])) for k in ("open", "high", "low", "close", "volume")]
        except (KeyError, TypeError, ValueError, OverflowError):
            replaced_invalid += 1
            continue
        if any(d > 1e-4 for d in diffs):
            conflicts += 1
            if len(conflict_examples) < 3:
                conflict_examples.append({
                    "time": r["time"],
                    "cache": {k: old.get(k) for k in ("open", "high", "low", "close", "volume")},
                    "repair": {k: r.get(k) for k in ("open", "high", "low", "close", "volume")},
                })
    return {"existing_rows": len(base_rows), "added_times": added,
            "replaced_invalid_times": replaced_invalid, "conflict_times": conflicts,
            "conflict_examples": conflict_examples}


def fetch_one(pro, ts_code: str, retries: int = 3):
    last = None
    for attempt in range(retries):
        try:
            df = pro.stk_mins(ts_code=ts_code, freq="5min",
                              start_date=REQUEST_START, end_date=REQUEST_END)
            return df, None
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}:{str(exc)[:100]}"
            if attempt + 1 < retries:
                time.sleep(2.0 * (attempt + 1))
    return None, last


def _fetch_code(root: Path, out: Path, code: str, sleep_s: float):
    ts_code = _ts_code(code)
    op = _overlay_path(out, code)
    fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    df, err = fetch_one(_thread_pro(), ts_code)
    if err is not None or df is None:
        return code, {
            "code": code, "ts_code": ts_code, "status": "failed",
            "source": "tushare_stk_mins", "request_start": REQUEST_START,
            "request_end": REQUEST_END, "fetched_at": fetched_at,
            "error": err or "empty_response",
        }
    raw_hash = _raw_sha256(df)
    rows, invalid = _normalize(df, code)
    if not rows:
        return code, {
            "code": code, "ts_code": ts_code, "status": "failed",
            "source": "tushare_stk_mins", "request_start": REQUEST_START,
            "request_end": REQUEST_END, "fetched_at": fetched_at,
            "raw_sha256": raw_hash, "rows": 0, "invalid_rows": len(invalid),
            "error": "no_valid_rows",
        }
    days = sorted({r["time"][:10] for r in rows})
    cmp = _compare_cache(root, code, rows)
    overlay = {
        "code": code, "source": "tushare_stk_mins",
        "fetched_at": fetched_at, "request_start": REQUEST_START,
        "request_end": REQUEST_END, "raw_sha256": raw_hash,
        "saved_at": fetched_at,
        "rows": rows,
    }
    _write_json_atomic(op, overlay)
    entry = {
        "code": code, "ts_code": ts_code, "status": "ok",
        "source": "tushare_stk_mins", "request_start": REQUEST_START,
        "request_end": REQUEST_END, "fetched_at": fetched_at,
        "raw_sha256": raw_hash,
        "overlay_relpath": str(op.relative_to(root)).replace("\\", "/")
        if op.is_relative_to(root) else str(op).replace("\\", "/"),
        "rows": len(rows), "days": len(days),
        "first_event_time": rows[0]["time"], "last_event_time": rows[-1]["time"],
        "first_day": days[0], "last_day": days[-1],
        "invalid_rows": len(invalid), "invalid_examples": invalid[:5],
        **cmp,
    }
    time.sleep(sleep_s)
    return code, entry


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", default=None)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sleep", type=float, default=0.18)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--codes", default="", help="可选逗号分隔代码，仅调试用")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    out = Path(args.out).resolve() if args.out else (root / OUT_REL)
    out.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "repair_manifest.json"
    manifest = _load_json(manifest_path) if manifest_path.exists() else {}
    entries = manifest.get("entries") if isinstance(manifest.get("entries"), dict) else {}
    if args.codes:
        codes = sorted({x.strip().zfill(6) for x in args.codes.split(",") if x.strip()})
    else:
        codes = _candidate_codes(root)
    if args.limit:
        codes = codes[:args.limit]
    manifest.update({
        "schema": "osc-entry-quality-minute-repair.v1",
        "source": "tushare_stk_mins",
        "provider": "tushare.pro.stk_mins",
        "frequency": "5min",
        "request_start": REQUEST_START,
        "request_end": REQUEST_END,
        "event_time_rule": "bar end time as provided by tushare trade_time; no future bar used",
        "production_cache_modified": False,
        "overlay_dir": str((out / "minutes")).replace("\\", "/"),
        "started_at": manifest.get("started_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })
    skipped = 0
    todo = []
    for code in codes:
        op = _overlay_path(out, code)
        prev = entries.get(code) or {}
        if prev.get("status") == "ok" and op.exists():
            skipped += 1
        else:
            todo.append(code)
    print(json.dumps({"todo": len(todo), "skipped": skipped, "total": len(codes),
                      "workers": args.workers}, ensure_ascii=False), flush=True)
    ok = 0
    failed = 0
    if todo:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futs = {ex.submit(_fetch_code, root, out, code, args.sleep): code for code in todo}
            for idx, fut in enumerate(as_completed(futs), 1):
                code = futs[fut]
                try:
                    got_code, entry = fut.result()
                except Exception as exc:  # noqa: BLE001
                    got_code = code
                    entry = {"code": code, "status": "failed", "fetched_at":
                             datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                             "error": f"{type(exc).__name__}:{str(exc)[:100]}"}
                entries[got_code] = entry
                if entry.get("status") == "ok":
                    ok += 1
                else:
                    failed += 1
                manifest["entries"] = entries
                manifest["codes_requested"] = len(codes)
                manifest["codes_ok"] = sum(1 for v in entries.values() if v.get("status") == "ok")
                manifest["codes_failed"] = sum(1 for v in entries.values() if v.get("status") == "failed")
                manifest["rows_total"] = sum(int(v.get("rows") or 0) for v in entries.values())
                manifest["days_total"] = sum(int(v.get("days") or 0) for v in entries.values())
                manifest["added_times_total"] = sum(int(v.get("added_times") or 0) for v in entries.values())
                manifest["replaced_invalid_times_total"] = sum(
                    int(v.get("replaced_invalid_times") or 0) for v in entries.values())
                manifest["conflict_times_total"] = sum(
                    int(v.get("conflict_times") or 0) for v in entries.values())
                if idx % 10 == 0 or idx == len(todo) or entry.get("status") != "ok":
                    _write_json_atomic(manifest_path, manifest)
                if idx % 25 == 0 or idx == len(todo) or entry.get("status") != "ok":
                    print(json.dumps({"progress": idx, "total_todo": len(todo), "ok": ok,
                                      "skip": skipped, "fail": failed,
                                      "last_code": got_code,
                                      "rows": entry.get("rows") or 0}, ensure_ascii=False),
                          flush=True)
    manifest.update({
        "completed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "codes_requested": len(codes),
        "codes_ok": sum(1 for v in entries.values() if v.get("status") == "ok"),
        "codes_failed": sum(1 for k, v in entries.items() if v.get("status") == "failed"),
        "rows_total": sum(int(v.get("rows") or 0) for v in entries.values()),
        "days_total": sum(int(v.get("days") or 0) for v in entries.values()),
        "added_times_total": sum(int(v.get("added_times") or 0) for v in entries.values()),
        "replaced_invalid_times_total": sum(
            int(v.get("replaced_invalid_times") or 0) for v in entries.values()),
        "conflict_times_total": sum(int(v.get("conflict_times") or 0) for v in entries.values()),
    })
    manifest["entries"] = entries
    _write_json_atomic(manifest_path, manifest)
    print(json.dumps({k: manifest.get(k) for k in (
        "codes_requested", "codes_ok", "codes_failed", "rows_total", "days_total",
        "added_times_total", "replaced_invalid_times_total", "conflict_times_total")},
        ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
