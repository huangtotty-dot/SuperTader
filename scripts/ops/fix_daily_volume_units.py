# -*- coding: utf-8 -*-
"""修复/审计日线缓存成交量单位异常（2026-11-29 初版；2026-12-30 重写）。

口径：缓存 volume 一律「手」。修复优先级：行内 amount/price 反推 → 通达信同日量 →
当日 quote_bus 快照量；只改明确相差 ≥20 倍的异常行，自动备份到
`t_io/cache/daily_kline/_bak_volume_repair_YYYYMMDD_HHMM/`。

用法：
  python scripts/ops/fix_daily_volume_units.py --dry
  python scripts/ops/fix_daily_volume_units.py
  python scripts/ops/fix_daily_volume_units.py --codes 688201 300290
  python scripts/ops/fix_daily_volume_units.py --audit-missing
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime

_BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _BASE not in sys.path:
    sys.path.insert(0, _BASE)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只报告不写盘")
    ap.add_argument("--codes", nargs="*", default=None)
    ap.add_argument("--date", default=None, help="目标交易日（默认今天）")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--audit-missing", action="store_true",
                    help="同时列出通达信活跃但日线缓存缺失的股票")
    args = ap.parse_args()

    from core import daily_volume_repair as dvr
    target = args.date or datetime.now().strftime("%Y-%m-%d")
    st = dvr.repair_all(codes=args.codes, target_date=target, dry=args.dry,
                        limit=args.limit)
    print(f"[daily_volume_units] {'[dry] ' if args.dry else ''}target={target} -> {st}")
    if args.audit_missing:
        miss = dvr.active_missing_from_cache(cache_dir=dvr.CACHE_DIR)
        print(f"[missing] 通达信活跃但无日线缓存: {len(miss)} 只 {miss[:60]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
