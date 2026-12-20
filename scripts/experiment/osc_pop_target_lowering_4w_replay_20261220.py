# -*- coding: utf-8 -*-
"""OSC 早盘 pop 目标下调 −0.5% · 最近四周重放（2026-12-20，只读）。

范围：2026-11-23～2026-12-18（最近四个交易周）内已闭合的 OSC 交易，按实际退出日
（兑现周）归集；对比：
  · 旧规则 A：生产账本实际退出（pop_sell / sl5_deep / horizon_expired）
  · 新规则：早盘 D+1 pop 目标三档统一 −0.5%，即早盘最高价 >= entry×0.995
    且原规则未 pop 的交易，改为 D+1 10:00 卖出；原 pop 交易保持同一动作。

口径：
  · 早盘最高价取自生产 `sells_morning_{date}.json` 的 `price`；
  · 新触发成交价用 D+1 5min 10:05 bar open（与 2026-12-20 主研究一致的代理，
    最近四周 8 笔真实 pop 成交核对显示该代理偏保守）；
  · 净收益使用统一往返成本 0.06908%（旧/新相同，价差改善中成本抵消）；
  · 数量用完整原始仓位（partial_exits 合计 + exit_qty，与 sells 成交量核对一致）；
  · 只写 t_io/validation/osc_pop_target_lowering_4w_20261220/，不改生产/账本。
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import math
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location(
    "osc_osc_mining", ROOT / "scripts" / "experiment" / "osc_oscillator_sell_mining_20261220.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

BOOK_DIR = ROOT / "t_io" / "state" / "weak_strong_book"
VAL_MINS = ROOT / "t_io" / "validation" / "osc_entry_quality_repair_20261218" / "minutes"
OUT = ROOT / "t_io" / "validation" / "osc_pop_target_lowering_4w_20261220"
START, END = "2026-11-23", "2026-12-18"
NEW_TARGET = -0.005
COST = M.COST
IMPACT20 = 0.002


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def suffix(code):
    return ".SH" if str(code).startswith(("6", "9")) else (
        ".BJ" if str(code).startswith(("4", "8")) else ".SZ")


def old_target(temp):
    if temp is not None:
        try:
            t = float(temp)
        except (TypeError, ValueError):
            t = None
        if t is not None:
            if t <= 40:
                return 0.02
            if t > 60:
                return 0.05
    return 0.03


def iso_week(date_text):
    d = dt.date.fromisoformat(str(date_text))
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def week_range(date_text):
    d = dt.date.fromisoformat(str(date_text))
    mon = d - dt.timedelta(days=d.weekday())
    fri = mon + dt.timedelta(days=4)
    return mon.isoformat(), fri.isoformat()


def load_morning_highs():
    out = {}
    for fp in sorted(BOOK_DIR.glob("sells_morning_2026-*.json")):
        date = fp.stem.split("_")[-1]
        payload = read_json(fp, {}) or {}
        for s in payload.get("sells") or []:
            if s.get("entry_date") and s.get("price") is not None:
                out[(str(s.get("code")), str(s.get("entry_date")), date)] = float(s["price"])
    return out


def load_5min_rows(code):
    """合并生产缓存与 12-18 独立补齐的 validation 5min（同一 bar 生产优先）。"""
    candidates = [
        ROOT / "t_io" / "cache" / "tushare_mins" / f"{code}{suffix(code)}_5min.json",
        VAL_MINS / f"{code}{suffix(code)}_5min.json",
    ]
    merged, sources = {}, []
    for p in candidates:
        if not p.exists():
            continue
        payload = read_json(p, {}) or {}
        rows = payload.get("rows") or []
        if rows:
            sources.append(str(p.relative_to(ROOT)))
        for x in rows:
            key = str(x.get("time") or "")[:16]
            if key and key not in merged:
                merged[key] = x
    return [merged[k] for k in sorted(merged)], ",".join(sources) or None


def load_sell_fills():
    """按 (code, entry_date, date) 汇总卖侧实际成交数量，用于核对原始仓位。"""
    out = defaultdict(int)
    for fp in sorted(BOOK_DIR.glob("sells_*_2026-*.json")):
        date = fp.stem.split("_")[-1]
        payload = read_json(fp, {}) or {}
        for s in payload.get("sells") or []:
            qty = int(s.get("filled_qty") or 0)
            if qty > 0 and s.get("entry_date"):
                out[(str(s.get("code")), str(s.get("entry_date")), date)] += qty
    return out


def px_1000_from_rows(rows, d1):
    """D+1 10:00 成交价代理：10:05 5min bar open（主研究同口径）。"""
    for x in rows:
        if str(x.get("time") or "")[:16] == f"{d1} 10:05":
            try:
                return float(x["open"]), "5min_1005_open"
            except (KeyError, TypeError, ValueError):
                return None, None
    return None, None


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    book = read_json(BOOK_DIR / "positions.json", {}) or {}
    cal = sorted({str(r.get("date"))[:10]
                  for r in (read_json(ROOT / "t_io" / "cache" / "daily_kline" / "index_sh000001.json",
                                      {}) or {}).get("rows") or [] if r.get("date")})
    cal_idx = {d: i for i, d in enumerate(cal)}
    morning_highs = load_morning_highs()
    sell_fills = load_sell_fills()

    rows, qty_mismatches = [], []
    for code, rec in (book.get("closed") or {}).items():
        xd = str(rec.get("exit_date") or "")
        if not (START <= xd <= END):
            continue
        ed = str(rec.get("entry_date") or "")
        ep = float(rec.get("entry_price") or 0)
        xp = float(rec.get("exit_price") or 0)
        rsn = str(rec.get("exit_reason") or "")
        temp = rec.get("temp")
        partials = rec.get("partial_exits") or []
        qty_exit = int(rec.get("exit_qty") or rec.get("qty") or 0)
        qty = sum(int(x.get("qty") or 0) for x in partials) + qty_exit
        fill_qty = int(sell_fills.get((str(code), ed, xd), 0))
        if qty != fill_qty:
            qty_mismatches.append({"code": str(code), "entry_date": ed, "exit_date": xd,
                                   "book_total_qty": qty, "sells_filled_qty": fill_qty})
        di = cal_idx.get(ed)
        d1 = cal[di + 1] if di is not None and di + 1 < len(cal) else None
        morning_high = morning_highs.get((str(code), ed, str(d1))) if d1 else None
        h5_src = "production_sells_morning"
        rows5, src5 = load_5min_rows(str(code))
        if morning_high is None and d1 and rows5:
            highs = [float(x["high"]) for x in rows5
                     if str(x.get("time") or "")[:10] == d1
                     and str(x.get("time") or "")[11:16] <= "10:00"]
            if highs:
                morning_high = max(highs)
                h5_src = "5min_fallback"
        px1000 = None
        if d1 and rows5:
            px1000, px_src = px_1000_from_rows(rows5, str(d1))
        else:
            px_src = None
        a_net = xp / ep - 1.0 - COST
        target = NEW_TARGET
        new_px = None
        new_net = a_net
        triggered = False
        if (rsn != "pop_sell" and morning_high is not None and px1000 is not None
                and ep > 0 and morning_high >= ep * (1.0 + target)):
            triggered = True
            new_px = px1000
            new_net = new_px / ep - 1.0 - COST
        delta_pp = 100.0 * (new_net - a_net)
        notional = qty * ep
        old_pnl = notional * a_net
        new_pnl = notional * new_net
        delta_cny = notional * (new_net - a_net)
        delta20_pp = delta_pp - (100.0 * IMPACT20 if triggered else 0.0)
        delta20_cny = delta_cny - (notional * IMPACT20 if triggered else 0.0)
        rows.append({
            "code": str(code), "entry_date": ed, "exit_date": xd,
            "exit_week": iso_week(xd), "entry_week": iso_week(ed),
            "d1": d1, "reason": rsn, "temp": temp,
            "entry_price": ep, "actual_exit_price": xp,
            "qty": qty, "notional_entry_cny": round(notional, 2),
            "morning_high": morning_high, "morning_high_source": h5_src,
            "old_target": old_target(temp), "new_target": target,
            "new_sell_price_proxy": new_px, "new_price_source": px_src if triggered else None,
            "a_net_pct": 100.0 * a_net, "new_net_pct": 100.0 * new_net,
            "triggered": triggered, "delta_pp": delta_pp,
            "delta20_pp": delta20_pp,
            "old_pnl_cny": old_pnl, "new_pnl_cny": new_pnl,
            "delta_cny": delta_cny, "delta20_cny": delta20_cny,
            "improved": bool(triggered and delta_pp > 0),
            "worsened": bool(triggered and delta_pp < 0),
        })

    rows.sort(key=lambda r: (r["exit_date"], r["code"]))
    n = len(rows)
    changed = [r for r in rows if r["triggered"]]
    # 全局诊断（与主研究同口径：按退出日聚类）
    trades_for_metrics = [{"exit_date": r["exit_date"], "reason": r["reason"]} for r in rows]
    deltas = [r["delta_pp"] for r in rows]
    changed_mask = [r["triggered"] for r in rows]
    overall = M.metrics_for(deltas, trades_for_metrics, changed_mask)
    overall["old_mean_net_pct"] = float(np.mean([r["a_net_pct"] for r in rows]))
    overall["new_mean_net_pct"] = float(np.mean([r["new_net_pct"] for r in rows]))
    overall["old_pnl_cny"] = sum(r["old_pnl_cny"] for r in rows)
    overall["new_pnl_cny"] = sum(r["new_pnl_cny"] for r in rows)
    overall["delta_cny"] = sum(r["delta_cny"] for r in rows)
    overall["delta20_cny"] = sum(r["delta20_cny"] for r in rows)
    overall["improved_n"] = sum(r["improved"] for r in rows)
    overall["worsened_n"] = sum(r["worsened"] for r in rows)

    def summarize(group_key):
        groups = defaultdict(list)
        for r in rows:
            groups[r[group_key]].append(r)
        out = []
        for wk in sorted(groups):
            rs = groups[wk]
            gd = [r["delta_pp"] for r in rs]
            gm = [r["triggered"] for r in rs]
            mm = M.metrics_for(gd, [{"exit_date": r["exit_date"], "reason": r["reason"]} for r in rs], gm)
            mon, fri = week_range(rs[0]["exit_date"] if group_key == "exit_week"
                                  else rs[0]["entry_date"])
            out.append({
                "week": wk, "week_start": mon, "week_end": fri,
                "closed_n": len(rs), "changed_n": sum(gm),
                "improved_n": sum(r["improved"] for r in rs),
                "worsened_n": sum(r["worsened"] for r in rs),
                "old_mean_net_pct": float(np.mean([r["a_net_pct"] for r in rs])),
                "new_mean_net_pct": float(np.mean([r["new_net_pct"] for r in rs])),
                "delta_mean_pp": float(np.mean(gd)),
                "delta20_mean_pp": float(np.mean([r["delta20_pp"] for r in rs])),
                "delta_min_pp": float(min(gd)),
                "delta_max_pp": float(max(gd)),
                "changed_days": mm.get("changed_days"),
                "old_pnl_cny": sum(r["old_pnl_cny"] for r in rs),
                "new_pnl_cny": sum(r["new_pnl_cny"] for r in rs),
                "delta_cny": sum(r["delta_cny"] for r in rs),
                "delta20_cny": sum(r["delta20_cny"] for r in rs),
                "changed_codes": ",".join(sorted(r["code"] for r in rs if r["triggered"])),
            })
        return out

    weekly_exit = summarize("exit_week")
    weekly_entry = summarize("entry_week")

    summary = {
        "schema": "osc-pop-target-lowering-4w-replay.v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "range": [START, END],
        "new_target": NEW_TARGET,
        "method": ("旧规则 A=账本实际退出；非 pop 且 D+1 早盘最高>=entry×0.995 的交易按 D+1 "
                   "10:00 卖（5min 10:05 open 代理）；原 pop 不变；原数量=partial_exits+exit_qty；"
                   "净收益统一往返成本 0.06908%；改善金额为同成本口径价差。"),
        "data": {"closed_trades": n, "changed_n": len(changed),
                 "qty_mismatches": qty_mismatches,
                 "morning_high_sources": dict(pd.Series(
                     [r["morning_high_source"] for r in rows]).value_counts(dropna=False)),
                 "triggered_days": len({r["exit_date"] for r in changed})},
        "overall": overall,
        "weekly_by_exit_week": weekly_exit,
        "weekly_by_entry_week": weekly_entry,
        "trades": rows,
        "caveats": [
            "历史重放，非独立前向证据；不能替代 2026-12-21 起的只读前向观察。",
            "10:00 成交价使用 5min 10:05 bar open 代理；最近四周 8 笔真实 pop 成交对比显示该代理均值约 −0.23%（略偏保守）。",
            "仅做交易级反事实，未模拟提前卖出后现金提前回笼对后续买入/仓位路径的连锁影响。",
            "仅统计 2026-11-23～12-18 已闭合交易；仍开放持仓与尚未发生的 D+1 未计入已实现改善。",
        ],
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2,
                                                  default=str), encoding="utf-8")
    pd.DataFrame(rows).to_csv(OUT / "trades.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(weekly_exit).to_csv(OUT / "weekly_by_exit_week.csv", index=False,
                                     encoding="utf-8-sig")
    pd.DataFrame(weekly_entry).to_csv(OUT / "weekly_by_entry_week.csv", index=False,
                                      encoding="utf-8-sig")

    lines = [
        "# OSC 早盘 pop 目标下调 −0.5% · 最近四周周度重放（2026-12-20）", "",
        f"- 范围：{START}～{END} 已闭合交易 **{n} 笔**；新规则触发 **{len(changed)} 笔**"
        f"（改善 {overall['improved_n']}、变差 {overall['worsened_n']}）；"
        f"原始仓位数量与卖侧成交量核对不一致 **{len(qty_mismatches)}** 笔。",
        f"- 旧规则平均净收益 **{overall['old_mean_net_pct']:+.3f}%** → 新规则 **{overall['new_mean_net_pct']:+.3f}%**，"
        f"单笔平均改善 **{overall['delta_mean_pp']:+.3f}pp**（20bp 冲击后 {overall['delta20bp_mean_pp']:+.3f}pp，"
        f"cluster_t={overall['cluster_t']:.2f}）。",
        f"- 金额（同口径费后，原完整仓位）：旧规则合计 **{overall['old_pnl_cny']:+,.2f} 元** → "
        f"新规则 **{overall['new_pnl_cny']:+,.2f} 元**，合计改善 **{overall['delta_cny']:+,.2f} 元**"
        f"（20bp 后 {overall['delta20_cny']:+,.2f} 元）。",
        "", "## 按实际退出周（兑现周）", "",
        "| 周 | 日期 | 闭合笔数 | 新触发 | 旧均值 | 新均值 | 单笔平均改善 | 旧合计(元) | 新合计(元) | 改善(元) | 20bp后(元) | 触发代码 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    def pct(x): return f"{x:+.3f}%"
    def pp(x): return f"{x:+.3f}pp"
    def cny(x): return f"{x:+,.2f}"
    for w in weekly_exit:
        lines.append(
            f"| {w['week']} | {w['week_start']}～{w['week_end']} | {w['closed_n']} | {w['changed_n']} | "
            f"{pct(w['old_mean_net_pct'])} | {pct(w['new_mean_net_pct'])} | {pp(w['delta_mean_pp'])} | "
            f"{cny(w['old_pnl_cny'])} | {cny(w['new_pnl_cny'])} | {cny(w['delta_cny'])} | "
            f"{cny(w['delta20_cny'])} | {w['changed_codes'].replace(',', '、')} |")
    lines += ["", "## 8 笔新触发明细", "",
              "| 退出日 | 周 | 代码 | 原退出 | 入场价 | 早盘高 | 原卖价 | 新10:00价 | 数量 | 单笔改善 | 改善(元) |",
              "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in changed:
        lines.append(
            f"| {r['exit_date']} | {r['exit_week']} | {r['code']} | {r['reason']} | "
            f"{r['entry_price']:.4f} | {r['morning_high']:.2f} | {r['actual_exit_price']:.4f} | "
            f"{r['new_sell_price_proxy']:.2f} | {r['qty']} | {r['delta_pp']:+.3f}pp | {r['delta_cny']:+,.2f} |")
    lines += ["", "## 按买入周归集（补充，仅口径差异）", "",
              "| 买入周 | 闭合笔数 | 新触发 | 单笔平均改善 | 改善(元) |",
              "|---|---:|---:|---:|---:|"]
    for w in weekly_entry:
        lines.append(f"| {w['week']} | {w['closed_n']} | {w['changed_n']} | "
                     f"{pp(w['delta_mean_pp'])} | {cny(w['delta_cny'])} |")
    lines += ["", "## 口径与边界", ""] + [f"- {x}" for x in summary["caveats"]]
    lines += ["", "产物：`summary.json` / `trades.csv` / `weekly_by_exit_week.csv` / `weekly_by_entry_week.csv`"]
    (OUT / "decision.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("done %.1fs -> %s" % (time.time() - t0, OUT))
    print(json.dumps({"overall": overall, "weekly_by_exit_week": weekly_exit},
                     ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
