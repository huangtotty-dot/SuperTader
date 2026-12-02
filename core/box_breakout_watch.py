# -*- coding: utf-8 -*-
"""盘中「箱体突破」快速播报（2026-12-01 owner：如何及时报出箱体突破）。

为什么需要它
------------
生产告警原先只搭在选股猎手 **30 分钟轮询**里，而且轮询本体被主循环稀释（实测 30~45 分钟
才跑一轮）、只扫「多头+均线粘合」子池；突破窗口又只有 **+0.3%~3%** —— 两次轮询之间冲过 3%
的票会被**永久漏掉**（时效复盘见 `doc/research/2026-12-01_主升浪间箱体特征研究.md` §14）。

本模块是一条独立的 daemon 线程：
  · **每 `poll_sec`（默认 60s）** 取一次行情；
  · 箱顶 = 用**已完成日线**（as-of 昨日）按生产 `_box_for` + 两道箱体闸
    （跨度 ≥60 自然日、近 60 日 ≥20 日在箱内）预计算，**按日缓存**；
  · 只对「有合格箱体」的股票（实测全猎手池约 600~700 只）取实时快照
    （`core.market_data.quote_bus`，走共享总线，不直连源）；
  · 命中「昨收 ≤ 箱顶 < 现价、突破 +0.3%~3%、当日涨幅 ≤7%」⇒ 立刻推飞书
    （与 30 分钟轮询共用 `hunter_poll._bk_dedup_claim` 去重，同一只票一天只报一次）。

边界
----
· 只读日线缓存 + 共享行情总线，不触发任何交易；
· 飞书开关沿用 `feishu.enabled + feishu.notify_on_hunter_breakout`（与 30 分钟轮询同一把）；
· 任何异常只记日志、下一拍重试，绝不把线程打挂。
"""
from __future__ import annotations

import time as _time
from datetime import datetime

import pandas as _pd

import core.hunter_poll as _hp
from core.scanners import _box_for, _cons_bars
# 2026-12-02：必须用 config 的 logger（"做T助手"）——独立 getLogger("box_breakout_watch")
# 只往 root 传播，而本仓只给 "做T助手" 挂了文件 handler ⇒ 线程日志/异常**一条都进不了**日志文件。
from config import log

DEFAULT_POLL_SEC = 60.0
_MAX_QUOTE_AGE_PAD = 0.8      # 行情缓存年龄 = 0.8 × 轮询周期（保证每拍取到新值）
_DEFAULT_MAX_AGE = 48.0


def build_box_map(codes, today: str) -> dict:
    """全部候选股的「合格箱体」→ {code: {top,width,days,cons}}。**零网络**。

    箱体口径与 30 分钟轮询完全一致（`_box_for` + 跨度/箱内天数两道闸），
    只是提前把箱顶算好，盘中每拍只做价格比较，不重复跑箱体识别。
    """
    out = {}
    for c in codes or []:
        code = str(c).split("_")[0]
        try:
            # ⚠️ 必须用原始缓存行：`load_daily_display` 盘中会因今日半成品根整档返回 None
            rows = _hp.completed_daily_hist(code, today)
            if len(rows) < _hp.BK_MIN_BARS:
                continue
            hist = _pd.DataFrame(rows)
            box = _box_for(hist, min_bars=_hp.BK_MIN_BARS)
            if not box or not box.get("high"):
                continue
            if int(box.get("days") or 0) < _hp.BK_MIN_BOX_DAYS:
                continue
            cons = _cons_bars(hist, box)
            if cons < _hp.BK_MIN_CONS_BARS:
                continue
            out[code] = {"top": float(box["high"]),
                         "width": float(box.get("width") or 0.0),
                         "days": int(box.get("days") or 0), "cons": int(cons)}
        except Exception:
            continue
    return out


def detect_breakouts(boxmap: dict, quotes: dict) -> list:
    """快照 + 箱顶 → 命中列表（与 `hunter_poll.find_box_breakouts` 同一判定口径）。"""
    hits = []
    for code, q in (quotes or {}).items():
        b = boxmap.get(code)
        if not b or not isinstance(q, dict):
            continue
        try:
            price = float(q.get("price") or 0.0)
            prev_close = float(q.get("pre_close") or 0.0)
        except Exception:
            continue
        top = float(b["top"])
        if price <= 0 or prev_close <= 0 or top <= 0:
            continue
        if not (prev_close <= top < price):
            continue
        pct = (price / top - 1.0) * 100.0
        chg = (price / prev_close - 1.0) * 100.0
        if not (_hp.BK_MIN_PCT <= pct <= _hp.BK_MAX_PCT):
            continue
        if chg > _hp.BK_MAX_CHG * 100.0:
            continue
        vr = q.get("vol_ratio")
        hits.append({
            "code": code, "name": str(q.get("name") or code),
            "price": round(price, 3), "prev_close": round(prev_close, 3),
            "box_top": round(top, 3),
            "pct": round(pct, 2), "chg": round(chg, 2),
            "cons_bars": b.get("cons"), "cons_run": None,
            "box_days": b.get("days"), "box_width": round(float(b.get("width") or 0), 1),
            "vol_ratio": (round(float(vr), 2) if vr else None),
        })
    hits.sort(key=lambda x: -x["pct"])
    return hits


def _quotes(codes, max_age):
    from core.market_data.quote_bus import get_quotes
    return get_quotes(list(codes), max_age_sec=max_age)


def tick(boxmap: dict, today: str, poll_sec: float = DEFAULT_POLL_SEC, quotes=None) -> int:
    """一拍：取行情 → 判定 → 多头过滤 → 原子去重 → 推飞书。返回**新推送**只数。"""
    if not boxmap:
        return 0
    if not _hp._breakout_feishu_enabled():
        return 0
    if quotes is None:
        try:
            _age = max(5.0, float(poll_sec) * _MAX_QUOTE_AGE_PAD)
            quotes = _quotes(list(boxmap), _age)
        except Exception as e:
            log.warning(f"箱体快速播报：取行情失败（下一拍重试）: {type(e).__name__}: {str(e)[:120]}")
            return 0
    hits = detect_breakouts(boxmap, quotes)
    if not hits:
        return 0
    # 飞书只播日线多头（判不了 ⇒ 放行；与 30 分钟轮询同一闸）
    try:
        from core.stage_gate import filter_bull
        hits, _drop = filter_bull(hits)
        if _drop:
            log.info(f"箱体快速播报：过滤非日线多头 {len(_drop)} 只 {[b['code'] for b in _drop]}")
    except Exception as e:
        log.warning(f"箱体快速播报：多头过滤异常（按原样播报）: {type(e).__name__}: {str(e)[:120]}")
    if not hits:
        return 0
    try:
        fresh = set(_hp._bk_dedup_claim(today, [h["code"] for h in hits]))
    except Exception as e:
        log.warning(f"箱体快速播报：去重领取失败（本轮不推，避免重复）: {type(e).__name__}: {e}")
        return 0
    fresh_hits = [h for h in hits if h["code"] in fresh]
    if not fresh_hits:
        return 0
    try:
        ok = _hp.push_breakouts({"breakouts": fresh_hits, "stats": {"date": today}}, today)
    except Exception as e:
        log.warning(f"箱体快速播报：推送链路异常: {type(e).__name__}: {str(e)[:160]}")
        return 0
    if ok:
        log.info(f"📦 箱体快速播报已推送 {len(fresh_hits)} 只: {[h['code'] for h in fresh_hits]}")
        return len(fresh_hits)
    return 0


def run_loop(poll_sec: float = DEFAULT_POLL_SEC) -> None:
    """daemon 线程主体：交易时段内每 `poll_sec` 一拍；箱体表按自然日重建。"""
    try:
        _sec = float(poll_sec or DEFAULT_POLL_SEC)
    except Exception:
        _sec = DEFAULT_POLL_SEC
    _sec = max(10.0, _sec)
    max_age = max(5.0, _sec * _MAX_QUOTE_AGE_PAD)
    cache = {"date": None, "map": {}}
    log.info(f"📦 箱体突破快速播报线程启动（每 {_sec:g}s，交易时段；行情缓存 {max_age:g}s）")
    while True:
        try:
            now = datetime.now()
            if _hp.in_trading_hours(now):
                today = now.strftime("%Y-%m-%d")
                if cache["date"] != today:
                    codes = _hp._hunter_pool_codes()
                    cache["map"] = build_box_map(codes, today)
                    cache["date"] = today
                    log.info(f"📦 箱体快速播报：箱体表已构建 {len(cache['map'])}/{len(codes)} 只（{today}）")
                tick(cache["map"], today, _sec)
        except Exception as e:
            log.warning(f"箱体快速播报：本轮异常（不影响下一拍）: {type(e).__name__}: {str(e)[:160]}")
        _time.sleep(_sec)
