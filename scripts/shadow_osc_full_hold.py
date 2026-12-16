# -*- coding: utf-8 -*-
"""候选㊲全持有期影子 CLI；只读生产输入，不写真实账本、不下单。

自然计划只能由 09:31 或之前的实时钩子生成。本 CLI 的迟到计划明确进 late_start，
不计自然样本，主要用于核对当前目标与板块退潮输入。
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import osc_full_hold_shadow as FH  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=dt.date.today().isoformat())
    parser.add_argument("--late-start-plan", action="store_true", help="只写 late_start 计划，不冒充自然样本")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--root", default=ROOT)
    args = parser.parse_args()
    if args.late_start_plan:
        book = FH._read(os.path.join(args.root, "t_io", "state", "weak_strong_book", "positions.json"), {}) or {}
        payload, path = FH.save_plan(args.root, args.date, book.get("open") or {}, natural=False)
        print(json.dumps({"path": path, "natural": payload["natural"],
                          "positions": len(payload["positions"]),
                          "p2_armed": sum(bool(r.get("p2_armed")) for r in payload["positions"])},
                         ensure_ascii=False))
    if args.summary:
        print(json.dumps(FH.build_summary(args.root), ensure_ascii=False, indent=2))
    if not args.late_start_plan and not args.summary:
        raise SystemExit("请指定 --late-start-plan 或 --summary；自然计划由实时钩子生成")


if __name__ == "__main__":
    main()
