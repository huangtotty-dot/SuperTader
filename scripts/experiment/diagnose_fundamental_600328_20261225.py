"""600328 冻结影子样本的只读分层诊断；不调用 _get_bars、不写行情缓存。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import urllib.parse

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.market_data.http_pool import pooled_get
from core.osc_fundamental_shadow import D1_CLOCKS, _bars_path, _f, _read_json

DAY0, DAY1, CODE = "2026-12-23", "2026-12-24", "600328"


def main():
    params = {
        "secid": "1.600328", "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": "5", "fqt": "0", "beg": DAY0.replace("-", ""),
        "end": DAY1.replace("-", ""), "lmt": "1000",
    }
    path = "/api/qt/stock/kline/get?" + urllib.parse.urlencode(params)
    report = {"code": CODE, "d0": DAY0, "d1": DAY1, "adjustment": "fqt=0",
              "host": "push2his.eastmoney.com", "request": {"status": "not_run"},
              "cache": {"path": str(_bars_path(ROOT, DAY0, CODE))}}
    try:
        txt = pooled_get("push2his.eastmoney.com", path, 12.0,
                         {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"},
                         encoding="utf-8")
        report["request"] = {"status": "ok", "response_empty": not bool(txt),
                             "response_bytes": len(txt.encode("utf-8")),
                             "response_sha256": hashlib.sha256(txt.encode("utf-8")).hexdigest()}
        try:
            obj = json.loads(txt)
        except ValueError as exc:
            report["parse"] = {"status": "invalid_json", "error": str(exc)[:200]}
            obj = None
    except Exception as exc:
        report["request"] = {"status": "failed", "error_type": type(exc).__name__,
                             "error": str(exc)[:300]}
        obj = None
    if obj is not None:
        data = obj.get("data") if isinstance(obj, dict) else None
        klines = data.get("klines") if isinstance(data, dict) else None
        report["response_structure"] = {"top_level_type": type(obj).__name__,
                                        "data_type": type(data).__name__,
                                        "klines_type": type(klines).__name__}
        klines = klines if isinstance(klines, list) else []
        raw_by_day = {day: set() for day in (DAY0, DAY1)}
        parsed_by_day = {day: set() for day in (DAY0, DAY1)}
        reasons = {"too_few_columns": 0, "invalid_timestamp": 0, "invalid_ohlc": 0}
        stamps = []
        for line in klines:
            parts = str(line).split(",")
            stamp = parts[0] if parts else ""
            stamps.append(stamp)
            if len(parts) < 7:
                reasons["too_few_columns"] += 1
                continue
            if len(stamp) < 16:
                reasons["invalid_timestamp"] += 1
                continue
            day, hhmm = stamp[:10], stamp[11:16]
            if day in raw_by_day:
                raw_by_day[day].add(hhmm)
            o, c, h, lo = (_f(parts[i]) for i in (1, 2, 3, 4))
            if None in (o, c, h, lo) or min(o, c, h, lo) <= 0:
                reasons["invalid_ohlc"] += 1
                continue
            if day in parsed_by_day:
                parsed_by_day[day].add(hhmm)
        report["rows"] = {"raw_count": len(klines), "first_stamp": min(stamps) if stamps else None,
                          "last_stamp": max(stamps) if stamps else None,
                          "filtered_reasons": reasons}
        report["coverage"] = {}
        for day, required in ((DAY0, ("10:00",)), (DAY1, D1_CLOCKS)):
            report["coverage"][day] = {
                "raw_required": {clock: clock in raw_by_day[day] for clock in required},
                "parsed_required": {clock: clock in parsed_by_day[day] for clock in required},
                "raw_count": len(raw_by_day[day]), "parsed_count": len(parsed_by_day[day]),
                "raw_times": sorted(raw_by_day[day])}
    cache = _read_json(report["cache"]["path"])
    report["cache"].update({
        "readable_dict": isinstance(cache, dict),
        "d0_match": isinstance(cache, dict) and cache.get("d0") == DAY0,
        "d1_match": isinstance(cache, dict) and cache.get("d1") == DAY1,
        "has_bars": isinstance(cache, dict) and bool(cache.get("bars")),
    })
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
