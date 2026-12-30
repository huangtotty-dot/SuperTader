# -*- coding: utf-8 -*-
"""板块轮动策略（sector_rotation_ma5）自动盘 UI 只读数据组装。

数据源（全部本地小文件，零网络、毫秒级）：
  t_io/state/sector_rotation_ma5/{heartbeat,live_status,pending,slot_ledger,scan_latest}.json
  t_io/state/sector_rotation_ma5/history/{YYYY-MM-DD}.json + index.json（按日期复盘）
  t_io/state/sector_rotation_ma5/events.jsonl（尾部）
  t_io/cache/daily_kline/{code}.json（仅当前持仓 ≤5 只取最新收盘价）
  stock_hunter/watchlist_concept.json（名称/主板块展示）

供 gui.py::Api.load_sector_rotation_auto / load_sector_rotation_history 调用；纯函数，便于离线单测。
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
STATE_REL = Path("t_io") / "state" / "sector_rotation_ma5"
HISTORY_REL = STATE_REL / "history"
DAILY_REL = Path("t_io") / "cache" / "daily_kline"
WL_REL = Path("stock_hunter") / "watchlist_concept.json"
MAX_SLOTS = 5
SLOT_PCT = 20.0
MERGES = {"创新药": "医药", "中药": "医药", "有机硅": "化工", "煤化工": "化工", "冰雪经济": "大消费"}
NON_BOARD = {"北交所", "央企"}


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _read_json(fp, default=None):
    try:
        return json.loads(Path(fp).read_text(encoding="utf-8"))
    except Exception:
        return default


def _board_of(info: dict) -> str:
    cats = []
    for i in range(1, 10):
        v = str(info.get(f"category{i}", "") or "").strip()
        if v:
            cats.append(MERGES.get(v, v))
    if not cats:
        v0 = str(info.get("category", "") or "")
        cats = [MERGES.get(x.strip(), x.strip()) for x in v0.split("|") if x.strip()]
    cats = [c for c in cats if c and c not in NON_BOARD]
    return cats[0] if cats else ""


def _load_watchlist(root: Path):
    wl = _read_json(root / WL_REL, {}) or {}
    names, boards = {}, {}
    if isinstance(wl, dict):
        for code, info in wl.items():
            if isinstance(info, dict):
                c = str(code).zfill(6)
                names[c] = str(info.get("name", "") or "").strip()
                boards[c] = _board_of(info)
    return names, boards


def _last_close(root: Path, code: str):
    rows = (_read_json(root / DAILY_REL / f"{str(code).zfill(6)}.json", {}) or {}).get("rows") or []
    for r in reversed(rows):
        v = _num(r.get("close"))
        if v is not None and v > 0:
            return v
    return None


def _tail_events(state_dir: Path, limit: int = 20):
    fp = state_dir / "events.jsonl"
    if not fp.exists():
        return []
    try:
        size = fp.stat().st_size
        with open(fp, "rb") as f:
            if size > 80000:
                f.seek(size - 80000)
                data = f.read()
                data = data[data.find(b"\n") + 1:]
            else:
                data = f.read()
        out = []
        for raw in data.split(b"\n"):
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
        return out[-limit:]
    except Exception:
        return []


def _enrich_sig(s, names, boards):
    """给信号/候选补上名称与主板块（watchlist 缺失时保留原值）。"""
    if not isinstance(s, dict):
        return s
    d = dict(s)
    c = str(d.get("code", "")).split("_")[0]
    d["name"] = names.get(c, d.get("name") or "")
    d["board"] = boards.get(c, d.get("board") or "")
    return d


def _history_dates(sd: Path):
    """历史复盘可选日期：history/index.json ∪ history/*.json ∪ 当前 scan_latest.as_of。"""
    dates = []
    idx = _read_json(sd / "history" / "index.json", None)
    if isinstance(idx, dict):
        dates = [str(x)[:10] for x in (idx.get("dates") or []) if str(x).strip()]
    elif isinstance(idx, list):
        dates = [str(x)[:10] for x in idx if str(x).strip()]
    hdir = sd / "history"
    if hdir.is_dir():
        for p in hdir.glob("*.json"):
            stem = p.stem
            if len(stem) == 10 and stem[4] == "-" and stem != "index":
                dates.append(stem)
    scan = _read_json(sd / "scan_latest.json", {}) or {}
    latest_asof = str(scan.get("as_of") or "")[:10]
    if latest_asof:
        dates.append(latest_asof)
    return sorted(set(d for d in dates if d))


def load_history(root=None, date=None) -> dict:
    """读取某交易日的板块轮动扫描归档（供 UI 按日期复盘）。

    · 优先读 t_io/state/sector_rotation_ma5/history/{date}.json；
    · 当日尚无归档但 scan_latest.as_of == date 时，回退读当前 scan_latest + pending；
    · date 为空取最新可用日期。
    """
    root = Path(root) if root else BASE
    sd = root / STATE_REL
    dates = _history_dates(sd)
    d = str(date or "")[:10]
    scan_latest = _read_json(sd / "scan_latest.json", {}) or {}
    latest_asof = str(scan_latest.get("as_of") or "")[:10]
    if not d:
        d = dates[-1] if dates else ""
    if not d:
        return {"schema": "sector-rotation-history.v1", "available": False,
                "error": "暂无板块轮动历史记录（先等待一次收盘扫描）", "dates": dates}
    payload = _read_json(sd / "history" / f"{d}.json", None)
    source = "history"
    if isinstance(payload, dict) and isinstance(payload.get("scan"), dict):
        raw_scan = payload["scan"]
        pending = (payload.get("pending") or {}) if isinstance(payload.get("pending"), dict) else {}
        saved_at = payload.get("saved_at")
    elif d and latest_asof == d:
        raw_scan = {k: v for k, v in scan_latest.items() if k != "config"}
        pending = _read_json(sd / "pending.json", {}) or {}
        saved_at = raw_scan.get("generated_at")
        source = "scan_latest_fallback"
    else:
        return {"schema": "sector-rotation-history.v1", "available": False,
                "date": d, "dates": dates, "error": f"{d} 无板块轮动扫描记录"}
    names, boards = _load_watchlist(root)
    scan = dict(raw_scan)
    for key in ("signals", "offensive_signals", "launch_signals", "sentiment_blocked_signals",
                "weak_defense_candidate_list"):
        scan[key] = [_enrich_sig(x, names, boards) for x in (raw_scan.get(key) or [])]
    scan["offensive_present"] = ("offensive_signals" in raw_scan)
    scan["launch_present"] = ("launch_signals" in raw_scan)
    scan["sentiment_blocked_present"] = ("sentiment_blocked_signals" in raw_scan)
    scan["weak_defense_candidate_list_present"] = ("weak_defense_candidate_list" in raw_scan)
    diag = scan.get("diagnostics") or pending.get("diagnostics") or {}
    sent = scan.get("sentiment") or pending.get("sentiment") or {}
    scan["diagnostics"] = diag
    scan["sentiment"] = sent
    scan["weak_paused"] = bool(diag.get("weak_paused"))
    pending = dict(pending)
    pending["buy"] = [_enrich_sig(x, names, boards) for x in (pending.get("buy") or [])]
    pending["sell"] = [str(x).split("_")[0] for x in (pending.get("sell") or [])]
    for _k in ("executable_buy", "blocked_buy"):
        if isinstance(pending.get(_k), list):
            pending[_k] = [_enrich_sig(x, names, boards) for x in pending[_k]]
    pending["executable_buy_present"] = ("executable_buy" in pending)
    pending["blocked_buy_present"] = ("blocked_buy" in pending)
    try:
        i = dates.index(d)
    except ValueError:
        i = -1
    return {
        "schema": "sector-rotation-history.v1",
        "available": True,
        "date": d,
        "source": source,
        "saved_at": saved_at,
        "dates": dates,
        "prev_date": dates[i - 1] if i > 0 else None,
        "next_date": dates[i + 1] if i >= 0 and i + 1 < len(dates) else None,
        "scan": scan,
        "pending": pending,
    }


def _age_seconds(ts: str, now: datetime):
    try:
        t = datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S")
        return max(0, int((now - t).total_seconds()))
    except Exception:
        return None


def build_view(root=None, now=None) -> dict:
    """组装自动盘·板块轮动策略页全部展示数据。"""
    root = Path(root) if root else BASE
    now = now or datetime.now()
    sd = root / STATE_REL
    live = _read_json(sd / "live_status.json", {}) or {}
    hb = _read_json(sd / "heartbeat.json", {}) or {}
    pending = _read_json(sd / "pending.json", {}) or {}
    ledger = _read_json(sd / "slot_ledger.json", {}) or {}
    scan = _read_json(sd / "scan_latest.json", {}) or {}
    names, boards = _load_watchlist(root)

    positions_raw = live.get("positions") or {}
    entries = ledger.get("entries") if isinstance(ledger, dict) else []
    entries = entries if isinstance(entries, list) else []
    by_code = {}
    for e in entries:
        if isinstance(e, dict) and e.get("code"):
            by_code[str(e["code"]).split("_")[0]] = e

    # 当前持仓（≤5 只）：按账本补齐槽位/成本/最新价/浮动
    positions = []
    used_slots = {}
    total_mv = 0.0
    for code, p in positions_raw.items():
        code = str(code).split("_")[0]
        qty = int(_num((p or {}).get("qty")) or 0) if isinstance(p, dict) else int(_num(p) or 0)
        if qty <= 0:
            continue
        ent = by_code.get(code) or {}
        slot = int(_num(ent.get("slot")) or 0) or None
        _fs = str(ent.get("fill_status") or "")
        _aq = _num(ent.get("actual_fill_qty")) or 0
        _has_fill = (_fs in ("filled", "partial", "partially_canceled", "partial_rejected")
                     or _aq > 0)
        entry_px = _num(ent.get("actual_fill_price")) if _has_fill else None
        if entry_px is None:
            entry_px = _num(ent.get("price"))
        actual_tc = _num(ent.get("actual_total_cost")) if _has_fill else None
        if actual_tc is None and _has_fill:
            # 2026-12-30：券商/成交回报可能不给手续费 ⇒ actual_total_cost="NA"。
            # 此时浮盈必须用「实际成交金额（actual_gross_amount）」而非计划限价 total_cost
            # （计划价=现价×1.02，会把 601665 实际盈利 +690 显示成亏损 -1271）。
            actual_tc = _num(ent.get("actual_gross_amount")) or _num(ent.get("actual_amount"))
            if actual_tc is None and entry_px is not None and qty > 0:
                actual_tc = entry_px * qty
        total_cost = actual_tc if actual_tc is not None else _num(ent.get("total_cost"))
        last_px = _last_close(root, code)
        if last_px is None:
            last_px = entry_px
        mv = round(last_px * qty, 2) if last_px is not None else None
        if mv is not None:
            total_mv += mv
        upnl = round(mv - total_cost, 2) if (mv is not None and total_cost is not None) else None
        upct = round(upnl / total_cost * 100.0, 2) if (upnl is not None and total_cost) else None
        positions.append({
            "code": code,
            "name": names.get(code, ""),
            "board": boards.get(code, ""),
            "slot": slot,
            "qty": qty,
            "available": int(_num((p or {}).get("available")) or 0) if isinstance(p, dict) else 0,
            "entry_date": ent.get("date"),
            "entry_price": round(entry_px, 3) if entry_px is not None else None,
            "total_cost": round(total_cost, 2) if total_cost is not None else None,
            "pct_of_total": round(_num(ent.get("pct_of_total")), 2) if _num(ent.get("pct_of_total")) is not None else None,
            "last_price": round(last_px, 3) if last_px is not None else None,
            "market_value": mv,
            "unreal_pnl": upnl,
            "unreal_pct": upct,
        })
        if slot:
            used_slots[slot] = code
    positions.sort(key=lambda x: (x["slot"] or 99, x["code"]))

    # 5 槽视图（1..5）：空槽也列出，证明“5槽”约束
    pos_by_code = {p["code"]: p for p in positions}
    slot_rows = []
    next_free = [s for s in range(1, MAX_SLOTS + 1) if s not in used_slots]
    for s in range(1, MAX_SLOTS + 1):
        code = used_slots.get(s)
        if not code:
            # 账本缺 slot 的持仓按顺序补显示位
            if next_free and next_free[0] == s and any(p.get("slot") is None for p in positions):
                for p in positions:
                    if p.get("slot") is None:
                        code = p["code"]; p["slot"] = s; used_slots[s] = code
                        next_free.pop(0)
                        break
        if code and code in pos_by_code:
            p = pos_by_code[code]
            slot_rows.append({
                "slot": s, "occupied": True, "code": code, "name": p["name"], "board": p["board"],
                "qty": p["qty"], "entry_date": p["entry_date"], "entry_price": p["entry_price"],
                "total_cost": p["total_cost"], "pct_of_total": p["pct_of_total"],
                "last_price": p["last_price"], "market_value": p["market_value"],
                "unreal_pnl": p["unreal_pnl"], "unreal_pct": p["unreal_pct"],
            })
        else:
            slot_rows.append({"slot": s, "occupied": False, "code": "", "name": ""})

    total_cap = _num(live.get("total_capital"))
    cash_obj = live.get("cash") if isinstance(live.get("cash"), dict) else {}
    cash_avail = _num(cash_obj.get("available"))
    if cash_avail is None:
        cash_avail = _num(cash_obj.get("available_cash"))
    exposure = round(total_mv / total_cap * 100.0, 2) if (total_cap and total_cap > 0 and total_mv) else None

    pending_buy = [_enrich_sig(x, names, boards) for x in (pending.get("buy") or [])]
    pending_sell = [str(x).split("_")[0] for x in (pending.get("sell") or [])]
    signals = [_enrich_sig(x, names, boards) for x in (scan.get("signals") or [])]
    # 2026-12-29：弱势区实际走防御子策略，但保留进攻主策略候选 + launch 阶段候选供 UI 参考展示；
    # 以及“除综合情绪条件外已满足、本应入选但被情绪条件拦下”的候选
    offensive_signals = [_enrich_sig(x, names, boards) for x in (scan.get("offensive_signals") or [])]
    launch_signals = [_enrich_sig(x, names, boards) for x in (scan.get("launch_signals") or [])]
    sentiment_blocked_signals = [_enrich_sig(x, names, boards)
                                 for x in (scan.get("sentiment_blocked_signals") or [])]
    weak_defense_candidates = [_enrich_sig(x, names, boards)
                               for x in (scan.get("weak_defense_candidate_list") or [])]
    scan_diag = scan.get("diagnostics") or pending.get("diagnostics") or {}
    scan_sentiment = scan.get("sentiment") or pending.get("sentiment") or {}

    hb_ts = hb.get("ts") or live.get("ts")
    hb_age = _age_seconds(hb_ts, now) if hb_ts else None
    phase = hb.get("phase") or live.get("phase") or ""
    running = bool(hb_ts and hb_age is not None and hb_age <= 180)

    available = bool(live or hb or pending or scan or positions or entries)
    return {
        "schema": "sector-rotation-auto-ui.v1",
        "available": available,
        "strategy": "板块轮动 × 首次站上5日线（弱转强）",
        "strategy_id": hb.get("strategy_id") or live.get("strategy_id") or "842bcd59-013d-11f2-a35e-98fa9b8df5e7",
        "version": hb.get("version") or live.get("version") or "",
        "heartbeat": {"ts": hb_ts, "phase": phase, "age_sec": hb_age,
                      "running": running, "stale": bool(hb_age is not None and hb_age > 180)},
        "account": {
            "total_capital": round(total_cap, 2) if total_cap is not None else None,
            "cash_available": round(cash_avail, 2) if cash_avail is not None else None,
            "positions_count": len(positions),
            "slots_used": len([p for p in positions if p.get("qty", 0) > 0]),
            "slots_max": MAX_SLOTS,
            "slot_pct": SLOT_PCT,
            "market_value": round(total_mv, 2) if positions else 0.0,
            "exposure_pct": exposure,
        },
        "slots": slot_rows,
        "positions": positions,
        "pending": {
            "generated_on": pending.get("generated_on"),
            "consumed_on": pending.get("consumed_on"),
            "generated_at": pending.get("generated_at"),
            "buy": pending_buy,
            "sell": pending_sell,
            "buy_n": len(pending_buy),
            "buy_signal_n": pending.get("buy_signal_n", len(pending_buy)),
            "executable_buy": [_enrich_sig(x, names, boards)
                               for x in (pending.get("executable_buy") or [])],
            "executable_buy_n": pending.get("executable_buy_n"),
            "executable_buy_present": ("executable_buy" in pending),
            "blocked_buy": [_enrich_sig(x, names, boards)
                            for x in (pending.get("blocked_buy") or [])],
            "blocked_buy_n": pending.get("blocked_buy_n"),
            "blocked_buy_present": ("blocked_buy" in pending),
            "sell_n": len(pending_sell),
            # 2026-12-29：T+1 开盘 5 槽分配预测（扫描时点快照，仅展示）
            "slot_plan": pending.get("slot_plan"),
        },
        "scan": {
            "as_of": scan.get("as_of"),
            "generated_at": scan.get("generated_at"),
            "slot_plan": scan.get("slot_plan"),
            "slot_plan_hypothetical": scan.get("slot_plan_hypothetical"),
            "top_boards": scan.get("top_boards") or pending.get("top_boards") or [],
            "signals": signals,
            "offensive_signals": offensive_signals,
            "offensive_n": len(offensive_signals),
            "offensive_present": ("offensive_signals" in scan),
            "launch_signals": launch_signals,
            "launch_n": len(launch_signals),
            "launch_present": ("launch_signals" in scan),
            # 2026-12-29：除综合情绪条件外已满足、本应入选但被情绪条件拦下的候选（仅标注）
            "sentiment_blocked_signals": sentiment_blocked_signals,
            "sentiment_blocked_n": len(sentiment_blocked_signals),
            "sentiment_blocked_present": ("sentiment_blocked_signals" in scan),
            "weak_defense_candidate_list": weak_defense_candidates,
            "weak_defense_candidate_list_n": len(weak_defense_candidates),
            "weak_defense_candidate_list_present": ("weak_defense_candidate_list" in scan),
            "weak_paused": bool(scan_diag.get("weak_paused")),
            "sentiment": scan_sentiment,
            "diagnostics": scan_diag,
        },
        # 2026-12-29：历史复盘可选日期（history 归档 ∪ 当前 scan_latest.as_of）
        "history_dates": _history_dates(sd),
        "events": _tail_events(sd, 20),
        "state_dir": str(sd),
        "built_at": now.strftime("%Y-%m-%d %H:%M:%S"),
    }


__all__ = ["build_view", "load_history", "MAX_SLOTS", "SLOT_PCT"]
