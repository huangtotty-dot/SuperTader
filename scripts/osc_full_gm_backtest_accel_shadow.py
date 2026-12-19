# -*- coding: utf-8 -*-
"""在 OSC 全区间掘金回测旁路运行「涨停家数加速」影子（只读本地日线缓存，写独立校验目录）。

对应生产影子：core/osc_accel_shadow.py（§10.7）。
  · 读取：repo t_io/cache/daily_kline、stock_hunter/watchlist_concept.json（只读）
  · 写入：--out-root/t_io/validation/osc_accel_shadow（绝不写生产目录）
  · 不调用 gateway、不改真实账本/参数。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_accel_shadow as A  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-06-22")
    ap.add_argument("--end", default="2026-12-18")
    ap.add_argument("--out-root", required=True,
                    help="输出根（会在其下写 t_io/validation/osc_accel_shadow）")
    ap.add_argument("--data-root", default=str(ROOT),
                    help="只读数据根（默认仓库根；需含 t_io/cache/daily_kline 与 watchlist）")
    ap.add_argument("--min-boards", type=int, default=A.MIN_BOARDS)
    args = ap.parse_args()

    data_root = Path(args.data_root).resolve()
    out_root = Path(args.out_root).resolve()
    if not out_root.is_relative_to((ROOT / "t_io" / "validation").resolve()):
        raise SystemExit("out-root 必须在仓库 t_io/validation 下: %s" % out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    days = A.trading_days(data_root)
    idx = {d: i for i, d in enumerate(days)}
    members, code2board = A.board_members(data_root)
    all_codes = list(code2board.keys())
    panel = A._load_panel(all_codes, set(days), data_root)
    t1 = time.time()
    print("[accel-shadow] panel codes=%d boards=%d load=%.1fs" % (
        len(panel), len(members), t1 - t0), flush=True)
    results = []
    for d in days:
        if d < args.start or d > args.end or d not in idx:
            continue
        res = A._record_day(d, idx[d], days, idx, panel, members, code2board,
                            out_root, args.min_boards)
        results.append({"date": d, "status": res.get("status"), "reason": res.get("reason"),
                        "signal_n": res.get("signal_n"), "control_n": res.get("control_n"),
                        "by_horizon": res.get("by_horizon")})
    out_dir = out_root / A.OUT_REL
    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8")) \
        if (out_dir / "summary.json").exists() else {}
    run_meta = {
        "schema": "osc-accel-shadow-backtest.v1",
        "start": args.start, "end": args.end,
        "data_root": str(data_root), "out_root": str(out_root),
        "days": len(results), "elapsed_sec": round(time.time() - t0, 1),
        "by_horizon": summary.get("by_horizon"),
        "results": results,
    }
    (out_dir / "backtest_run_summary.json").write_text(
        json.dumps(run_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[accel-shadow] done days=%d elapsed=%.1fs by_horizon=%s" % (
        len(results), time.time() - t0,
        json.dumps(summary.get("by_horizon"), ensure_ascii=False)), flush=True)


if __name__ == "__main__":
    main()
