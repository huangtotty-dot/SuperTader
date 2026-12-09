# -*- coding: utf-8 -*-
"""维科夫 Spring（挖坑假破）对箱体突破质量的影响（2026-12-09）。

背景：四轮箱体突破研究全判负、「时间久」「量能大」两个直觉维度已被否证。但维科夫操盘法里
最独特、且**从未被验证**的信号是 Spring——吸筹/整理箱体形成后，价格向下**假破**箱体下沿、
几天内**快速收回**（收盘回到箱体内），维科夫认为这是"最后洗盘"，之后往往跟 SOS 放量突破 +
markup 主升浪。

本脚本在生产同口径的箱体突破回放框架（box_alert_quality_20261201.py）上，加一个 Spring 检测：
  · 箱体 = 生产 `_box_for`（30 日紧致箱），五道闸 + 首次突破，与真实告警一致；
  · Spring = 箱体形成期间 [box_start, 突破前一日]，存在某日 `low < 箱体下沿×(1−depth)`
    且 `close ≥ 箱体下沿×recover`（盘中挖坑、收盘收回）；
  · 结果变量 = capture（突破后 90 日内下一 ZigZag 高点相对入场价的涨幅）+ 20 日收盘收益；
  · 对照 = 有 Spring 的突破 vs 无 Spring 的突破，看 capture / 胜率 / 下一腿≥主升 是否拉开。

无前视：box_low / box_start 都来自 as-of 日的 `_box_for`（只用当日之前的数据），
Spring 检测只扫 [box_start, 突破前一日]。

运行：
  python scripts/experiment/box_spring_wyckoff_20261209.py           # 600 只抽样（默认）
  python scripts/experiment/box_spring_wyckoff_20261209.py --all     # 全市场（Spring 样本更多）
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
N_STOCKS = 600
STEP = 8
REV = 0.15

# Spring 口径（维科夫）：挖坑深度 / 收盘收回 / 量能闸
SPRING_DEPTH = 0.03      # low 跌破下沿 ≥3%
SPRING_RECOVER = 0.99    # close 收回至下沿 99% 以内（即没有效破位）


def _zigzag(h, l, rev=REV):
    piv = []
    n = len(h)
    if n < 2:
        return piv
    direction, hi_i, hi_p, lo_i, lo_p = 1, 0, h[0], 0, l[0]
    for i in range(1, n):
        if direction == 1:
            if h[i] > hi_p:
                hi_i, hi_p = i, h[i]
            elif l[i] <= hi_p * (1 - rev):
                piv.append((hi_i, "H"))
                direction, lo_i, lo_p = -1, i, l[i]
        else:
            if l[i] < lo_p:
                lo_i, lo_p = i, l[i]
            elif h[i] >= lo_p * (1 + rev):
                piv.append((lo_i, "L"))
                direction, hi_i, hi_p = 1, i, h[i]
    return piv


def _detect_spring(l, c, v, box_low, si, t, depth=SPRING_DEPTH, recover=SPRING_RECOVER,
                   vol_cap=None):
    """在 [si, t) 内找 Spring（挖坑假破）。

    返回 (has, max_depth_pct, n_days, vol_ratio_at_spring)：
      max_depth_pct = 最深假破相对箱体下沿的深度%（正数）；
      n_days        = 假破日到突破日的距离（交易日）；
      vol_ratio_at_spring = 最深假破日的量 / 箱体均量（若给了 vol_cap 则要求 ≤vol_cap）。
    """
    best = None
    box_vol = float(np.mean(v[si:t])) if t > si else 0.0
    for i in range(si, t):
        if l[i] <= 0 or box_low <= 0:
            continue
        dp = (box_low - l[i]) / box_low
        if dp < depth:
            continue
        if c[i] < box_low * recover:
            continue
        if vol_cap is not None and box_vol > 0 and v[i] > box_vol * vol_cap:
            continue
        if best is None or dp > best[0]:
            best = (dp, i)
    if best is None:
        return (False, None, None, None)
    dp, i = best
    vr = (v[i] / box_vol) if box_vol > 0 else None
    return (True, round(dp * 100.0, 1), t - i, (round(vr, 2) if vr is not None else None))


def _collect(files):
    out = []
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
            h = df["high"].astype(float).values
            l = df["low"].astype(float).values
            c = df["close"].astype(float).values
            v = df["volume"].astype(float).values
        except Exception:
            continue
        n = len(df)
        piv = _zigzag(h, l)
        seen = set()
        for t in range(80, n - 41, STEP):
            hist = df.iloc[:t]
            try:
                box = SC._box_for(hist)
            except Exception:
                continue
            if not box:
                continue
            try:
                top = float(box["high"])
                box_low = float(box["low"])
                key = (str(box.get("start")), round(top, 2), round(box_low, 2))
            except Exception:
                continue
            if key in seen:
                continue
            price = float(c[t])
            prev = float(c[t - 1])
            if prev <= 0 or price <= 0 or top <= 0:
                continue
            if not (prev <= top < price):
                continue
            pct = (price / top - 1.0) * 100.0
            chg = (price / prev - 1.0) * 100.0
            if not (0.3 <= pct <= 3.0) or chg > 7.0:
                continue
            days = int(box.get("days") or 0)
            try:
                cons = SC._cons_bars(hist, box)
            except Exception:
                cons = 0
            if days < 60 or cons < 20:
                continue
            seen.add(key)
            dates = hist["date"].tolist()
            try:
                si = dates.index(str(box["start"])[:10])
            except ValueError:
                si = max(0, len(dates) - 30)
            if si >= t - 5:
                continue
            # Spring 检测（主口径 + 深度敏感性 + 量能变体）
            spring = _detect_spring(l, c, v, box_low, si, t)
            spring_vol = _detect_spring(l, c, v, box_low, si, t, vol_cap=1.5)
            # 结果：下一段 ZigZag 高点（90 日内）相对入场价
            cap = None
            for idx, typ in piv:
                if idx > t and typ == "H":
                    cap = float(h[idx]) / price - 1.0 if idx <= t + 90 else None
                    break
            f20 = (float(c[t + 20]) / price - 1.0) if t + 20 < n else None
            out.append({
                "code": fn[:-5],
                "width": float(box.get("width") or 0), "days": days, "cons": cons,
                "spring": spring[0], "spring_depth": spring[1], "spring_dist": spring[2],
                "spring_vol": spring[3],
                "spring_vol_capped": spring_vol[0],
                "cap": (cap * 100.0) if cap is not None else None,
                "f20": (f20 * 100.0) if f20 is not None else None,
            })
    return out


def _stats(rows, tag):
    cap = [r["cap"] for r in rows if r.get("cap") is not None]
    f20 = [r["f20"] for r in rows if r.get("f20") is not None]
    if not cap:
        print(f"[{tag}] 无样本")
        return
    y = np.array(cap)
    print(f"[{tag}] n={len(y):4d}  capture中位 {np.median(y):6.2f}% / 均值 {np.mean(y):6.2f}% "
          f"/ 胜率 {np.mean(y > 0) * 100:5.1f}%  |  20日收益中位 "
          f"{np.median(f20):6.2f}%（n={len(f20)}）" if f20 else "")


def main():
    files = sorted(f for f in os.listdir(DAILY)
                   if f.endswith(".json") and not f.startswith("index_"))
    if "--all" in sys.argv:
        n_stocks = len(files)
        random.seed(11)
        sample = files
    else:
        n_stocks = N_STOCKS
        random.seed(11)
        sample = random.sample(files, min(N_STOCKS, len(files)))
    rows = _collect(sample)
    print(f"生产告警样本 {len(rows)} 个（{n_stocks} 只股票 · 每 {STEP} 交易日采样）\n")

    print("=" * 78)
    print("主口径：Spring = 箱体期间某日 low 跌破下沿≥3% 且 close 收回至下沿 99% 内")
    _stats(rows, "全部告警       ")
    _stats([r for r in rows if r["spring"]], "有 Spring      ")
    _stats([r for r in rows if not r["spring"]], "无 Spring      ")
    _stats([r for r in rows if r["spring_vol_capped"]], "有 Spring·量≤1.5×")

    # Spring 深度敏感性
    print("\n" + "=" * 78)
    print("挖坑深度分组（有 Spring 样本里按 depth 分）")
    sp = [r for r in rows if r["spring"] and r.get("spring_depth") is not None]
    if sp:
        depths = sorted(r["spring_depth"] for r in sp)
        for q, lo, hi in ((1, -1, 5), (2, 5, 10), (3, 10, 1e9)):
            g = [r for r in sp if lo <= r["spring_depth"] < hi]
            if g:
                _stats(g, f"  挖坑 {lo}~{hi if hi < 1e9 else '∞'}%  ")

    # Spring 距突破的距离（维科夫：spring 后应较快 SOS，太久则失效）
    print("\n" + "=" * 78)
    print("Spring 到突破的交易日距离分组")
    if sp:
        for q, lo, hi in ((1, 0, 10), (2, 10, 30), (3, 30, 1e9)):
            g = [r for r in sp if r.get("spring_dist") is not None and lo <= r["spring_dist"] < hi]
            if g:
                _stats(g, f"  距离 {lo}~{hi if hi < 1e9 else '∞'}日  ")

    # 20 日收益（短线视角）
    print("\n" + "=" * 78)
    print("20 日收盘收益对照（短线视角）")
    f20_rows = [r for r in rows if r.get("f20") is not None]
    if f20_rows:
        y = np.array([r["f20"] for r in f20_rows])
        print(f"全部：中位 {np.median(y):6.2f}% / 胜率 {np.mean(y > 0) * 100:5.1f}%（n={len(y)}）")
        for tag, sub in (("有 Spring", [r for r in f20_rows if r["spring"]]),
                         ("无 Spring", [r for r in f20_rows if not r["spring"]])):
            if sub:
                yy = np.array([r["f20"] for r in sub])
                print(f"  {tag}: 中位 {np.median(yy):6.2f}% / 胜率 {np.mean(yy > 0) * 100:5.1f}%（n={len(yy)}）")

    # ---- 显著性检验 + 组合 + 样本外（2026-12-09 追加）----
    from math import erf, sqrt

    def _welch(a, b):
        a = np.asarray([x for x in a if x is not None], float)
        b = np.asarray([x for x in b if x is not None], float)
        na, nb = len(a), len(b)
        if na < 2 or nb < 2:
            return None, None
        va, vb = a.var(ddof=1), b.var(ddof=1)
        se = (va / na + vb / nb) ** 0.5
        if se == 0:
            return None, None
        t = (a.mean() - b.mean()) / se
        p = 2 * (1 - 0.5 * (1 + erf(abs(t) / sqrt(2))))
        return t, p

    print("\n" + "=" * 78)
    print("Welch t 检验（有 Spring vs 无 Spring，均值差）")
    for key, label in (("f20", "20日收益"), ("cap", "capture")):
        a = [r[key] for r in rows if r["spring"] and r.get(key) is not None]
        b = [r[key] for r in rows if not r["spring"] and r.get(key) is not None]
        t, p = _welch(a, b)
        if t is not None:
            print(f"  {label}: 有Spring {np.mean(a):+.3f}% vs 无 {np.mean(b):+.3f}%  "
                  f"(t={t:.2f}, p={p:.3f})")
        else:
            print(f"  {label}: 样本不足")

    # 组合：深挖坑(≥5%) + 快突破(≤30日)
    print("\n" + "=" * 78)
    print("组合：Spring 挖坑≥5% 且 距突破≤30日（维科夫：洗盘应够深、之后应较快 SOS）")
    combo = [r for r in rows if r["spring"] and r.get("spring_depth") is not None
             and r["spring_depth"] >= 5 and r.get("spring_dist") is not None
             and r["spring_dist"] <= 30]
    _stats(combo, "深挖坑+快突破  ")
    combo_ids = {id(r) for r in combo}
    rest = [r for r in rows if id(r) not in combo_ids]
    a = [r["f20"] for r in combo if r.get("f20") is not None]
    b = [r["f20"] for r in rest if r.get("f20") is not None]
    t, p = _welch(a, b)
    if t is not None:
        print(f"  组合 20日收益均值 {np.mean(a):+.3f}% vs 其余 {np.mean(b):+.3f}%  "
              f"(t={t:.2f}, p={p:.3f}, n={len(a)}/{len(b)})")
    for half, pred in (("码偶", lambda r: int(r["code"][-1]) % 2 == 0),
                       ("码奇", lambda r: int(r["code"][-1]) % 2 == 1)):
        g = [r for r in combo if pred(r)]
        _stats(g, f"  深挖坑+快突破·{half}")

    # 落盘（供后续分析，避免重扫 15 分钟）
    out_fp = os.path.join(ROOT, "t_io", "validation", "box_spring", "rows.json")
    os.makedirs(os.path.dirname(out_fp), exist_ok=True)
    with open(out_fp, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, default=str)
    print(f"\n样本已落盘: {out_fp}")


if __name__ == "__main__":
    main()
