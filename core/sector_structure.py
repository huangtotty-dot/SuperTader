# -*- coding: utf-8 -*-
"""板块「资金结构」快照（2026-11-29）：涨停家数 / 连板高度 / 成交额占比变化。

用途：给「板块指标」面板加上**描述性**的资金结构读数（钱在哪个板块、有没有梯队），
**不是买卖信号** —— 三轮研究（广度 / 资金结构 / 资金+广度联合）在非重叠样本上均未
发现稳定预测力，见 doc/solutions/2026-11-29_板块广度共振与主升浪研究.md。

口径
  · 涨停：主板/中小板 ≥9.7%，创业板/科创板 ≥19.7%（ST 的 5% 档会漏计，方向性不受影响）
  · 连板高度：板块内最长连续涨停天数（截至该日）
  · 成交额：`volume × close` 近似（缓存 `volume` 统一为手，沪深/科创同口径；缺公共 ×100 因子，
    板块占比只用相对值不受影响）；
    占比变化 = 当日板块成交额占比 / 近 20 日占比均值 − 1
缓存：`t_io/cache/sector_structure.json`（按自然日一份，后台单飞构建 ~10~20s）。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CACHE_FP = os.path.join(_ROOT, "t_io", "cache", "sector_structure.json")
_DAILY = os.path.join(_ROOT, "t_io", "cache", "daily_kline")
_SCHEMA = 1
_LOOKBACK = 25

_state = {"ts": 0.0, "val": None, "running": False}
_lock = threading.Lock()


def _limit(code: str) -> float:
    c = str(code)
    return 0.197 if c.startswith(("30", "68", "301", "688")) else 0.097


def build() -> dict:
    import gui
    from core import chart_cache as cc
    bmap = gui._concept_board()
    boards = {}
    for c, b in bmap.items():
        b = str(b or "").strip()
        if b:
            boards.setdefault(b, []).append(c)
    # 日期 → 全市场成交额
    mkt = {}
    per_board = {b: {} for b in boards}     # board -> date -> {lu,h,amt}
    for b, codes in boards.items():
        per = per_board[b]
        for code in codes:
            fp = os.path.join(_DAILY, code + ".json")
            try:
                with open(fp, encoding="utf-8") as f:
                    rows = json.load(f).get("rows") or []
            except Exception:
                continue
            if len(rows) < 40:
                continue
            rows = rows[-int(_LOOKBACK) - 6:]
            lim = _limit(code)
            # 2026-12-30：缓存成交量统一为手（含 688/689），不再按板块乘 0.01；全市场同口径近似。
            unit = 1.0
            streak = 0
            prev = None
            for r in rows:
                d = str(r.get("date") or "")[:10]
                try:
                    c = float(r.get("close") or 0)
                    v = float(r.get("volume") or 0)
                except Exception:
                    prev = None
                    continue
                if prev and prev > 0 and d:
                    pct = c / prev - 1
                    streak = streak + 1 if pct >= lim else 0
                    e = per.setdefault(d, {"lu": 0, "h": 0, "amt": 0.0})
                    if streak:
                        e["lu"] += 1
                        e["h"] = max(e["h"], streak)
                    amt = v * c * unit
                    e["amt"] += amt
                    mkt[d] = mkt.get(d, 0.0) + amt
                prev = c
    out_boards = {}
    for b, per in per_board.items():
        days = sorted(d for d in per if d in mkt)
        if not days:
            continue
        d = days[-1]
        shares = [per[x]["amt"] / mkt[x] for x in days if mkt.get(x)]
        if not shares:
            continue
        base = sum(shares[-20:]) / len(shares[-20:])
        cur = shares[-1]
        out_boards[b] = {"lu": int(per[d]["lu"]), "h": int(per[d]["h"]),
                         "share": round(cur * 100, 2),
                         "share_ratio": round((cur / base - 1) * 100, 1) if base else 0.0,
                         "date": d}
    return {"schema": _SCHEMA, "date": datetime.now().strftime("%Y-%m-%d"),
            "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "boards": out_boards}


def get_cached() -> dict:
    """只读缓存 + 缺则后台重建（js_api 用）。"""
    today = datetime.now().strftime("%Y-%m-%d")
    now = time.time()
    with _lock:
        d = _state.get("val")
        if d is None:
            try:
                with open(_CACHE_FP, encoding="utf-8") as f:
                    d = json.load(f)
            except Exception:
                d = None
        if d and d.get("schema") == _SCHEMA:
            _state.update({"val": d, "ts": now})
        running = _state.get("running")
    fresh = bool(d) and str(d.get("date") or "") == today
    if not fresh and not running:
        with _lock:
            _state["running"] = True

        def _bg():
            try:
                out = build()
                os.makedirs(os.path.dirname(_CACHE_FP), exist_ok=True)
                tmp = _CACHE_FP + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(out, f, ensure_ascii=False)
                os.replace(tmp, _CACHE_FP)
                with _lock:
                    _state.update({"val": out, "ts": time.time()})
            except Exception:
                pass
            finally:
                with _lock:
                    _state["running"] = False
        threading.Thread(target=_bg, daemon=True, name="sector-structure").start()
    if not d:
        return {"available": False, "warming": True, "boards": {}}
    out = dict(d)
    out["available"] = True
    out["warming"] = bool(not fresh)
    return out
