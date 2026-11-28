# -*- coding: utf-8 -*-
"""未分类个股 → 现有概念板块的兜底映射（2026-11-28）。

数据来源：`config/board_overrides.json`（由 `scripts/ops/build_board_overrides.py` 生成：
按 sector/concept 文本关键词把 `watchlist_concept.json` 里 `category*` 为空的股票
归入现有 35 个板块之一）。

用途：突破扫描/猎手展示里 `industry == 未分类` 时用它兜底；**不修改** watchlist 原文件、
也不进入 `_concept_board()`（那张表有单一真源守卫测试，避免口径漂移）。
"""
from __future__ import annotations

import json
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FP = os.path.join(_ROOT, "config", "board_overrides.json")
_state = {"mtime": None, "map": {}}


def _load() -> dict:
    try:
        mt = os.path.getmtime(_FP)
    except OSError:
        return {}
    if _state["mtime"] == mt:
        return _state["map"]
    try:
        with open(_FP, encoding="utf-8") as f:
            d = json.load(f)
        m = d.get("map") if isinstance(d, dict) else {}
        _state.update({"mtime": mt, "map": m if isinstance(m, dict) else {}})
    except Exception:
        _state.update({"mtime": None, "map": {}})
    return _state["map"]


def board_for(code) -> str:
    """股票代码 → 兜底板块名；没有映射返回 ""。"""
    try:
        c = str(code).split("_")[0]
    except Exception:
        return ""
    return str(_load().get(c) or "")


def industry_or(code: str, industry: str) -> str:
    """行业名为空/未分类时用兜底映射替换。"""
    ind = str(industry or "").strip()
    if ind and ind != "未分类":
        return ind
    return board_for(code) or ind or "未分类"
