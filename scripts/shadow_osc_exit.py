# -*- coding: utf-8 -*-
"""OSC 卖侧 A/B/C 影子日检 · CLI（核心逻辑在 `core/osc_exit_shadow.py`）。

预注册：`doc/review/复盘清单.md` §10.6（V3.9，2026-12-07 起）。
策略进程会在 14:59 自动刷新（`hooks.on_bar`）；本 CLI 用于手工补算/复盘。

用法：
    python scripts/shadow_osc_exit.py --date 2026-12-07          # 记当日
    python scripts/shadow_osc_exit.py --refresh                 # 重算窗口内全部已有日期
    python scripts/shadow_osc_exit.py --date 2026-12-04 --allow-pre-window --out-dir <tmp>   # 仅测试

只读账本/行情，只写 `t_io/validation/osc_exit_high/shadow/`；不调 gateway、不下单。
"""
import argparse
import datetime as _dt
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.osc_exit_shadow import (  # noqa: E402
    WINDOW_START, build_date, build_summary, refresh_window)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=_dt.date.today().isoformat())
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--allow-pre-window", action="store_true")
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args()

    if args.date < WINDOW_START and not args.allow_pre_window:
        raise SystemExit("拒绝：%s 早于预注册窗口 %s；测试请加 --allow-pre-window --out-dir <tmp>"
                         % (args.date, WINDOW_START))
    if args.allow_pre_window and not args.out_dir:
        raise SystemExit("--allow-pre-window 必须同时给 --out-dir（避免污染正式影子）")

    if args.refresh:
        start = "2026-10-01" if args.allow_pre_window else WINDOW_START
        r = refresh_window(args.date, out_dir=args.out_dir, start=start)
        print("refreshed %d dates (positions %d)" % (r["dates"], r["positions"]))
    else:
        payload, st = build_date(args.date, out_dir=args.out_dir)
        if st != "ok":
            raise SystemExit("无法生成影子记录 %s：%s" % (args.date, st))
        print("wrote %s positions" % len(payload.get("positions") or []))

    s = build_summary(out_dir=args.out_dir)
    pc = s["paired"]["a_minus_c"]
    print("summary: dates=%d positions=%d settled=%d | A n=%d B n=%d C n=%d | A-C n=%d mean=%s t=%s"
          % (s["n_dates"], s["positions"]["total"], s["positions"]["settled"],
             s["arms"]["a"].get("n", 0), s["arms"]["b"].get("n", 0), s["arms"]["c"].get("n", 0),
             pc.get("n", 0),
             ("%+.2f%%" % (100 * pc["mean"])) if pc.get("n") else "-",
             ("%.2f" % pc["t"]) if pc.get("t") else "-"))


if __name__ == "__main__":
    main()
