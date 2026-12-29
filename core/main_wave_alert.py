# -*- coding: utf-8 -*-
"""主升浪策略「买点满足」飞书即时通知（2026-12-29 owner）。

触发时机：收盘扫描（或手动刷新池）后，只要候选池中有股票 buy_signal=True（即
root + quality + 量能过滤全部满足），立即推飞书卡片；无论 comp 是否 ≥45 都通知，
并在卡片中标注是「可买（已进待买队列）」还是「仅情绪闸门未过（可手动关注）」。
去重：同一日期同一代码只推一次（t_io/state/main_wave/alert_pushed.json），发送失败不
写去重记录，下一轮扫描/重启后会重试。
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from core.feishu_cards import feishu_card_header, feishu_hr, feishu_md_div
from core.feishu_push import FEISHU_KEYWORD, send_feishu_payload_ex

BASE = Path(__file__).resolve().parents[1]
STATE_REL = Path("t_io") / "state" / "main_wave"
DEDUP_NAME = "alert_pushed.json"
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


def _f(x, d=2):
    v = _num(x)
    return "—" if v is None else f"{v:.{d}f}"


def buy_signals_of(stocks) -> list[dict]:
    """从 followup/scan 股票列表中挑出买点满足（v0.2: buy_signal/root+quality+vol）。"""
    out = []
    for s in stocks or []:
        if isinstance(s, dict) and (s.get("buy_signal") or s.get("buy_qualified")):
            out.append(s)
    return out


def build_buy_card(stocks: list[dict], *, date: str, comp=None, comp_ok=None,
                   gate: str = "", pending_codes=None, generated_at: str = "",
                   gate_enabled: bool = True) -> dict:
    """构造飞书卡片 payload（纯函数，可离线单测）。stocks 应为已筛选的买点股票。"""
    comp_txt = "—" if _num(comp) is None else f"{_num(comp):.1f}"
    if not gate_enabled:
        zone_txt = "情绪闸门已临时关闭（前向验证可开仓）"
    else:
        zone_txt = "可开仓" if comp_ok else ("暂停开仓（仅观察）" if comp is not None else "comp 缺失")
    pending = set(str(x).split("_")[0] for x in (pending_codes or []))
    elements = [feishu_md_div(
        f"**日期** {date}　**综合情绪 comp** {comp_txt}（{zone_txt}）\n"
        f"{('闸门：' + gate) if gate else ''}"
        + (f"\n扫描时间：{generated_at}" if generated_at else "")
    ), feishu_hr()]
    for s in stocks:
        code = str(s.get("code") or "")
        name = str(s.get("name") or "")
        board = str(s.get("board") or "")
        selected = bool(comp_ok) or (code in pending) or (not gate_enabled)
        if selected:
            status = "✅ **可买**：已进入待买队列（次日 09:30~09:45 先卖后买）"
        elif comp is not None and not comp_ok:
            status = "⚠️ **买点满足但仅情绪闸门未过（comp<45）**：暂不自动买，可手动关注"
        else:
            status = "⚠️ 买点满足（comp 状态未知，暂不自动买）"
        elements.append(feishu_md_div(
            f"**{name}（{code}）** · {board} · 触发日 {s.get('trigger_date') or '—'}"
            f"（池内 {s.get('days_since_trig') if s.get('days_since_trig') is not None else '—'} 日）\n"
            f"收盘 {_f(s.get('close'), 3)} · 当日 {_f(s.get('ret1_pct'))}% · 回撤 {_f(s.get('dd_from_peak_pct'))}%"
            f" · 粘合 {_f(s.get('pre_spread_min5_pct'))}% · v5/20 {_f(s.get('buy_v520'), 3)}\n"
            f"持续放量 act_ratio {_f(s.get('act_ratio'))} · 触发以来最低v5/20 {_f(s.get('vol_min_v520'))}"
            f" · 买点条件 {s.get('buy_met', '—')}/{s.get('buy_total', '—')}\n"
            f"{status}"
        ))
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": feishu_card_header(f"🚀 主升浪买点触发 - {FEISHU_KEYWORD}", "red"),
            "elements": elements,
        },
    }


def push_buy_signals(stocks, *, date: str, comp=None, comp_ok=None, gate: str = "",
                     pending_codes=None, generated_at: str = "", root=None,
                     dry_run: bool = False, gate_enabled: bool = True) -> dict:
    """推送买点通知（同日期同代码去重；失败不记去重，下次重试）。"""
    root_p = Path(root) if root else BASE
    sd = root_p / STATE_REL
    dedup_fp = sd / DEDUP_NAME
    picks = buy_signals_of(stocks)
    if not picks:
        return {"sent": False, "reason": "no_buy_signal", "codes": [], "new_codes": []}
    dedup = _read_dedup(dedup_fp)
    pushed = set(str(x) for x in (dedup.get(str(date)[:10]) or []))
    new = [s for s in picks if str(s.get("code") or "") not in pushed]
    if not new:
        return {"sent": False, "reason": "already_pushed",
                "codes": [str(s.get("code")) for s in picks], "new_codes": []}
    payload = build_buy_card(new, date=date, comp=comp, comp_ok=comp_ok, gate=gate,
                             pending_codes=pending_codes, generated_at=generated_at,
                             gate_enabled=gate_enabled)
    codes_new = [str(s.get("code") or "") for s in new]
    if dry_run:
        return {"sent": False, "reason": "dry_run", "codes": [str(s.get("code")) for s in picks],
                "new_codes": codes_new, "payload": payload}
    mid = f"main-wave-buy-{str(date)[:10]}-{','.join(codes_new)}"
    sent, err = send_feishu_payload_ex(payload, success_log="", error_prefix="main_wave_buy",
                                       max_attempts=3, message_id=mid)
    if sent:
        d = dict(dedup)
        key = str(date)[:10]
        prev = list(d.get(key) or [])
        d[key] = sorted(set(str(x) for x in prev) | set(codes_new))
        _save_dedup(dedup_fp, d)
    return {"sent": bool(sent), "error": err, "codes": [str(s.get("code")) for s in picks],
            "new_codes": codes_new, "payload": payload}
