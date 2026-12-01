# -*- coding: utf-8 -*-
"""箱体突破推送的「入场时点 / 持有 / 止损」实验（2026-12-01）。

背景：`doc/research/2026-12-01_主升浪间箱体特征研究.md` §11/§12 已证明——
生产告警的箱体特征（宽/回撤/收敛）没有增量区分度，且突破后 20 日收盘收益基线约 −0.7%。
本实验改问：**信号本身能不能通过入场时点与出场规则变成正期望？**

信号：生产同口径（`_box_for` + 现行五道闸，同一箱体只取首次突破）× 随机抽取股票 × 每 8 交易日采样。

入场（日线近似，无法做真分时确认，见局限）：
  · 信号日收盘（参考基准，现实中收盘才知道信号）；
  · 次日开盘（**可执行**）；
  · 次日收盘且不低于信号日收盘（次日不回落才跟）；
  · 次日开盘且高开 ≤2%（不追高开）；
  · 回踩箱顶限价（突破后 10 日内最低回到箱顶 → 以箱顶成交）。

出场：
  · 持有 5 / 10 / 20 个交易日收盘；
  · 止损 −5%（日内最低触发，跳空按开盘价成交），20 日超时平仓；
  · 止损 −5% + 止盈 +10%（同日双触发按**止损**处理，保守），20 日超时平仓。

成本：`core.cost_model` 股票往返 0.06908%/笔。
统计：笔数 / 平均 / 中位 / 胜率 / t 值；各入场路径另报**成交率**。

⚠️ 局限：只有日线，无法检验真正「突破当日/次日的分时确认」；止损/止盈同日双触发按止损
成交，偏保守；复权与前视风险与 §10/§11 相同。

运行：python scripts/experiment/box_breakout_timing_20261201.py
"""
import json
import os
import random
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
import pandas as pd

import core.scanners as SC

DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
N_STOCKS = 400
STEP = 8
COST = 0.0006908          # 股票往返成本（core.cost_model）

ENTRY_NAMES = ("信号日收盘(参考)", "次日开盘", "次日收盘且不回落", "次日开盘·高开≤2%", "回踩箱顶")
# (名称, kind, days, stop, tp)
EXITS = (
    ("持有5日", "hold", 5, None, None),
    ("持有10日", "hold", 10, None, None),
    ("持有20日", "hold", 20, None, None),
    ("止损5%/20日", "stop", 20, 0.05, None),
    ("止损5%/止盈10%/20日", "stop", 20, 0.05, 0.10),
)


def _hold(idx, px, c, n, days):
    j = idx + days
    if j >= n:
        return None
    return (float(c[j]) / px - 1.0) - COST


def _stop_tp(idx, px, o, h, l, c, n, stop, tp, days, same_day=False):
    start = idx if same_day else idx + 1
    for j in range(start, min(n, idx + days + 1)):
        sl = px * (1 - stop)
        if l[j] <= sl:
            fill = min(sl, float(o[j])) if float(o[j]) < sl else sl
            return (fill / px - 1.0) - COST
        if tp is not None:
            tpx = px * (1 + tp)
            if h[j] >= tpx:
                fill = max(tpx, float(o[j])) if float(o[j]) > tpx else tpx
                return (fill / px - 1.0) - COST
    j = idx + days
    if j >= n:
        return None
    return (float(c[j]) / px - 1.0) - COST


def _exit(kind, days, stop, tp, idx, px, o, h, l, c, n, same_day):
    if kind == "hold":
        return _hold(idx, px, c, n, days)
    return _stop_tp(idx, px, o, h, l, c, n, stop, tp, days, same_day=same_day)


def _collect(files):
    """→ 每笔信号 (o, h, l, c, n, t, price, top)。"""
    sigs = []
    for fn in files:
        try:
            rows = json.loads(open(os.path.join(DAILY, fn), encoding="utf-8").read()).get("rows") or []
        except Exception:
            continue
        if len(rows) < 200:
            continue
        df = pd.DataFrame(rows)
        try:
            df["date"] = df["date"].astype(str)
            o = df["open"].astype(float).values
            h = df["high"].astype(float).values
            l = df["low"].astype(float).values
            c = df["close"].astype(float).values
        except Exception:
            continue
        n = len(df)
        seen = set()
        for t in range(80, n - 2, STEP):
            hist = df.iloc[:t]
            try:
                box = SC._box_for(hist)
            except Exception:
                continue
            if not box or not box.get("high"):
                continue
            top = float(box["high"])
            key = (str(box.get("start")), round(top, 2), round(float(box["low"]), 2))
            if key in seen:
                continue
            prev = float(c[t - 1]); price = float(c[t])
            if prev <= 0 or price <= 0 or top <= 0 or not (prev <= top < price):
                continue
            pct = (price / top - 1.0) * 100.0
            chg = (price / prev - 1.0) * 100.0
            if not (0.3 <= pct <= 3.0) or chg > 7.0:
                continue
            try:
                cons = SC._cons_bars(hist, box)
            except Exception:
                cons = 0
            if int(box.get("days") or 0) < 60 or cons < 20:
                continue
            seen.add(key)
            sigs.append((o, h, l, c, n, t, price, top))
    return sigs


def _entry(ename, o, h, l, c, n, t, price, top):
    """按路径生成入场 (idx, price, same_day) 或 None。"""
    if ename == "信号日收盘(参考)":
        return (t, price, False)
    if t + 1 >= n - 1:
        return None
    if ename == "次日开盘":
        return (t + 1, float(o[t + 1]), True)
    if ename == "次日收盘且不回落":
        return (t + 1, float(c[t + 1]), False) if float(c[t + 1]) >= price else None
    if ename == "次日开盘·高开≤2%":
        return (t + 1, float(o[t + 1]), True) if float(o[t + 1]) <= price * 1.02 else None
    if ename == "回踩箱顶":
        for j in range(t + 1, min(n - 1, t + 11)):
            if float(l[j]) <= top:
                return (j, top, True)
        return None
    return None


def _stats(vals, tag):
    if not vals:
        print(f"    {tag:<22} 无样本")
        return
    a = np.array(vals, float)
    mean = float(a.mean())
    sd = float(a.std(ddof=1)) if len(a) > 2 else 0.0
    t = mean / (sd / np.sqrt(len(a))) if sd > 0 else 0.0
    print(f"    {tag:<22} n={len(a):4d}  平均 {mean * 100:6.2f}%  中位 {np.median(a) * 100:6.2f}%  "
          f"胜率 {np.mean(a > 0) * 100:5.1f}%  t={t:5.2f}")


def main():
    files = sorted(f for f in os.listdir(DAILY)
                   if f.endswith(".json") and not f.startswith("index_"))
    random.seed(11)
    files = random.sample(files, min(N_STOCKS, len(files)))
    sigs = _collect(files)
    print(f"信号 {len(sigs)} 个（生产同口径 · {len(files)} 只股票 · 每 {STEP} 交易日采样）\n")
    # 成交率
    filled = {k: 0 for k in ENTRY_NAMES}
    for (o, h, l, c, n, t, price, top) in sigs:
        for ename in ENTRY_NAMES:
            if _entry(ename, o, h, l, c, n, t, price, top):
                filled[ename] += 1
    print("入场成交率：" + " · ".join(f"{k} {v}/{len(sigs)}" for k, v in filled.items()) + "\n")

    for ename in ENTRY_NAMES:
        print(f"── {ename} ──")
        route = {name: [] for name, *_ in EXITS}
        for (o, h, l, c, n, t, price, top) in sigs:
            ent = _entry(ename, o, h, l, c, n, t, price, top)
            if not ent or ent[1] <= 0:
                continue
            idx, px, same_day = ent
            for name, kind, days, stop, tp in EXITS:
                r = _exit(kind, days, stop, tp, idx, px, o, h, l, c, n, same_day)
                if r is not None:
                    route[name].append(r)
        for name, *_ in EXITS:
            _stats(route[name], name)
        print()


if __name__ == "__main__":
    main()
