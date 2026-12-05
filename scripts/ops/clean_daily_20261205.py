# -*- coding: utf-8 -*-
"""日线缓存清洗（2026-12-05）：补齐活跃股的缺失尾部 + 修 4 个过期指数。

审计发现（2026-12-05）
- 全市场非北交所 5537 个文件：无重复日期、无乱序、无 OHLC 违规、无 NaN；
- 但 **2230 只在 12-04 有成交的股票，日线尾部停在 11-26～12-03**（1434 只停在 12-01）；
- 4 个指数缓存过期：sh000300 停在 12-02；sh000510 / sh000905 停在 09-28；sz399106 停在 09-30。

口径
- 个股：`daily_kline_raw(..., days=800, qfq=True)` 取腾讯前复权 → `merge_daily_cache` 按日期并集合并
  （**不覆盖、不截短**；未确认的盘中快照根按既有闸丢弃）。
- 指数：同样取腾讯前复权，按日期并集合并后原子写（保留原有 `src` 等字段）。
- 只写 `t_io/cache/daily_kline/`；不碰账本/策略；日志 `t_io/logs/clean_daily_20261205.jsonl`。

用法：
    python scripts/ops/clean_daily_20261205.py --dry-run
    python scripts/ops/clean_daily_20261205.py --index
    python scripts/ops/clean_daily_20261205.py --stocks --workers 6
    python scripts/ops/clean_daily_20261205.py --index --stocks --workers 6
"""
import argparse
import glob
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from core.market_data.tencent_provider import (  # noqa: E402
    TencentProvider, daily_kline_raw, merge_daily_cache)
from core.market_data.http_pool import pooled_get  # noqa: E402

DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
LOG = os.path.join(ROOT, "t_io", "logs", "clean_daily_20261205.jsonl")
TARGET = "2026-12-04"
INDEXES = ["sh000300", "sh000510", "sh000905", "sz399106"]
HOST = "web.ifzq.gtimg.cn"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.qq.com/",
           "Connection": "keep-alive"}


def last_date(fp):
    try:
        rows = json.load(open(fp, encoding="utf-8")).get("rows") or []
        return rows[-1]["date"] if rows else None
    except Exception:
        return None


def fetch_index(sym, days=2000):
    path = f"/appstock/app/fqkline/get?param={sym},day,,,{int(days)},qfq"
    raw = pooled_get(HOST, path, 10, HEADERS, encoding="utf-8")
    data = json.loads(raw)
    node = ((data or {}).get("data") or {}).get(sym) or {}
    kline = node.get("day") or node.get("qfqday") or []
    rows = []
    for i in kline:
        if len(i) < 6:
            continue
        r = {"date": str(i[0])[:10], "open": float(i[1]), "close": float(i[2]),
             "high": float(i[3]), "low": float(i[4]), "volume": float(i[5] or 0)}
        if len(i) >= 7 and str(i[6]).replace('.', '').isdigit():
            r["amount"] = float(i[6])
        rows.append(r)
    return rows


def fix_index(sym, dry=False):
    fp = os.path.join(DAILY, f"index_{sym}.json")
    old = json.load(open(fp, encoding="utf-8")) if os.path.exists(fp) else {"rows": []}
    old_rows = [r for r in (old.get("rows") or []) if r.get("date")]
    before = old_rows[-1]["date"] if old_rows else None
    try:
        new_rows = fetch_index(sym)
    except Exception as e:
        return {"sym": sym, "status": "fetch_fail", "error": str(e)[:120], "before": before}
    if not new_rows:
        return {"sym": sym, "status": "empty", "before": before}
    by_date = {str(r.get("date")): dict(r) for r in old_rows if r.get("date")}
    for r in new_rows:
        d = r["date"]
        base = dict(by_date.get(d, {}))
        base["date"] = d
        base.update({k: r[k] for k in ("open", "close", "high", "low", "volume")})
        if "amount" in r:
            base["amount"] = r["amount"]
        by_date[d] = base
    merged = [by_date[k] for k in sorted(by_date)]
    if not dry:
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"rows": merged, "saved_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                      f, ensure_ascii=False)
        os.replace(tmp, fp)
    return {"sym": sym, "status": "ok", "before": before, "after": merged[-1]["date"],
            "rows": len(merged), "added": len(merged) - len(old_rows)}


def stale_codes():
    out = []
    for f in glob.glob(os.path.join(DAILY, "*.json")):
        name = os.path.basename(f)
        if name.startswith("index_"):
            continue
        code = name[:-5]
        if code[0] in "48":
            continue
        d = last_date(f)
        if d and d < TARGET:
            out.append(code)
    return out


def live_traded(codes):
    p = TencentProvider()
    q = p.snapshot_auction_many(codes, chunk_size=900)
    live = [c for c in codes
            if (q.get(c) or {}).get("ts_date") == TARGET
            and ((q.get(c) or {}).get("vol_hand") or 0) > 0]
    return live, len(q), getattr(p, "last_chunk_failures", None)


def fix_one(code, dry=False):
    fp = os.path.join(DAILY, f"{code}.json")
    before = last_date(fp)
    try:
        df = daily_kline_raw(code, days=800, qfq=True)
    except Exception as e:
        return {"code": code, "status": "fetch_fail", "error": str(e)[:120], "before": before}
    if df is None or df.empty:
        return {"code": code, "status": "empty", "before": before}
    after = str(df["date"].iloc[-1])
    if not dry:
        merge_daily_cache(code, df)
    return {"code": code, "status": "ok", "before": before, "after": after,
            "bars": int(len(df))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", action="store_true")
    ap.add_argument("--stocks", action="store_true")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if not (args.index or args.stocks or args.dry_run):
        ap.error("至少给 --index / --stocks / --dry-run")

    log = open(LOG, "a", encoding="utf-8") if not args.dry_run else None

    def emit(rec):
        if log:
            log.write(json.dumps(rec, ensure_ascii=False) + "\n")
            log.flush()

    if args.index:
        for sym in INDEXES:
            r = fix_index(sym, dry=args.dry_run)
            print("index", r)
            emit(r)

    if args.stocks:
        stale = stale_codes()
        print("stale non-BJ", len(stale))
        live, got, fails = live_traded(stale)
        print("quotes", got, "chunk_failures", fails, "live&traded", len(live))
        if args.limit:
            live = live[: args.limit]
        t0 = time.time()
        ok = fail = 0
        done = 0
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futs = {ex.submit(fix_one, c, args.dry_run): c for c in live}
            for fu in as_completed(futs):
                done += 1
                try:
                    r = fu.result()
                except Exception as e:
                    r = {"code": futs[fu], "status": "error", "error": str(e)[:120]}
                if r.get("status") == "ok":
                    ok += 1
                else:
                    fail += 1
                emit(r)
                if done % 200 == 0:
                    print("... %d/%d ok=%d fail=%d %.0fs" % (done, len(live), ok, fail, time.time() - t0))
        print("stocks done ok=%d fail=%d in %.0fs" % (ok, fail, time.time() - t0))

    if log:
        log.close()


if __name__ == "__main__":
    main()
