# -*- coding: utf-8 -*-
"""H2/H6 峰后降温：入场禁买与已有持仓降暴露的离线 A/B 对照。

只读本地冻结数据，不联网、不调用柜台、不改生产参数。两层证据严格分开：
1. 长期日线代理：S 日完整日线形成信号，S+1 开盘入场；省略 10:00 VWAP。
2. 近期真实入选：真实 decision.picks + 当时 fills.buys[].price，卖侧仍为日线近似。

T-1 EOD 温度只影响 T 日。sent_ma、comp、raw_sent 独立建臂；Tcombo 始终用
生产 composite_temp.sent_ma。输出仅供离线筛查，不能替代生产全管线验证。
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import shutil
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
AUTO_DIR = ROOT / "execution" / "auto"
for _path in (str(ROOT), str(AUTO_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK  # noqa: E402
from oversold_gap_confirm.executor import DEFAULTS, layered_exit_params  # noqa: E402
from oversold_gap_confirm.prescreen import full_market_meta, universe_board_map  # noqa: E402
from scripts.experiment.h_hypothesis_daily import sent_series  # noqa: E402

AS_OF = "2026-12-04"
CAPITAL = 330218.75
DAILY_BUDGET = 400000.0
SINGLE_BUDGET = 100000.0
HEADROOM = 0.95
LOT = 100
GAP_CAP = 0.08
LU_PCT = 0.095
BOARD_TOP_N = 5
DEEP_DEV20 = -0.07
RECENT_START = "2026-10-19"
OUT_DIR = ROOT / "t_io" / "validation" / "h2h6_postpeak_ab"
BOOK_DIR = ROOT / "t_io" / "state" / "weak_strong_book"
DAILY_DIR = ROOT / "t_io" / "cache" / "daily_kline"
TEMP_DIR = ROOT / "t_io" / "index_regime"
ARMS = ("sent_ma", "comp", "raw_sent")
VARIANTS = ("slope1", "slope5", "strict")
ZONES = ("all", "mid60", "mid70")
PRIMARY_ZONE = "mid60"


def read_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
    tmp.replace(path)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def number(value):
    """合法正数转 float；其余返回 None。绝不把 0/NaN 当有效价格。"""
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def temperature(value):
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def zone_ok(value, zone: str) -> bool:
    v = temperature(value)
    if v is None:
        return False
    if zone == "all":
        return True
    if zone == "mid60":
        return 40.0 <= v < 60.0
    if zone == "mid70":
        return 40.0 <= v < 70.0
    raise ValueError(f"unknown zone: {zone}")


def gate_states(rows, field: str, variant: str) -> dict:
    """逐日因果状态机；只使用当日及此前有效温度。

    新高只更新候选；首次下降时才确认历史候选为峰值。NA 当日不触发、不前填、
    不计入峰后有效日；≤25 清零。峰后第 1～5 个有效日内才允许变体触发。
    """
    if variant not in VARIANTS:
        raise ValueError(variant)
    out = {}
    history = []                 # 真实有效值；绝不向前填 NA
    candidate = None
    candidate_date = None
    postpeak_days = 0
    for raw in rows:
        day = str(raw.get("date"))[:10]
        v = temperature(raw.get(field))
        rec = {"date": day, "field": field, "variant": variant, "value": v,
               "trigger": False, "in_postpeak": False, "postpeak_day": None,
               "confirmed_peak": None, "confirmed_peak_date": None,
               "slope1": None, "slope5": None, "status": "ok"}
        if v is None:
            rec["status"] = "na_no_fill"
            out[day] = rec
            continue
        if history:
            rec["slope1"] = v - history[-1]
        if len(history) >= 5:
            rec["slope5"] = (v - history[-5]) / 5.0
        prev_slope5 = ((history[-1] - history[-6]) / 5.0
                       if len(history) >= 6 else None)

        if v <= 25.0:
            candidate, candidate_date, postpeak_days = None, None, 0
            rec["status"] = "trough_reset"
        else:
            if candidate is None or v >= candidate:
                candidate, candidate_date, postpeak_days = v, day, 0
                rec["status"] = "new_peak_candidate"
            elif postpeak_days == 0:
                if candidate >= 70.0:
                    postpeak_days = 1
                    rec["status"] = "peak_confirmed"
                else:
                    rec["status"] = "below_peak_threshold"
            else:
                postpeak_days += 1
                rec["status"] = "postpeak"
            if postpeak_days > 0 and candidate is not None and candidate >= 70.0:
                rec["confirmed_peak"] = candidate
                rec["confirmed_peak_date"] = candidate_date
                if 1 <= postpeak_days <= 5:
                    rec["in_postpeak"] = True
                    rec["postpeak_day"] = postpeak_days
                else:
                    rec["status"] = "postpeak_expired"

        condition = False
        if rec["in_postpeak"]:
            if variant == "slope1":
                condition = rec["slope1"] is not None and rec["slope1"] < 0
            elif variant == "slope5":
                condition = (prev_slope5 is not None and prev_slope5 >= 0
                             and rec["slope5"] is not None and rec["slope5"] < 0)
            else:
                condition = (len(history) >= 2 and history[-1] < history[-2]
                             and v < history[-1] and candidate is not None
                             and candidate - v >= 5.0)
        rec["trigger"] = bool(condition)
        history.append(v)
        out[day] = rec
    return out


def build_gate_tables(composite: dict, raw_rows: list) -> dict:
    tables = {}
    comp_rows = [{"date": d, **(v or {})} for d, v in sorted(composite.items())]
    for arm in ARMS:
        rows = raw_rows if arm == "raw_sent" else comp_rows
        field = "sent" if arm == "raw_sent" else arm
        for variant in VARIANTS:
            tables[f"{arm}|{variant}"] = gate_states(rows, field, variant)
    return tables


def lagged_state(calendar: list, states: dict, action_date: str, zone: str = "all") -> dict:
    """T 日动作只读 T-1 的 EOD 状态；无温度或不在日历均 fail-closed 为不触发。"""
    if action_date not in calendar:
        return {"trigger": False, "in_postpeak": False, "value": None,
                "status": "date_not_in_calendar", "source_date": None}
    i = calendar.index(action_date)
    if i <= 0:
        return {"trigger": False, "in_postpeak": False, "value": None,
                "status": "no_previous_day", "source_date": None}
    source = calendar[i - 1]
    state = dict(states.get(source) or {})
    return {**state, "source_date": source,
            "trigger": bool(state.get("trigger")) and zone_ok(state.get("value"), zone),
            "zone": zone}


def load_daily(path: Path, as_of: str = AS_OF) -> tuple[list, dict, dict]:
    """读本地日线；排除 forming/as-of 后行，返回 rows、by_date、文件元数据。"""
    payload = read_json(path)
    forming = {str(x)[:10] for x in (payload.get("forming") or [])}
    rows, by_date = [], {}
    for raw in payload.get("rows") or []:
        day = str((raw or {}).get("date") or "")[:10]
        if len(day) != 10 or day in forming or day > as_of or day in by_date:
            continue
        vals = {k: number(raw.get(k)) for k in ("open", "high", "low", "close")}
        if any(v is None for v in vals.values()):
            continue
        row = {"date": day, **vals}
        rows.append(row)
        by_date[day] = row
    rows.sort(key=lambda r: r["date"])
    meta = {"path": str(path.relative_to(ROOT)), "sha256": sha256(path),
            "bytes": path.stat().st_size, "saved_at": payload.get("saved_at"),
            "first": rows[0]["date"] if rows else None,
            "last": rows[-1]["date"] if rows else None, "valid_rows": len(rows)}
    return rows, by_date, meta


def market_calendar() -> tuple[list, dict]:
    path = DAILY_DIR / "index_sh000001.json"
    rows, _, meta = load_daily(path)
    dates = [r["date"] for r in rows]
    if not dates or dates[-1] != AS_OF:
        raise RuntimeError(f"上证日历未覆盖 as_of={AS_OF}: {dates[-1] if dates else None}")
    return dates, meta


def _stable_hot(counter: Counter) -> list:
    return [b for b, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
            if n > 0][:BOARD_TOP_N]


def scan_long_term(calendar: list, sent_ma: dict) -> tuple[list, dict, dict, dict]:
    """长期代理扫描：S 日完整日线确认，S+1 开盘；不使用未来板块热度。"""
    meta_map = full_market_meta()
    board_map = universe_board_map(full_market=True)
    cal_pos = {d: i for i, d in enumerate(calendar)}
    lu_by_day = defaultdict(Counter)
    weak_by_day_board = defaultdict(Counter)
    pre = []
    bars_used, daily_manifest = {}, {}
    counts = Counter()
    counts["static_universe"] = len(meta_map)
    for code in sorted(meta_map):
        board = board_map.get(code, "")
        path = DAILY_DIR / f"{code}.json"
        if not board:
            counts["excluded_no_board"] += 1
            continue
        if not path.exists():
            counts["excluded_missing_daily_file"] += 1
            continue
        try:
            rows, by_date, file_meta = load_daily(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            counts["excluded_bad_daily_file"] += 1
            continue
        daily_manifest[code] = file_meta
        if len(rows) < 22:
            counts["excluded_insufficient_warmup"] += 1
            continue
        kept = False
        for i in range(20, len(rows) - 1):
            row = rows[i]
            day = row["date"]
            ci = cal_pos.get(day)
            if ci is None or ci <= 0 or ci + 1 >= len(calendar):
                continue
            prev = rows[i - 1]
            # 不用停牌前的旧收盘冒充前一交易日收盘。
            if prev["date"] != calendar[ci - 1]:
                continue
            pc = prev["close"]
            chg = row["close"] / pc - 1.0
            if chg >= LU_PCT:
                lu_by_day[day][board] += 1
            ma20 = sum(r["close"] for r in rows[i - 20:i]) / 20.0
            if not pc < ma20:
                continue
            weak_by_day_board[day][board] += 1
            # S 日完整代理：开盘高于昨收、最低守住昨收、收盘高于昨收。
            if not (row["open"] > pc and row["low"] >= pc and row["close"] > pc):
                continue
            entry_date = calendar[ci + 1]
            entry_bar = by_date.get(entry_date)
            if entry_bar is None:
                counts["excluded_missing_next_open"] += 1
                continue
            pre.append({"code": code, "signal_date": day, "entry_date": entry_date,
                        "entry_price": entry_bar["open"], "board": board,
                        "dev20": pc / ma20 - 1.0, "gap": row["close"] / pc - 1.0,
                        "open_gap": row["open"] / pc - 1.0,
                        "proxy_close": row["close"], "prev_close": pc, "ma20": ma20,
                        "temperature_date": day, "prod_temp": sent_ma.get(day)})
            kept = True
        if kept:
            bars_used[code] = by_date
        counts["files_scanned"] += 1

    hot_by_day = {d: set(_stable_hot(cnt)) for d, cnt in lu_by_day.items()}
    grouped = defaultdict(list)
    for sig in pre:
        sday, board = sig["signal_date"], sig["board"]
        ci = cal_pos.get(sday, 0)
        heat_day = calendar[ci - 1] if ci > 0 else None
        hot = hot_by_day.get(heat_day, set())
        if board not in hot:
            counts["excluded_board_not_hot_at_S_minus_1"] += 1
            continue
        pool_n = sum(weak_by_day_board.get(sday, Counter()).get(b, 0) for b in hot)
        if pool_n < 3:
            counts["excluded_min_pool"] += 1
            continue
        if sig["open_gap"] > GAP_CAP:
            counts["excluded_g8"] += 1
            continue
        sig["pool_n"] = pool_n
        sig["board_heat_date"] = heat_day
        grouped[sig["entry_date"]].append(sig)
    signals = []
    for day in sorted(grouped):
        picks = sorted(grouped[day], key=lambda s: (-s["gap"], s["code"]))[:4]
        counts["pre_top4_eligible"] += len(grouped[day])
        signals.extend(picks)
    counts["signals"] = len(signals)
    counts["independent_entry_days"] = len({s["entry_date"] for s in signals})
    return signals, bars_used, daily_manifest, dict(counts)


def _decision_dev20(decision: dict, code: str):
    for row in decision.get("stocks") or []:
        if str(row.get("code") or "") == code:
            pc, ma = number(row.get("prev_close")), number(row.get("ma20"))
            if pc is not None and ma is not None:
                return pc / ma - 1.0
    return None


def scan_recent(calendar: list, sent_ma: dict) -> tuple[list, dict, dict, dict]:
    """真实 10:00 入选 + 当时 fills 参考价；绝不递归抓全部被评估股票。"""
    cal_pos = {d: i for i, d in enumerate(calendar)}
    signals, bars_used, daily_manifest = [], {}, {}
    counts = Counter()
    for path in sorted(BOOK_DIR.glob("decision_2026-*.json")):
        day = path.stem.replace("decision_", "")
        if not (RECENT_START <= day <= AS_OF):
            continue
        decision = read_json(path)
        picks = decision.get("picks") or []
        counts["decision_days"] += 1
        if not picks:
            continue
        counts["days_with_picks"] += 1
        fp = BOOK_DIR / f"fills_{day}.json"
        fills = read_json(fp) if fp.exists() else {}
        refs = {}
        for rec in fills.get("buys") or []:
            code = str(rec.get("code") or "")
            px = number(rec.get("price"))
            if code and px is not None and code not in refs:
                refs[code] = px
        ci = cal_pos.get(day)
        if ci is None or ci <= 0:
            counts["excluded_no_lagged_calendar"] += len(picks)
            continue
        source_date = calendar[ci - 1]
        for pick in picks:
            counts["raw_picks"] += 1
            code = str(pick.get("code") or "")
            px = refs.get(code)
            if px is None:
                counts["excluded_missing_fills_reference_price"] += 1
                continue
            path_daily = DAILY_DIR / f"{code}.json"
            if not path_daily.exists():
                counts["excluded_missing_daily_file"] += 1
                continue
            if code not in bars_used:
                rows, by_date, file_meta = load_daily(path_daily)
                bars_used[code] = by_date
                daily_manifest[code] = file_meta
            if day not in bars_used[code]:
                counts["excluded_missing_entry_daily_bar"] += 1
                continue
            dev20 = _decision_dev20(decision, code)
            if dev20 is None:
                # decision 的 picked 行不直接带 prev_close/ma20；按生产定义从 T-1
                # 及此前的 20 根完整日线重建，禁止读取 T 日收盘或未来数据。
                by_date = bars_used[code]
                past = [by_date[d]["close"] for d in calendar[:ci]
                        if d in by_date]
                if source_date not in by_date or len(past) < 20:
                    counts["excluded_missing_dev20_causal_daily"] += 1
                    continue
                pc = by_date[source_date]["close"]
                ma20 = sum(past[-20:]) / 20.0
                dev20 = pc / ma20 - 1.0
                counts["dev20_rebuilt_from_T_minus_1_daily"] += 1
            signals.append({"code": code, "signal_date": day, "entry_date": day,
                            "entry_price": px, "board": pick.get("board") or "",
                            "name": pick.get("name") or "", "dev20": dev20,
                            "gap": number(pick.get("gap")),
                            "open_gap": number(pick.get("open_gap")),
                            "temperature_date": source_date,
                            "prod_temp": sent_ma.get(source_date),
                            "reference_source": f"t_io/state/weak_strong_book/fills_{day}.json:buys.price",
                            "reference_price_kind": "production_10am_reference_not_fill_vwap"})
    counts["signals"] = len(signals)
    counts["independent_entry_days"] = len({s["entry_date"] for s in signals})
    return signals, bars_used, daily_manifest, dict(counts)


def attach_gates(signals: list, tables: dict) -> list:
    out = []
    for original in signals:
        sig = dict(original)
        annotations = {}
        for key, states in tables.items():
            state = dict(states.get(sig["temperature_date"]) or {})
            state["trigger_by_zone"] = {
                z: bool(state.get("trigger")) and zone_ok(state.get("value"), z)
                for z in ZONES
            }
            state["control_by_zone"] = {
                z: (not bool(state.get("in_postpeak"))) and zone_ok(state.get("value"), z)
                for z in ZONES
            }
            state["postpeak_not_triggered_by_zone"] = {
                z: bool(state.get("in_postpeak")) and not state["trigger_by_zone"][z]
                and zone_ok(state.get("value"), z) for z in ZONES
            }
            annotations[key] = state
        sig["gates"] = annotations
        out.append(sig)
    return out


def signal_id(sig: dict) -> str:
    return f"{sig['entry_date']}|{sig['code']}"


def floor_lot(cap: float, price: float, lot: int = LOT) -> int:
    cap, price = number(cap), number(price)
    if cap is None or price is None:
        return 0
    return max(0, int(math.floor(cap / price / lot + 1e-12)) * lot)


def trade_outcome(sig: dict, bars: dict, calendar: list) -> dict:
    """单信号独立 Tcombo 反事实；只用于信号统计/被闸机会成本，不冒充组合成交。"""
    cal_pos = {d: i for i, d in enumerate(calendar)}
    entry_day = sig["entry_date"]
    entry = sig["entry_price"]
    code_bars = bars.get(sig["code"], {})
    pop, hold, stop, universal = layered_exit_params(sig.get("prod_temp"), pop_targets=(0.02, 0.03, 0.05))
    deep = sig.get("dev20") is not None and sig["dev20"] < DEEP_DEV20
    result = {"signal_id": signal_id(sig), "closed": False, "censored": True,
              "entry_date": entry_day, "entry_price": entry,
              "exit_date": None, "exit_price": None, "reason": "open_end",
              "net_return": None, "net_pct": None, "pop_target": pop,
              "hold_days": hold, "stop_pct": stop, "stop_universal": universal,
              "production_sent_ma": sig.get("prod_temp")}
    if entry_day not in cal_pos:
        result["reason"] = "entry_not_in_calendar"
        return result
    start = cal_pos[entry_day]
    # 到期日若停牌无价则保持开放；后续有价格时仍按已到期处理，对齐生产。
    last_date = calendar[-1]
    for day in calendar[start + 1:]:
        if day > AS_OF:
            break
        age = cal_pos[day] - start
        bar = code_bars.get(day)
        if bar is None:
            continue
        if age == 1:
            target = entry * (1.0 + pop)
            if bar["open"] >= target or bar["high"] >= target:
                px = bar["open"] if bar["open"] >= target else target
                result.update(closed=True, censored=False, exit_date=day,
                              exit_price=px, reason="pop_sell")
                break
        # 生产 build_sell_plan 先到期、后止损。
        if age >= hold:
            result.update(closed=True, censored=False, exit_date=day,
                          exit_price=bar["close"], reason="horizon_expired")
            break
        if (universal or deep) and bar["close"] < entry * (1.0 - stop):
            result.update(closed=True, censored=False, exit_date=day,
                          exit_price=bar["close"], reason="sl5_deep")
            break
    if result["closed"]:
        ret = (result["exit_price"] * (1.0 - FEE_SELL_STOCK)
               - entry * (1.0 + FEE_BUY_STOCK)) / entry
        result["net_return"] = ret
        result["net_pct"] = ret * 100.0
    else:
        result["last_observed_date"] = last_date
    return result


def fixed_horizon_return(sig: dict, bars: dict, calendar: list, horizon: int):
    """固定 D+N 收盘费后收益；不提前 pop，不用尾部未结算样本补值。"""
    try:
        i = calendar.index(sig["entry_date"])
    except ValueError:
        return None
    j = i + horizon
    if j >= len(calendar) or calendar[j] > AS_OF:
        return None
    bar = bars.get(sig["code"], {}).get(calendar[j])
    if bar is None:
        return None
    return ((bar["close"] * (1.0 - FEE_SELL_STOCK)
             - sig["entry_price"] * (1.0 + FEE_BUY_STOCK)) / sig["entry_price"])


def entry_day_clusters(records: list, value_key: str) -> dict:
    """同日多股先等权聚合为一个入场日，避免把同日股票当独立样本。"""
    grouped = defaultdict(list)
    for rec in records:
        value = rec.get(value_key)
        if value is not None and math.isfinite(float(value)):
            grouped[rec["entry_date"]].append(float(value))
    return {d: statistics.mean(vals) for d, vals in sorted(grouped.items()) if vals}


def build_outcomes(signals: list, bars: dict, calendar: list) -> dict:
    return {signal_id(sig): trade_outcome(sig, bars, calendar) for sig in signals}


def summarize_signal_group(signals: list, outcomes: dict, bars: dict, calendar: list) -> dict:
    """完整往返与固定视界分离；货币机会成本用单票 10 万整手名义口径。"""
    closed, censored = [], []
    for sig in signals:
        oc = outcomes[signal_id(sig)]
        (closed if oc["closed"] else censored).append((sig, oc))
    cluster_rows = [{"entry_date": oc["entry_date"], "net_pct": oc["net_pct"]}
                    for _, oc in closed]
    day_values = entry_day_clusters(cluster_rows, "net_pct")
    missed = avoided = 0.0
    nominal_open_or_too_small = 0
    for sig, oc in closed:
        qty = floor_lot(SINGLE_BUDGET, sig["entry_price"])
        if qty <= 0:
            nominal_open_or_too_small += 1
            continue
        pnl = (qty * oc["exit_price"] * (1.0 - FEE_SELL_STOCK)
               - qty * sig["entry_price"] * (1.0 + FEE_BUY_STOCK))
        if pnl > 0:
            missed += pnl
        else:
            avoided += -pnl
    fixed, fixed_missing = {}, Counter()
    for horizon in range(1, 6):
        rows = []
        for sig in signals:
            ret = fixed_horizon_return(sig, bars, calendar, horizon)
            if ret is None:
                fixed_missing[f"D+{horizon}"] += 1
            else:
                rows.append({"entry_date": sig["entry_date"], "net_pct": ret * 100.0})
        days = entry_day_clusters(rows, "net_pct")
        fixed[f"D+{horizon}"] = {
            "n": len(rows), "independent_entry_days": len(days),
            "daily_cluster_mean_net_pct": (statistics.mean(days.values()) if days else None),
            "censored_or_missing": fixed_missing[f"D+{horizon}"]}
    pop_n = sum(oc["reason"] == "pop_sell" for _, oc in closed)
    exp_n = sum(oc["reason"] == "horizon_expired" for _, oc in closed)
    exp_loss_n = sum(oc["reason"] == "horizon_expired" and oc["net_return"] < 0
                     for _, oc in closed)
    return {
        "signals": len(signals),
        "independent_entry_days": len({s["entry_date"] for s in signals}),
        "closed_roundtrips": len(closed), "tail_censored": len(censored),
        "closed_entry_days": len(day_values),
        "daily_cluster_mean_net_pct": statistics.mean(day_values.values()) if day_values else None,
        "daily_cluster_median_net_pct": statistics.median(day_values.values()) if day_values else None,
        "positive_entry_day_ratio": (sum(v > 0 for v in day_values.values()) / len(day_values)
                                     if day_values else None),
        "pop_count": pop_n,
        "pop_rate_of_closed_pct": 100.0 * pop_n / len(closed) if closed else None,
        "horizon_expired_count": exp_n,
        "horizon_expired_loss_count": exp_loss_n,
        "horizon_loss_share_of_expired_pct": 100.0 * exp_loss_n / exp_n if exp_n else None,
        "fixed_horizon": fixed,
        "nominal_counterfactual": {
            "definition": "每个信号独立 Tcombo；单票10万元向下整手；非实际现金队列收益",
            "closed_with_nominal_position": len(closed) - nominal_open_or_too_small,
            "below_one_lot": nominal_open_or_too_small,
            "missed_profit": missed, "avoided_loss": avoided,
            "net_opportunity_cost": missed - avoided,
        },
    }


def max_drawdown(equity: list, initial: float = CAPITAL) -> float:
    peak, mdd = initial, 0.0
    for value in equity:
        peak = max(peak, value)
        if peak > 0:
            mdd = max(mdd, 1.0 - value / peak)
    return mdd


def simulate_portfolio(signals: list, bars: dict, calendar: list,
                       states: dict, gate_key: str, arm: str, zone: str) -> dict:
    """统一现金/持仓账本；B 减仓为独立臂，不与 A 禁买叠加。"""
    if arm not in ("baseline", "A_no_buy", "B_half", "B_full"):
        raise ValueError(arm)
    cash = CAPITAL
    open_pos = {}
    day_signals = defaultdict(list)
    for sig in signals:
        day_signals[sig["entry_date"]].append(sig)
    for rows in day_signals.values():
        rows.sort(key=lambda s: (-s["gap"] if s.get("gap") is not None else math.inf, s["code"]))
    start_i = calendar.index(min(day_signals)) if day_signals else len(calendar) - 1
    sim_days = [d for d in calendar[start_i:] if d <= AS_OF]
    cal_pos = {d: i for i, d in enumerate(calendar)}
    daily, events, roundtrips, reductions = [], [], [], []
    counts = Counter()
    notional_buy = notional_sell = 0.0
    exposure = []

    def sell(code, qty, price, day, reason):
        nonlocal cash, notional_sell
        rec = open_pos.get(code)
        qty = min(int(qty), int((rec or {}).get("qty") or 0))
        px = number(price)
        if rec is None or qty <= 0 or px is None:
            counts["sell_not_executed"] += 1
            return False
        old_qty = rec["qty"]
        gross = qty * px
        fee = gross * FEE_SELL_STOCK
        allocated_cost = rec["invested_cost"] * qty / old_qty
        pnl = gross - fee - allocated_cost
        cash += gross - fee
        notional_sell += gross
        rec["qty"] -= qty
        rec["invested_cost"] -= allocated_cost
        if rec["qty"] <= 0:
            open_pos.pop(code, None)
        event = {"date": day, "code": code, "side": "SELL", "qty": qty,
                 "price": px, "fee": fee, "reason": reason, "net_pnl": pnl,
                 "remaining_qty": rec["qty"] if code in open_pos else 0}
        events.append(event)
        counts[f"sell_{reason}"] += 1
        if reason in ("B_half", "B_full"):
            reductions.append(event)
        if code not in open_pos:
            roundtrips.append(dict(event, entry_date=rec["entry_date"]))
        return True

    for day in sim_days:
        # ① D+1 pop；全日 high 只是生产早盘 pop 的近似，报告必须披露。
        for code in sorted(list(open_pos)):
            rec = open_pos.get(code)
            if rec is None or rec["entry_date"] == day:
                continue
            age = cal_pos[day] - cal_pos[rec["entry_date"]]
            bar = bars.get(code, {}).get(day)
            if age != 1 or bar is None:
                continue
            pop = layered_exit_params(rec.get("prod_temp"), pop_targets=(0.02, 0.03, 0.05))[0]
            target = rec["entry_price"] * (1.0 + pop)
            if bar["open"] >= target or bar["high"] >= target:
                sell(code, rec["qty"], bar["open"] if bar["open"] >= target else target,
                     day, "pop_sell")

        # ② H6：T-1 触发才在 T 日对既有可卖持仓减仓；当日新买尚未进入账本。
        action = lagged_state(calendar, states, day, zone)
        if arm in ("B_half", "B_full") and action.get("trigger"):
            counts["h6_action_days"] += 1
            for code in sorted(list(open_pos)):
                rec = open_pos.get(code)
                if rec is None or rec["entry_date"] == day:
                    counts["h6_t1_locked"] += 1
                    continue
                bar = bars.get(code, {}).get(day)
                if bar is None:
                    counts["h6_no_open_price"] += 1
                    continue
                old_qty = rec["qty"]
                qty = old_qty if arm == "B_full" else (old_qty // 2 // LOT) * LOT
                if qty < LOT:
                    counts["h6_below_one_lot"] += 1
                    continue
                sell(code, qty, bar["open"], day, arm)

        # ③ 新买；A 只屏蔽触发信号，其他信号和 B/baseline 完全一致。
        daily_left = DAILY_BUDGET
        for sig in day_signals.get(day, []):
            code, px = sig["code"], sig["entry_price"]
            counts["selected_signals"] += 1
            gate = (sig.get("gates") or {}).get(gate_key) or {}
            blocked = (arm == "A_no_buy" and
                       bool((gate.get("trigger_by_zone") or {}).get(zone)))
            if blocked:
                counts["A_blocked_signals"] += 1
                events.append({"date": day, "code": code, "side": "NO_BUY",
                               "reason": "A_postpeak_gate", "source_date": sig["temperature_date"]})
                continue
            old = open_pos.get(code)
            if old is not None and old["entry_date"] == day:
                counts["buy_t1_locked"] += 1
                continue
            if daily_left <= 0:
                counts["buy_daily_budget_blocked"] += 1
                continue
            cap = min(SINGLE_BUDGET, daily_left, cash * HEADROOM)
            qty = floor_lot(cap, px)
            while qty >= LOT and qty * px * (1.0 + FEE_BUY_STOCK) > cash + 1e-8:
                qty -= LOT
            if qty < LOT:
                counts["buy_below_lot_or_cash"] += 1
                continue
            gross = qty * px
            fee = gross * FEE_BUY_STOCK
            cash -= gross + fee
            if cash < -1e-6:
                raise AssertionError("cash overdraft")
            cash = max(0.0, cash)
            daily_left -= gross
            notional_buy += gross
            counts["executed_entries"] += 1
            if old is None:
                open_pos[code] = {
                    "entry_date": sig["entry_date"], "entry_price": px, "qty": qty,
                    "dev20": sig.get("dev20"), "prod_temp": sig.get("prod_temp"),
                    "board": sig.get("board"), "invested_cost": gross + fee,
                    "last_price": px,
                }
            else:
                # 与生产 register_buys_to_book 一致：量相加、价加权，保留首次日期/温度/dev20。
                new_qty = old["qty"] + qty
                old["entry_price"] = (old["entry_price"] * old["qty"] + px * qty) / new_qty
                old["qty"] = new_qty
                old["invested_cost"] += gross + fee
                old["last_price"] = px
            events.append({"date": day, "code": code, "side": "BUY", "qty": qty,
                           "price": px, "fee": fee, "reason": "osc_entry"})

        # ④ 14:50 止损/到期；当日新买 T+1 锁定。B 剩余仓继续 Tcombo。
        for code in sorted(list(open_pos)):
            rec = open_pos.get(code)
            if rec is None or rec["entry_date"] == day:
                counts["close_t1_locked"] += 1
                continue
            bar = bars.get(code, {}).get(day)
            if bar is None:
                counts["close_no_price"] += 1
                continue
            age = cal_pos[day] - cal_pos[rec["entry_date"]]
            _pop, hold, stop, universal = layered_exit_params(rec.get("prod_temp"), pop_targets=(0.02, 0.03, 0.05))
            deep = rec.get("dev20") is not None and rec["dev20"] < DEEP_DEV20
            if age >= hold:
                sell(code, rec["qty"], bar["close"], day, "horizon_expired")
            elif (universal or deep) and bar["close"] < rec["entry_price"] * (1.0 - stop):
                sell(code, rec["qty"], bar["close"], day, "sl5_deep")

        # ⑤ EOD MTM：现金已扣买费，持仓按可变现净值计卖费；缺价只用既有最后价。
        mv = 0.0
        for code, rec in open_pos.items():
            bar = bars.get(code, {}).get(day)
            if bar is not None:
                rec["last_price"] = bar["close"]
            else:
                counts["eod_stale_price_marks"] += 1
            mv += rec["qty"] * rec["last_price"] * (1.0 - FEE_SELL_STOCK)
        eq = cash + mv
        exposure.append(mv / eq if eq > 0 else 0.0)
        daily.append({"date": day, "cash": cash, "market_value_net": mv,
                      "equity": eq, "open_positions": len(open_pos),
                      "gate_source_date": action.get("source_date"),
                      "gate_trigger": bool(action.get("trigger"))})

    equities = [r["equity"] for r in daily]
    final_eq = equities[-1] if equities else CAPITAL
    exp_n = sum(r["reason"] == "horizon_expired" for r in roundtrips)
    exp_loss_n = sum(r["reason"] == "horizon_expired" and r["net_pnl"] < 0 for r in roundtrips)
    pop_n = sum(r["reason"] == "pop_sell" for r in roundtrips)
    summary = {
        "arm": arm, "zone": zone, "initial_capital": CAPITAL,
        "final_equity": final_eq, "net_pnl": final_eq - CAPITAL,
        "net_return_pct": (final_eq / CAPITAL - 1.0) * 100.0,
        "max_drawdown_pct": max_drawdown(equities) * 100.0,
        "selected_signals": counts["selected_signals"],
        "executed_entries": counts["executed_entries"],
        "entry_execution_rate_pct": (100.0 * counts["executed_entries"] / len(signals)
                                     if signals else None),
        "independent_entry_days": len({s["entry_date"] for s in signals}),
        "closed_positions": len(roundtrips), "open_positions_tail": len(open_pos),
        "pop_count": pop_n, "horizon_expired_count": exp_n,
        "horizon_expired_loss_count": exp_loss_n,
        "horizon_loss_share_of_expired_pct": 100.0 * exp_loss_n / exp_n if exp_n else None,
        "mean_exposure_pct": statistics.mean(exposure) * 100.0 if exposure else 0.0,
        "max_exposure_pct": max(exposure) * 100.0 if exposure else 0.0,
        "buy_notional": notional_buy, "sell_notional": notional_sell,
        "counts": dict(counts),
    }
    return {"summary": summary, "daily": daily, "events": events,
            "roundtrips": roundtrips, "reductions": reductions}


def matched_control_summary(triggered: list, controls: list, calendar: list) -> dict:
    """确定性最近邻：同板块，联合考虑时间/gap/dev20；不匹配均值不冒充因果。"""
    cal_pos = {d: i for i, d in enumerate(calendar)}
    unused = {id(s): s for s in controls}
    pairs = []
    for sig in sorted(triggered, key=lambda s: (s["entry_date"], s["code"])):
        candidates = [s for s in unused.values() if s.get("board") == sig.get("board")]
        if not candidates:
            continue
        def distance(other):
            dt = abs(cal_pos[sig["entry_date"]] - cal_pos[other["entry_date"]]) / 60.0
            dg = abs((sig.get("gap") or 0.0) - (other.get("gap") or 0.0)) / 0.03
            dd = abs(sig["dev20"] - other["dev20"]) / 0.05
            return math.sqrt(dt * dt + dg * dg + dd * dd)
        other = min(candidates, key=lambda s: (distance(s), s["entry_date"], s["code"]))
        dist = distance(other)
        unused.pop(id(other), None)
        pairs.append({"triggered_id": signal_id(sig), "control_id": signal_id(other),
                      "same_board": True, "distance": dist,
                      "calendar_day_distance": abs(cal_pos[sig["entry_date"]]
                                                   - cal_pos[other["entry_date"]]),
                      "gap_distance": abs((sig.get("gap") or 0.0)
                                          - (other.get("gap") or 0.0)),
                      "dev20_distance": abs(sig["dev20"] - other["dev20"])})
    return {"triggered": len(triggered), "controls": len(controls),
            "matched": len(pairs),
            "coverage_pct": 100.0 * len(pairs) / len(triggered) if triggered else None,
            "median_distance": statistics.median(p["distance"] for p in pairs) if pairs else None,
            "median_calendar_day_distance": (statistics.median(p["calendar_day_distance"] for p in pairs)
                                               if pairs else None),
            "median_gap_distance": statistics.median(p["gap_distance"] for p in pairs) if pairs else None,
            "median_dev20_distance": (statistics.median(p["dev20_distance"] for p in pairs)
                                      if pairs else None),
            "definition": "同板块一对一日内序贪心；时间/60日、gap/0.03、dev20/0.05标准化欧氏距离",
            "causal_claim_allowed": False, "pairs": pairs}


def freeze_inputs() -> dict:
    """先冻结关键输入；日线不大规模复制，但逐文件 SHA 在扫描时另存。"""
    dest = OUT_DIR / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    relative = [
        "t_io/index_regime/composite_temp.json",
        "t_io/index_regime/composite_temp.meta.json",
        "t_io/index_regime/e5_ths_cache.json",
        "t_io/cache/sentiment_local.json",
        "t_io/cache/daily_kline/index_sh000001.json",
        "stock_hunter/watchlist_concept.json",
        "t_io/rotation/industry_map.csv",
    ]
    files = {}
    for rel in relative:
        src = ROOT / rel
        if not src.exists():
            files[rel] = {"exists": False}
            continue
        target = dest / src.name
        shutil.copy2(src, target)
        files[rel] = {"exists": True, "bytes": src.stat().st_size,
                      "sha256": sha256(src), "frozen_copy": str(target.relative_to(ROOT)),
                      "frozen_sha256": sha256(target)}
        if files[rel]["sha256"] != files[rel]["frozen_sha256"]:
            raise AssertionError(f"frozen copy hash mismatch: {rel}")
    code_paths = [
        "scripts/experiment/h2h6_postpeak_ab.py",
        "scripts/experiment/h_hypothesis_daily.py",
        "execution/auto/oversold_gap_confirm/decision.py",
        "execution/auto/oversold_gap_confirm/executor.py",
        "execution/auto/oversold_gap_confirm/prescreen.py",
        "core/cost_model.py",
    ]
    code = {rel: {"sha256": sha256(ROOT / rel), "bytes": (ROOT / rel).stat().st_size}
            for rel in code_paths}
    manifest = {"created_at": datetime.now().isoformat(timespec="seconds"),
                "as_of": AS_OF, "offline_only": True, "network_access": False,
                "files": files, "code_versions": code,
                "daily_policy": "不复制全部日线；扫描层分别保存实际读取文件逐码SHA/首末日/字节数"}
    write_json(dest / "manifest.json", manifest)
    return manifest


def metric_delta(base: dict, arm: dict) -> dict:
    return {
        "net_pnl_delta": arm["net_pnl"] - base["net_pnl"],
        "net_return_delta_pp": arm["net_return_pct"] - base["net_return_pct"],
        "mdd_improvement_pp": base["max_drawdown_pct"] - arm["max_drawdown_pct"],
        "net_improved": arm["net_pnl"] > base["net_pnl"] + 1e-8,
        "mdd_not_worse": arm["max_drawdown_pct"] <= base["max_drawdown_pct"] + 1e-8,
    }


def public_metrics(result: dict) -> dict:
    return deepcopy(result["summary"])


def run_layer(layer: str, signals: list, bars: dict, calendar: list, tables: dict) -> dict:
    outcomes = build_outcomes(signals, bars, calendar)
    write_json(OUT_DIR / f"signals_{layer}.json", signals)
    write_json(OUT_DIR / f"outcomes_{layer}.json", outcomes)
    results = {}
    baseline_cache = None
    for temp_arm in ARMS:
        results[temp_arm] = {}
        for variant in VARIANTS:
            key = f"{temp_arm}|{variant}"
            states = tables[key]
            results[temp_arm][variant] = {}
            for zone in ZONES:
                if baseline_cache is None:
                    baseline_cache = simulate_portfolio(signals, bars, calendar, states,
                                                        key, "baseline", zone)
                base = baseline_cache
                a = simulate_portfolio(signals, bars, calendar, states, key, "A_no_buy", zone)
                b = simulate_portfolio(signals, bars, calendar, states, key, "B_half", zone)
                bf = simulate_portfolio(signals, bars, calendar, states, key, "B_full", zone)
                triggered, control, postpeak_other = [], [], []
                for sig in signals:
                    gate = sig["gates"][key]
                    if gate["trigger_by_zone"][zone]:
                        triggered.append(sig)
                    if gate["control_by_zone"][zone]:
                        control.append(sig)
                    if gate["postpeak_not_triggered_by_zone"][zone]:
                        postpeak_other.append(sig)
                groups = {
                    "triggered": summarize_signal_group(triggered, outcomes, bars, calendar),
                    "same_zone_non_postpeak_control": summarize_signal_group(
                        control, outcomes, bars, calendar),
                    "postpeak_but_variant_not_triggered": summarize_signal_group(
                        postpeak_other, outcomes, bars, calendar),
                }
                match = matched_control_summary(triggered, control, calendar)
                record = {
                    "layer": layer, "temperature_arm": temp_arm, "variant": variant, "zone": zone,
                    "baseline": public_metrics(base),
                    "A_no_buy": public_metrics(a), "B_half": public_metrics(b),
                    "B_full_sensitivity": public_metrics(bf),
                    "A_vs_baseline": metric_delta(base["summary"], a["summary"]),
                    "B_half_vs_baseline": metric_delta(base["summary"], b["summary"]),
                    "B_full_vs_baseline_sensitivity": metric_delta(base["summary"], bf["summary"]),
                    "A_opportunity_cost": groups["triggered"]["nominal_counterfactual"],
                    "signal_groups": groups, "matched_control": match,
                    "offline_gate_net_up_and_mdd_not_worse": {
                        "A_no_buy": bool(metric_delta(base["summary"], a["summary"])["net_improved"]
                                         and metric_delta(base["summary"], a["summary"])["mdd_not_worse"]),
                        "B_half": bool(metric_delta(base["summary"], b["summary"])["net_improved"]
                                       and metric_delta(base["summary"], b["summary"])["mdd_not_worse"]),
                    },
                    "production_gate": False,
                    "production_gate_reason": "仅离线代理/小样本，未完成真实全管线对照",
                }
                results[temp_arm][variant][zone] = record
                detail = {
                    "summary": record,
                    "daily": {name: sim["daily"] for name, sim in
                              (("baseline", base), ("A_no_buy", a),
                               ("B_half", b), ("B_full_sensitivity", bf))},
                    "events": {name: sim["events"] for name, sim in
                               (("baseline", base), ("A_no_buy", a),
                                ("B_half", b), ("B_full_sensitivity", bf))},
                    "roundtrips": {name: sim["roundtrips"] for name, sim in
                                   (("baseline", base), ("A_no_buy", a),
                                    ("B_half", b), ("B_full_sensitivity", bf))},
                }
                write_json(OUT_DIR / f"portfolio_{layer}_{temp_arm}_{variant}_{zone}.json", detail)
                print(f"{layer:6s} {temp_arm:8s} {variant:6s} {zone:5s} "
                      f"A ΔPnL={record['A_vs_baseline']['net_pnl_delta']:+.0f} "
                      f"ΔMDD={record['A_vs_baseline']['mdd_improvement_pp']:+.2f}pp | "
                      f"B ΔPnL={record['B_half_vs_baseline']['net_pnl_delta']:+.0f} "
                      f"ΔMDD={record['B_half_vs_baseline']['mdd_improvement_pp']:+.2f}pp")
    return {"signals": len(signals),
            "independent_entry_days": len({s["entry_date"] for s in signals}),
            "actual_entry_window": [min((s["entry_date"] for s in signals), default=None),
                                    max((s["entry_date"] for s in signals), default=None)],
            "outcome_closed": sum(o["closed"] for o in outcomes.values()),
            "outcome_tail_censored": sum(not o["closed"] for o in outcomes.values()),
            "results": results}


def main(argv=None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    started = time.time()
    sys.stdout.reconfigure(encoding="utf-8")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    input_manifest = freeze_inputs()

    composite = read_json(TEMP_DIR / "composite_temp.json")
    composite_meta = read_json(TEMP_DIR / "composite_temp.meta.json")
    # raw 只从本地缓存独立因果重建；绝不与 composite MA5/MA3 拼接。
    raw_rows = sent_series(AS_OF, ROOT)
    write_json(OUT_DIR / "inputs" / "raw_sent_reconstructed.json", raw_rows)
    tables = build_gate_tables(composite, raw_rows)
    write_json(OUT_DIR / "gate_daily.json", tables)
    calendar, calendar_meta = market_calendar()
    sent_ma = {d: temperature((v or {}).get("sent_ma")) for d, v in composite.items()}
    temp_dates = set(composite)
    calendar_set = set(calendar)
    calendar_crosscheck = {
        "calendar_first": calendar[0], "calendar_last": calendar[-1],
        "temperature_first": min(temp_dates), "temperature_last": max(temp_dates),
        "temperature_dates_not_in_calendar": sorted(temp_dates - calendar_set),
        "calendar_dates_not_in_temperature": sorted(calendar_set - temp_dates),
    }

    print("[1/2] 长期日线代理扫描（S 日信号、S+1 开盘；无 VWAP）")
    long_signals, long_bars, long_daily_manifest, long_counts = scan_long_term(calendar, sent_ma)
    long_signals = attach_gates(long_signals, tables)
    write_json(OUT_DIR / "daily_manifest_long.json", long_daily_manifest)
    print(f"长期信号 {len(long_signals)}，开始组合 A/B")
    long_result = run_layer("long", long_signals, long_bars, calendar, tables)

    print("[2/2] 近期真实 10:00 入选 + 当时 fills 参考价")
    recent_signals, recent_bars, recent_daily_manifest, recent_counts = scan_recent(calendar, sent_ma)
    recent_signals = attach_gates(recent_signals, tables)
    write_json(OUT_DIR / "daily_manifest_recent.json", recent_daily_manifest)
    print(f"近期信号 {len(recent_signals)}，开始组合 A/B")
    recent_result = run_layer("recent", recent_signals, recent_bars, calendar, tables)

    summary = {
        "schema": 1, "as_of": AS_OF,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "elapsed_seconds": time.time() - started,
        "production_gate": False,
        "production_gate_reason": "本轮没有长期10:00分钟/VWAP及真正全管线对照；只能离线筛查，不得宣称生产验证通过",
        "parameters": {
            "capital": CAPITAL, "daily_budget": DAILY_BUDGET, "single_budget": SINGLE_BUDGET,
            "cash_headroom": HEADROOM, "lot": LOT, "top_n": 4, "gap_cap": GAP_CAP,
            "fee_buy": FEE_BUY_STOCK, "fee_sell": FEE_SELL_STOCK,
            "fee_source": "core.cost_model", "minimum_commission_5": False,
            "tcombo": "始终使用生产 composite_temp.sent_ma；≤40:pop2/3日/SL3普适；>60:pop5/5日/SL5深；其余pop3/5日/SL5深",
            "accounting_order": "D+1 pop → B减仓 → 新买 → 14:50止损/到期 → EOD MTM",
            "zones": {"all": "全温区", "mid60": "[40,60) 主温区", "mid70": "[40,70) 敏感性"},
            "postpeak": "已确认峰值≥70；峰后1~5有效交易日；≤25重置；NA不前填",
        },
        "input_manifest": input_manifest,
        "composite_meta": {"as_of": composite_meta.get("as_of"),
                           "generated_at": composite_meta.get("generated_at"),
                           "series_sha256_normalized": composite_meta.get("series_sha256")},
        "calendar": calendar_meta, "calendar_crosscheck": calendar_crosscheck,
        "data_quality": {"long": long_counts, "recent": recent_counts},
        "limitations": [
            "长期为S日完整日线代理、S+1开盘，省略10:00 VWAP，不是生产10:00策略复刻",
            "当前静态universe/板块映射有幸存者偏差，板块非PIT；复权与公司行动口径未完全验证",
            "未完整建模涨跌停、停牌和盘口流动性；长期仅剔缺价，不宣称全部可成交",
            "近期使用真实picks与当时参考价，但卖侧为日线近似；全日high和次日开盘无法证明盘中先后顺序",
            "尾部开放样本只进组合MTM/MDD或固定视界，不混入完整往返",
            "raw来自当前底层缓存因果重算，可能有事后修订，不是逐日历史快照",
            "费用不含5元最低佣金；小额近期样本可能低估真实费用",
            "匹配统计用于诊断，样本/匹配覆盖不足时不构成严格因果证明",
        ],
        "long": long_result, "recent": recent_result,
    }
    write_json(OUT_DIR / "summary.json", summary)
    print(f"完成 {time.time() - started:.1f}s；产物 {OUT_DIR / 'summary.json'}")
    return summary


if __name__ == "__main__":
    main()
