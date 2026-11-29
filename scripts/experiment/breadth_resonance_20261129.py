# -*- coding: utf-8 -*-
"""板块广度指标「共振 → 主升浪」研究（2026-11-29 owner）。

问题：板块指标里的 5 项（站上5日线 / 站上20日线 / 多头占比 / 均线粘合 / 周线MACD红柱）
出现什么组合（共振）时，后面会来一波大的主升浪？

方法（全离线）
  · 广度序列：`t_io/cache/sector_ma_breadth.json`（35 个板块 × 520 个交易日，逐日 5 项）
  · 板块指数：成分股等权日收益累计（与「板块×情绪周期」同一套 `_concept_board` 映射）
  · 目标：「主升浪」= 板块指数**未来 20 日收益 ≥ 阈值**（阈值按分位数定，脚本里同时给 10% / 12% / 15%）
  · 统计：单指标阈值、两两/三三共振的
       命中率 P(主升 | 信号)、覆盖率、提升度 lift = 命中率 / 基准率、样本数
  · 防重叠：额外按**每 20 个交易日**取样（不重叠窗口）复核一遍，避免"连续多天同一波"把样本灌水

运行：python scripts/experiment/breadth_resonance_20261129.py
"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np

CACHE = os.path.join(ROOT, "t_io", "cache", "sector_ma_breadth.json")
DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")


def _sector_index():
    """板块等权指数 → {board: {date: level}}（与板块×情绪周期同口径）。"""
    import gui
    from core import chart_cache as cc
    bmap = gui._concept_board()
    boards = {}
    for c, b in bmap.items():
        b = str(b or "").strip()
        if b:
            boards.setdefault(b, []).append(c)
    base = os.path.join(DAILY)
    rets = {}
    for b, codes in boards.items():
        per = {}
        for c in codes:
            ds, cl = cc.daily_close_series(os.path.join(base, c + ".json"))
            if len(cl) < 30:
                continue
            for i in range(1, len(cl)):
                if cl[i - 1] > 0:
                    per.setdefault(ds[i], []).append(cl[i] / cl[i - 1] - 1)
        lvl, cur = {}, 100.0
        for d in sorted(per):
            if len(per[d]) < 3:
                continue
            cur *= (1 + sum(per[d]) / len(per[d]))
            lvl[d] = cur
        if len(lvl) > 200:
            rets[b] = lvl
    return rets


def main():
    d = json.load(open(CACHE, encoding="utf-8"))
    secs = d.get("sectors") or []
    print("广度序列：", len(secs), "个板块 · 每板块", len(secs[0]["points"]) if secs else 0, "点")
    idx = _sector_index()
    print("板块指数：", len(idx), "个板块")

    rows = []          # (board, date, pct5, pct20, bull, conv, wm, fwd20, fwd10)
    for s in secs:
        nm = s["name"]
        lvl = idx.get(nm)
        if not lvl:
            continue
        days = sorted(lvl)
        pos = {x: i for i, x in enumerate(days)}
        pts = s["points"]
        for i, p in enumerate(pts):
            di = pos.get(str(p["date"]))
            if di is None or di + 20 >= len(days):
                continue
            f20 = lvl[days[di + 20]] / lvl[days[di]] - 1
            f10 = lvl[days[di + 10]] / lvl[days[di]] - 1 if di + 10 < len(days) else None
            rows.append((nm, str(p["date"]),
                         p.get("pct5"), p.get("pct20"), p.get("pct_bull"),
                         p.get("pct_conv"), p.get("pct_wm"), f20, f10))
    print("样本：", len(rows), "个板块×日期")
    fwd = np.array([r[7] for r in rows])
    print("未来20日收益分位： p50 %.1f%% p75 %.1f%% p85 %.1f%% p90 %.1f%% p95 %.1f%%"
          % (np.percentile(fwd, 50) * 100, np.percentile(fwd, 75) * 100,
             np.percentile(fwd, 85) * 100, np.percentile(fwd, 90) * 100,
             np.percentile(fwd, 95) * 100))

    def evaluate(name, cond_fn, thr):
        hit = [r for r in rows if cond_fn(r) and r[7] >= thr]
        sig = [r for r in rows if cond_fn(r)]
        if len(sig) < 40:
            return None
        base = float(np.mean([r[7] >= thr for r in rows]))
        prec = len(hit) / len(sig)
        ret = float(np.mean([r[7] for r in sig])) * 100
        return (name, len(sig), prec * 100, base * 100, prec / base if base else 0, ret)

    out = []
    thresholds = [("pct5", 3), ("pct20", 2), ("bull", 4), ("conv", 5), ("wm", 6)]
    lvls = {"pct5": [50, 60, 70, 80], "pct20": [40, 50, 60, 70],
            "bull": [20, 30, 40, 50], "conv": [10, 20, 30], "wm": [40, 50, 60, 70]}

    for key, ti in thresholds:
        for lv in lvls[key]:
            fn = (lambda k, v: (lambda r: r[ti] is not None and r[ti] >= v))(key, lv)
            for thr in (0.10, 0.12, 0.15):
                res = evaluate(f"{key}≥{lv}", fn, thr)
                if res:
                    out.append(res + (thr,))

    # 共振：三项及以上同向
    combos = [
        ("5日≥60 & 20日≥50", lambda r: (r[2] or 0) >= 60 and (r[3] or 0) >= 50),
        ("5日≥60 & 20日≥50 & 多头≥30", lambda r: (r[2] or 0) >= 60 and (r[3] or 0) >= 50 and (r[4] or 0) >= 30),
        ("5日≥60 & 20日≥50 & 多头≥40", lambda r: (r[2] or 0) >= 60 and (r[3] or 0) >= 50 and (r[4] or 0) >= 40),
        ("5日≥70 & 20日≥60 & 多头≥40", lambda r: (r[2] or 0) >= 70 and (r[3] or 0) >= 60 and (r[4] or 0) >= 40),
        ("5日≥70 & 20日≥60 & 周红≥50", lambda r: (r[2] or 0) >= 70 and (r[3] or 0) >= 60 and (r[6] or 0) >= 50),
        ("20日≥60 & 粘合≥20 & 多头≥30", lambda r: (r[3] or 0) >= 60 and (r[5] or 0) >= 20 and (r[4] or 0) >= 30),
        ("5日≥60 & 20日≥50 & 粘合≥20", lambda r: (r[2] or 0) >= 60 and (r[3] or 0) >= 50 and (r[5] or 0) >= 20),
        ("多头≥40 & 周红≥50", lambda r: (r[4] or 0) >= 40 and (r[6] or 0) >= 50),
        ("5日≥70 & 20日≥60 & 多头≥50 & 周红≥60",
         lambda r: (r[2] or 0) >= 70 and (r[3] or 0) >= 60 and (r[4] or 0) >= 50 and (r[6] or 0) >= 60),
    ]
    for nm, fn in combos:
        for thr in (0.10, 0.12, 0.15):
            res = evaluate(nm, fn, thr)
            if res:
                out.append(res + (thr,))

    out.sort(key=lambda x: -x[4])
    print("\n== 按提升度 lift 排序（阈值=未来20日收益 ≥12% 为主）")
    print(f"{'规则':<34}{'样本':>6}{'命中率':>8}{'基准':>7}{'lift':>6}{'平均收益':>9}")
    shown = 0
    for nm, n, prec, base, lift, ret, thr in out:
        if abs(thr - 0.12) < 1e-9:
            print(f"{nm:<34}{n:>6}{prec:>7.1f}%{base:>6.1f}%{lift:>6.2f}{ret:>8.2f}%")
            shown += 1
            if shown >= 22:
                break

    print("\n== 非重叠复核（每 20 个交易日取样一次）")
    seen = {}
    nr = []
    for r in rows:
        k = (r[0], r[1])
        nr.append(r)
    # 简化：仅保留每个板块每隔 20 个样本点
    by = {}
    for r in rows:
        by.setdefault(r[0], []).append(r)
    nr = []
    for b, arr in by.items():
        nr.extend(arr[::20])
    rows2 = nr
    for nm, fn in combos[:6]:
        sig = [r for r in rows2 if fn(r)]
        if len(sig) < 12:
            continue
        hit = [r for r in sig if r[7] >= 0.12]
        base = np.mean([r[7] >= 0.12 for r in rows2])
        print(f"{nm:<34} n={len(sig):>3} 命中 {len(hit)/len(sig)*100:5.1f}% "
              f"基准 {base*100:4.1f}% lift {(len(hit)/len(sig))/(base if base else 1):.2f} "
              f"平均 {np.mean([r[7] for r in sig])*100:+.2f}%")


if __name__ == "__main__":
    main()
