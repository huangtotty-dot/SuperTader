# -*- coding: utf-8 -*-
"""为 V6 前向研究拉取完整单日 5min 证据；只写 validation，不改生产缓存。"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from analysis.index_regime_intraday import _iri_fetch_stk_mins_one_day  # noqa: E402
from core import osc_full_hold_shadow as FH  # noqa: E402
from core.chart_cache import fetch_minute_tencent  # noqa: E402
from scripts.experiment import osc_profit_protection_replay_20261216 as B  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_heat_age_forward_v6" / "source_bars"


def normalize_rows(frame, date):
    if frame is None or frame.empty:
        return []
    output = {}
    for source in frame.to_dict("records"):
        time_text = str(source.get("time") or "")
        if not time_text.startswith(str(date)):
            continue
        try:
            values = {k: float(source[k]) for k in ("open", "high", "low", "close", "volume")}
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if (not all(math.isfinite(v) for v in values.values())
                or min(values[k] for k in ("open", "high", "low", "close")) <= 0
                or values["volume"] < 0 or values["high"] < values["low"]):
            continue
        output[time_text] = {"time": time_text, **values,
                             "amount": float(source.get("amount") or 0.0)}
    return [output[key] for key in sorted(output)]


def audit_rows(rows, date):
    times = {r["time"][11:16] for r in rows if r["time"][:10] == str(date)}
    expected = B.expected_times(pop_day=False)
    missing = [t for t in expected if t not in times]
    return {"rows": len(rows), "expected_intraday_bars": len(expected),
            "complete_day": not missing, "missing_times": missing,
            "first_time": min(times) if times else None, "last_time": max(times) if times else None}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    parser.add_argument("--codes", default="", help="可选，逗号分隔；默认读取当日P1计划")
    parser.add_argument("--provider", choices=("auto", "tushare", "tencent"), default="auto")
    args = parser.parse_args()
    day = str(args.date)
    if args.codes:
        codes = [x.strip() for x in args.codes.split(",") if x.strip()]
    else:
        plan, _ = FH.load_plan(ROOT, day)
        codes = [str(r["code"]) for r in (plan or {}).get("positions") or []]
    if not codes:
        raise SystemExit("没有可拉取的持仓代码；不探测无关股票")
    OUT.mkdir(parents=True, exist_ok=True)
    payload = {"schema": 1, "date": day, "frequency": "5min", "requested_provider": args.provider,
               "fetched_at": datetime.now().isoformat(timespec="seconds"),
               "production_cache_modified": False, "rows_by_code": {}, "audit": {}}
    for i, code in enumerate(sorted(set(codes))):
        ts_code = code + B.suffix(code)
        rows, source, errors = [], None, []
        try:
            if args.provider in ("auto", "tushare"):
                frame = _iri_fetch_stk_mins_one_day(ts_code, day, "5min")
                rows, source = normalize_rows(frame, day), "tushare_stk_mins"
            if args.provider == "tencent" or (args.provider == "auto" and not rows):
                frame = fetch_minute_tencent(ts_code, "5min", 640)
                rows, source = normalize_rows(frame, day), "tencent_mkline"
            audit = audit_rows(rows, day)
            audit["status"] = "ok" if audit["complete_day"] else "incomplete_day"
            audit["source"] = source
            if rows:
                payload["rows_by_code"][code] = rows
        except Exception as exc:  # 单票失败隔离，其他票继续；不打印凭证或请求详情
            errors.append(type(exc).__name__)
            audit = {"status": "fetch_error", "complete_day": False, "source": source,
                     "error_types": errors}
        payload["audit"][code] = audit
        print(json.dumps({"code": code, **audit}, ensure_ascii=False))
        if i + 1 < len(set(codes)):
            time.sleep(0.4)
    path = OUT / f"{day}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(tmp, path)
    complete = sum(bool(v.get("complete_day")) for v in payload["audit"].values())
    print(json.dumps({"path": str(path), "complete_codes": complete, "requested_codes": len(set(codes)),
                      "production_cache_modified": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
