# -*- coding: utf-8 -*-
"""主升浪策略（自动盘·主升浪页 + 每日后续股）只读 UI 数据组装。

数据源（全部本地小文件，零网络、毫秒级）：
  t_io/state/main_wave/{heartbeat,live_status,pending,slot_ledger,scan_latest}.json
  t_io/state/main_wave/events.jsonl（尾部）
  t_io/state/main_wave/followup/{YYYY-MM-DD}.json + index.json + latest.json
  t_io/cache/daily_kline/{code}.json（当前持仓最新收盘）
  stock_hunter/watchlist_concept.json（名称/主板块）

供 gui.py::Api.load_main_wave_auto / load_main_wave_followup 调用；纯函数，便于离线单测。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
STATE_REL = Path("t_io") / "state" / "main_wave"
DAILY_REL = Path("t_io") / "cache" / "daily_kline"
WL_REL = Path("stock_hunter") / "watchlist_concept.json"
MAX_SLOTS = 5
SLOT_PCT = 20.0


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


def _load_watchlist(root: Path):
    wl = _read_json(root / WL_REL, {}) or {}
    names, boards = {}, {}
    if isinstance(wl, dict):
        from strategies.main_wave import primary_board_of
        for code, info in wl.items():
            if isinstance(info, dict):
                c = str(code).zfill(6)
                names[c] = str(info.get("name", "") or "").strip()
                boards[c] = primary_board_of(info)
    return names, boards


def _last_close(root: Path, code: str):
    rows = (_read_json(root / DAILY_REL / f"{str(code).zfill(6)}.json", {}) or {}).get("rows") or []
    for r in reversed(rows):
        v = _num(r.get("close"))
        if v is not None and v > 0:
            return v
    return None


def _tail_events(state_dir: Path, limit: int = 30):
    fp = state_dir / "events.jsonl"
    if not fp.exists():
        return []
    try:
        size = fp.stat().st_size
        with open(fp, "rb") as f:
            if size > 120000:
                f.seek(size - 120000)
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


def _capital_view(live: dict):
    """资金状态展示口径（2026-12-29）：区分 ok / zero / unknown / error；
    旧版 live_status 无 capital_status 时：positive 可判有效；0/缺失无法区分 ⇒ unknown，不得冒充真实 0。"""
    live = live if isinstance(live, dict) else {}
    status = str(live.get("capital_status") or "").strip()
    reason = str(live.get("capital_reason") or "").strip()
    total = _num(live.get("total_capital"))
    if status == "ok":
        if total is None or total <= 0:
            return "unknown", reason or "capital_total_missing", None, False
        return "ok", reason or "ok", total, True
    if status == "zero":
        return "zero", reason or "total_capital_zero", 0.0, False
    if status in ("unknown", "error"):
        return status, reason or ("account_error" if status == "error" else "capital_unknown"), None, False
    if total is not None and total > 0:
        return "ok", reason or "legacy_positive_total", total, True
    if not live:
        return "unknown", "no_live_status", None, False
    return "unknown", reason or "legacy_status_without_capital_status", None, False


def _age_seconds(ts: str, now: datetime):
    try:
        t = datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S")
        return max(0, int((now - t).total_seconds()))
    except Exception:
        return None


def _followup_index(sd: Path):
    idx = _read_json(sd / "followup" / "index.json", None)
    dates = []
    if isinstance(idx, dict):
        dates = [str(x) for x in (idx.get("dates") or [])]
    elif isinstance(idx, list):
        dates = [str(x) for x in idx]
    if not dates:
        fdir = sd / "followup"
        if fdir.is_dir():
            dates = sorted(p.stem for p in fdir.glob("*.json")
                           if len(p.stem) == 10 and p.stem[4] == "-" and p.stem != "index")
    return sorted(set(dates))


def load_followup(root=None, date=None) -> dict:
    """读取某交易日每日后续股；date 为空取 latest/最新可用日期。"""
    root = Path(root) if root else BASE
    sd = root / STATE_REL
    dates = _followup_index(sd)
    d = str(date)[:10] if date else ""
    if not d:
        latest = _read_json(sd / "followup" / "latest.json", {}) or {}
        d = str(latest.get("date") or (dates[-1] if dates else ""))[:10]
    if not d:
        return {"schema": "main-wave-followup.v1", "available": False,
                "error": "暂无每日后续股记录（先运行主升浪扫描或 backfill）", "dates": dates}
    payload = _read_json(sd / "followup" / f"{d}.json", None)
    if not isinstance(payload, dict):
        return {"schema": "main-wave-followup.v1", "available": False,
                "error": f"{d} 无后续股记录", "dates": dates, "date": d}
    out = dict(payload)
    # 2026-12-29：为历史归档/最新 followup 补买点判定与未满足原因（旧文件缺字段也能立即展示）
    try:
        from strategies.main_wave import diagnose_buy_point
        if payload.get("comp_gate_enabled") is False:
            cok = True  # 2026-12-29 前向验证期间情绪闸门临时关闭
        else:
            cok = bool(payload.get("comp_ok")) if payload.get("comp") is not None else None
        stocks = [diagnose_buy_point(s, cok) for s in (payload.get("stocks") or [])]
        out["stocks"] = stocks
        # 2026-12-29 owner：候选池排序优先显示满足买点的股票（ready 优先，其次仅情绪未过，再其它），
        # 超过5槽也全部显示（不截断，用户可能手动买）；其余按池内天数/代码
        def _pool_sort_key(s):
            st = s.get("buy_status")
            if st == "ready":
                pri = 0
            elif st == "comp_blocked" or s.get("buy_qualified") or s.get("buy_signal"):
                pri = 1
            else:
                pri = 2
            # 2026-12-29 owner：按最新质量「越接近买点越靠前」：
            # 买点满足优先；其余按 满足条件数多 → 质量缺口小 → 池内天数新 → 代码
            met = int(s.get("buy_met") or 0)
            gap = _num(s.get("buy_gap"))
            gap = 9.0 if gap is None else float(gap)
            return (pri, -met, gap, int(s.get("days_since_trig") or 999), str(s.get("code") or ""))
        stocks.sort(key=_pool_sort_key)
        out["stocks"] = stocks
        out["buy_ready_n"] = sum(1 for s in stocks if s.get("buy_status") == "ready")
        out["comp_blocked_n"] = sum(1 for s in stocks if s.get("buy_status") == "comp_blocked")
    except Exception:
        pass
    out["available"] = True
    out["dates"] = dates
    out["prev_date"] = dates[dates.index(d) - 1] if d in dates and dates.index(d) > 0 else None
    out["next_date"] = dates[dates.index(d) + 1] if d in dates and dates.index(d) + 1 < len(dates) else None
    return out


def build_view(root=None, now=None) -> dict:
    """组装自动盘·主升浪页状态（不含每日后续股明细，明细走 load_followup）。"""
    root = Path(root) if root else BASE
    now = now or datetime.now()
    sd = root / STATE_REL
    live = _read_json(sd / "live_status.json", {}) or {}
    hb = _read_json(sd / "heartbeat.json", {}) or {}
    pending = _read_json(sd / "pending.json", {}) or {}
    ledger = _read_json(sd / "slot_ledger.json", {}) or {}
    scan = _read_json(sd / "scan_latest.json", {}) or {}
    dates = _followup_index(sd)
    names, boards = _load_watchlist(root)

    positions_raw = live.get("positions") or {}
    entries = ledger.get("entries") if isinstance(ledger, dict) else []
    entries = entries if isinstance(entries, list) else []
    by_code = {}
    for e in entries:
        if isinstance(e, dict) and e.get("code"):
            by_code[str(e["code"]).split("_")[0]] = e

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
            # 2026-12-30：手续费未知("NA")时用实际成交金额作为成本，不能回退计划限价 total_cost
            actual_tc = _num(ent.get("actual_gross_amount")) or _num(ent.get("actual_amount"))
            if actual_tc is None and entry_px is not None and qty > 0:
                actual_tc = entry_px * qty
        total_cost = actual_tc if actual_tc is not None else _num(ent.get("total_cost"))
        last_px = _last_close(root, code) or entry_px
        mv = round(last_px * qty, 2) if last_px is not None else None
        if mv is not None:
            total_mv += mv
        upnl = round(mv - total_cost, 2) if (mv is not None and total_cost is not None) else None
        upct = round(upnl / total_cost * 100.0, 2) if (upnl is not None and total_cost) else None
        positions.append({
            "code": code, "name": names.get(code, ""), "board": boards.get(code, ""),
            "slot": slot, "qty": qty,
            "available": int(_num((p or {}).get("available")) or 0) if isinstance(p, dict) else 0,
            "entry_date": ent.get("date"),
            "entry_price": round(entry_px, 3) if entry_px is not None else None,
            "total_cost": round(total_cost, 2) if total_cost is not None else None,
            "pct_of_total": round(_num(ent.get("pct_of_total")), 2) if _num(ent.get("pct_of_total")) is not None else None,
            "last_price": round(last_px, 3) if last_px is not None else None,
            "market_value": mv, "unreal_pnl": upnl, "unreal_pct": upct,
        })
        if slot:
            used_slots[slot] = code
    positions.sort(key=lambda x: (x["slot"] or 99, x["code"]))

    pos_by_code = {p["code"]: p for p in positions}
    slot_rows = []
    next_free = [s for s in range(1, MAX_SLOTS + 1) if s not in used_slots]
    for s in range(1, MAX_SLOTS + 1):
        code = used_slots.get(s)
        if not code and next_free and next_free[0] == s and any(p.get("slot") is None for p in positions):
            for p in positions:
                if p.get("slot") is None:
                    code = p["code"]; p["slot"] = s; used_slots[s] = code
                    next_free.pop(0)
                    break
        if code and code in pos_by_code:
            p = pos_by_code[code]
            slot_rows.append({"slot": s, "occupied": True, **{k: p[k] for k in (
                "code", "name", "board", "qty", "entry_date", "entry_price", "total_cost",
                "pct_of_total", "last_price", "market_value", "unreal_pnl", "unreal_pct")}})
        else:
            slot_rows.append({"slot": s, "occupied": False, "code": "", "name": ""})

    cap_status, cap_reason, cap_total, cap_ok = _capital_view(live)
    cash_obj = live.get("cash") if isinstance(live.get("cash"), dict) else {}
    cash_avail = _num(cash_obj.get("available"))
    if cash_avail is None:
        cash_avail = _num(cash_obj.get("available_cash"))
    if cap_status in ("unknown", "error"):
        total_cap = None
        cash_avail = None
    elif cap_status == "zero":
        total_cap = 0.0
        cash_avail = cash_avail if cash_avail is not None else 0.0
    else:
        total_cap = cap_total
    exposure = round(total_mv / total_cap * 100.0, 2) if (total_cap and total_cap > 0 and total_mv) else None

    def _enrich_sig(s):
        if not isinstance(s, dict):
            return s
        d = dict(s)
        c = str(d.get("code", "")).split("_")[0]
        d["name"] = names.get(c, d.get("name") or "")
        d["board"] = boards.get(c, d.get("board") or "")
        return d

    pending_buy = [_enrich_sig(x) for x in (pending.get("buy") or [])]
    pending_sell = [str(x).split("_")[0] for x in (pending.get("sell") or [])]
    signals = [_enrich_sig(x) for x in (scan.get("signals") or [])]
    hb_ts = hb.get("ts") or live.get("ts")
    age = _age_seconds(hb_ts, now)
    running = bool(age is not None and age <= 180 and hb.get("running", True))

    latest_followup = _read_json(sd / "followup" / "latest.json", {}) or {}
    avail = bool(hb or live or scan or pending or dates)
    return {
        "schema": "main-wave-auto-ui.v1",
        "available": avail,
        "strategy": "主升浪趋势策略",
        "strategy_version": hb.get("version") or scan.get("version") or "",
        "strategy_id": hb.get("strategy_id") or scan.get("strategy_id") or "f07270e0-0286-11f2-8941-98fa9b8df5e7",
        "state_dir": str(STATE_REL).replace("\\", "/"),
        "heartbeat": {
            "ts": hb_ts, "age_sec": age, "running": running,
            "stale": bool(age is None or age > 180),
            "phase": hb.get("phase") or live.get("phase") or "",
            "version": hb.get("version") or "",
        },
        "account": {
            "total_capital": total_cap, "cash_available": cash_avail,
            "capital_status": cap_status, "capital_reason": cap_reason,
            "capital_ok": bool(cap_ok),
            "exposure_pct": exposure, "slots_max": MAX_SLOTS, "slot_pct": SLOT_PCT,
            "slots_used": len(positions),
        },
        "positions": positions,
        "slots": slot_rows,
        "pending": {
            "generated_on": pending.get("generated_on"),
            "consumed_on": pending.get("consumed_on"),
            "buy_n": len(pending_buy), "sell_n": len(pending_sell),
            "buy": pending_buy, "sell": pending_sell,
            "sell_reasons": pending.get("sell_reasons") or {},
        },
        "scan": {
            "as_of": scan.get("as_of"),
            "generated_at": scan.get("generated_at"),
            "comp": scan.get("comp"),
            "comp_ok": scan.get("comp_ok"),
            "comp_gate_enabled": scan.get("comp_gate_enabled"),
            "gate": scan.get("gate"),
            "signals": signals,
            "diagnostics": scan.get("diagnostics") or {},
        },
        "events": _tail_events(sd, 30),
        "followup_dates": dates,
        "followup_latest": {
            "date": latest_followup.get("date") or (dates[-1] if dates else None),
            "pool_stocks": latest_followup.get("pool_stocks"),
            "signal_n": latest_followup.get("signal_n"),
            "comp": latest_followup.get("comp"),
            "comp_ok": latest_followup.get("comp_ok"),
            "comp_gate_enabled": latest_followup.get("comp_gate_enabled"),
            "gate": latest_followup.get("gate"),
        },
    }
