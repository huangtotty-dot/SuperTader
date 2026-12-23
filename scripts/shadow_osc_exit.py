# -*- coding: utf-8 -*-
"""OSC 卖侧 A/B/C 影子日检 · 安全刷新与独立 EOD 审计 CLI。

用法：
    python scripts/shadow_osc_exit.py --date 2026-12-07          # init_backfill 补算
    python scripts/shadow_osc_exit.py --refresh                 # 窗口内已有 probe 补算
    python scripts/shadow_osc_exit.py --eod-audit               # 盘后独立核验/告警/补算
    python scripts/shadow_osc_exit.py --date 2026-12-04 --allow-pre-window --out-dir <tmp> --root <fixture>

只读账本/行情生产输入，只写 validation 影子与审计产物；不调 gateway、不下单。
自然 bar 的完成态只能由 hooks 的 natural_bar 来源产生，本 CLI 绝不冒充自然验收。
"""
import argparse
import datetime as _dt
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.osc_exit_shadow import (  # noqa: E402
    CURRENT_VERSION, LEGACY_VERSION, WINDOW_START, build_summary,
    default_out_dir, safe_refresh_window)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=_dt.date.today().isoformat())
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--eod-audit", action="store_true",
                    help="独立盘后审计；无自然 bar 时也执行，来源固定 eod_audit")
    ap.add_argument("--allow-pre-window", action="store_true")
    ap.add_argument("--root", default=ROOT, help="输入根目录；正式默认项目根，测试传临时夹具根")
    ap.add_argument("--out-dir", default=None, help="影子输出目录；默认 root 下 validation")
    ap.add_argument("--audit-dir", default=None, help="结构化审计输出目录")
    args = ap.parse_args()

    if args.date < WINDOW_START and not args.allow_pre_window:
        raise SystemExit("拒绝：%s 早于预注册窗口 %s；测试请加 --allow-pre-window --out-dir <tmp> --root <fixture>"
                         % (args.date, WINDOW_START))
    if args.allow_pre_window and not (args.out_dir and args.root):
        raise SystemExit("--allow-pre-window 必须同时给 --out-dir 与 --root（避免污染正式影子）")

    trigger = "eod_audit" if args.eod_audit else "init_backfill"
    start = "2026-10-01" if args.allow_pre_window else WINDOW_START
    report = safe_refresh_window(args.date, root=args.root, out_dir=args.out_dir,
                                 audit_dir=args.audit_dir, trigger=trigger, start=start)
    target = report["target"]
    if not report["completed"]:
        raise SystemExit("影子刷新未验收 %s：%s（trigger=%s，audit=%s）" % (
            args.date, target.get("status"), trigger, report["audit_path"]))
    print("verified %s status=%s trigger=%s dates=%d positions=%d" % (
        args.date, target.get("status"), trigger, report["dates"], report["positions"]))

    # safe_refresh_window 已按版本/trigger 分配隔离目录；按版本分组展示，
    # 当前版本无样本时如实显示 0，不借用 legacy 的 17 个 settled。
    def _print_ver(ver, out_dir):
        try:
            s = build_summary(root=args.root, out_dir=out_dir, research_version=ver)
        except Exception as exc:
            print("version=%s status=not_comparable/version_mixed error=%s"
                  % (ver, "%s:%s" % (type(exc).__name__, str(exc)[:120])))
            return
        if s.get("not_comparable") is True or s.get("within_version_comparable") is False:
            print("version=%s comparable=false status=%s reason=%s forced=true"
                  % (ver, s.get("comparison_status"),
                     s.get("not_comparable_reason")))
            return
        pc = s["paired"]["a_minus_c"]
        pos = s["positions"]
        print("version=%s comparable=false within_version_comparable=true status=%s | "
              "files=%d dates=%d positions=%d "
              "settled=%d open=%d missing_px=%d b_pending=%d | A n=%d B n=%d C n=%d | "
              "A-C n=%d mean=%s t=%s"
              % (ver, s.get("status"), s.get("version_files", s.get("n_dates", 0)),
                 s["n_dates"], pos["total"], pos["settled"], pos["open"],
                 pos["px_na"], pos["b_pending_5min"],
                 s["arms"]["a"].get("n", 0), s["arms"]["b"].get("n", 0),
                 s["arms"]["c"].get("n", 0), pc.get("n", 0),
                 ("%+.2f%%" % (100 * pc["mean"])) if pc.get("n") else "-",
                 ("%.2f" % pc["t"]) if pc.get("t") else "-"))

    rv = report.get("research_version") or CURRENT_VERSION
    if rv == CURRENT_VERSION:
        _print_ver(LEGACY_VERSION, default_out_dir(args.root, trigger=trigger,
                                                   date=args.date,
                                                   research_version=LEGACY_VERSION))
        _print_ver(CURRENT_VERSION, report["out_dir"])
    else:
        _print_ver(LEGACY_VERSION, report["out_dir"])
        _print_ver(CURRENT_VERSION, default_out_dir(args.root, trigger=trigger,
                                                    date=args.date,
                                                    research_version=CURRENT_VERSION))


if __name__ == "__main__":
    main()
