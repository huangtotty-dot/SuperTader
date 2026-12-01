# -*- coding: utf-8 -*-
"""箱体突破告警的**时效复盘**：30 分钟轮询会漏掉多少、延迟多久（2026-12-01）。

问题：生产告警每 30 分钟才扫一次、且只看「多头+均线粘合」子池；突破窗口是
`昨收 ≤ 箱顶 < 现价` 且突破幅度 0.3%~3% —— 两次轮询之间冲过 3% 的票会被**永久漏掉**。
本脚本用分钟线量化这个损失，并对比更高频轮询的命中率，作为快速 watcher 的节拍依据。

数据（全离线）
  · `t_io/cache/tushare_mins/*_5min.json`：约 3000 只 × 75 个交易日（2026-08-12 ~ 12-01）；
  · `t_io/cache/daily_kline/*.json`：日线，用来按生产口径算**隔夜箱体**。

方法
  · 对每个股票-交易日：用「前一交易日及以前」的日线跑 `core.scanners._box_for`，
    并套用生产告警的箱体闸（跨度 ≥60 自然日、近 60 日 ≥20 日在箱内）；
  · 当日 5 分钟线逐根检查：`昨收 ≤ 箱顶 < 收盘`、突破 0.3%~3%、当日涨幅 ≤7%；
  · 轮询时刻分别模拟：每 5 分钟 / 30 分钟（对齐 :00、:30）/ 30 分钟（偏移 :05、:35）
    —— 生产实际由进程启动时刻决定且被主循环稀释，这里给的是**乐观上界**；
  · 统计：突破日数、各节拍的命中率、首次信号相对首次上破的延迟（分钟）、
    漏掉时当日最大突破幅度分布（判断是"跑太快"还是"回落"）。

运行：python scripts/experiment/box_breakout_timeliness_20261201.py
"""
import json
import os
import random
import sys
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
import pandas as pd

import core.scanners as SC

MINS = os.path.join(ROOT, "t_io", "cache", "tushare_mins")
DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
N_STOCKS = 300


def _session_minute(t: str):
    """'HH:MM' → 自 09:30 起的交易分钟（午休不计；13:00 记作 120）。"""
    try:
        hh, mm = int(t[11:13]), int(t[14:16])
    except Exception:
        return None
    if hh < 12:
        return (hh - 9) * 60 + mm - 30
    return 120 + (hh - 13) * 60 + mm


def _signal(bar, top, prev_close):
    price = float(bar["close"])
    if prev_close <= 0 or top <= 0 or price <= 0 or not (prev_close <= top < price):
        return False
    pct = (price / top - 1.0) * 100.0
    chg = (price / prev_close - 1.0) * 100.0
    return (0.3 <= pct <= 3.0) and (chg <= 7.0)


def _review_stock(fn, code):
    try:
        m = json.loads(open(os.path.join(MINS, fn), encoding="utf-8").read()).get("rows") or []
        d = json.loads(open(os.path.join(DAILY, code + ".json"), encoding="utf-8").read()).get("rows") or []
    except Exception:
        return []
    if len(m) < 100 or len(d) < 120:
        return []
    try:
        df = pd.DataFrame(d)
        df["date"] = df["date"].astype(str)
        df["close"] = df["close"].astype(float)
    except Exception:
        return []
    days = defaultdict(list)
    for bar in m:
        t = str(bar.get("time") or "")
        if len(t) >= 16:
            days[t[:10]].append(bar)
    out = []
    for day, bars in sorted(days.items()):
        bars.sort(key=lambda b: str(b.get("time")))
        hist = df[df["date"] < day]
        if len(hist) < 80:
            continue
        try:
            box = SC._box_for(hist)
        except Exception:
            box = None
        if not box or not box.get("high"):
            continue
        if int(box.get("days") or 0) < 60:
            continue
        try:
            cons = SC._cons_bars(hist, box)
        except Exception:
            cons = 0
        if cons < 20:
            continue
        top = float(box["high"])
        prev_close = float(hist["close"].iloc[-1])
        if prev_close <= 0 or prev_close > top:
            continue
        # 当日是否上破
        crossed = [b for b in bars if float(b.get("high") or 0) > top]
        if not crossed:
            continue
        t_cross = _session_minute(str(crossed[0].get("time"))) or None
        t_sig5 = None
        t_sig30a = None
        t_sig30b = None
        for b in bars:
            t = str(b.get("time"))
            tm = _session_minute(t)
            if tm is None:
                continue
            if _signal(b, top, prev_close):
                if t_sig5 is None:
                    t_sig5 = tm
                mm = int(t[14:16])
                if mm in (0, 30) and t_sig30a is None:
                    t_sig30a = tm
                if mm in (5, 35) and t_sig30b is None:
                    t_sig30b = tm
        max_pct = max((float(b["high"]) / top - 1.0) * 100.0 for b in bars)
        out.append({"day": day, "cross": t_cross, "sig5": t_sig5,
                    "sig30a": t_sig30a, "sig30b": t_sig30b, "max_pct": max_pct})
    return out


def main():
    files = [f for f in os.listdir(MINS) if f.endswith("_5min.json")]
    random.seed(5)
    files = random.sample(files, min(N_STOCKS, len(files)))
    rows = []
    for fn in files:
        code = fn.split(".")[0]
        if not os.path.exists(os.path.join(DAILY, code + ".json")):
            continue
        rows.extend(_review_stock(fn, code))
    n = len(rows)
    print(f"股票 {len(files)} 只 · 突破日样本 {n} 个（已套生产箱体闸）\n")
    if not n:
        return
    for key, label in (("sig5", "每 5 分钟轮询"), ("sig30a", "30 分钟（对齐 :00/:30）"),
                       ("sig30b", "30 分钟（偏移 :05/:35）")):
        got = [r for r in rows if r[key] is not None]
        lat = [r[key] - r["cross"] for r in got if r["cross"] is not None]
        print(f"{label:<24} 命中 {len(got)}/{n} = {len(got) / n * 100:5.1f}%"
              + (f" · 延迟中位 {np.median(lat):.0f} 分钟 / 均值 {np.mean(lat):.0f}"
                 if lat else " · 全部漏掉"))
    missed30 = [r for r in rows if r["sig30a"] is None]
    if missed30:
        mp = np.array([r["max_pct"] for r in missed30])
        print(f"\n30 分钟轮询漏掉 {len(missed30)} 个：当日最大突破幅度 中位 {np.median(mp):.1f}% "
              f"/ P75 {np.percentile(mp, 75):.1f}% / P90 {np.percentile(mp, 90):.1f}%")
        print(f"  其中当日最大突破 >3%（冲过窗口）占 {np.mean(mp > 3) * 100:.1f}%")
    hit5 = [r for r in rows if r["sig5"] is not None]
    if hit5:
        mp = np.array([r["max_pct"] for r in rows])
        print(f"\n5 分钟轮询漏掉 {n - len(hit5)} 个（占 {(n - len(hit5)) / n * 100:.1f}%）："
              f"多为单根 5min 直接跳过 0.3~3% 窗口或当日涨幅 >7%")


if __name__ == "__main__":
    main()
