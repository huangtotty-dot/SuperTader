# -*- coding: utf-8 -*-
"""修复 S0 预挂探测早期文件被覆盖 + 10-21 缺 final（2026-12-05）。

事故
- `preplace_probe_2026-10-12/13/14/15/16/19.json` 全部被同一次写入（generated_at
  2026-12-04 18:35:14）覆盖成 12-04 的持仓（000681/301117，entry 2026-12-04），
  原始 D+1 记录丢失。
- `preplace_probe_2026-10-21.json` 只有 09:37 的 `plan`，没有 10:00 的 `final`。

修复口径
- 持仓名单从**账本**恢复：10-13 = 10-12 买入的 605198/688003（605198 的 10-12 记录
  已被同代码 12-03 回合覆盖，取 `positions.json.bak_20261019_121717_reconcile_1019`）；
  10-15 = 10-14 买入的 301373；10-19 = 10-16 买入的 600127/603168/601118；
  10-12/10-14/10-16 当日无可卖 D+1 持仓 ⇒ 空记录。
- 10:00 数据从本地 `t_io/cache/tushare_mins/*_5min.json` 重建（**5 分钟棒**，不是原始
  60s 棒）：`bar_high_to_10` = 09:30–10:00 最高、`px_10am_ref` = 10:00 棒收盘、
  `touch_time` = 首根 high≥limit 的棒、`conservative_fill` = 任一根 high≥limit+1tick。
  取不到的票（300587）记 `n_bars=0` / `px_10am_ref=null`，**不编造**。
- 目标价沿用探测的平 3%（早期持仓无 `temp`，与 fail-open 口径一致）。
- 原文件先备份为 `*.corrupt_20261204` / `*.plan_20261021`，修复文件带
  `_reconstructed` 字段说明来源；不覆盖任何 12-07 之后的影子数据。

用法：python scripts/ops/repair_probe_20261205.py [--dry-run]
"""
import argparse
import json
import os
import shutil
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BOOK = os.path.join(ROOT, "t_io", "state", "weak_strong_book")
MINS = os.path.join(ROOT, "t_io", "cache", "tushare_mins")
TICK = 0.01
TARGET = 0.03

# 账本恢复的 D+1 持仓（code, qty, entry_price, 来源）
PLAN = {
    "2026-10-12": [],
    "2026-10-13": [("605198", 1800, 62.043), ("688003", 1700, 65.662)],
    "2026-10-14": [],
    "2026-10-15": [("301373", 300, 108.81)],
    "2026-10-16": [],
    "2026-10-19": [("600127", 7000, 14.27), ("603168", 16300, 6.12), ("601118", 100, 6.53)],
}
PLAN_1021 = [("000887", 100, 17.37), ("300503", 900, 55.498), ("300587", 200, 4.10),
             ("301667", 100, 49.63), ("688322", 1100, 85.993)]


def suffix(code):
    return ".SH" if code[0] in "69" else (".BJ" if code[0] in "48" else ".SZ")


def bars_to_10(code, date):
    fp = os.path.join(MINS, code + suffix(code) + "_5min.json")
    try:
        d = json.load(open(fp, encoding="utf-8"))
    except Exception:
        return None
    rows = [r for r in (d.get("rows") or []) if str(r.get("time", "")).startswith(date)]
    bars = []
    for r in rows:
        hhmm = str(r["time"])[11:16]
        if "09:30" <= hhmm <= "10:00":
            bars.append(r)
    return bars or None


def enrich_row(code, qty, entry, date):
    limit = round(entry * (1.0 + TARGET), 2)
    row = {"code": code, "entry_date": _prev_entry_date(date), "entry_price": round(entry, 3),
           "qty": int(qty), "limit_px": limit,
           "touch_time": None, "px_10am_ref": None, "bar_high_to_10": None,
           "conservative_fill": False, "would_trigger_control": False, "n_bars": 0,
           "bars_src": "missing"}
    bars = bars_to_10(code, date)
    if not bars:
        return row
    row["n_bars"] = len(bars)
    row["bars_src"] = "tushare_5min"
    row["bar_high_to_10"] = max(float(b["high"]) for b in bars)
    hit = [b for b in bars if float(b["high"]) >= limit]
    if hit:
        row["touch_time"] = str(hit[0]["time"])
    row["would_trigger_control"] = bool(row["bar_high_to_10"] >= limit)
    row["conservative_fill"] = bool(any(float(b["high"]) >= limit + TICK for b in bars))
    row["px_10am_ref"] = float(bars[-1]["close"])   # 10:00 棒收盘
    return row


def _prev_entry_date(date):
    # 仅用于重建行的 entry_date 标注；调用方覆盖为真实值
    return date


def build(date, positions, entry_date):
    rows = []
    for code, qty, entry in positions:
        r = enrich_row(code, qty, entry, date)
        r["entry_date"] = entry_date
        rows.append(r)
    return {"date": date, "generated_at": _now(), "phase": "final", "target_pct": TARGET,
            "rows": rows,
            "_reconstructed": {
                "at": _now(),
                "reason": "原文件被 2026-12-04 18:35:14 的写入覆盖" if date <= "2026-10-19"
                          else "原文件缺 final（只有 plan）",
                "positions_from": "账本 positions.json / positions.json.bak_20261019_121717_reconcile_1019",
                "prices_from": "t_io/cache/tushare_mins/*_5min.json（5 分钟棒，非原始 60s）",
                "target_pct": TARGET,
            }}


def _now():
    import datetime
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    changed = []
    for date, pos in PLAN.items():
        fp = os.path.join(BOOK, "preplace_probe_%s.json" % date)
        bak = fp + ".corrupt_20261204"
        entry_date = {"2026-10-13": "2026-10-12", "2026-10-15": "2026-10-14",
                      "2026-10-19": "2026-10-16"}.get(date, date)
        payload = build(date, pos, entry_date)
        if args.dry_run:
            print("%s rows=%d (dry)" % (date, len(payload["rows"])))
            continue
        if os.path.exists(fp) and not os.path.exists(bak):
            shutil.copy2(fp, bak)
        _write(fp, payload)
        changed.append(date)
    # 10-21 final
    fp = os.path.join(BOOK, "preplace_probe_2026-10-21.json")
    plan_bak = fp + ".plan_20261021"
    payload = build("2026-10-21", PLAN_1021, "2026-10-20")
    if not args.dry_run:
        if os.path.exists(fp) and not os.path.exists(plan_bak):
            shutil.copy2(fp, plan_bak)
        payload["phase"] = "final"
        payload["_reconstructed"]["reason"] = "原文件缺 final（只有 09:37 plan）；plan 已备份为 .plan_20261021"
        _write(fp, payload)
        changed.append("2026-10-21")
    print("repaired:", ", ".join(changed) if changed else "(dry-run)")


def _write(fp, payload):
    tmp = fp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    os.replace(tmp, fp)


if __name__ == "__main__":
    main()
