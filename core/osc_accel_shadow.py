# -*- coding: utf-8 -*-
"""OSC「涨停家数加速」候选层旁路影子（2026-12-08 owner）。

背景（四轮实验判词）：
  · OSC 的「超跌」信号本身强（t≈32）；「涨停家数加速」在热门板块内部有温和增量
    （加速 t≈16 vs 减速 t≈10，约 +0.04%/5 日），owner 要长期追踪复盘。
  · 与 H6 峰后降温影子同思路：只读生产数据、只写 `t_io/validation/osc_accel_shadow/`，
    不发委托、不推飞书、不改生产状态。

信号（每个 EOD 现算）：
  超跌   = 昨收 < MA20（个股，20 日均线含昨收）
  涨停   = 收盘触及涨停价（round(昨收×(1+ratio),2)）
  板块涨停家数 = 概念板块当日涨停数
  热门   = 涨停家数排名前一半（rank_pct < 0.5）
  加速   = 今日涨停家数 > 昨日涨停家数

  信号组 = 超跌 × 热门 × 加速；对照 = 超跌 × 热门 × 减速。

前向收益追踪（回看式，无需未来日历）：
  每个 EOD 写 `records/{date}.json`（候选 + entry=当日收盘），并回看 T-1/T-3/T-5 的
  record，算 signal/control 的等权前向收益与超额，落 `marks/{date}.json`，累计进
  `summary.json`（逐日超额序列 + 均值 + t + 样本数）。

数据：个股日线 `t_io/cache/daily_kline/`（读全池 ~5394 只，约 8 分钟；EOD 一次性任务可接受）。

用法（EOD 链 / 手工）：
  python -c "from core.osc_accel_shadow import record_signal; record_signal('2026-12-08')"
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "t_io" / "cache" / "daily_kline"
OUT_REL = Path("t_io") / "validation" / "osc_accel_shadow"
WATCHLIST = ROOT / "stock_hunter" / "watchlist_concept.json"
HS = (1, 3, 5)
MIN_BOARDS = 16


def trading_days(root=ROOT):
    rows = json.loads((Path(root) / "t_io" / "cache" / "daily_kline" /
                       "index_sh000001.json").read_text(encoding="utf-8"))["rows"]
    return [str(r["date"])[:10] for r in rows]


def board_members(root=ROOT):
    """概念板块（与 OSC universe_board_map 同源：概念主板块优先）。"""
    wl = json.loads((Path(root) / "stock_hunter" / "watchlist_concept.json")
                    .read_text(encoding="utf-8"))
    out, code2board = {}, {}
    for c, v in wl.items():
        if not isinstance(v, dict) or not c.isdigit():
            continue
        b = str(v.get("category") or "").strip()
        if b and c.isdigit():
            out.setdefault(b, set()).add(c)
            code2board[c] = b
    return out, code2board


def limit_ratio(code):
    if code.startswith(("920", "83", "87", "88")):
        return 0.30
    if code.startswith(("300", "688")):
        return 0.20
    return 0.10


def _load_stock(code, keep, root):
    try:
        rows = json.loads((Path(root) / "t_io" / "cache" / "daily_kline" /
                           f"{code}.json").read_text(encoding="utf-8"))["rows"]
    except Exception:
        return code, None
    seq = [r for r in rows if str(r["date"])[:10] in keep and r.get("close")]
    seq.sort(key=lambda r: str(r["date"])[:10])
    if len(seq) < 21:
        return code, None
    dates = [str(r["date"])[:10] for r in seq]
    closes = np.array([float(r["close"]) for r in seq], dtype=float)
    opens = np.array([float(r.get("open") or r["close"]) for r in seq], dtype=float)
    n = len(seq)
    limitups = [0] * n
    ratio = limit_ratio(code)
    for i in range(1, n):
        lp = round(float(closes[i - 1]) * (1 + ratio), 2)
        if float(closes[i]) >= lp - 1e-6:
            limitups[i] = 1
    return code, (dates, closes, opens, limitups)


def _load_panel(codes, keep, root):
    panel = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for code, d in ex.map(lambda c: _load_stock(c, keep, root), codes):
            if d:
                panel[code] = d
    return panel


def _finite_or_none(value):
    """历史非标准 JSON 可能含 NaN；读入后统一转成明确的无样本 null。"""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if np.isfinite(value) else None


def _t(a):
    a = np.asarray([x for x in (_finite_or_none(v) for v in a) if x is not None], dtype=float)
    if len(a) < 5:
        return float("nan"), len(a)
    m = a.mean(); se = a.std(ddof=1) / np.sqrt(len(a))
    return (m / se if se else float("nan")), len(a)


def _atomic_write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1, allow_nan=False),
                       encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def record_signal(as_of, root=ROOT, min_boards=MIN_BOARDS) -> dict:
    """EOD 影子：记录当日信号组/对照组，回看 T-1/3/5 前向收益，累计 summary。"""
    root = Path(root)
    day = str(as_of or "")[:10]
    days = trading_days(root)
    idx = {d: i for i, d in enumerate(days)}
    if day not in idx:
        return {"status": "no_action", "reason": "not_trading_day", "as_of": day}
    i_today = idx[day]
    members, code2board = board_members(root)
    all_codes = list(code2board.keys())
    panel = _load_panel(all_codes, set(days), root)
    if not panel:
        return {"status": "no_action", "reason": "no_data", "as_of": day}
    return _record_day(day, i_today, days, idx, panel, members, code2board, root, min_boards)


def _record_day(day, i_today, days, idx, panel, members, code2board, root, min_boards) -> dict:
    """给定已加载 panel，算当日信号/对照、回看 T-H、累计 summary（不重复读盘）。"""
    # 板块涨停家数（逐日）
    board_lu = {}
    for code, (dates, closes, opens, limitups) in panel.items():
        b = code2board.get(code)
        if not b:
            continue
        for j, d in enumerate(dates):
            if limitups[j]:
                board_lu.setdefault(b, {})[d] = board_lu.setdefault(b, {}).get(d, 0) + 1

    def day_rank(d):
        cnts = {b: board_lu[b].get(d, 0) for b in members if board_lu.get(b, {}).get(d, 0) > 0}
        if len(cnts) < min_boards:
            return None, {}
        order = sorted(cnts, key=lambda b: -cnts[b])
        N = len(order)
        return {b: i / max(1, N - 1) for i, b in enumerate(order)}, cnts

    rank_today, cnts_today = day_rank(day)
    if rank_today is None:
        return {"status": "no_action", "reason": "too_few_boards", "as_of": day}
    prev_day = days[i_today - 1] if i_today > 0 else None
    cnts_prev = {}
    if prev_day:
        _, cnts_prev = day_rank(prev_day)

    signal, control = [], []
    for code, (dates, closes, opens, limitups) in panel.items():
        b = code2board.get(code)
        if not b or b not in rank_today:
            continue
        loc = {d: j for j, d in enumerate(dates)}
        j = loc.get(day)
        if j is None or j < 20:
            continue
        cs = np.cumsum(closes)
        ma20 = (cs[j - 1] - cs[j - 21]) / 20.0
        if not (closes[j - 1] > 0 and closes[j - 1] < ma20):
            continue
        if rank_today[b] >= 0.5:
            continue
        accel = cnts_today.get(b, 0) > cnts_prev.get(b, 0) if cnts_prev else False
        rec = {"code": code, "close": round(float(closes[j]), 4)}
        (signal if accel else control).append(rec)

    out = root / OUT_REL
    record = {"date": day, "signal_n": len(signal), "control_n": len(control),
              "signal": signal, "control": control}
    _atomic_write(out / "records" / f"{day}.json", record)

    marks = {"date": day}
    summary_add = []
    for H in HS:
        k = i_today - H
        if k < 0:
            continue
        src_day = days[k]
        rec_fp = out / "records" / f"{src_day}.json"
        if not rec_fp.exists():
            continue
        src = json.loads(rec_fp.read_text(encoding="utf-8"))
        s_fwd = _group_fwd(panel, src.get("signal") or [], src_day, day)
        c_fwd = _group_fwd(panel, src.get("control") or [], src_day, day)
        excess = (s_fwd - c_fwd) if (s_fwd is not None and c_fwd is not None) else None
        marks[f"H{H}"] = {"signal_fwd": s_fwd, "control_fwd": c_fwd, "excess": excess,
                          "signal_n": len(src.get("signal") or []),
                          "control_n": len(src.get("control") or [])}
        summary_add.append({"mark_date": day, "horizon": H, "excess": excess,
                            "signal_n": len(src.get("signal") or []),
                            "control_n": len(src.get("control") or [])})
    _atomic_write(out / "marks" / f"{day}.json", marks)

    summary_fp = out / "summary.json"
    summary = json.loads(summary_fp.read_text(encoding="utf-8")) if summary_fp.exists() else {}
    series = summary.get("series") or []
    for item in series:
        if isinstance(item, dict):
            item["excess"] = _finite_or_none(item.get("excess"))
    seen = {(s.get("mark_date"), s.get("horizon")) for s in series}
    for add in summary_add:
        if (add["mark_date"], add["horizon"]) in seen:
            continue
        series.append(add)
    series.sort(key=lambda x: (x["mark_date"], x["horizon"]))
    summary["series"] = series
    summary["updated_at"] = day
    summary["by_horizon"] = {}
    for H in HS:
        xs = [s["excess"] for s in series
              if s["horizon"] == H and _finite_or_none(s.get("excess")) is not None]
        t, n = _t(xs)
        summary["by_horizon"][f"H{H}"] = {"n": n, "mean_excess": round(float(np.mean(xs)), 6)
                                          if xs else None,
                                          "t": round(float(t), 2) if np.isfinite(t) else None}
    _atomic_write(summary_fp, summary)

    return {"status": "ok", "as_of": day, "signal_n": len(signal),
            "control_n": len(control), "marks": marks, "by_horizon": summary["by_horizon"]}


def backfill(start_day, end_day, root=ROOT, min_boards=MIN_BOARDS) -> dict:
    """一次性读盘，回填 [start_day, end_day] 区间（用于初始样本，避免逐天重读 5394 文件）。"""
    root = Path(root)
    days = trading_days(root)
    idx = {d: i for i, d in enumerate(days)}
    members, code2board = board_members(root)
    all_codes = list(code2board.keys())
    panel = _load_panel(all_codes, set(days), root)
    if not panel:
        return {"status": "no_action", "reason": "no_data"}
    results = []
    for d in days:
        if d < start_day or d > end_day or d not in idx:
            continue
        results.append(_record_day(d, idx[d], days, idx, panel, members, code2board,
                                   root, min_boards))
    return {"status": "ok", "days": len(results), "results": results}


def _group_fwd(panel, recs, src_day, tgt_day):
    vals = []
    for r in recs:
        code = r.get("code")
        entry = r.get("close")
        d = panel.get(code)
        if not d or not entry:
            continue
        dates, closes, _, _ = d
        loc = {x: j for j, x in enumerate(dates)}
        j = loc.get(tgt_day)
        if j is None:
            continue
        value = float(closes[j]) / float(entry) - 1
        if np.isfinite(value):
            vals.append(value)
    return float(np.mean(vals)) if vals else None


if __name__ == "__main__":
    import sys
    record_signal(sys.argv[1] if len(sys.argv) > 1 else None)
