# -*- coding: utf-8 -*-
"""箱体震荡质量研究（2026-11-28 owner：「如何再提升箱体震荡扫描出来的个股质量」）。

问题：当前口径（箱体跨度 ≥60 自然日、振幅 ≤20%、近 60 日磨盘 ≥20 天、pos 12~88%）
选出的票，哪些特征真的与"后续突破/上涨"相关？尤其"在箱体里酝酿时间越长，爆发力越强"
是否成立。

方法（全离线，本地日线缓存）：
  · 交易日历取 `index_sh000001`；as-of 日期按每 20 个交易日取一个（近 ~2 年）
  · 每只股票在每个 as-of 日，用 `core.chart_metrics._detect_boxes`（与生产同源）算当前箱体；
    过基线闸后记录：跨度(天)、振幅%、磨盘天数、斜率、位置、触及次数
  · 前向收益：r5/r20（收盘→收盘）、max20（20 日内最高收盘涨幅）、
    broke10（10 日内最高价越过箱体上沿 0.3% 的比例）
  · 分组统计：按跨度/振幅/磨盘/斜率/位置分桶，输出均值、胜率、样本数
  · 对照组：随机抽样 1/10 股票在同一 as-of 日的无条件 r5/r20（所有股票的平均水平）

运行：python scripts/experiment/box_osc_quality_20261128.py
"""
import json
import os
import sys
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
import pandas as pd

import core.chart_analytics as CA
import core.scanners as SC

DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
MIN_GAP = 20


def _is_stock(code):
    if len(code) != 6 or not code.isdigit() or code[0] in "15":
        return False
    if code[:2] in ("51", "56", "58", "50", "52", "11", "12", "13"):
        return False
    return code[:2] in ("60", "00", "30", "68") or code[0] in "48" or code[:3] == "920"


def _load(code):
    fp = os.path.join(DAILY, f"{code}.json")
    if not os.path.exists(fp):
        fp = os.path.join(DAILY, f"index_{code}.json")
    try:
        with open(fp, encoding="utf-8") as f:
            rows = json.load(f).get("rows") or []
    except Exception:
        return None
    if len(rows) < 120:
        return None
    df = pd.DataFrame(rows)
    if not {"date", "open", "high", "low", "close", "volume"} <= set(df.columns):
        return None
    df = df.dropna(subset=["close", "high", "low"])
    if len(df) < 120:
        return None
    df["date"] = df["date"].astype(str).str[:10]
    for c in ("high", "low", "close"):
        df[c] = df[c].astype(float)
    return df.reset_index(drop=True)


def main():
    idx = _load("sh000001") if os.path.exists(os.path.join(DAILY, "index_sh000001.json")) else None
    if idx is None:
        print("无指数缓存")
        return
    cal = list(idx["date"])
    # as-of：每 20 个交易日一个，跳过最后 20 天（需要前向）
    asofs = cal[150:-20:MIN_GAP]
    print("as-of 日期:", len(asofs), asofs[0], "→", asofs[-1], flush=True)

    files = [n[:-5] for n in os.listdir(DAILY) if n.endswith(".json")]
    codes = [c for c in files if _is_stock(c)]
    print("股票数:", len(codes), flush=True)

    recs = []
    base_r5, base_r20 = [], []
    for _i, code in enumerate(codes):
        if _i % 500 == 0:
            print("  ...", _i, "/", len(codes), flush=True)
        df = _load(code)
        if df is None:
            continue
        dates = list(df["date"])
        pos_of = {d: i for i, d in enumerate(dates)}
        closes = df["close"].values
        highs = df["high"].values
        _base = (_i % 10 == 0)
        for a in asofs:
            i = pos_of.get(a)
            if i is None or i < 100 or i + 20 >= len(closes):
                continue
            f5 = closes[i + 5] / closes[i] - 1
            f20 = closes[i + 20] / closes[i] - 1
            mx20 = highs[i + 1:i + 21].max() / closes[i] - 1
            if _base:
                base_r5.append(f5)
                base_r20.append(f20)
            hist = df.iloc[: i + 1]
            if len(hist) < 100:
                continue
            try:
                box = SC._box_for(hist, min_bars=30)
            except Exception:
                continue
            if not box:
                continue
            days = int(box.get("days") or 0)
            amp = float(box.get("width") or 0)
            if days < 60 or amp > 20:
                continue
            cons = SC._cons_bars(hist, box)
            if cons < 20:
                continue
            lo, hi = float(box["low"]), float(box["high"])
            if hi <= lo:
                continue
            c = float(closes[i])
            if not (lo <= c <= hi):
                continue
            p = (c - lo) / (hi - lo) * 100
            if not (12 <= p <= 88):
                continue
            cs = list(closes[max(0, i - 39): i + 1])
            k = min(5, len(cs) - 1) or 1
            aa = sum(cs[:k]) / k
            zz = sum(cs[-k:]) / k
            mean = (aa + zz) / 2 or 1e-9
            slope = (zz - aa) / mean / max(1, len(cs) - k) * 100
            if abs(slope) > 0.35:
                continue
            t = box.get("touches") or (0, 0)
            recs.append({
                "code": code, "asof": a, "days": days, "amp": amp, "cons": cons,
                "slope": slope, "pos": p, "touch": int(t[0]) + int(t[1]),
                "r5": f5, "r20": f20, "mx20": mx20,
                "broke10": bool(highs[i + 1:i + 11].max() > hi * 1.003),
            })

    print("\n样本:", len(recs), "| 对照 r5/r20 均值:",
          round(np.mean(base_r5) * 100, 2), "% /", round(np.mean(base_r20) * 100, 2), "%", flush=True)
    if not recs:
        return
    R = pd.DataFrame(recs)
    R["r5p"] = R["r5"] * 100
    R["r20p"] = R["r20"] * 100
    R["mx20p"] = R["mx20"] * 100

    def bucket(col, edges, labels):
        print(f"\n== 按 {col} 分组（n={len(R)}）")
        print(f"{'组':<14}{'n':>6}{'r5%':>8}{'胜率5':>8}{'r20%':>8}{'胜率20':>8}{'max20%':>9}{'破10日%':>9}")
        for lab, lo, hi in zip(labels, edges[:-1], edges[1:]):
            seg = R[(R[col] >= lo) & (R[col] < hi)]
            if len(seg) < 20:
                continue
            print(f"{lab:<14}{len(seg):>6}{seg.r5p.mean():>8.2f}{(seg.r5 > 0).mean() * 100:>7.0f}%"
                  f"{seg.r20p.mean():>8.2f}{(seg.r20 > 0).mean() * 100:>7.0f}%"
                  f"{seg.mx20p.mean():>9.2f}{seg.broke10.mean() * 100:>8.0f}%")

    bucket("days", [60, 90, 120, 180, 240, 1000], ["60-89", "90-119", "120-179", "180-239", "≥240"])
    bucket("amp", [0, 5, 10, 15, 20, 99], ["<5", "5-10", "10-15", "15-20", "≥20"])
    bucket("cons", [0, 30, 45, 60, 999], ["20-29", "30-44", "45-59", "60"])
    bucket("slope", [-9, -0.2, -0.05, 0.05, 0.2, 9], ["<-0.2", "-0.2~-0.05", "±0.05", "0.05~0.2", ">0.2"])
    bucket("pos", [0, 30, 45, 60, 75, 100], ["12-29", "30-44", "45-59", "60-74", "75-88"])
    bucket("touch", [0, 3, 6, 10, 999], ["0-2", "3-5", "6-9", "≥10"])

    # 评分相关性
    R["score"] = (100 * (0.50 * np.minimum(R.days, 240) / 240
                         + 0.25 * np.maximum(0, 1 - R.amp / 20)
                         + 0.15 * np.minimum(R.cons, 60) / 60
                         + 0.10 * np.maximum(0, 1 - R.slope.abs() / 0.35)))
    for y in ("r5p", "r20p", "mx20p"):
        print(f"corr(score, {y}) = {R.score.corr(R[y]):+.3f}")
    print("corr(days, r20p) =", round(R.days.corr(R.r20p), 3),
          "| corr(amp, r20p) =", round(R.amp.corr(R.r20p), 3),
          "| corr(cons, r20p) =", round(R.cons.corr(R.r20p), 3))
    out = os.path.join(ROOT, "t_io", "validation", "box_osc_quality_20261128.csv")
    try:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        R.to_csv(out, index=False, encoding="utf-8-sig")
        print("明细已存:", out)
    except Exception as e:
        print("明细保存失败:", e)


if __name__ == "__main__":
    main()
