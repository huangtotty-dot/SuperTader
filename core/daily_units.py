# -*- coding: utf-8 -*-
"""日线成交量单位归一（2026-11-29）。

背景（2026-11-29 owner 截图：688757 胜科纳米的 K 线量柱最后一根是前面的 ~150 倍，
整张图的量柱被压扁）：
  · 腾讯快照 `vol_hand` 对**科创板(688/689) 是「股」**、其余是「手」；
  · 历史日线缓存经 2026-10-22 迁移后统一为「手」；
  · 但某些写入路径（盘后补当日 bar / 修复脚本 / 不同 provider）把 688 的「股」原样写进缓存
    ⇒ 单根量柱 ×100，把整幅图压扁。

做法：**按与既有历史的量级一致性**自动校正，不硬编码板块规则——
  对每条新行，取同股最近 20 条的成交量中位数作基准；
  若 ratio > 30 ⇒ 该行 ÷100（再判一次，最多 3 次）；若 ratio < 1/15 ⇒ ×100。
  正常行（ratio 0.03~30）不动，因此对主板/创业板/科创一律安全。
"""
from __future__ import annotations

import statistics

_RATIO_HI = 30.0
_RATIO_LO = 1.0 / 30.0


def _median(vals):
    vals = [v for v in vals if v and v > 0]
    return statistics.median(vals) if vals else 0.0


def normalize_rows(rows, ref_rows=None):
    """按量级一致性校正 `rows` 的 volume（就地修改并返回修正条数）。

    `rows`：待写入的 [{date, open, close, high, low, volume}, ...]
    `ref_rows`：同股既有历史（用于基准）；为空则用 rows 自身的前 20 条中位数。
    """
    if not rows:
        return 0
    ref = [float(r.get("volume") or 0) for r in (ref_rows or []) if str(r.get("date") or "") < str(rows[0].get("date") or "")]
    base = _median(ref)
    fixed = 0
    if base <= 0:
        # 无历史 ⇒ 用本批前段做基准（跳过前 1 条，避免单行异常影响）
        seq = [float(r.get("volume") or 0) for r in rows]
        base = _median(seq[1:21]) if len(seq) > 1 else 0
    if base <= 0:
        return 0
    for r in rows:
        try:
            v = float(r.get("volume") or 0)
        except Exception:
            continue
        if v <= 0:
            continue
        ratio = v / base
        n = 0
        while ratio > _RATIO_HI and n < 3:
            v /= 100.0
            ratio = v / base
            n += 1
        while ratio < _RATIO_LO and n < 3:
            v *= 100.0
            ratio = v / base
            n += 1
        if n:
            r["volume"] = v
            fixed += 1
    return fixed
