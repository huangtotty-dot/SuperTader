# -*- coding: utf-8 -*-
"""板块轮动策略「成交」飞书即时通知（2026-12-30 owner）。

触发时机：开盘执行（09:30~09:45 先卖后买）与盘中破 MA5 离场实际下单成功后，
立即推飞书卡片，列出买入/卖出明细（代码+名称+板块+槽位+策略+数量+成交价+金额）。
同一日期同一方向同一代码只推一次（t_io/state/sector_rotation_ma5/
trade_alert_pushed.json）；发送失败不写去重记录，下次可重试。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from core.feishu_cards import feishu_card_header, feishu_hr, feishu_md_div
from core.feishu_push import FEISHU_KEYWORD, send_feishu_payload_ex

BASE = Path(__file__).resolve().parents[1]
STATE_REL = Path("t_io") / "state" / "sector_rotation_ma5"
DEDUP_NAME = "trade_alert_pushed.json"
_KEEP_DAYS = 10


def _read_dedup(fp: Path) -> dict:
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_dedup(fp: Path, d: dict) -> None:
    try:
        keys = sorted(k for k in d if len(str(k)) == 10)
        for k in keys[:-_KEEP_DAYS]:
            d.pop(k, None)
        fp.parent.mkdir(parents=True, exist_ok=True)
        tmp = fp.with_name("." + fp.name + ".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, fp)
    except Exception:
        pass


def _num(x):
    try:
        v = float(x)
        return v if v == v and abs(v) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _f(x, d=3):
    v = _num(x)
    return "—" if v is None else f"{v:.{d}f}"


def _money(x):
    v = _num(x)
    if v is None:
        return "—"
    return "¥{:,.0f}".format(v)


def _row_key(r: dict) -> str:
    return "%s:%s" % (str(r.get("side") or "").upper(), str(r.get("code") or ""))


def build_trade_card(rows: list[dict], *, date: str, executed_at: str = "",
                     source: str = "开盘执行") -> dict:
    """构造成交飞书卡片 payload（纯函数，可离线单测）。"""
    elements = [feishu_md_div(
        f"**日期** {date}　**成交时间** {executed_at or '—'}　**来源** {source}"
    ), feishu_hr()]
    for r in rows:
        side = str(r.get("side") or "").upper()
        side_txt = "买入" if side == "BUY" else ("卖出" if side == "SELL" else side)
        code = str(r.get("code") or "")
        name = str(r.get("name") or "")
        board = str(r.get("board") or "")
        slot = r.get("slot")
        strategy = str(r.get("strategy") or "")
        pct = _num(r.get("pct_of_total"))
        q = _num(r.get("qty"))
        qty_txt = ("{:,.0f}".format(q) if q is not None else "—")
        lines = [
            f"**{side_txt}** {name}（{code}）"
            + (f" · {board}" if board else "")
            + (f" · 槽 {slot}" if slot not in (None, "") else "")
            + (f" · 策略 {strategy}" if strategy else ""),
            f"数量 {qty_txt} 股 · 成交价 {_f(r.get('price'))} · 金额 {_money(r.get('amount'))}"
            + (f" · 占总资金 {pct:.2f}%" if pct is not None else ""),
        ]
        if r.get("reason"):
            lines.append(f"原因：{r.get('reason')}")
        elements.append(feishu_md_div("\n".join(lines)))
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": feishu_card_header(f"🔔 板块轮动成交 - {FEISHU_KEYWORD}", "red"),
            "elements": elements,
        },
    }


def push_trades(rows, *, date: str, executed_at: str = "", source: str = "开盘执行",
                root=None, dry_run: bool = False) -> dict:
    """推送成交通知（同日期同方向同代码去重；失败不记去重，下次重试）。"""
    root_p = Path(root) if root else BASE
    sd = root_p / STATE_REL
    dedup_fp = sd / DEDUP_NAME
    picks = [r for r in (rows or []) if isinstance(r, dict) and r.get("code")]
    if not picks:
        return {"sent": False, "reason": "no_trade", "keys": [], "new_keys": []}
    dedup = _read_dedup(dedup_fp)
    pushed = set(str(x) for x in (dedup.get(str(date)[:10]) or []))
    new = [r for r in picks if _row_key(r) not in pushed]
    if not new:
        return {"sent": False, "reason": "already_pushed",
                "keys": [_row_key(r) for r in picks], "new_keys": []}
    payload = build_trade_card(new, date=date, executed_at=executed_at, source=source)
    new_keys = [_row_key(r) for r in new]
    if dry_run:
        return {"sent": False, "reason": "dry_run", "keys": [_row_key(r) for r in picks],
                "new_keys": new_keys, "payload": payload}
    mid = f"srot-trade-{str(date)[:10]}-{','.join(new_keys)}"
    sent, err = send_feishu_payload_ex(payload, success_log="", error_prefix="sector_rotation_trade",
                                       max_attempts=3, message_id=mid)
    if sent:
        d = dict(dedup)
        key = str(date)[:10]
        prev = list(d.get(key) or [])
        d[key] = sorted(set(str(x) for x in prev) | set(new_keys))
        _save_dedup(dedup_fp, d)
    return {"sent": bool(sent), "error": err, "keys": [_row_key(r) for r in picks],
            "new_keys": new_keys, "payload": payload}
