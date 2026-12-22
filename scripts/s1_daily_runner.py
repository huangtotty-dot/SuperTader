# -*- coding: utf-8 -*-
"""独立后台单飞 S1 日更入口（2026-12-22）。

用法：
  python scripts/s1_daily_runner.py [--date YYYY-MM-DD] [--backoff 1800]
由主循环 `core.s1_daily_scheduler.maybe_start_daily_update` 启动；手工执行同样可单飞。
只负责调度 `scripts/s1_data_update.py all` 子进程并记录真实退出码/最终面板日期/IC 状态；
不在 GUI/js_api/scan_once 调用线程同步执行全量 S1。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.s1_daily_scheduler import run_daily_update  # noqa: E402


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", default=None)
    ap.add_argument("--backoff", type=float, default=1800)
    args = ap.parse_args(argv)
    res = run_daily_update(root=ROOT, as_of=args.date, backoff_sec=args.backoff)
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    return 0 if res.get("status") in ("succeeded", "up_to_date", "already_running",
                                      "backoff", "manual_update_running") else 1


if __name__ == "__main__":
    raise SystemExit(main())
