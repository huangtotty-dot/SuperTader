# -*- coding: utf-8 -*-
"""箱体震荡个股的**单一评定口径**（2026-11-28）。

核心问题：「箱体震荡个股」扫描（gui.load_box_osc）与历史数量统计（core.box_osc_hist）
必须逐日口径一致，否则图上数量和实时扫描能差两个数量级。这里把门槛、评分、分档
收成一份实现，两边都调用 `evaluate()`。

口径（由 38,605 个「股票×日期」样本实证校准，见
doc/solutions/2026-11-28_箱体震荡质量研究.md）：
  · 当前箱体（rel=0）跨度 ≥90 自然日；60-89 天是最差一档（r20 +0.66%）
  · 振幅 5%~20%；<5% 的"死箱"没有爆发力（+0.07%）
  · 近 60 个交易日磨盘 ≥55 天；45-59 天最差（+0.05%）、满 60 天最好（+2.15%）
  · |斜率| ≤0.2%/日；>0.2%/日 胜率仅 45%
  · 现价在箱体 12%~88%
评分 = 磨盘 35% + 跨度 30% + 振幅 20%（峰值 12.5%）+ 平坦度 15%
分档 = A ≥90 / B ≥80 / C 其余
"""
from __future__ import annotations

MIN_BOX_DAYS = 90
MIN_AMP = 5.0
MAX_AMP = 20.0
MIN_CONS = 55
MAX_SLOPE = 0.2
MIN_POS = 12.0
MAX_POS = 88.0
MIN_PRICE = 2.0
MAX_CHG = 9.5


def score_of(days: int, amp: float, cons: int, slope: float) -> float:
    if days < 120:
        dd = 1.0
    elif days < 180:
        dd = 0.9
    elif days < 240:
        dd = 0.75
    else:
        dd = 0.5
    aa = max(0.0, min(1.0, 1.0 - abs(amp - 12.5) / 7.5))
    cc = min(cons, 60) / 60.0
    ss = max(0.0, 1.0 - abs(slope) / MAX_SLOPE)
    return 100.0 * (0.35 * cc + 0.30 * dd + 0.20 * aa + 0.15 * ss)


def tier_of(score: float) -> str:
    return "A" if score >= 90 else ("B" if score >= 80 else "C")


def evaluate(df):
    """日线帧（截至评估日，含当日）→ 指标 dict 或 None（不满足箱体震荡口径）。

    返回 {days, amp, cons, slope, pos, score, tier, hi, lo}。
    `days` 为箱体自然日跨度、`amp` 为箱体振幅%、`cons` 为近 60 日磨盘天数。
    """
    if df is None or getattr(df, "empty", True) or len(df) < 60:
        return None
    from core.scanners import _box_for, _cons_bars
    try:
        box = _box_for(df, min_bars=30)
    except Exception:
        return None
    if not box:
        return None
    days = int(box.get("days") or 0)
    amp = float(box.get("width") or 0)
    if days < MIN_BOX_DAYS or amp < MIN_AMP or amp > MAX_AMP:
        return None
    cons = _cons_bars(df, box)
    if cons < MIN_CONS:
        return None
    lo, hi = float(box["low"]), float(box["high"])
    if hi <= lo:
        return None
    try:
        closes = [float(x) for x in df["close"].tolist()]
    except Exception:
        return None
    if len(closes) < 6:
        return None
    c_now = closes[-1]
    if not (lo <= c_now <= hi) or c_now < MIN_PRICE:
        return None
    pos = (c_now - lo) / (hi - lo) * 100
    if not (MIN_POS <= pos <= MAX_POS):
        return None
    cs = closes[-40:]
    k = min(5, len(cs) - 1) or 1
    a = sum(cs[:k]) / k
    z = sum(cs[-k:]) / k
    mean = (a + z) / 2 or 1e-9
    slope = (z - a) / mean / max(1, len(cs) - k) * 100
    if abs(slope) > MAX_SLOPE:
        return None
    prev = closes[-2]
    if prev > 0 and abs(c_now / prev - 1) * 100 > MAX_CHG:
        return None
    score = score_of(days, amp, cons, slope)
    return {"days": days, "amp": round(amp, 1), "cons": cons,
            "slope": round(slope, 3), "pos": round(pos, 1),
            "score": round(score, 1), "tier": tier_of(score),
            "hi": round(hi, 2), "lo": round(lo, 2), "close": round(c_now, 2)}
