# -*- coding: utf-8 -*-
"""日线成交量单位归一（core.daily_units，2026-11-29；2026-12-30 重写）。

约定（唯一口径）：
  · `t_io/cache/daily_kline/*.json` 的 `volume` 一律是 **手**（沪深主板/创业板/科创板
    同一口径；2026-10-22 迁移后即如此）；
  · 腾讯 qt 快照 `vol_hand`（f[6]）对**科创板(688/689) 是「股」**、其余是「手」，
    入缓存前必须按板块归一到手（`tencent_provider._vol_div` / `quote_daily_bar` / 各 forming 路径）；
  · 通达信 `.day` 原始量是股，`tdx_calibrate.read_tdx` 已 /100 为手。

背景（2026-11-29 owner 截图：688757 胜科纳米 K 线量柱最后一根是前面的 ~150 倍）与
2026-12-30 复查：旧版 `normalize_rows` 用「最早 20 行/很久以前历史中位数」当基准，且
`merge_daily_cache` 合并后对整段 800 行做归一 ⇒ 近期放量超过早期中位 30 倍的**正常行**
被误除 100（002439 启明星辰 12-28、002212 天融信 12-30、000555 神州信息 12-28/29 等
101 只 / 307 行），同时 688 当日行（股）没被归一。重写后：

  1. **有成交额的行优先用自身 amount/price 反推**：`amount / (均价 × 100)` 即手数，
     与 `volume` 差 ~100 倍时直接按方向修正。今日行都有 amount，彻底不依赖历史；
  2. **整批单位错位用重叠日期推断**：ref_rows 与 rows 有 >=3 个同日重叠时，取
     `rows_v / ref_v` 中位数；~100 或 ~1/100 ⇒ 整批同乘归一（覆盖 provider 整段返回股）；
  3. **其余行（历史无 amount）才做局部量级异常检测**：基准优先取 ref 中该日期之前最近
     20 行的中位数，否则取本行前后各 10 行的中位数；只抓 ≥50 倍 / ≤1/50 的明确单位错，
     并且不会跨 3 年用早期低量当基准。
"""
from __future__ import annotations

import math
import statistics

_LOCAL_HI = 50.0          # 局部量级异常：>=50 倍才判单位错（旧版 30 倍过松）
_LOCAL_LO = 1.0 / _LOCAL_HI
_AMT_HI = 20.0            # 成交额反推：>=20 倍 / <=1/20 才判单位错（均价日内波动远小于此）
_AMT_LO = 1.0 / _AMT_HI
_BATCH_HI = 30.0          # 整批重叠日期比值：>=30 倍 / <=1/30 判整批单位错位
_BATCH_LO = 1.0 / _BATCH_HI


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _vol(row):
    return _num((row or {}).get("volume")) or 0.0


def _date(row):
    return str((row or {}).get("date") or "")[:10]


def _median(vals):
    vals = [v for v in vals if v and v > 0]
    return statistics.median(vals) if vals else 0.0


def _row_ref_price(row):
    """同日参考均价：优先 (high+low)/2，其次 close。用于成交额反推手数。"""
    hi = _num(row.get("high"))
    lo = _num(row.get("low"))
    if hi and lo and hi > 0 and lo > 0:
        return (hi + lo) / 2.0 if hi >= lo else (lo + hi) / 2.0
    c = _num(row.get("close"))
    return c if c and c > 0 else 0.0


def volume_amount_ratio(row):
    """返回 `volume / (amount/(price*100))`；缺 amount/price 返回 None。"""
    v = _vol(row)
    amt = _num(row.get("amount"))
    px = _row_ref_price(row)
    if v <= 0 or amt is None or amt <= 0 or px <= 0:
        return None
    implied = amt / (px * 100.0)
    if implied <= 0:
        return None
    return v / implied


def volume_amount_consistent(row, lo=_AMT_LO, hi=_AMT_HI):
    """行内 volume 与 amount/price 是否同数量级；缺字段返回 None（无法判定）。"""
    r = volume_amount_ratio(row)
    if r is None:
        return None
    return bool(lo <= r <= hi)


def _fix_by_amount(row):
    amt = _num(row.get("amount"))
    px = _row_ref_price(row)
    v = _vol(row)
    if v <= 0 or amt is None or amt <= 0 or px <= 0:
        return False
    implied = amt / (px * 100.0)
    if implied <= 0:
        return False
    r0 = v / implied
    if _AMT_LO <= r0 <= _AMT_HI:
        return False
    nv = v
    n = 0
    while r0 >= _AMT_HI and n < 2:
        nv /= 100.0
        r0 = nv / implied
        n += 1
    while r0 <= _AMT_LO and n < 2:
        nv *= 100.0
        r0 = nv / implied
        n += 1
    if abs(nv - v) > 0:
        row["volume"] = nv
        return True
    return False


def fix_row_by_amount(row):
    """按行内 amount/price 校正单行 volume 单位（~100 倍）；返回是否改动。"""
    return _fix_by_amount(row)


def _ref_base(ref_sorted, date):
    """ref 中该日期之前最近 20 条的中位数；没有更早日期返回 0。"""
    if not ref_sorted:
        return 0.0
    older = [_vol(r) for r in ref_sorted if _vol(r) > 0 and (not date or _date(r) < date)]
    if not older:
        return 0.0
    return _median(older[-20:])


def normalize_rows(rows, ref_rows=None):
    """按量级/成交额一致性校正 `rows` 的 volume（就地修改并返回修正条数）。

    `rows`：待写入/已合并的 [{date, open, close, high, low, volume, (amount)}...]
    `ref_rows`：同股既有历史（用于基准）；为空则用 rows 自身前后邻行做基准。
    """
    if not rows:
        return 0
    ref_sorted = sorted(
        [r for r in (ref_rows or []) if _vol(r) > 0],
        key=lambda r: _date(r),
    )
    fixed = set()
    trusted = set()   # 有 amount 且已对齐（或已修好）的行，不再参与历史中位数判定

    # 1) 行内成交额反推（今日修复行都带 amount；与历史量级完全解耦）
    for i, r in enumerate(rows):
        if _vol(r) <= 0:
            continue
        ratio = volume_amount_ratio(r)
        if ratio is None:
            continue
        if not (_AMT_LO <= ratio <= _AMT_HI):
            if _fix_by_amount(r):
                fixed.add(i)
        trusted.add(i)

    # 2) 整批单位错位：与 ref 的重叠日期比值中位数 ~100 / ~1/100 ⇒ 整批归一
    if ref_sorted:
        ref_map = {_date(r): _vol(r) for r in ref_sorted if _date(r)}
        ratios = []
        for i, r in enumerate(rows):
            if i in trusted:
                continue
            rv = ref_map.get(_date(r))
            if rv and rv > 0 and _vol(r) > 0:
                ratios.append(_vol(r) / rv)
        if len(ratios) >= 3:
            med = statistics.median(ratios)
            factor = None
            if med >= _BATCH_HI:
                factor = 1.0 / 100.0
            elif med <= _BATCH_LO:
                factor = 100.0
            if factor is not None:
                for i, r in enumerate(rows):
                    if i in trusted or _vol(r) <= 0:
                        continue
                    r["volume"] = _vol(r) * factor
                    fixed.add(i)

    # 3) 历史无 amount 行的局部量级异常（每行独立判断，不回看多年以前的最早 20 行）
    for i, r in enumerate(rows):
        if i in trusted:
            continue
        v = _vol(r)
        if v <= 0:
            continue
        base = _ref_base(ref_sorted, _date(r))
        if base <= 0:
            lo_i = max(0, i - 10)
            hi_i = min(len(rows), i + 11)
            neigh = [_vol(rows[j]) for j in range(lo_i, hi_i)
                     if j != i and _vol(rows[j]) > 0]
            base = _median(neigh)
        if base <= 0:
            continue
        ratio = v / base
        if ratio >= _LOCAL_HI:
            r["volume"] = v / 100.0
            fixed.add(i)
        elif ratio <= _LOCAL_LO:
            r["volume"] = v * 100.0
            fixed.add(i)

    return len(fixed)
