# -*- coding: utf-8 -*-
"""OSC 极冰点「硬核防御股持股」· 自然前向只读影子。

owner 2026-12-25 批准尝试（仅前向影子，不改生产）：
  · 触发：入场日 D 的 D-1 收盘 `composite_temp.comp <= 20`（极冰点）。
  · 选股（PIT，只用截至 D-1 数据）：全 A（剔 ST/退市/北交所/B股）中
    最新已公告年报股息率 DIVIDENT_RATIO >= 4%，按 60 日年化波动率升序取前 4 只，等权。
  · 持有：D 开盘入场；任一交易日收盘若 `comp > 30` 或 `sent_ma > 50`（即已脱离极冰点/
    情绪恢复），下一个交易日开盘全部卖出并切回 OSC。
  · 并行记录 formal_def 对照臂：同一规则，但触发阈值放宽到 D-1 `comp <= 25`（冰点），
    用于缩短前向样本等待时间；两臂独立记账。
  · 对照基线：现金 0 收益（summary 内给出 equal-weight 事件收益 vs 0）。

纪律：
  · 自然前向起点 START_DATE=2026-12-28，禁止回填；此前日期只返回 not_started。
  · 只读 t_io/index_regime/composite_temp.json、t_io/cache/daily_kline/*.json、
    t_io/cache/fundamental/eastmoney_dividend/raw_dividend.json、
    t_io/rotation/industry_map.csv。
  · 只写 OUT_REL 下 records/{date}.json、book.json、summary.json。
  · 不读 gateway、不下单、不改评分/持仓/现金/账本/通知；production_change_authorized=False。

用法：
  python -c "from core.osc_ice_defense_shadow import record_day; print(record_day('2026-12-28'))"
"""
from __future__ import annotations

import csv
import json
import math
import os
import statistics
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
START_DATE = "2026-12-28"
VERSION = "osc-ice-defense-shadow-v1"
SCHEMA = 1
OUT_REL = Path("t_io") / "validation" / "osc_ice_defense_shadow"
COMP_REL = Path("t_io") / "index_regime" / "composite_temp.json"
KLINE_REL = Path("t_io") / "cache" / "daily_kline"
CAL_REL = KLINE_REL / "index_sh000001.json"
DIV_REL = Path("t_io") / "cache" / "fundamental" / "eastmoney_dividend" / "raw_dividend.json"
IND_REL = Path("t_io") / "rotation" / "industry_map.csv"

TOP_N = 4
DIV_YIELD_MIN = 0.04
VOL_WIN = 60
EXTREME_THR = 20.0
FORMAL_THR = 25.0
EXIT_COMP = 30.0
EXIT_SENT = 50.0
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
ARMS = ("extreme_def", "formal_def")
THRESH = {"extreme_def": EXTREME_THR, "formal_def": FORMAL_THR}
MIN_TRIGGER_DAYS = {"extreme_def": 6, "formal_def": 15}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _atomic_write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def out_dir(root=ROOT):
    return Path(root) / OUT_REL


def _net(buy, sell):
    return (sell * (1 - FEE_SELL) - buy * (1 + FEE_BUY)) / buy * 100.0


def trading_days(root=ROOT):
    payload = _read_json(Path(root) / CAL_REL, {}) or {}
    return sorted({str(r.get("date"))[:10] for r in (payload.get("rows") or [])
                   if isinstance(r, dict) and r.get("date")})


def _load_comp(root=ROOT):
    raw = _read_json(Path(root) / COMP_REL, {}) or {}
    return raw if isinstance(raw, dict) else {}


def _load_dividend(root=ROOT):
    raw = _read_json(Path(root) / DIV_REL, {}) or {}
    by = {}
    for rows in raw.values():
        if not isinstance(rows, list):
            continue
        for r in rows:
            if not isinstance(r, dict):
                continue
            code = str(r.get("SECURITY_CODE") or "").zfill(6)
            nd = str(r.get("PLAN_NOTICE_DATE") or "")[:10]
            rd = str(r.get("REPORT_DATE") or "")[:10]
            y = _f(r.get("DIVIDENT_RATIO"))
            if not (code and nd and y is not None and rd.endswith("12-31")):
                continue
            if r.get("ASSIGN_PROGRESS") == "取消分配":
                continue
            by.setdefault(code, []).append((nd, rd, y))
    for v in by.values():
        v.sort()
    return by


def _pit_yield(div_by, code, date):
    best = None
    for nd, rd, y in div_by.get(code, ()):
        if nd > date:
            break
        if best is None or rd > best[0]:
            best = (rd, y)
    return best[1] if best else None


def _meta_codes(root=ROOT):
    """全 A 元数据：剔 ST/退市/北交所/B股（与 OSC 买侧 universe 同口径）。"""
    out = set()
    fp = Path(root) / IND_REL
    try:
        with fp.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                code = str(r.get("代码") or "").strip().zfill(6)
                name = str(r.get("名称") or "").strip()
                if not (code.isdigit() and len(code) == 6):
                    continue
                if code[:1] in "48" or code[:3] in ("920", "200", "900"):
                    continue
                up = name.upper()
                if "ST" in up or "退" in name:
                    continue
                out.add(code)
    except Exception:
        return set()
    return out


def _load_kline(root, code):
    fp = Path(root) / KLINE_REL / f"{code}.json"
    payload = _read_json(fp)
    if not isinstance(payload, dict):
        return None
    rows = [r for r in (payload.get("rows") or []) if isinstance(r, dict) and r.get("date")]
    rows.sort(key=lambda r: r["date"])
    if len(rows) < 30:
        return None
    return {
        "d": [str(r["date"])[:10] for r in rows],
        "o": [_f(r.get("open")) for r in rows],
        "c": [_f(r.get("close")) for r in rows],
    }


def select_picks(prev_date, entry_date, root=ROOT, div_by=None, meta=None):
    """PIT 选股：D-1 收盘前已公告最新年报股息率>=4%，60日波动最低 TOP_N 只。"""
    div_by = _load_dividend(root) if div_by is None else div_by
    meta = _meta_codes(root) if meta is None else meta
    cands = []
    for code in sorted(div_by):
        if code not in meta:
            continue
        y = _pit_yield(div_by, code, prev_date)
        if y is None or y < DIV_YIELD_MIN:
            continue
        kl = _load_kline(root, code)
        if not kl:
            continue
        dts, c, o = kl["d"], kl["c"], kl["o"]
        try:
            idx = dts.index(prev_date)
        except ValueError:
            continue
        if idx + 1 >= len(dts) or dts[idx + 1] != entry_date:
            continue
        if idx + 1 < VOL_WIN + 1:
            continue
        win = [x for x in c[idx - (VOL_WIN - 1):idx + 1] if x is not None]
        if len(win) < VOL_WIN:
            continue
        rets = [win[i] / win[i - 1] - 1.0 for i in range(1, len(win)) if win[i - 1] > 0]
        if len(rets) < 30:
            continue
        std = statistics.stdev(rets) if len(rets) >= 2 else 0.0
        if std <= 0:
            continue
        vol = std * math.sqrt(252.0)
        entry_open = o[idx + 1]
        if entry_open is None or entry_open <= 0:
            continue
        cands.append({
            "code": code, "dy": round(y, 5), "vol60": round(vol, 5),
            "prev_close": c[idx], "entry_open": entry_open,
        })
    cands.sort(key=lambda x: (x["vol60"], x["code"]))
    return cands[:TOP_N]


def _open_on(root, code, day):
    kl = _load_kline(root, code)
    if not kl or day not in kl["d"]:
        return None
    i = kl["d"].index(day)
    px = kl["o"][i]
    return px if px and px > 0 else None


def _close_on(root, code, day):
    kl = _load_kline(root, code)
    if not kl:
        return None
    if day in kl["d"]:
        i = kl["d"].index(day)
        return kl["c"][i]
    prev = [d for d in kl["d"] if d <= day]
    if prev:
        i = kl["d"].index(prev[-1])
        return kl["c"][i]
    return None


def _book_path(root):
    return out_dir(root) / "book.json"


def _load_book(root):
    b = _read_json(_book_path(root))
    if not isinstance(b, dict):
        b = {}
    arms = b.get("arms") if isinstance(b.get("arms"), dict) else {}
    for a in ARMS:
        arms.setdefault(a, {"active": None, "closed": []})
        if not isinstance(arms[a].get("closed"), list):
            arms[a]["closed"] = []
    return {"version": VERSION, "arms": arms, "updated_at": b.get("updated_at")}


def record_day(as_of, root=ROOT):
    """记录 as_of 当日动作（自然前向，禁止回填）；幂等：已存在记录直接返回。"""
    root = Path(root)
    day = str(as_of or "")[:10]
    out = out_dir(root)
    days = trading_days(root)
    if not days or day not in days:
        return {"status": "no_action", "reason": "not_trading_day", "as_of": day}
    if day < START_DATE:
        return {"status": "not_started", "reason": "before_start_date",
                "as_of": day, "start_date": START_DATE}
    rec_path = out / "records" / f"{day}.json"
    existing = _read_json(rec_path)
    if isinstance(existing, dict) and existing.get("version") == VERSION:
        return existing
    comp = _load_comp(root)
    i = days.index(day)
    prev_d = days[i - 1] if i > 0 else None
    prev_comp = _f((comp.get(prev_d) or {}).get("comp")) if prev_d else None
    prev_sent = _f((comp.get(prev_d) or {}).get("sent_ma")) if prev_d else None
    div_by = _load_dividend(root)
    meta = _meta_codes(root)
    book = _load_book(root)
    arms_out = {}
    for arm in ARMS:
        st = book["arms"][arm]
        active = st.get("active")
        action = {"entered": False, "exited": False, "held": False}
        exit_info = None
        # 1) 退出判定（用 D-1 收盘的 comp / sent_ma）
        if active and ((prev_comp is not None and prev_comp > EXIT_COMP)
                       or (prev_sent is not None and prev_sent > EXIT_SENT)):
            picks_eval = []
            for p in active.get("picks") or []:
                px = _open_on(root, p["code"], day)
                px_src = "open"
                if px is None:
                    px = _close_on(root, p["code"], prev_d) if prev_d else None
                    px_src = "prev_close_fallback"
                ret = _net(p["entry_open"], px) if (px and p.get("entry_open")) else None
                picks_eval.append({**p, "exit_open": px, "exit_price_source": px_src,
                                   "ret_net": round(ret, 4) if ret is not None else None})
            rets = [x["ret_net"] for x in picks_eval if x["ret_net"] is not None]
            used_exit = (prev_comp is not None and prev_comp > EXIT_COMP) or \
                        (prev_sent is not None and prev_sent > EXIT_SENT)
            closed = {
                "arm": arm, "entry_date": active["entry_date"], "exit_date": day,
                "prev_comp": prev_comp, "prev_sent_ma": prev_sent,
                "exit_reason": ("comp>30" if (prev_comp is not None and prev_comp > EXIT_COMP)
                                else "sent_ma>50"),
                "picks": picks_eval,
                "n_picks": len(rets),
                "mean_ret_net": round(statistics.mean(rets), 4) if rets else None,
                "win_rate": round(sum(1 for r in rets if r > 0) / len(rets) * 100.0, 2)
                if rets else None,
            }
            st["closed"].append(closed)
            st["active"] = None
            active = None
            action["exited"] = True
            exit_info = closed
        # 2) 入场判定（用 D-1 收盘 comp <= 阈值）
        thr = THRESH[arm]
        if active is None and prev_comp is not None and prev_comp <= thr:
            picks = select_picks(prev_d, day, root=root, div_by=div_by, meta=meta)
            if picks:
                st["active"] = {"arm": arm, "entry_date": day, "prev_date": prev_d,
                                "prev_comp": prev_comp, "prev_sent_ma": prev_sent,
                                "entry_threshold": thr, "picks": picks}
                active = st["active"]
                action["entered"] = True
            else:
                action["trigger_without_picks"] = True
        # 3) 当日持仓 MTM / held 标记
        mtm = None
        if active:
            action["held"] = not action["entered"]
            vals = []
            for p in active.get("picks") or []:
                cl = _close_on(root, p["code"], day)
                if cl and p.get("entry_open"):
                    vals.append(_net(p["entry_open"], cl))
            if vals:
                mtm = round(statistics.mean(vals), 4)
        arms_out[arm] = {
            "trigger": bool(prev_comp is not None and prev_comp <= THRESH[arm]),
            "prev_comp": prev_comp, "prev_sent_ma": prev_sent,
            "action": action, "mtm_ret_net": mtm,
            "open_position": active,
            "exit": exit_info,
        }
    rec = {
        "schema": SCHEMA, "version": VERSION, "date": day, "natural": True,
        "start_date": START_DATE, "recorded_at": _now(),
        "prev_date": prev_d, "prev_comp": prev_comp, "prev_sent_ma": prev_sent,
        "status": "ok", "arms": arms_out, "warnings": [],
    }
    if prev_comp is None:
        rec["warnings"].append("missing_prev_comp")
    book["updated_at"] = _now()
    _atomic_write(_book_path(root), book)
    _atomic_write(rec_path, rec)
    summary = build_summary(root)
    return {
        "status": "ok", "as_of": day, "prev_comp": prev_comp,
        "prev_sent_ma": prev_sent,
        "arms": {a: {"trigger": arms_out[a]["trigger"],
                     "entered": arms_out[a]["action"]["entered"],
                     "exited": arms_out[a]["action"]["exited"],
                     "held": arms_out[a]["action"]["held"],
                     "mtm_ret_net": arms_out[a]["mtm_ret_net"]} for a in ARMS},
        "sample": summary.get("sample"),
    }


def _agg_closed(closed):
    rets = [c["mean_ret_net"] for c in closed if c.get("mean_ret_net") is not None]
    if not rets:
        return {"n_events": len(closed), "n_valid": 0, "mean_ret": None,
                "win_rate": None, "worst": None, "best": None, "total_ret": None}
    return {
        "n_events": len(closed), "n_valid": len(rets),
        "mean_ret": round(statistics.mean(rets), 4),
        "win_rate": round(sum(1 for r in rets if r > 0) / len(rets) * 100.0, 2),
        "worst": round(min(rets), 4),
        "best": round(max(rets), 4),
        "total_ret": round(sum(rets), 4),
    }


def build_summary(root=ROOT):
    root = Path(root)
    out = out_dir(root)
    recs = []
    for fp in sorted((out / "records").glob("*.json")):
        r = _read_json(fp)
        if isinstance(r, dict) and str(r.get("date") or "") >= START_DATE:
            recs.append(r)
    book = _load_book(root)
    arms = {}
    for arm in ARMS:
        closed = book["arms"][arm].get("closed") or []
        active = book["arms"][arm].get("active")
        trigger_days = sum(1 for r in recs if (r.get("arms", {}).get(arm, {}) or {}).get("trigger"))
        entry_days = sum(1 for r in recs
                         if ((r.get("arms", {}).get(arm, {}) or {}).get("action", {}) or {}).get("entered"))
        a = _agg_closed(closed)
        open_mtm = None
        for r in reversed(recs):
            x = (r.get("arms", {}).get(arm, {}) or {}).get("mtm_ret_net")
            if x is not None:
                open_mtm = x
                break
        arms[arm] = {
            "trigger_threshold": THRESH[arm],
            "n_trigger_days": trigger_days, "n_entry_days": entry_days,
            "closed": a,
            "cash_baseline_mean_ret": 0.0,
            "excess_vs_cash": a["mean_ret"],
            "open_position": active, "open_mtm_ret_net": open_mtm,
            "review_ready": bool(trigger_days >= MIN_TRIGGER_DAYS[arm]),
        }
    sample = {
        "natural_start_date": START_DATE,
        "n_recorded_days": len(recs),
        "review_min_trigger_days": MIN_TRIGGER_DAYS,
        "review_ready": {a: arms[a]["review_ready"] for a in ARMS},
        "production_change_authorized": False,
    }
    summary = {
        "schema": SCHEMA, "version": VERSION, "updated_at": _now(),
        "start_date": START_DATE, "sample": sample, "arms": arms,
        "rule": {
            "trigger_extreme": "D-1 composite_temp.comp <= 20",
            "trigger_formal": "D-1 composite_temp.comp <= 25（对照臂）",
            "picks": "PIT 最新已公告年报 DIVIDENT_RATIO >= 4%，60日年化波动最低前4，等权",
            "entry": "D 开盘（daily_kline open 参考价）",
            "exit": "D-1 comp > 30 或 sent_ma > 50 → 次日开盘卖并切回 OSC",
            "cash_baseline": "同触发日现金 0 收益，用于对照",
        },
        "records": [{"date": r.get("date"), "prev_comp": r.get("prev_comp"),
                     "arms": {a: {"trigger": (r.get("arms", {}).get(a, {}) or {}).get("trigger"),
                                  "entered": ((r.get("arms", {}).get(a, {}) or {}).get("action", {}) or {}).get("entered"),
                                  "exited": ((r.get("arms", {}).get(a, {}) or {}).get("action", {}) or {}).get("exited")}
                              for a in ARMS}} for r in recs],
    }
    _atomic_write(out / "summary.json", summary)
    return summary


if __name__ == "__main__":
    import sys
    day = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y-%m-%d")
    print(json.dumps(record_day(day), ensure_ascii=False, indent=1))
