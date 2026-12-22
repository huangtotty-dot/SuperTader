# -*- coding: utf-8 -*-
"""任务 B：沪深300/科创50 指数共享缓存受控补齐（2026-12-22）。

用法：
  python scripts/experiment/repair_index_cache_20261222.py           # dry-run（只读，不写缓存）
  python scripts/experiment/repair_index_cache_20261222.py --apply   # 备份后正式合并

流程：备份 index_sh000300/index_sh000688 → 同一 MarketDataFacade 严格历史路径取目标日
（GM→腾讯→东财，目标日必须有效且成交额不得为 amount=volume 伪值）→ 安全合并入共享缓存
（merge_index_daily_cache，不截短历史/保留 amount/原子写/eod_verified 仅验证日）→ 核验：
行数不缩短、日期递增无重复无 forming、目标日 amount 完整、12-22 可被 ic_monitor.resolve_as_of
识别、官方 equity_daily_2026-12-22.json 哈希与关键值不变。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATES = ("2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22")
INDEXES = ("sh000300", "sh000688")
CACHE_DIR = ROOT / "t_io" / "cache" / "daily_kline"
OUT_DIR = ROOT / "t_io" / "validation" / "index_cache_repair_20261222"
OFFICIAL = ROOT / "t_io" / "metrics" / "equity_daily_2026-12-22.json"
EXPECTED_BENCH = -0.007751801898953192
EXPECTED_ALPHA = -0.0015625766002977937


def sha256(fp: Path):
    fp = Path(fp)
    return hashlib.sha256(fp.read_bytes()).hexdigest() if fp.exists() else None


def cache_snapshot(idx):
    fp = CACHE_DIR / f"index_{idx}.json"
    d = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else {}
    rows = d.get("rows") or []
    return {
        "path": str(fp), "sha256": sha256(fp),
        "exists": fp.exists(), "n_rows": len(rows),
        "first_date": rows[0].get("date") if rows else None,
        "last_date": rows[-1].get("date") if rows else None,
        "forming": d.get("forming") or [],
        "eod_verified": d.get("eod_verified") or [],
        "saved_at": d.get("saved_at"), "source": d.get("source"),
        "target_rows": {x: next((r for r in rows if str(r.get("date"))[:10] == x), None)
                        for x in DATES},
    }


def fetch_target(idx, day):
    from core.market_data.facade import MarketDataFacade
    fac = MarketDataFacade()
    df = fac.index_daily(idx, days=800, end_date=day, require_date=True)
    row = None
    if df is not None and not df.empty:
        sub = df[df["date"].astype(str).str[:10] == day]
        if not sub.empty:
            row = {k: (float(sub.iloc[-1][k]) if k != "date" else str(sub.iloc[-1][k])[:10])
                   for k in ("date", "open", "high", "low", "close", "volume", "amount")}
    info = {
        "idx": idx, "date": day, "source": (df.attrs.get("source") if df is not None else None),
        "n_df": 0 if df is None else len(df),
        "valid_date": bool(row) and MarketDataFacade._index_date_valid(df, day),
        "amount_complete": bool(row) and MarketDataFacade._index_amount_complete(df, day),
        "row": row,
    }
    return df, info


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if args.apply:
        bdir = OUT_DIR / "backup"
        bdir.mkdir(parents=True, exist_ok=True)
        for idx in INDEXES:
            fp = CACHE_DIR / f"index_{idx}.json"
            if fp.exists():
                shutil.copy2(fp, bdir / fp.name)

    before = {idx: cache_snapshot(idx) for idx in INDEXES}
    off_before = {"sha256": sha256(OFFICIAL),
                  "data": json.loads(OFFICIAL.read_text(encoding="utf-8")) if OFFICIAL.exists() else {}}
    plan = []
    for idx in INDEXES:
        for day in DATES:
            df, info = fetch_target(idx, day)
            info["df"] = df
            plan.append(info)

    dry = {"apply": bool(args.apply), "dates": list(DATES), "indexes": list(INDEXES),
           "before": before, "official_before": {"sha256": off_before["sha256"],
                                                 "benchmark_ret": off_before["data"].get("benchmark_ret"),
                                                 "alpha": off_before["data"].get("alpha")},
           "fetched": [{k: v for k, v in x.items() if k != "df"} for x in plan]}
    ok_fetch = all(x["valid_date"] and x["amount_complete"] for x in plan)
    dry["fetch_all_valid"] = ok_fetch
    if not args.apply:
        print(json.dumps(dry, ensure_ascii=False, indent=1))
        return 0 if ok_fetch else 3

    if not ok_fetch:
        dry["status"] = "BLOCKED_EXTERNAL_DATA"
        (OUT_DIR / "apply_report.json").write_text(
            json.dumps(dry, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(dry, ensure_ascii=False, indent=1))
        return 3

    from core.market_data.tencent_provider import merge_index_daily_cache
    merges = []
    for item in plan:
        out = merge_index_daily_cache(
            item["idx"], item["df"], source=item["source"],
            eod_verified_dates=[item["date"]], end_date=item["date"],
            cache_dir=str(CACHE_DIR))
        merges.append({"idx": item["idx"], "date": item["date"], **out})
    dry["merges"] = merges
    after = {idx: cache_snapshot(idx) for idx in INDEXES}
    off_after_data = json.loads(OFFICIAL.read_text(encoding="utf-8")) if OFFICIAL.exists() else {}
    off_after = {"sha256": sha256(OFFICIAL),
                 "benchmark_ret": off_after_data.get("benchmark_ret"),
                 "alpha": off_after_data.get("alpha")}
    checks = {}
    for idx in INDEXES:
        d = json.loads((CACHE_DIR / f"index_{idx}.json").read_text(encoding="utf-8"))
        rows = d.get("rows") or []
        dates = [str(r.get("date"))[:10] for r in rows]
        checks[idx] = {
            "rows_not_shortened": len(rows) >= before[idx]["n_rows"],
            "dates_strictly_increasing": dates == sorted(set(dates)),
            "no_forming": not (d.get("forming") or []),
            "last_date_2026_12_22": bool(dates) and dates[-1] == "2026-12-22",
            "all_target_rows_present": all(x in dates for x in DATES),
            "target_rows": {x: next((r for r in rows if str(r.get("date"))[:10] == x), None)
                            for x in DATES},
            "target_amount_complete": all(
                (next((r for r in rows if str(r.get("date"))[:10] == x), None) or {}).get("amount", 0) > 0
                and abs(float((next((r for r in rows if str(r.get("date"))[:10] == x), None) or {}).get("amount", 0))
                        - float((next((r for r in rows if str(r.get("date"))[:10] == x), None) or {}).get("volume", 0))) > 1.0
                for x in DATES),
            "eod_verified_has_2026_12_22": "2026-12-22" in (d.get("eod_verified") or []),
            "amount_all_present": all(float(r.get("amount") or 0) > 0 for r in rows),
        }
    from t_io.validation.factor_mining import ic_monitor as IM
    cal = IM.resolve_as_of("2026-12-22", CACHE_DIR)
    checks["ic_monitor_resolve_as_of"] = {
        "as_of": str(cal.get("as_of").date()) if cal.get("as_of") is not None else None,
        "calendar_verified": cal.get("calendar_verified"),
        "calendar_source": cal.get("calendar_source"),
    }
    checks["official_equity"] = {
        "sha256_unchanged": off_before["sha256"] == off_after["sha256"],
        "benchmark_ret_unchanged": off_before["data"].get("benchmark_ret") == off_after["benchmark_ret"],
        "alpha_unchanged": off_before["data"].get("alpha") == off_after["alpha"],
        "benchmark_ret_expected": abs(float(off_after["benchmark_ret"] or 0) - EXPECTED_BENCH) < 1e-15,
        "alpha_expected": abs(float(off_after["alpha"] or 0) - EXPECTED_ALPHA) < 1e-15,
    }
    dry["after"] = after
    dry["official_after"] = off_after
    dry["checks"] = checks
    dry["status"] = "applied" if all(
        all(v for k, v in c.items() if isinstance(v, bool)) for c in
        [checks["sh000300"], checks["sh000688"],
         {"ic": checks["ic_monitor_resolve_as_of"]["as_of"] == "2026-12-22"
          and checks["ic_monitor_resolve_as_of"]["calendar_verified"] is True},
         {"off": all(v for k, v in checks["official_equity"].items())}]
    ) else "applied_with_failed_checks"
    (OUT_DIR / "apply_report.json").write_text(
        json.dumps(dry, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: dry[k] for k in ("status", "checks", "official_after")},
                     ensure_ascii=False, indent=1))
    return 0 if dry["status"] == "applied" else 4


if __name__ == "__main__":
    raise SystemExit(main())
