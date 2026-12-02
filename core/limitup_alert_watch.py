# -*- coding: utf-8 -*-
"""全市场涨停 · 飞书实时播报（2026-11-24 owner：「有涨停的个股第一时间推给我」）。

口径（owner 2026-11-24 拍板）：
  · 范围 = **全市场**（不限持仓/股池）；
  · **同一只票一天只推一次**（2026-11-30 owner：「炸板了不要反复报，信息爆炸」）。
    开板（炸板）后再回封 **不再重复推送**；一直封着的也不重复；
  · 节拍 10s：同花顺涨停聚焦 dataapi（`limit_up_pool`，翻页拉全，~2 页/次）；
  · 每拍至多一张卡片（同一拍里封的多只合并），发送失败**不推进状态** ⇒ 下一拍自动重试。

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
import os
import random
import threading as _threading
import time as _time
from datetime import datetime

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


def _build_card(new_items, now: datetime):
    """一拍的新涨停 → 飞书卡片（同拍多只合并；最多列 _MAX_LINES 只）。"""
    try:
        from core.concept_tags import label_of
    except Exception:
        label_of = lambda code: {}      # noqa: E731
    lines = [f"**全市场涨停 · {len(new_items)} 只新封**", ""]
    for it in new_items[:_MAX_LINES]:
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
    if len(new_items) > _MAX_LINES:
        lines += ["", f"…另 {len(new_items) - _MAX_LINES} 只（见同花顺涨停池）"]
    lines += ["", f"口径：同花顺涨停聚焦（全市场）· 每 {_POLL_SEC}s 轮询，同一只一天只报一次；"
                  f"本拍 +{len(new_items)}"]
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
    ok = send_feishu_payload(_build_card(new_items, now),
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
