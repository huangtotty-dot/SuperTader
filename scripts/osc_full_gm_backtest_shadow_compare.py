# -*- coding: utf-8 -*-
"""OSC 全区间 GM 回测 · 多条影子对比汇总（只读主账本/产物，写回测 validation 目录）。

汇总：
  1) 生产影子（已在回测钩子内运行）：S0 预挂目标限价探测、候选㊲ P1/P2 全持有期影子、H6 影子；
  2) 卖侧 A/B/C 影子：生产窗口（12-07 起，钩子自然写入）+ 全区间离线探索回放
     （明确标注 exploratory，不冒充预注册前向证据；B 臂用只读 tushare 5min 缓存）；
  3) 涨停家数加速影子（scripts/osc_full_gm_backtest_accel_shadow.py 独立运行）。
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_exit_shadow as EX  # noqa: E402
from core import osc_full_hold_shadow as FH  # noqa: E402


def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _safe_stats(vals):
    vals = [float(v) for v in vals if isinstance(v, (int, float)) and math.isfinite(v)]
    if not vals:
        return {"n": 0}
    n = len(vals)
    m = sum(vals) / n
    s = sorted(vals)
    med = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0
    sd = (sum((x - m) ** 2 for x in vals) / (n - 1)) ** 0.5 if n > 1 else None
    return {"n": n, "mean": m, "median": med, "min": s[0], "max": s[-1],
            "t": (m / (sd / (n ** 0.5))) if sd and sd > 0 else None,
            "win": sum(1 for x in vals if x > 0) / n}


def _paired(xs, ys):
    diffs = [x - y for x, y in zip(xs, ys)
             if isinstance(x, (int, float)) and isinstance(y, (int, float))
             and math.isfinite(x) and math.isfinite(y)]
    if not diffs:
        return {"n": 0}
    st = _safe_stats(diffs)
    st["improve"] = sum(1 for d in diffs if d > 0)
    st["worsen"] = sum(1 for d in diffs if d < 0)
    return st


def _preplace_s0(sandbox: Path):
    book_dir = sandbox / "t_io" / "state" / "weak_strong_book"
    rows = []
    dates = []
    for fp in sorted(glob.glob(str(book_dir / "preplace_probe_2026-*.json"))):
        p = _load(fp) or {}
        if p.get("phase") != "final":
            continue
        dates.append(p.get("date"))
        for r in p.get("rows") or []:
            rows.append(dict(r, date=p.get("date")))
    touched = [r for r in rows if r.get("touch_time")]
    return {
        "files_final": len(dates),
        "first_date": min(dates) if dates else None,
        "last_date": max(dates) if dates else None,
        "positions_total": len(rows),
        "touched_pre10": len(touched),
        "touch_rate": (len(touched) / len(rows)) if rows else None,
        "conservative_fill": sum(1 for r in rows if r.get("conservative_fill")),
        "would_trigger_control": sum(1 for r in rows if r.get("would_trigger_control")),
        "touch_by_date": dict(Counter(str(r.get("date")) for r in touched)),
    }


def _full_hold(sandbox: Path):
    summary = FH.build_summary(root=sandbox)
    base = sandbox / "t_io" / "validation" / "osc_full_hold_exit_shadow" / "shadow"
    full_pos, window_pos = [], []
    for fp in sorted(glob.glob(str(base / "2026-*.json"))):
        p = _load(fp) or {}
        if p.get("phase") != "final" or not p.get("natural"):
            continue
        for r in p.get("positions") or []:
            full_pos.append(r)
            if str(r.get("entry_date") or "") >= "2026-12-16":
                window_pos.append(r)

    def agg(pos):
        p1 = [r for r in pos if r.get("p1_delta_pp") is not None]
        p2 = [r for r in pos if r.get("p2_delta_pp") is not None]
        a_net = [r.get("a_net") for r in pos if r.get("a_net") is not None]
        p1_net = [r.get("p1_net") for r in pos if r.get("p1_net") is not None]
        p2_net = [r.get("p2_net") for r in pos if r.get("p2_net") is not None]
        return {
            "positions": len(pos),
            "settled_a_n": len(a_net),
            "a_net_pct": _safe_stats([x * 100 for x in a_net]),
            "p1_filled": sum(str(r.get("p1_status") or "").startswith("filled_") for r in pos),
            "p1_net_pct": _safe_stats([x * 100 for x in p1_net]),
            "p1_delta_pp": _safe_stats([r.get("p1_delta_pp") for r in p1]),
            "p2_triggered": sum(r.get("p2_status") == "triggered_10am" for r in pos),
            "p2_net_pct": _safe_stats([x * 100 for x in p2_net]),
            "p2_delta_pp": _safe_stats([r.get("p2_delta_pp") for r in p2]),
        }

    return {"production_summary": summary,
            "full_period": agg(full_pos),
            "window_entry_ge_20261216": agg(window_pos)}


def _exit_shadow_production(sandbox: Path):
    base = sandbox / "t_io" / "validation" / "osc_exit_high" / "shadow"
    s = _load(base / "shadow_summary.json")
    if s is None:
        try:
            s = EX.build_summary(root=sandbox, out_dir=str(base))
        except Exception:
            s = {"available": False}
    return {"dirname": str(base), "summary": s}


def _exit_shadow_full(sandbox: Path):
    out_dir = sandbox / "t_io" / "validation" / "osc_exit_high" / "shadow_backtest_full"
    if not out_dir.exists():
        return {"available": False, "dirname": str(out_dir)}
    s = _load(out_dir / "shadow_summary.json")
    if s is None:
        s = EX.build_summary(root=sandbox, out_dir=str(out_dir))
    return {"available": True, "dirname": str(out_dir), "summary": s}


def _run_exit_shadow_full(sandbox: Path, start: str, end: str, data_root: Path):
    """全区间探索回放：只读 repo 5min/daily 缓存，写 sandbox 专属目录。"""
    out_dir = sandbox / "t_io" / "validation" / "osc_exit_high" / "shadow_backtest_full"
    out_dir.mkdir(parents=True, exist_ok=True)
    # 只读输入缓存改指向仓库（不写生产）；book/probe/composite 仍读 sandbox。
    EX._daily_dir = lambda root: str(data_root / "t_io" / "cache" / "daily_kline")
    EX._mins_dir = lambda root: str(data_root / "t_io" / "cache" / "tushare_mins")
    res = EX.refresh_window(str(end), root=str(sandbox), out_dir=str(out_dir), start=str(start))
    s = EX.build_summary(root=str(sandbox), out_dir=str(out_dir))
    return {"available": True, "dirname": str(out_dir), "refresh": res, "summary": s}


def _accel(out_root: Path):
    base = out_root / "t_io" / "validation" / "osc_accel_shadow"
    return {
        "dirname": str(base),
        "summary": _load(base / "summary.json"),
        "run": _load(base / "backtest_run_summary.json"),
    }


def _h6(sandbox: Path):
    base = sandbox / "t_io" / "validation" / "h6_postpeak_shadow"
    states = []
    for fp in sorted(glob.glob(str(base / "state" / "*.json"))):
        p = _load(fp) or {}
        states.append({"file": os.path.basename(fp), "locked": p.get("locked"),
                       "lock_reason": p.get("lock_reason"), "date": p.get("date")})
    actions = sorted(glob.glob(str(base / "actions" / "**" / "*.json"), recursive=True))
    plans = sorted(glob.glob(str(base / "plans" / "*.json")))
    return {"available": bool(states or actions or plans),
            "plans": len(plans), "actions": len(actions), "states": states}


def _main_summary(run_dir: Path):
    s = _load(run_dir / "summary.json") or {}
    return {
        "config": s.get("config"),
        "equity": {k: (s.get("equity") or {}).get(k) for k in (
            "initial_cash", "final_equity", "total_return", "annualized_return",
            "max_drawdown", "trading_days_recorded")},
        "trades": {k: (s.get("trades") or {}).get(k) for k in (
            "buy_orders_filled", "sell_orders_filled", "buy_notional", "sell_notional",
            "closed_in_book", "closed_win_rate_approx", "budget_bound_breach_count")},
        "days": {k: (s.get("days") or {}).get(k) for k in (
            "prescreen_days", "buy_days", "sell_days", "no_buy_days_count",
            "no_buy_reason_counts")},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--shadow-root", default="",
                    help="额外影子输出根（默认 <repo>/t_io/validation/osc_full_gm_backtest_20261219）")
    ap.add_argument("--start", default="2026-06-22")
    ap.add_argument("--end", default="2026-12-18")
    ap.add_argument("--run-exit-full", action="store_true")
    ap.add_argument("--data-root", default=str(ROOT))
    args = ap.parse_args()

    run_dir = Path(args.run_dir).resolve()
    sandbox = run_dir / "sandbox"
    shadow_root = Path(args.shadow_root).resolve() if args.shadow_root else \
        (ROOT / "t_io" / "validation" / "osc_full_gm_backtest_20261219")
    data_root = Path(args.data_root).resolve()

    exit_full = None
    if args.run_exit_full:
        exit_full = _run_exit_shadow_full(sandbox, args.start, args.end, data_root)
    else:
        exit_full = _exit_shadow_full(sandbox)

    result = {
        "schema": "osc-full-gm-backtest-shadow-compare.v1",
        "run_dir": str(run_dir),
        "notice": ("离线回测影子对照：生产影子（S0/P1/P2/H6/生产窗口ABC）按生产口径；"
                   "全区间 ABC 与 涨停家数加速 为基于回测账本/本地历史缓存的探索性回放，"
                   "不冒充预注册前向证据，不影响真实/回测主账本。"),
        "main_strategy": _main_summary(run_dir),
        "s0_preplace_probe": _preplace_s0(sandbox),
        "full_hold_p1_p2": _full_hold(sandbox),
        "exit_abc_production_window": _exit_shadow_production(sandbox),
        "exit_abc_full_backtest_exploratory": exit_full,
        "accel_shadow": _accel(shadow_root),
        "h6_shadow": _h6(sandbox),
    }
    out_fp = run_dir / "shadow_compare.json"
    out_fp.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str),
                      encoding="utf-8")
    # markdown
    lines = ["# OSC 全区间回测 · 影子对照", "",
             result["notice"], "",
             "## 主策略", "",
             "```json", json.dumps(result["main_strategy"], ensure_ascii=False, indent=1), "```", "",
             "## S0 预挂目标限价探测", "",
             "```json", json.dumps(result["s0_preplace_probe"], ensure_ascii=False, indent=1), "```", "",
             "## 候选㊲ 全持有期 P1/P2 影子", "",
             "```json", json.dumps(result["full_hold_p1_p2"]["full_period"], ensure_ascii=False, indent=1),
             "```", "",
             "生产窗口 entry_date>=2026-12-16:", "",
             "```json", json.dumps(result["full_hold_p1_p2"]["window_entry_ge_20261216"], ensure_ascii=False, indent=1),
             "```", "",
             "## 卖侧 A/B/C 影子（生产窗口 12-07 起，钩子自然写入）", "",
             "```json", json.dumps(result["exit_abc_production_window"]["summary"], ensure_ascii=False, indent=1),
             "```", "",
             "## 卖侧 A/B/C 影子（全区间离线探索回放）", "",
             "```json", json.dumps((result["exit_abc_full_backtest_exploratory"] or {}).get("summary"),
                                 ensure_ascii=False, indent=1), "```", "",
             "## 涨停家数加速影子（全区间）", "",
             "```json", json.dumps((result["accel_shadow"].get("summary") or {}).get("by_horizon"),
                                 ensure_ascii=False, indent=1), "```", "",
             "## H6 影子", "",
             "```json", json.dumps(result["h6_shadow"], ensure_ascii=False, indent=1), "```", ""]
    (run_dir / "shadow_compare.md").write_text("\n".join(lines), encoding="utf-8")
    print(out_fp)
    print(run_dir / "shadow_compare.md")


if __name__ == "__main__":
    main()
