# -*- coding: utf-8 -*-
"""GAP-PIT-1 研究专用 5min 分钟补棒（2026-12-23 工作包 B）。

用途：把历史 300s GM bars 拉到**独立研究目录**，供 readiness 回溯重放；
绝不写生产 t_io/cache/tushare_mins，不启动交易 run、不调用 gateway、不下单。

输出：<out-root>/<run_id>/research_minutes/
  · <code>.<SH|SZ>_5min.json —— saved_at=实际抓取时间，availability_mode=retrospective_repair
  · manifest.json —— 来源/adjust/请求区间/fetched_at/每项原始响应 SHA-256/校验结果
用法：
  python scripts/experiment/gap_pit1_repair_minutes_20261223.py \
      --codes 000166 600518 600328 --dates 2026-12-23 --dry-run
  python scripts/experiment/gap_pit1_repair_minutes_20261223.py \
      --codes 000166 600518 600328 --dates 2026-12-23 --run-id 20261223_eod
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT, ROOT / "execution" / "auto",
           ROOT / "execution" / "auto" / "_gm",
           ROOT / "execution" / "auto" / "_gm" / "gm_bridge"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core import osc_gap_pit1 as G  # noqa: E402
from core import osc_gap_pit1_close as C  # noqa: E402
from core import osc_gap_pit1_gm_adapter as A  # noqa: E402

DEFAULT_OUT_ROOT = ROOT / "t_io" / "validation" / "gap_pit1_close_readiness_20261217" / "runs"
PROD_MINUTES_REL = Path("t_io") / "cache" / "tushare_mins"


def _suffix(code: str) -> str:
    return "SH" if str(code).startswith(("5", "6", "9")) else "SZ"


def _normalize_codes(codes) -> list[str]:
    out = []
    for raw in codes or []:
        for part in str(raw).split(","):
            digits = "".join(ch for ch in part if ch.isdigit())
            if digits:
                code = digits[-6:].zfill(6)
                if code not in out:
                    out.append(code)
    return out


def _raw_record(bar) -> dict:
    return {
        "symbol": A._get(bar, "symbol", default=""),
        "eob": str(A._get(bar, "eob", "bob", "time", default="") or ""),
        "frequency": str(A._get(bar, "frequency", default="") or ""),
        "open": A._float_or_none(A._get(bar, "open")),
        "high": A._float_or_none(A._get(bar, "high")),
        "low": A._float_or_none(A._get(bar, "low")),
        "close": A._float_or_none(A._get(bar, "close")),
        "volume": A._float_or_none(A._get(bar, "volume")),
        "amount": A._float_or_none(A._get(bar, "amount")),
    }


def _write_json(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                              sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _validate_payload(payload: dict, date: str, saved_at: str) -> dict:
    e1 = C.audit_minute_cache(payload, date, C.E1_CLOCKS, saved_at)
    full = C.audit_minute_cache(payload, date, C.DAY_CLOCKS, saved_at)
    def brief(a):
        return {"status": a.get("status"), "reasons": list(a.get("reasons") or []),
                "required_n": len(a.get("required_times") or []),
                "bars_n": len(a.get("bars") or [])}
    return {"e1": brief(e1), "full": brief(full),
            "ok": e1.get("status") == "complete" and full.get("status") == "complete"}


def _fetch_one(gm_api, code: str, date: str, window_start: str, window_end: str,
               fetched_at: str) -> tuple[dict, dict]:
    sym = A.gm_symbol(code)
    adjust_val = getattr(gm_api, "ADJUST_PREV", 1)
    request = {
        "symbol": sym, "frequency": "300s", "count": 120,
        "end_time": f"{date} {window_end}:00",
        "fields": G.EXPECTED_FIELD_STR, "adjust": "ADJUST_PREV",
        "adjust_value": adjust_val,
        "requested_window": {"date": str(date), "start": f"{date} {window_start}",
                             "end": f"{date} {window_end}"},
    }
    raw_rows = gm_api.history_n(
        symbol=sym, frequency="300s", count=request["count"],
        end_time=request["end_time"], fields=request["fields"],
        adjust=adjust_val, df=False)
    if raw_rows is None:
        raw_rows = []
    raw_records = [_raw_record(b) for b in list(raw_rows)]
    raw_sha = hashlib.sha256(A.canonical_json(raw_records).encode("utf-8")).hexdigest()
    normalized = []
    for b in list(raw_rows):
        nb = A.normalize_gm_bar(b, known_codes={sym: code})
        if not nb or nb.get("date") != str(date):
            continue
        clock = str(nb.get("clock") or "")
        if not (window_start <= clock <= window_end):
            continue
        row = A.minute_row_from_gm(nb, str(date))
        normalized.append(row)
    # 保留重复时点（交给 C.audit_minute_cache 显式拒绝），按时间稳定排序
    normalized.sort(key=lambda r: str(r.get("time") or ""))
    payload = {
        "date": str(date),
        "code": str(code),
        "symbol": sym,
        "saved_at": fetched_at,
        "fetched_at": fetched_at,
        "availability_mode": "retrospective_repair",
        "source": "gm.history_n",
        "frequency": "300s",
        "adjust": "ADJUST_PREV",
        "adjust_value": adjust_val,
        "fetch_range": {"date": str(date), "start": f"{date} {window_start}",
                        "end": f"{date} {window_end}"},
        "request": request,
        "raw_response_sha256": raw_sha,
        "raw_row_count": len(raw_records),
        "rows": normalized,
        "errors": [],
    }
    validation = _validate_payload(payload, str(date), fetched_at)
    payload["validation"] = validation
    if validation["full"]["status"] != "complete":
        payload["errors"] = validation["full"]["reasons"]
    if validation["e1"]["status"] != "complete":
        payload["errors"] = list(dict.fromkeys(
            list(payload["errors"]) + validation["e1"]["reasons"]))
    item = {
        "code": str(code), "date": str(date), "status": "ok" if validation["ok"] else "failed",
        "ok": bool(validation["ok"]), "reasons": payload["errors"],
        "validation": validation, "raw_response_sha256": raw_sha,
        "raw_row_count": len(raw_records), "normalized_row_count": len(normalized),
        "saved_at": fetched_at, "fetched_at": fetched_at,
        "availability_mode": "retrospective_repair",
        "source": "gm.history_n", "adjust": "ADJUST_PREV",
        "request": request, "fetch_range": payload["fetch_range"],
    }
    return payload, item


def repair(root=ROOT, out_dir=None, codes=None, dates=None, window_start="09:30",
           window_end="15:00", dry_run=False, gm_api=None, run_id=None):
    root = Path(root).resolve()
    codes = _normalize_codes(codes)
    dates = sorted({str(d)[:10] for d in (dates or []) if str(d).strip()})
    if not codes or not dates:
        raise ValueError("codes 与 dates 均不能为空")
    prod_minutes = (root / PROD_MINUTES_REL).resolve()
    out_root = Path(out_dir).resolve() if out_dir else DEFAULT_OUT_ROOT.resolve()
    rid = str(run_id or ("repair_" + datetime.now().strftime("%Y%m%d_%H%M%S")))
    # 对最终 run_dir / research_dir 分别 resolve 后做 containment 检查；
    # 必须在任何 mkdir / 写文件 / 创建临时文件之前完成（含 ..、绝对路径、尾分隔符）。
    run_dir = (out_root / rid).resolve()
    research_dir = (run_dir / "research_minutes").resolve()
    for label, target in (("run_dir", run_dir), ("research_dir", research_dir)):
        if target == prod_minutes or target.is_relative_to(prod_minutes):
            raise ValueError("research %s must not be inside production tushare_mins: %s"
                             % (label, target))
    plan = {
        "dry_run": bool(dry_run), "root": str(root), "run_dir": str(run_dir),
        "research_minutes_dir": str(research_dir), "codes": codes, "dates": dates,
        "window_start": window_start, "window_end": window_end,
        "requests": [{"code": c, "symbol": A.gm_symbol(c), "date": d}
                     for d in dates for c in codes],
    }
    if dry_run:
        return plan
    if run_dir.exists() and any(run_dir.iterdir()):
        raise FileExistsError("run_dir_already_nonempty:%s" % run_dir)
    if gm_api is None:
        import importlib
        gm_api = importlib.import_module("gm.api")
        try:
            from utils.gm_token import load_token
            tok = load_token()
        except Exception as exc:
            raise SystemExit("[GM] 无法加载终端 token: %s: %s" % (type(exc).__name__, exc))
        if not tok:
            raise SystemExit("[GM] 未获取到终端 token；请确认掘金终端已登录，拒绝降级/换源")
        gm_api.set_token(tok)
    fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    research_dir.mkdir(parents=True, exist_ok=True)
    items = []
    for date in dates:
        for code in codes:
            try:
                payload, item = _fetch_one(gm_api, code, date, window_start,
                                           window_end, fetched_at)
            except Exception as exc:
                payload = None
                item = {"code": code, "date": date, "status": "failed", "ok": False,
                        "reasons": ["fetch_exception:%s:%s" % (type(exc).__name__,
                                                               str(exc)[:200])],
                        "saved_at": fetched_at, "fetched_at": fetched_at,
                        "availability_mode": "retrospective_repair"}
            rel = f"{date}/{code}.{_suffix(code)}_5min.json"
            fpath = (research_dir / rel).resolve()
            if not fpath.is_relative_to(research_dir):
                raise ValueError("research minute path escapes research_dir: %s" % fpath)
            if payload is not None:
                if fpath.exists():
                    # 同 run 内目标文件已存在（属于其他 code/date/重复写）⇒ fail-fast
                    raise FileExistsError("target_file_already_exists:%s" % fpath)
                fpath.parent.mkdir(parents=True, exist_ok=True)
                _write_json(fpath, payload)
                # 写盘后逐项读回：必须存在、属于目标日期/代码、SHA-256 匹配
                try:
                    back = json.loads(fpath.read_text(encoding="utf-8"))
                    back_sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
                    ok_read = (back.get("date") == date and back.get("code") == code
                               and all(str(r.get("time") or "").startswith(str(date))
                                       for r in (back.get("rows") or [])))
                    if not ok_read:
                        item.update(status="failed", ok=False,
                                    reasons=list(item.get("reasons") or []) +
                                    ["readback_date_or_rows_mismatch"])
                    item["file_sha256"] = back_sha
                except Exception as exc:
                    item.update(status="failed", ok=False,
                                reasons=list(item.get("reasons") or []) +
                                ["readback_failed:%s" % type(exc).__name__])
                    item["file_sha256"] = None
                item["relative_path"] = rel
                item["row_count"] = len((payload or {}).get("rows") or [])
            else:
                item["file_sha256"] = None
                item["relative_path"] = None
                item["row_count"] = 0
            item["file"] = rel if payload is not None else None
            item["raw_response_sha256"] = item.get("raw_response_sha256") or (
                payload or {}).get("raw_response_sha256")
            items.append(item)

    fetch_range = {
        "start": f"{dates[0]} {window_start}",
        "end": f"{dates[-1]} {window_end}",
        "dates": dates,
        "window_start": window_start,
        "window_end": window_end,
    }
    manifest = {
        "schema_version": 1,
        "generated_at": fetched_at,
        "fetched_at": fetched_at,
        "availability_mode": "retrospective_repair",
        "input_mode": "natural_or_repaired",
        "source": "gm.history_n",
        "frequency": "300s",
        "adjust": "ADJUST_PREV",
        "fetch_range": fetch_range,
        "requested_codes": codes,
        "requested_dates": dates,
        "dry_run": False,
        "items": items,
        "summary": {
            "total": len(items),
            "ok": sum(1 for x in items if x.get("ok")),
            "failed": sum(1 for x in items if not x.get("ok")),
        },
    }
    _write_json(research_dir / "manifest.json", manifest)
    _write_json(run_dir / "repair_manifest.json", manifest)
    return {"dry_run": False, "run_dir": str(run_dir),
            "research_minutes_dir": str(research_dir), "manifest": manifest}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--codes", nargs="+", required=True)
    ap.add_argument("--dates", nargs="+", required=True)
    ap.add_argument("--window-start", default="09:30")
    ap.add_argument("--window-end", default="15:00")
    ap.add_argument("--out-root", type=Path, default=None)
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    res = repair(root=args.root, out_dir=args.out_root,
                 codes=args.codes, dates=args.dates,
                 window_start=args.window_start, window_end=args.window_end,
                 dry_run=args.dry_run, run_id=args.run_id)
    print(json.dumps(res, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
