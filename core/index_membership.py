# -*- coding: utf-8 -*-
"""个股 → 所属指数（宽基成分表），给「个股联动」面板显示用（2026-12-06 owner）。

owner：「个股联动输入股票名字后，弹出的界面里继续显示所属的指数；多个就都列出来」。

## 口径

只收**需要成分表才能确定**的宽基指数；「上证指数 / 深证成指」这类按市场全收的
不列（每只票都"属于"，没有信息量——深证成指是深市前 500，勉强有信息，保留）：

    沪深300 / 上证50 / 中证500 / 中证1000 / 科创50 / 创业板指 / 创业板50 / 深证成指 / 北证50

## 数据源与缓存

- **主源 = 东财数据中心** `datacenter-web.eastmoney.com` `RPT_INDEX_COMPONENT`
  （2026-12-06 实测：沪深300 正好 300、中证500 500、中证1000 1000、中证A500 500、
  科创综指 586、上证 2239、深证综指 2940 —— **完整且随调样更新**；每只 0.1~0.5s）。
  `push2/push2his` 那套东财主机在本机被风控，`datacenter-web` 这条一直可用。
- 兜底：新浪「最新成分」分页（`core/index_leaders._sina_members`，部分指数给不全），
  主要用于东财缺的 **北证50**（东财该报表不含，新浪 50 只完整）。
  GM `stk_get_index_constituents` 实测不可用（"无法连接到终端服务"），不再作为主源。
- 指数调样（半年一次）⇒ 落 `t_io/cache/index_membership.json`，**7 天**内不再重建。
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
# 指数调样半年一次；东财主源全量重建只要 ~3s ⇒ 3 天刷新一次，调样后很快跟上。
_TTL_SEC = 3 * 24 * 3600.0

#: (显示名, 新浪 indexid)。顺序 = 面板里的展示顺序（宽基 → 板块指数 → **综合类**）。
#: 2026-12-06 补充综合类（上证综指/科创综指/创业板综/深证综指）：次新股（如长鑫科技
#: 688825）进不了任何宽基，没有综合类就整行「指数」消失——owner 实报。
INDEXES = (
    ("沪深300", "000300"),
    ("上证50", "000016"),
    ("中证500", "000905"),
    ("中证1000", "000852"),
    ("中证A500", "000510"),
    # 2026-12-06 owner：「还是少了中证2000」——932000 是 CSI 发布，东财成分报表里没有，
    # 只能走新浪 paging（40 只/页 × ~59 页，兜底 max_pages=80），构建放后台、档 TTL 3 天。
    ("中证2000", "932000"),
    ("科创50", "000688"),
    ("创业板指", "399006"),
    ("创业板50", "399673"),
    ("深证成指", "399001"),
    ("北证50", "899050"),
    ("科创综指", "000680"),
    ("创业板综", "399102"),
    ("上证指数", "000001"),
    ("深证综指", "399106"),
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


_EM_URL = "/api/data/v1/get?reportName=RPT_INDEX_COMPONENT&columns=SECURITY_CODE"


def _get(host, path, timeout=12.0, encoding="utf-8"):
    """⚠️ `encoding` 必须显式 utf-8：`pooled_get` 默认按 gbk 解码（腾讯口径），
    东财 JSON 走默认会乱码（2026-11-24 血案，见 core/index_leaders._get 同款注释）。"""
    from core.market_data.http_pool import pooled_get
    return pooled_get(host, path, timeout,
                      {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0",
                       "Referer": "https://data.eastmoney.com/"}, encoding=encoding)


def _em_members(index_code, page_size=500, max_pages=20):
    """东财数据中心指数成分 → {6位码}。失败/空 → set()。"""
    import urllib.parse
    out = set()
    for page in range(1, max_pages + 1):
        flt = urllib.parse.quote(f'(INDEX_CODE="{index_code}")')
        path = f"{_EM_URL}&filter={flt}&pageNumber={page}&pageSize={page_size}"
        try:
            d = json.loads(_get("datacenter-web.eastmoney.com", path))
        except Exception:
            break
        res = d.get("result") or {}
        rows = res.get("data") or []
        for r in rows:
            c = str(r.get("SECURITY_CODE") or "")
            if len(c) == 6 and c.isdigit():
                out.add(c)
        if not rows or page >= int(res.get("pages") or 0):
            break
    return out


def _sina_members_soft(index_code):
    """新浪兜底（东财缺的指数，如北证50）；失败 → set()。"""
    try:
        from core.index_leaders import _sina_members
        return set(_sina_members(index_code, max_pages=80))
    except Exception:
        return set()


def _build_members():
    """东财主源 + 新浪兜底 → {code: [指数名...]}。单指数失败就跳过（部分可用也比没有强）。"""
    members: dict = {}
    counts: dict = {}
    for name, idx in INDEXES:
        got = _em_members(idx)
        if not got:
            got = _sina_members_soft(idx)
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


def members_of(index_name):
    """指数名 → 成分 6 位码列表（升序）。档未生成返回 []。

    给「市场风向标」补「沪深300 全部成分股」用（2026-12-06 owner）。
    """
    ensure_fresh()
    names = _load()
    return sorted(c for c, ns in names.items() if index_name in (ns or []))


def stats():
    """{指数名: 只数}；档未生成 {}。"""
    try:
        with open(_FP, encoding="utf-8") as f:
            d = json.load(f)
        return d.get("indexes") or {}
    except Exception:
        return {}


if __name__ == "__main__":
    # 手动刷新：python core/index_membership.py
    # （东财主源全量约 3s；指数调样后想立刻生效就跑一次，不必等 3 天 TTL）
    import sys as _sys
    try:
        _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    _d = _build_members()
    _write(_d)
    print(f"已刷新 {_d.get('built_at')}：共 {len(_d.get('members') or {})} 只")
    for _n, _c in (_d.get("indexes") or {}).items():
        print(f"  {_n:<8}{_c:>5} 只")
