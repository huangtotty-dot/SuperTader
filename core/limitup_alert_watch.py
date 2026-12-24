# -*- coding: utf-8 -*-
"""全市场涨停 · 飞书实时播报（2026-11-24 owner：「有涨停的个股第一时间推给我」）。

口径（owner 2026-11-24 拍板）：
  · 范围 = **全市场**（不限持仓/股池）；
  · **同一只票一天只推一次**（2026-11-30 owner：「炸板了不要反复报，信息爆炸」）。
    开板（炸板）后再回封 **不再重复推送**；一直封着的也不重复；
  · 节拍 10s：同花顺涨停聚焦 dataapi（`limit_up_pool`，翻页拉全，~2 页/次）；
  · 每拍至多一张卡片（同一拍里封的多只合并），发送失败**不推进状态** ⇒ 下一拍自动重试。
  · **相关个股（2026-12-23 owner）**：概念强关联 = 同主概念（`watchlist_concept.json`
    的概念层级顶层），并用 `linkage_matrix.npz` **近半年（183 自然日，约 125 交易日）**
    日收益相关性做校验（只保留正相关、按相关度排序取前 25）；再用 QuoteBus 快照筛
    当日涨幅 **>5%**。同概念涨停合并成一组播报，每组涨停下面紧跟该概念的相关个股；
    最多列 `_MAX_RELATED_LINES` 只（防信息爆炸），矩阵/行情失败不影响主涨停卡。

状态文件 `t_io/state/limitup_alert_state.json` =
  {"date": "YYYYMMDD", "codes": [...池子快照...], "pushed": [...今日已推送...]}：
  · 新封 = 本次池子 − **pushed**（已推送集合，不再看"上一拍快照"）；
  · 炸板后再回封 ⇒ 仍在 pushed 里 ⇒ **不重复推**（owner 2026-11-30 口径）；
  · 发送失败不推进 pushed（下拍重试）；同日 09:31 之后进程重启：首拍静默接管
    （pushed 初始化为当时的整池，避免重推）。
  · **炸板提示（2026-11-30 owner）**：前两拍还在池、现在**连续 2 拍**不在池（≈20s，防接口抖）
    ⇒ 推一条「涨停炸板」卡；同一只**当天最多一条**（`opened` 集合）。回封不再推涨停卡。

与盯盘主循环零引擎耦合：只读同花顺公开接口 + 复用 `config.send_feishu_payload` /
`core.feishu_cards` / `core.concept_tags.label_of`；任何异常都吞掉，绝不影响交易主循环。
"""
from __future__ import annotations

import json
import math
import os
import random
import threading as _threading
import time as _time
from datetime import datetime, timedelta

from config import FEISHU_KEYWORD, log, send_feishu_payload
from core.feishu_cards import feishu_card_header as _feishu_card_header
from core.feishu_cards import feishu_md_div as _feishu_md_div

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_STATE_FP = os.path.join(_ROOT, "t_io", "state", "limitup_alert_state.json")

_POLL_SEC = 10
_URL = "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool"
_UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0 Safari/537.36",
]
_MAX_LINES = 12          # 单卡最多列出的只数（超出的收起为"另 N 只"）
_MAX_RELATED_LINES = 12  # 每组最多列出的相关个股只数（防信息爆炸；门槛仍为涨幅 >5%）
_RELATED_THRESHOLD = 5.0 # 相关个股只列当日涨幅严格 >5% 的
_RELATED_LOOKBACK_DAYS = 183  # 近半年（自然日；约 125 个交易日）
_RELATED_TOP_N = 25      # 同概念候选按近半年相关度取正相关前 N 只（与个股联动面板默认对齐）
_RELATED_MIN_OVERLAP_RATIO = 0.6  # 窗口内至少 60% 共同交易日才计算相关
_BROAD_RELATION_TAGS = frozenset({"成分股"})  # 泛标签不作为"概念强关联"
_LINKAGE_FP = os.path.join(_ROOT, "t_io", "cache", "linkage_matrix.npz")
_LINKAGE_CACHE = {"key": None, "data": None}
_SILENT_TAKEOVER_HM = "09:31"   # 同日此时间之后重启 ⇒ 首拍静默接管，不重推整池

_thread = None


def _break_alert_enabled() -> bool:
    """炸板提示开关（2026-12-02 owner：「炸板不需要提醒」）。

    默认 **关闭**；需要时在 `config.json` 的 `feishu.notify_on_limitup_break` 设 true。
    涨停快照/新封播报不受本开关影响。
    """
    try:
        from config import load_runtime_config
        f = (load_runtime_config() or {}).get("feishu") or {}
        return bool(f.get("notify_on_limitup_break", False))
    except Exception:
        return False


def _in_window(now: datetime) -> bool:
    """只在工作日 09:20~15:05 轮询（集合竞价起；收盘后池子不再变，推了也没意义）。"""
    if now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return "09:20" <= hm <= "15:05"


def _load_state() -> dict:
    try:
        with open(_STATE_FP, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_state(date_yyyymmdd: str, codes, pushed=None, opened=None,
                pending_absent=None, names=None) -> None:
    try:
        os.makedirs(os.path.dirname(_STATE_FP), exist_ok=True)
        tmp = _STATE_FP + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"date": date_yyyymmdd, "codes": sorted(codes),
                       "pushed": sorted(pushed) if pushed is not None else [],
                       "opened": sorted(opened) if opened is not None else [],
                       "pending_absent": (pending_absent or {}),
                       "names": (names or {})},
                      f, ensure_ascii=False)
        os.replace(tmp, _STATE_FP)
    except Exception:
        pass


def _poll_pool(date_yyyymmdd: str):
    """同花顺涨停聚焦 → 当日全市场涨停清单；**网络失败返回 None**（≠ 空池）。

    返回 [{code, name, tag, again, rate}]；tag ∈ FIRST_LIMIT/LIMIT_BACK，
    again=is_again_limit（1=回封），rate=涨跌幅%（用来标 20cm/30cm）。
    """
    try:
        import requests
    except Exception:
        return None
    out, page, guard = [], 1, 0
    while page <= 5 and guard < 10:
        guard += 1
        params = {"page": page, "limit": 200, "field": "199112", "filter": "HS,GEM2STAR",
                  "order_field": "330329", "order_type": 0, "date": date_yyyymmdd,
                  "_": int(_time.time() * 1000)}
        headers = {"User-Agent": random.choice(_UAS), "Referer": "http://data.10jqka.com.cn/",
                   "cookie": "v=AaBb1234567890abcdefghijklmnopqrstuv"}
        got = False
        for attempt in range(2):
            try:
                r = requests.get(_URL, params=params, headers=headers, timeout=8.0)
                j = r.json() if r.status_code == 200 and r.content else {}
                if j.get("status_code") != 0:
                    _time.sleep(0.4 + attempt)
                    continue
                info = (j.get("data") or {}).get("info") or []
                for x in info:
                    code = str(x.get("code") or "").zfill(6)
                    if len(code) != 6 or not code.isdigit():
                        continue
                    try:
                        rate = float(x.get("change_rate") or 0.0)
                    except Exception:
                        rate = 0.0
                    out.append({"code": code, "name": str(x.get("name") or ""),
                                "tag": str(x.get("change_tag") or ""),
                                "again": bool(x.get("is_again_limit")),
                                "rate": rate})
                got = True
                page = 99 if len(info) < 200 else page + 1
                break
            except Exception:
                _time.sleep(0.4 + attempt)
        if not got:
            return None
    return out


def _tag_txt(it: dict) -> str:
    # THS 只给「首板 / 非首板」下界（连板数恒 null）⇒ 非首板统一标「连板/回封」，不猜具体板数
    txt = ("首板" if it.get("tag") == "FIRST_LIMIT"
           else ("连板/回封" if it.get("again") else "连板"))
    rate = float(it.get("rate") or 0.0)
    if rate >= 29.0:
        txt += " · 30cm"
    elif rate >= 19.0:
        txt += " · 20cm"
    return txt


def _load_concept_map():
    """本地概念表 {code: {board, concepts}}（core.concept_tags 同源缓存；失败返回空）。"""
    try:
        from core.concept_tags import _build
        return _build() or {}
    except Exception:
        return {}


def _strong_concepts(ent):
    """概念层级顶层（`养殖-水产` → `养殖`），去重保序；剔除泛标签。"""
    out = []
    if not isinstance(ent, dict):
        return out
    for con in (ent.get("concepts") or []):
        c = str(con).strip()
        if not c or c in _BROAD_RELATION_TAGS:
            continue
        top = c.split("-")[0].strip()
        if top and top not in out:
            out.append(top)
    return out


def _group_limitup_items(new_items, concept_map=None):
    """把新涨停按**概念强关联**分组（共享任一强概念的涨停合并到同一组）。

    组内 `concepts`：多只合并时取组内共享概念（按首次出现顺序）；单只时取该股全部
    强概念。无概念的涨停归入"其他"组；每组附带 related=[] 占位。
    """
    cmap = _load_concept_map() if concept_map is None else concept_map
    items = [it for it in (new_items or []) if isinstance(it, dict) and it.get("code")]
    if not items:
        return []
    strong = [_strong_concepts((cmap.get(str(it["code"])) or {})) for it in items]
    n = len(items)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_concept = {}
    for i, concepts in enumerate(strong):
        for c in concepts:
            by_concept.setdefault(c, []).append(i)
    for idxs in by_concept.values():
        for j in idxs[1:]:
            union(idxs[0], j)
    no_concept = [i for i, cs in enumerate(strong) if not cs]
    if len(no_concept) > 1:
        for j in no_concept[1:]:
            union(no_concept[0], j)

    grouped, order = {}, []
    for i in range(n):
        r = find(i)
        if r not in grouped:
            grouped[r] = []
            order.append(r)
        grouped[r].append(i)
    out = []
    for r in order:
        idxs = grouped[r]
        if len(idxs) > 1:
            counts = {}
            for i in idxs:
                for c in strong[i]:
                    counts[c] = counts.get(c, 0) + 1
            shared = []
            for i in idxs:
                for c in strong[i]:
                    if counts.get(c, 0) > 1 and c not in shared:
                        shared.append(c)
            concepts = shared or list(dict.fromkeys(c for i in idxs for c in strong[i]))
        else:
            concepts = list(strong[idxs[0]])
        out.append({"concepts": concepts,
                    "items": [items[i] for i in idxs],
                    "related": []})
    return out


def _load_linkage_matrix():
    """读取全池日收益矩阵 `linkage_matrix.npz`（按文件 mtime+size 缓存；失败返回 None）。"""
    try:
        st = os.stat(_LINKAGE_FP)
        key = (_LINKAGE_FP, st.st_mtime_ns, st.st_size)
        if _LINKAGE_CACHE.get("key") == key and _LINKAGE_CACHE.get("data") is not None:
            return _LINKAGE_CACHE["data"]
        import numpy as np
        z = np.load(_LINKAGE_FP, allow_pickle=False)
        dates = [str(x) for x in z["dates"]]
        codes = [str(x) for x in z["codes"]]
        R = z["R"]
        if len(dates) != R.shape[0] or len(codes) != R.shape[1]:
            data = None
        else:
            data = (dates, codes, R)
        _LINKAGE_CACHE.update({"key": key, "data": data})
        return data
    except Exception:
        return None


def _half_year_rows(dates):
    """取矩阵中相对最后一个交易日近半年（`_RELATED_LOOKBACK_DAYS` 自然日）的行索引。"""
    if not dates:
        return []
    try:
        last = datetime.strptime(str(dates[-1])[:10], "%Y-%m-%d")
        start = (last - timedelta(days=_RELATED_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
        return [i for i, d in enumerate(dates) if str(d)[:10] >= start]
    except Exception:
        return list(range(len(dates)))


def _corr_with_target(W, x, min_days):
    """向量化：窗口收益矩阵 W(T×N) 每列与目标收益 x(T,) 的 Pearson 相关（成对有效日）。"""
    import numpy as np
    x = np.asarray(x, dtype=np.float64)
    W = np.asarray(W, dtype=np.float64)
    valid = np.isfinite(W) & np.isfinite(x)[:, None]
    cnt = valid.sum(axis=0)
    xv = np.where(valid, x[:, None], 0.0)
    yv = np.where(valid, W, 0.0)
    sx = xv.sum(axis=0)
    sy = yv.sum(axis=0)
    sxx = (xv * xv).sum(axis=0)
    syy = (yv * yv).sum(axis=0)
    sxy = (xv * yv).sum(axis=0)
    corr = np.full(W.shape[1], np.nan, dtype=np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        n = np.maximum(cnt, 1)
        cov = sxy - sx * sy / n
        vx = sxx - sx * sx / n
        vy = syy - sy * sy / n
        ok = (cnt >= min_days) & (vx > 1e-12) & (vy > 1e-12)
        corr[ok] = cov[ok] / np.sqrt(vx[ok] * vy[ok])
    return corr


def _fetch_related_quotes(codes):
    """相关个股实时快照：走 QuoteBus（共享缓存 + 统一出网；失败返回空，不影响涨停推送）。"""
    try:
        from core.market_data.quote_bus import get_quotes
        return get_quotes(list(codes), max_age_sec=float(_POLL_SEC)) or {}
    except Exception:
        return {}


def _quote_pct(q, date=None):
    """快照涨跌幅（%）；带日期字段时拒绝非当日旧快照。"""
    if not isinstance(q, dict):
        return None
    if date:
        tsd = q.get("ts_date")
        if tsd and str(tsd)[:10] != str(date):
            return None
    try:
        raw = q.get("pct")
        if raw is not None:
            val = float(raw)
            return val if math.isfinite(val) else None
        price = float(q.get("price") or 0)
        pre_close = float(q.get("pre_close") or 0)
        if price > 0 and pre_close > 0:
            val = (price / pre_close - 1.0) * 100.0
            return val if math.isfinite(val) else None
    except (TypeError, ValueError, OverflowError):
        return None
    return None


def _group_limitups_with_related(new_items, exclude_codes=None, now=None):
    """按概念强关联分组涨停，并给每组配同概念、近半年正相关的 >5% 相关个股。

    · 涨停分组：共享任一强概念（概念层级顶层）的合并一组；
    · 相关候选：同组概念的全部股票（排除本拍涨停及当前涨停池）；
    · 历史校验：`linkage_matrix.npz` 近半年（183 自然日）日收益 Pearson 相关，
      只保留正相关，按相关度取前 25；行情经 QuoteBus 读取后仅保留当前涨幅 >5%。
    """
    cmap = _load_concept_map()
    groups = _group_limitup_items(new_items, cmap)
    if not groups or not cmap:
        return groups
    try:
        import numpy as np
    except Exception:
        return groups
    by_concept = {}
    for code, ent in cmap.items():
        for c in _strong_concepts(ent):
            by_concept.setdefault(c, set()).add(str(code))
    target_codes = {str(it["code"]) for g in groups for it in g["items"]}
    excluded = set(target_codes)
    for c in (exclude_codes or []):
        excluded.add(str(c))

    mat = _load_linkage_matrix()
    all_cand = {}
    if mat:
        dates, codes, R = mat
        rows = _half_year_rows(dates)
        if len(rows) >= 10:
            W = np.asarray(R[rows, :], dtype=np.float64)
            min_days = max(10, int(len(rows) * _RELATED_MIN_OVERLAP_RATIO))
            code_idx = {c: i for i, c in enumerate(codes)}
            for g in groups:
                concepts = g.get("concepts") or []
                if not concepts:
                    continue
                cand_set = set()
                for con in concepts:
                    cand_set |= by_concept.get(con, set())
                cand_set -= excluded
                if not cand_set:
                    continue
                best = None
                for it in g["items"]:
                    j = code_idx.get(str(it["code"]))
                    if j is None:
                        continue
                    corr = _corr_with_target(W, W[:, j], min_days)
                    best = corr.copy() if best is None else np.fmax(best, corr)
                if best is None:
                    continue
                pairs = []
                for c in cand_set:
                    k = code_idx.get(c)
                    if k is None:
                        continue
                    r = best[k]
                    if np.isfinite(r) and r > 0:
                        pairs.append((float(r), c))
                if not pairs:
                    continue
                pairs.sort(key=lambda x: (-x[0], x[1]))
                picked = pairs[:_RELATED_TOP_N]
                g["_cand_corr"] = {c: r for r, c in picked}
                for r, c in picked:
                    all_cand[c] = True
    quotes = _fetch_related_quotes(sorted(all_cand)) if all_cand else {}
    date = now.strftime("%Y-%m-%d") if now is not None else None
    for g in groups:
        cand_corr = g.pop("_cand_corr", {})
        rel = []
        for c, r in cand_corr.items():
            q = (quotes or {}).get(c) or {}
            pct = _quote_pct(q, date=date)
            if pct is None or pct <= _RELATED_THRESHOLD:
                continue
            rel.append({"code": c, "name": str(q.get("name") or c),
                        "pct": round(pct, 2), "corr": round(float(r), 3),
                        "via": f"近半年相关 {float(r):.2f}"})
        rel.sort(key=lambda x: (-x["pct"], -float(x.get("corr") or 0), x["code"]))
        g["related"] = rel
    return groups


def _build_card(new_items, now: datetime, groups=None):
    """一拍的新涨停 → 飞书卡片（按概念强关联分组；同概念涨停合并，组下带相关个股）。

    groups: `_group_limitups_with_related()` 的分组结果；None 时仅按概念分组、无相关个股。
    """
    try:
        from core.concept_tags import label_of
    except Exception:
        label_of = lambda code: {}      # noqa: E731
    if not groups:
        groups = _group_limitup_items(new_items)
    if not groups and new_items:
        groups = [{"concepts": [], "items": list(new_items), "related": []}]
    lines = [f"**全市场涨停 · {len(new_items)} 只新封 · {len(groups)} 个概念组**", ""]
    shown = 0
    for gi, g in enumerate(groups):
        g_items = list(g.get("items") or [])
        if not g_items:
            continue
        concept_txt = "、".join(g.get("concepts") or []) or "其他"
        lines.append(f"🏷 **【{concept_txt}】涨停 {len(g_items)} 只**")
        remain = _MAX_LINES - shown
        show_items = g_items[:remain] if remain > 0 else []
        for it in show_items:
            tag = ""
            try:
                lab = label_of(it["code"]) or {}
                if lab.get("board"):
                    tag = f"　🏷 **{lab['board']}**"
                    if lab.get("concepts"):
                        tag += f"（{' · '.join(lab['concepts'][:2])}）"
            except Exception:
                tag = ""
            lines.append(f"⚡ **{it.get('name') or it['code']}（{it['code']}）**"
                         f"　{_tag_txt(it)}{tag}　`{now.strftime('%H:%M:%S')}`")
            shown += 1
        if len(show_items) < len(g_items):
            lines.append(f"　…另 {len(g_items) - len(show_items)} 只")
        rel = list(g.get("related") or [])
        if rel:
            lines.append("　📈 相关个股(涨幅>5%)：")
            for r in rel[:_MAX_RELATED_LINES]:
                try:
                    pct_txt = f"+{float(r.get('pct') or 0):.2f}%"
                except (TypeError, ValueError):
                    pct_txt = ""
                via = str(r.get("via") or "")
                lines.append(f"　　↳ **{r.get('name') or r['code']}（{r['code']}）**"
                             f"　{pct_txt}" + (f"　{via}" if via else ""))
            if len(rel) > _MAX_RELATED_LINES:
                lines.append(f"　　…另 {len(rel) - _MAX_RELATED_LINES} 只相关个股")
        if shown >= _MAX_LINES:
            break
    if shown < len(new_items):
        lines += ["", f"…另 {len(new_items) - shown} 只（见同花顺涨停池）"]
    lines += ["", f"口径：同花顺涨停聚焦（全市场）· 每 {_POLL_SEC}s 轮询，同一只一天只报一次；"
                  f"相关个股=同概念强关联+近半年历史相关校验且当前涨幅>5%；本拍 +{len(new_items)}"]
    return {"msg_type": "interactive", "notify_type": 1, "card": {
        "config": {"wide_screen_mode": True},
        "header": _feishu_card_header(f"⚡ 涨停快报 - {FEISHU_KEYWORD}", "red"),
        "elements": [_feishu_md_div("\n".join(lines))]}}


def _build_open_card(items, now: datetime):
    """炸板提示卡：同一拍里炸板的多只合并一张。"""
    try:
        from core.concept_tags import label_of
    except Exception:
        label_of = lambda code: {}      # noqa: E731
    lines = [f"**涨停炸板 · {len(items)} 只**", ""]
    for it in items[:_MAX_LINES]:
        tag = ""
        try:
            lab = label_of(it["code"]) or {}
            if lab.get("board"):
                tag = f"　🏷 **{lab['board']}**"
        except Exception:
            tag = ""
        lines.append(f"💥 **{it.get('name') or it['code']}（{it['code']}）**{tag}"
                     f"　`{now.strftime('%H:%M:%S')}`")
    if len(items) > _MAX_LINES:
        lines += ["", f"…另 {len(items) - _MAX_LINES} 只"]
    lines += ["", "口径：连续 2 拍不在同花顺涨停池 ⇒ 判炸板；同一只当天只报一次"]
    return {"msg_type": "interactive", "notify_type": 1, "card": {
        "config": {"wide_screen_mode": True},
        "header": _feishu_card_header(f"💥 涨停炸板 - {FEISHU_KEYWORD}", "orange"),
        "elements": [_feishu_md_div("\n".join(lines))]}}


def _tick(now: datetime | None = None) -> list:
    """一拍：拉池 → 对比上次快照 → 新封推送。返回本次新封清单（便于测试/日志）。"""
    now = now or datetime.now()
    if not _in_window(now):
        return []
    d = now.strftime("%Y%m%d")
    pool = _poll_pool(d)
    if pool is None:
        return []                                  # 网络失败：不动状态，下一拍重试
    codes = {x["code"] for x in pool}
    st = _load_state()
    same_day = str(st.get("date") or "") == d
    # 2026-11-30：以 **pushed（今日已推送）** 为准，而不是"上一拍快照"——
    # 后者会让炸板回封的票再次算成"新封"而重复播报。
    # 注意：pushed 可能是**空列表**（今日还没推成功）——不能 `or codes`，否则空 pushed
    # 会被当日快照顶替 ⇒ 发送失败后的重试被误判成"已推"而静默（单测 test_send_failure 抓的）。
    _pj = st.get("pushed") if same_day else None
    pushed = set(_pj) if _pj is not None else (set(st.get("codes") or []) if same_day else set())
    opened = set(st.get("opened") or []) if same_day else set()
    pending = dict(st.get("pending_absent") or {}) if same_day else {}
    names = dict(st.get("names") or {}) if same_day else {}
    prev = set(st.get("codes") or []) if same_day else set()
    for x in pool:
        if x.get("name"):
            names[x["code"]] = x["name"]
    if not same_day and now.strftime("%H:%M") > _SILENT_TAKEOVER_HM:
        # 盘中重启：静默接管，不重推整池
        _save_state(d, codes, pushed=codes, opened=opened, pending_absent={}, names=names)
        return []
    # ── 炸板：连续 2 拍不在池 ⇒ 推一次（同一只当天最多一条）
    # 2026-12-02 owner：「炸板不需要提醒」⇒ **默认关闭**（config 可开回）。
    if _break_alert_enabled():
        for c in list(pending):
            if c in codes:
                pending.pop(c, None)
        suspects = []
        # 候选 = 「上一拍还在、这一拍消失」∪「已经在 pending 里继续缺席」
        #   ⚠️ 不能只看 prev−codes：第一拍缺席后 state.codes 已写成空池，第二拍就再也数不到它
        #      （单测 test_zhaban_single_after_two_ticks 抓的）。
        for c in sorted((prev - codes) | set(pending)):
            if c in opened:
                continue
            pending[c] = int(pending.get(c, 0)) + 1
            if pending[c] >= 2:
                suspects.append(c)
        if suspects:
            items = [{"code": c, "name": names.get(c, c)} for c in suspects]
            ok_open = send_feishu_payload(_build_open_card(items, now),
                                          success_log=f"✅ 涨停炸板已推送: {suspects}",
                                          error_prefix="涨停炸板推送")
            if ok_open:
                opened |= set(suspects)
                for c in suspects:
                    pending.pop(c, None)
    new_items = [x for x in pool if x["code"] not in pushed]
    if not new_items:
        _save_state(d, codes, pushed=pushed, opened=opened,
                    pending_absent=pending, names=names)
        return []
    groups = None
    try:
        groups = _group_limitups_with_related(new_items, exclude_codes=codes, now=now)
    except Exception as e:
        log.debug(f"涨停概念分组/相关个股计算失败（不影响涨停快报）: {type(e).__name__}: {str(e)[:120]}")
    ok = send_feishu_payload(_build_card(new_items, now, groups=groups),
                             success_log=f"✅ 涨停快报已推送: {[x['code'] for x in new_items]}",
                             error_prefix="涨停快报推送")
    if ok:
        # 只有推成功才推进 pushed ⇒ 失败下拍重试；炸板回封因已在 pushed 中而静默
        _save_state(d, codes, pushed=pushed | codes, opened=opened,
                    pending_absent=pending, names=names)
    else:
        _save_state(d, codes, pushed=pushed, opened=opened,
                    pending_absent=pending, names=names)
    return new_items


def _loop() -> None:
    while True:
        try:
            _tick()
        except Exception as e:
            log.warning(f"⚠️ 涨停快报异常（已吞掉）: {type(e).__name__}: {str(e)[:160]}")
        _time.sleep(_POLL_SEC)


def _start_limitup_alert_watch() -> None:
    """main.py 启动时调用：独立 daemon 线程，失败只告警不阻断主循环。"""
    global _thread
    try:
        if _thread is not None and _thread.is_alive():
            return
        _thread = _threading.Thread(target=_loop, daemon=True, name="limitup-alert-watch")
        _thread.start()
        log.info(f"⚡ 涨停快报: 已启动（全市场，{_POLL_SEC}s 一拍；同一只一天只报一次；"
                 f"炸板提示{'开' if _break_alert_enabled() else '关'}）")
    except Exception as e:
        log.warning(f"⚠️ 涨停快报启动失败（不阻断主循环）: {str(e)[:160]}")
