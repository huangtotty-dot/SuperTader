# -*- coding: utf-8 -*-
"""修复日线缓存里的成交量单位异常（2026-11-29）。

症状：某只股票 K 线量柱最后一天是前一天的 ~100 倍（科创板「股」被当成「手」写进缓存），
整幅图的量柱被压扁。

做法：逐行与**前 20 行成交量中位数**比较，ratio >15 ⇒ ÷100、ratio <1/15 ⇒ ×100
（最多 3 次）。只改异常行；正常行不动，因此对全市场安全。

用法：
  python scripts/ops/fix_daily_volume_units.py [--dry] [--codes 688757 ...]
"""
import argparse
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIR = os.path.join(BASE, "t_io", "cache", "daily_kline")
HI, LO = 30.0, 1.0 / 30.0
RECENT = 10          # 默认只修最近 10 行（历史段的 100 倍差异多为真实量能突变，别乱改）


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--codes", nargs="*", default=None)
    ap.add_argument("--recent", type=int, default=RECENT)
    ap.add_argument("--all-codes", action="store_true", help="不按 68/689 过滤（默认只修科创板）")
    args = ap.parse_args()
    if args.codes:
        files = [f"{c}.json" for c in args.codes]
    else:
        files = [n for n in os.listdir(DIR) if n.endswith(".json") and not n.startswith("index_")]
        if not args.all_codes:
            files = [n for n in files if n.startswith(("68",))]
    changed_files = 0
    changed_rows = 0
    samples = []
    for fn in files:
        fp = os.path.join(DIR, fn)
        try:
            with open(fp, encoding="utf-8") as f:
                d = json.load(f)
            rows = d.get("rows") or []
        except Exception:
            continue
        if len(rows) < 25:
            continue
        fixed = 0
        _start = max(20, len(rows) - max(1, int(args.recent)))
        for i in range(_start, len(rows)):
            try:
                v = float(rows[i].get("volume") or 0)
            except Exception:
                continue
            base = sorted(float(r.get("volume") or 0) for r in rows[i - 20:i])[10]
            if base <= 0 or v <= 0:
                continue
            ratio = v / base
            n = 0
            while ratio > HI and n < 3:
                v /= 100.0
                ratio = v / base
                n += 1
            while ratio < LO and n < 3:
                v *= 100.0
                ratio = v / base
                n += 1
            if n:
                rows[i]["volume"] = v
                fixed += 1
                if len(samples) < 8:
                    samples.append((fn[:-5], rows[i].get("date"), base, v))
        if fixed:
            changed_files += 1
            changed_rows += fixed
            if not args.dry:
                tmp = fp + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(d, f, ensure_ascii=False)
                os.replace(tmp, fp)
    print(f"{'[dry] ' if args.dry else ''}文件 {changed_files} · 修正行 {changed_rows}")
    print("样本:", samples)


if __name__ == "__main__":
    main()
