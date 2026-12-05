# -*- coding: utf-8 -*-
"""个股 → 所属指数（宽基成分表），给「个股联动」面板显示用（2026-12-06 owner）。

owner：「个股联动输入股票名字后，弹出的界面里继续显示所属的指数；多个就都列出来」。

## 口径

只收**需要成分表才能确定**的宽基指数；「上证指数 / 深证成指」这类按市场全收的
不列（每只票都"属于"，没有信息量——深证成指是深市前 500，勉强有信息，保留）：

    沪深300 / 上证50 / 中证500 / 中证1000 / 科创50 / 创业板指 / 创业板50 / 深证成指 / 北证50

## 数据源与缓存

- 主源 GM `stk_get_index_constituents`（与 `core/index_leaders.py` 同一条路），
  GM 不可用（实测 2026-12-06 "无法连接到终端服务"）⇒ 新浪「最新成分」分页兜底。
- 调整样本不频繁 ⇒ 落 `t_io/cache/index_membership.json`，**7 天**内不再重建。
- 档缺失/过期 ⇒ 后台单飞重建（**js_api 线程零网络**，AGENTS.md 铁律②），
  本次返回旧档或空，下次自动出现。

产物：`{"built_at": "YYYY-MM-DD HH:MM:SS",
        "indexes": {指数名: 成分只数},
        "members": {6位码: ["沪深300", "中证500", ...]}}`
"""
from __future__ import annotations

import json
import os
import threading as _threading
import time as _time
from datetime import datetime

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FP = os.path.join(_ROOT, "t_io", "cache", "index_membership.json")
_TTL_SEC = 7 * 24 * 3600.0

#: (显示名, 新浪 indexid)。顺序 = 面板里的展示顺序（大盘 → 中小盘 → 板块指数）。
INDEXES = (
    ("沪深300", "000300"),
    ("上证50", "000016"),
    ("中证500", "000905"),
    ("中证1000", "000852"),
    ("科创50", "000688"),
    ("创业板指", "399006"),
    ("创业板50", "399673"),
    ("深证成指", "399001"),
    ("北证50", "899050"),
)

_mem = {"mtime": None, "members": {}}
_build = {"running": False, "at": 0.0}
_lock = _threading.Lock()


def _load():
    """读档（按 mtime 记忆）。返回 members dict；失败 {}。"""
    try:
        mt = os.path.getmtime(_FP)
    except OSError:
        return _mem["members"]
    if _mem["mtime"] == mt and _mem["members"]:
        return _mem["members"]
    try:
        with open(_FP, encoding="utf-8") as f:
            d = json.load(f)
        m = d.get("members") if isinstance(d, dict) else None
        if not isinstance(m, dict):
            return _mem["members"]
        _mem.update({"mtime": mt, "members": {str(k): list(v or []) for k, v in m.items()}})
    except Exception:
        return _mem["members"]
    return _mem["members"]


def _stale():
    try:
        return (_time.time() - os.path.getmtime(_FP)) > _TTL_SEC
    except OSError:
        return True


def _build_members():
    """新浪成分分页 → {code: [指数名...]}。任一指数失败就跳过该指数（部分可用也比没有强）。"""
    from core.index_leaders import _sina_members
    members: dict = {}
    counts: dict = {}
    for name, idx in INDEXES:
        try:
            got = _sina_members(idx, max_pages=60)
        except Exception:
            got = {}
        if not got:
            continue
        counts[name] = len(got)
        for code in got:
            members.setdefault(str(code), []).append(name)
    return {"built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "indexes": counts, "members": members}


def _write(d):
    os.makedirs(os.path.dirname(_FP), exist_ok=True)
    tmp = _FP + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, _FP)


def _kick_build():
    """后台单飞重建；1 小时内只试一次（失败别反复打新浪）。"""
    with _lock:
        if _build["running"] or (_time.time() - float(_build["at"] or 0)) < 3600:
            return
        _build["running"] = True
        _build["at"] = _time.time()

    def _bg():
        try:
            d = _build_members()
            if d.get("members"):
                _write(d)
        except Exception:
            pass
        finally:
            _build["running"] = False

    _threading.Thread(target=_bg, name="index-membership-build", daemon=True).start()


def ensure_fresh():
    """档缺失/过期 ⇒ 后台重建（不阻塞、不抛）。"""
    try:
        if _stale():
            _kick_build()
    except Exception:
        pass


def indexes_of(code):
    """6 位码 → 所属指数名列表（按 INDEXES 顺序）。档未生成时返回 []。"""
    c = str(code or "").split("_")[0]
    if len(c) != 6 or not c.isdigit():
        return []
    ensure_fresh()
    tags = _load().get(c) or []
    order = {n: i for i, (n, _) in enumerate(INDEXES)}
    return sorted([t for t in tags if t in order], key=lambda t: order[t])


def stats():
    """{指数名: 只数}；档未生成 {}。"""
    try:
        with open(_FP, encoding="utf-8") as f:
            d = json.load(f)
        return d.get("indexes") or {}
    except Exception:
        return {}
