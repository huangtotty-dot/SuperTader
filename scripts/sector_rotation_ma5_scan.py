# -*- coding: utf-8 -*-
"""板块轮动 × 首次站上5日线（弱转强）· 每日收盘后信号扫描（只读本地缓存，不下单）。

用法：
    python scripts/sector_rotation_ma5_scan.py                # 最新交易日
    python scripts/sector_rotation_ma5_scan.py --date 2026-12-25
    python scripts/sector_rotation_ma5_scan.py --no-write     # 只打印不落盘

产物：t_io/validation/sector_rotation_ma5_shadow/signals_{as_of}.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from strategies.sector_rotation_ma5 import (  # noqa: E402
    DAILY_DIR_DEFAULT, WATCHLIST_DEFAULT, run_scan,
)
OUT_DIR_DEFAULT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_shadow"


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="as-of 交易日（默认取日线缓存最新日）")
    ap.add_argument("--daily-dir", default=str(DAILY_DIR_DEFAULT))
    ap.add_argument("--watchlist", default=str(WATCHLIST_DEFAULT))
    ap.add_argument("--out", default=None, help="输出 JSON 路径")
    ap.add_argument("--no-write", action="store_true")
    a = ap.parse_args(argv)

    res = run_scan(a.date, daily_dir=a.daily_dir, watchlist_path=a.watchlist)
    as_of = res.get("as_of") or "unknown"
    out = Path(a.out) if a.out else OUT_DIR_DEFAULT / f"signals_{as_of}.json"
    if not a.no_write:
        _atomic_write_json(out, res)
    print(f"[{res.get('version')}] as_of={as_of} top_boards={len(res['top_boards'])} "
          f"signals={len(res['signals'])} sentiment={res.get('sentiment')} diagnostics={res['diagnostics']}")
    for b in res["top_boards"]:
        print(f"  板块#{b['rank']} {b['board']} score={b['s_breakout2']} n={b['n']} "
              f"b_ret1={b['b_ret1']}% pct5={b['b_pct5']}% pct20={b['b_pct20']}% "
              f"reclaim={b['b_reclaim_frac']}%")
    for s in res["signals"]:
        print(f"  SIGNAL {s['code']} {s['name']} [{s['board']}] close={s['close']} "
              f"ret1={s['ret1']}% ret60={s['ret60']}% rank1={s['rank_ret1_in_board']} "
              f"pct60={s['pct_ret60_in_board']} pct20={s['pct_ret20_in_board']} "
              f"pct_amt={s['pct_amt_in_board']}")
    if not a.no_write:
        print(f"written: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
