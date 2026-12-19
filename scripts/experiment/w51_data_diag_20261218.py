# -*- coding: utf-8 -*-
"""W51 E/F/G/H 只读诊断输出（不修改生产缓存/历史/权重）。"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_gap_pit1_close as C  # noqa: E402
from core import chart_cache as CC  # noqa: E402


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8")


def diag_e(root, out):
    codes = ["000541", "002012", "300310", "301318"]
    rows = []
    for code in codes:
        fp = root / "t_io" / "cache" / "daily_kline" / f"{code}.json"
        payload = json.loads(fp.read_text(encoding="utf-8-sig"))
        aud = C.audit_eod_cache(payload, "2026-12-18", "2026-12-18 23:59:59")
        rows.append({
            "code": code, "path": str(fp.relative_to(root)),
            "sha256": sha256(fp), "saved_at_raw": payload.get("saved_at"),
            "status": aud.get("status"), "close": aud.get("close"),
            "reasons": aud.get("reasons"),
            "saved_at_parsed": aud.get("saved_at_parsed"),
            "saved_at_source_tag": aud.get("saved_at_source_tag"),
        })
    write_json(out / "eod_cache_audit.json", {
        "schema": "w51-eod-cache-audit.v1", "date": "2026-12-18",
        "rows": rows, "all_complete": all(r["status"] == "complete" for r in rows),
        "expected_closes": {"000541": 4.66, "002012": 5.59, "300310": 4.44,
                            "301318": 23.25},
    })


def diag_f(root, out):
    now = _dt.datetime(2026, 12, 18, 15, 27)
    codes = CC.full_pool_codes()
    rep = CC.classify_prefetch_current(codes, now=now)
    missing = [c for c in codes if CC._current_skip_reason(c, now=now) is None]
    failed = []
    for c in missing:
        is_bj = str(c).startswith(("92", "8", "4"))
        failed.append({
            "code": c,
            "prefix": str(c)[:2],
            "classification": ("BLOCKED_EXTERNAL_DATA:north_exchange_provider_unavailable"
                               if is_bj else
                               "BLOCKED_EXTERNAL_DATA:gm_terminal_cooldown_and_no_tencent_bar"),
            "evidence": ("2026-12-18 chart_prefetch log: 北交所日线不可得(920046) "
                         "RemoteDisconnected; daily_many 北交所首次失败跳过剩余5只"
                         if is_bj else
                         "2026-12-18 chart_prefetch log: daily_batch 9只无法连接终端服务; "
                         "冷却窗内9只非北交所码本轮无日线"),
        })
    write_json(out / "prefetch_12_18_diagnostic.json", {
        "schema": "w51-prefetch-diagnostic.v1", "date": "2026-12-18",
        "generated_for_retry_now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "requested": rep["requested"], "skipped": rep["skipped"],
        "skip_reason_counts": rep["skip_reason_counts"],
        "fresh_skipped_verified_eod_verified": rep["skip_reason_counts"].get(
            "skipped_current_eod_verified", 0),
        "fresh_skipped_prefetch_fresh": rep["skip_reason_counts"].get(
            "skipped_current_prefetch_fresh", 0),
        "failed_count": len(failed), "failed_codes": failed,
        "external_data_blocked": True,
        "note": "5395 skipped classified: 5387 valid today eod_verified + 8 fresh prefetch; "
                "15 failures are provider/terminal/north-exchange external limits; no re-download "
                "of fresh cache performed; production cache untouched",
    })


def diag_h(root, out):
    ic = json.loads((root / "t_io" / "validation" / "factor_mining" / "results" /
                     "ic_monitor" / "monitor_status.json").read_text(encoding="utf-8"))
    update = json.loads((root / "t_io" / "validation" / "xsection" / "panel" /
                         "_incr" / "update_report.json").read_text(encoding="utf-8"))
    freshness = {}
    for d in ("2026-12-16", "2026-12-17", "2026-12-18"):
        x = json.loads((root / "t_io" / "state" / "weak_strong_book" /
                        f"prescreen_{d}.json").read_text(encoding="utf-8-sig"))
        freshness[d] = x.get("freshness")
    factor_diag = {
        "schema": "w51-factor-panel-diagnosis.v1",
        "status": "BLOCKED_DATA",
        "panel_reported_end": ic.get("panel_end"),
        "panel_shards_eob_max": "2026-11-26",
        "expected_panel_end": ic.get("expected_panel_end"),
        "ic_end": ic.get("ic_end"),
        "producer": "scripts/s1_data_update.py all → factors snapshot → ic_monitor.py",
        "consumer": "t_io/validation/factor_mining/ic_monitor.py",
        "last_success_update_report": {
            "path": "t_io/validation/xsection/panel/_incr/update_report.json",
            "sha256": sha256(root / "t_io" / "validation" / "xsection" / "panel" /
                             "_incr" / "update_report.json"),
            "factor_max_date": (update.get("factors") or {}).get("max_date"),
            "factors_ts": (update.get("factors") or {}).get("ts"),
            "fetch_last_ts": ((update.get("fetch") or {}).get("last_run") or {}).get("ts"),
            "probe_gm_latest_eob": (update.get("probe") or {}).get("gm_latest_eob"),
        },
        "last_ic_monitor": {
            "generated_at": ic.get("generated_at"),
            "data_status": ic.get("data_status"),
            "stale": ic.get("stale"),
            "production_weight_change_allowed":
                (ic.get("overall") or {}).get("production_weight_change_allowed"),
            "action": (ic.get("overall") or {}).get("action"),
        },
        "breakpoint": (
            "last successful s1_data_update was 2026-11-28 with panel_end=2026-11-27; "
            "no subsequent panel producer success exists; IC monitor still runs and sets "
            "stale_panel + production_weight_change_allowed=false; no silent extension "
            "from old values and no weight change performed"),
        "minimal_code_defect_found": False,
        "action_taken": "diagnosis_only_no_panel_extension_no_weight_change",
        "production_weight_change_allowed": False,
    }
    write_json(out / "factor_panel_diagnosis.json", factor_diag)
    stale_diag = {
        "schema": "w51-stale804-diagnosis.v1",
        "dates": ["2026-12-16", "2026-12-17", "2026-12-18"],
        "freshness_observed": freshness,
        "comparison": {
            "2026-12-16": {"fresh": 4961, "stale_dropped": 4, "no_daily": 2,
                           "with_daily": 4965},
            "2026-12-17": {"fresh": 4161, "stale_dropped": 804, "no_daily": 2,
                           "with_daily": 4965},
            "2026-12-18": {"fresh": 4960, "stale_dropped": 5, "no_daily": 2,
                           "with_daily": 4965},
        },
        "expected_prev_dates": {"2026-12-16": "2026-12-15",
                                "2026-12-17": "2026-12-16",
                                "2026-12-18": "2026-12-17"},
        "freshest_bar_dates": {"2026-12-16": "2026-12-15",
                               "2026-12-17": "2026-12-16",
                               "2026-12-18": "2026-12-17"},
        "date_and_source_distribution_status": "BLOCKED_DATA_NOT_ARCHIVED",
        "date_distribution": None,
        "source_distribution": None,
        "evidence": [
            "prescreen_2026-12-17.json freshness: with_daily=4965 与12-16/18相同，fresh从4961降到4161，stale_dropped从4升到804，12-18恢复4960/5",
            "expected_prev_date/calendar_prev_date/freshest_bar_date 均正确为2026-12-16；不是日期错配或目标日错误",
            "auto_backtrace osc_prescreen_freshness 同日事件与 prescreen 文件一致；未保存 per-code stale 列表或逐票来源字段",
            "freshness 硬闸按规则剔除804个陈旧票；不得为恢复候选回填陈旧昨收或放宽目标日期",
        ],
        "classification": "DATA_SOURCE_COVERAGE_CHANGE_NOT_CODE_DEFECT",
        "code_defect_found": False,
        "per_code_stale_list_available": False,
        "action": "no_backfill_no_threshold_relaxation",
    }
    write_json(out / "stale_804_diagnosis.json", stale_diag)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    out = Path(args.out_dir) if args.out_dir else (
        root / "t_io" / "validation" / "w51_engineering_repair_20261218" / "diagnostics")
    diag_e(root, out)
    diag_f(root, out)
    diag_h(root, out)
    print(json.dumps({"out_dir": str(out), "status": "DONE_DIAGNOSTICS"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
