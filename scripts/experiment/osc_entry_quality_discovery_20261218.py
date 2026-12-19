# -*- coding: utf-8 -*-
"""OSC 后 GAP 阶段探索：低 MFE 入场质量、10:30 延迟确认与板块入场确认。

只读历史归档（hist1_20261218_005 qualified_pool + 本地分钟/日线缓存），
只写 t_io/validation/osc_entry_quality_discovery_20261218/ 与报告；不读写生产账本，
不运行 MODE_LIVE，不下单，不修改生产策略，不提交 Git。

明确为 discovery（探索性研究），不是生产改造或正式晋级。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_DOWN
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_hist_replay1 as H  # noqa: E402
from core import osc_gap_pit1_close as C  # noqa: E402

HIST_RUN_REL = Path("t_io/validation/osc_hist_replay1/hist1_20261218_005")
OUT_REL = Path("t_io/validation/osc_entry_quality_discovery_20261218")
SIM_TIME = "2026-12-17 23:59:59"
TEMP = 40.0
TOP_N = 4
STARTING_CASH = 400000.0
SINGLE_BUDGET = 100000.0
DAILY_BUDGET = 400000.0
CASH_HEADROOM = 0.95
FEE_BUY = float(H._w50().FEE_BUY)
FEE_SELL = float(H._w50().FEE_SELL)
BLOCKS = (("E1", "2026-10-19", "2026-11-13"),
          ("E2", "2026-11-16", "2026-11-27"),
          ("E3", "2026-11-30", "2026-12-17"))

ENTRY_CLOCKS = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")
AFTER_ENTRY_CLOCKS = (
    tuple(f"10:{m:02d}" for m in range(5, 60, 5)) + ("11:00",) +
    tuple(f"11:{m:02d}" for m in range(5, 31, 5)) +
    tuple(f"13:{m:02d}" for m in range(5, 60, 5)) +
    tuple(f"14:{m:02d}" for m in range(0, 56, 5)) + ("15:00",)
)
FULL_DAY_HOLD_CLOCKS = (
    tuple(f"09:{m:02d}" for m in range(35, 60, 5)) + ("10:00",) +
    tuple(f"10:{m:02d}" for m in range(5, 60, 5)) + ("11:00",) +
    tuple(f"11:{m:02d}" for m in range(5, 31, 5)) +
    tuple(f"13:{m:02d}" for m in range(5, 60, 5)) +
    tuple(f"14:{m:02d}" for m in range(0, 60, 5)) + ("15:00",)
)
CONFIRM_1030_CLOCKS = ("10:05", "10:10", "10:15", "10:20", "10:25", "10:30")
CONFIRM_1015_CLOCKS = ("10:05", "10:10", "10:15")
CONFIRM_BASE_CLOCKS = tuple(
    f"09:{m:02d}" for m in range(35, 60, 5)) + ("10:00",) + tuple(
    f"10:{m:02d}" for m in range(5, 35, 5))

FACTOR_REGISTRY = [
    ("morning_return", "A", "10:00 close / first_open(09:30 or 09:35) - 1",
     "是否早盘已透支；高值可能透支"),
    ("late_momentum_15m", "A", "10:00 close / 09:45 close - 1",
     "最后15分钟是否仍推进"),
    ("range_position_30m", "A", "(10:00 close - low30)/(high30 - low30)",
     "30min区间位置，是否收在高位"),
    ("upper_shadow_30m", "A", "(high30 - 10:00 close)/(high30 - low30)",
     "是否冲高回落；高值可能衰竭"),
    ("vwap_deviation", "A", "10:00 close / vwap_proxy(09:35-10:00) - 1",
     "是否偏离真实成交中枢"),
    ("dev20", "A", "PIT prev_close / ma20 - 1",
     "趋势过热/MA20偏离"),
    ("volume_confirm", "A", "volume(09:35-10:00) / mean(前5交易日同窗口volume)",
     "推进是否有量支持"),
    ("rel_to_board", "A", "个股morning_return - 同日后验前已可见板块候选中位morning_return",
     "独立强势还是孤立冲高"),
    ("board_morning_median", "C", "同日同board全部reason=ok候选中位morning_return",
     "板块候选整体早盘强度"),
    ("board_morning_breadth", "C", "同日同board候选morning_return>0占比",
     "板块候选上涨广度"),
]


def _write_json(path: Path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_json_safe(payload), ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def _json_safe(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {str(k): _json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_json_safe(x) for x in v]
    return str(v)


def _write_csv(path: Path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            out = {}
            for field in fields:
                v = row.get(field)
                if v is None:
                    out[field] = "NA"
                elif isinstance(v, (dict, list, tuple)):
                    out[field] = json.dumps(_json_safe(v), ensure_ascii=False,
                                            sort_keys=True, allow_nan=False)
                elif isinstance(v, bool):
                    out[field] = "true" if v else "false"
                else:
                    out[field] = v
            w.writerow(out)


def _sha256_file(path: Path):
    try:
        raw = path.read_bytes()
    except Exception:
        return None
    return hashlib.sha256(raw).hexdigest()


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def _bool(v):
    if isinstance(v, bool):
        return v
    if v is None:
        return None
    s = str(v).strip().lower()
    if s in ("true", "1", "1.0"):
        return True
    if s in ("false", "0", "0.0"):
        return False
    return None


def _load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _quote_path(root: Path, code: str):
    suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
    return root / "t_io" / "cache" / "tushare_mins" / f"{code}.{suffix}_5min.json"


def _daily_path(root: Path, code: str):
    return root / "t_io" / "cache" / "daily_kline" / f"{code}.json"


def _minute_overlay_path(overlay_root: Path, code: str):
    suffix = "SH" if str(code).startswith(("5", "6", "9")) else "SZ"
    root = Path(overlay_root)
    sub = root / "minutes"
    return (sub if sub.is_dir() else root) / f"{code}.{suffix}_5min.json"


def _overlay_manifest_path(overlay_root: Path):
    root = Path(overlay_root)
    for p in (root / "repair_manifest.json", root.parent / "repair_manifest.json"):
        if p.exists():
            return p
    return root / "repair_manifest.json"


def _load_minute_payload(root: Path, code: str, overlay_root: Path | None = None):
    """只读加载分钟档。

    默认读生产缓存；若传入研究修复 overlay，则以 Tushare 统一源 overlay 为该代码的
    权威研究序列（不修改原缓存，避免既有缓存与补拉数据混用不同来源/单位）。
    """
    path = _quote_path(root, code)
    if overlay_root is None:
        return _load_json(path) if path.exists() else {}
    op = _minute_overlay_path(overlay_root, code)
    if not op.exists():
        return _load_json(path) if path.exists() else {}
    overlay = _load_json(op) if op.exists() else {}
    if not isinstance(overlay, dict):
        return _load_json(path) if path.exists() else {}
    rows = overlay.get("rows") if isinstance(overlay.get("rows"), list) else []
    out = dict(overlay)
    out["rows"] = [r for r in rows if isinstance(r, dict) and not C.bar_problem(r)]
    out["repair_overlay_used"] = True
    out["repair_overlay_authoritative"] = True
    out["repair_overlay_path"] = str(op)
    return out


def _archive_pit_audit(root: Path, date: str, board_events: dict):
    state_dir = root / "t_io" / "state" / "weak_strong_book"
    pre_path = state_dir / f"prescreen_{date}.json"
    dec_path = state_dir / f"decision_{date}.json"
    ds_path = state_dir / f"day_state_{date}.json"
    if not dec_path.exists():
        return {"status": "archive_decision_missing", "reasons": ["archive_decision_missing"],
                "qualified_n": 0, "pool_codes": []}
    pre = _load_json(pre_path) if pre_path.exists() else {}
    dec = _load_json(dec_path) if dec_path.exists() else {}
    ds = _load_json(ds_path) if ds_path.exists() else {}
    audit = H.audit_archive_day(date, dec, pre, ds, board_events.get(date) or [])
    pool = audit.get("qualified_pool") or []
    return {"status": audit.get("status"), "reasons": list(audit.get("reasons") or []),
            "qualified_n": len(pool),
            "pool_codes": sorted(str(x.get("code") or "") for x in pool)}


def _raw_access(root: Path, code: str, minute_payload: dict, daily_payload: dict,
                sim_time: str):
    access = H.HistoricalDataAccess(root, sim_time)
    mp = _quote_path(root, code)
    dp = _daily_path(root, code)
    access._minute_raw[code] = (mp, minute_payload)
    access._daily_raw[code] = (dp, daily_payload)
    return access


def _row_time_map(rows, date):
    out = {}
    dup = set()
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        stamp = str(r.get("time") or "")
        if not stamp.startswith(str(date)):
            continue
        if stamp in out:
            dup.add(stamp)
        else:
            out[stamp] = r
    return out, dup


def _validated_bars(rows, date, clocks):
    by_time, dup = _row_time_map(rows, date)
    if dup:
        return None, ["duplicate_bars:" + "|".join(sorted(dup))]
    bars = []
    problems = []
    for clock in clocks:
        stamp = f"{date} {clock}:00"
        row = by_time.get(stamp)
        if row is None:
            problems.append("missing:" + clock)
            continue
        bad = C.bar_problem(row)
        if bad:
            problems.append(f"{clock}:{bad}")
            continue
        bars.append(row)
    if problems:
        return None, problems
    return bars, []


def _vwap_of_bars(bars):
    pv = 0.0
    vv = 0.0
    for b in bars:
        vol = float(b["volume"])
        if vol <= 0:
            return None
        tp = (float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0
        pv += tp * vol
        vv += vol
    return pv / vv if vv > 0 else None


def compute_base_features(row: dict, access: H.HistoricalDataAccess,
                          trading_days: list[str]) -> dict:
    """A 方向基础因子；只用 entry_date 10:00 及之前已发生的 5min 棒。"""
    date = str(row["date"])
    code = str(row["code"])
    out = {"date": date, "code": code, "morning_return": None,
           "late_momentum_15m": None, "range_position_30m": None,
           "upper_shadow_30m": None, "vwap_deviation": None,
           "volume_confirm": None, "dev20": _num(row.get("dev20")),
           "feature_reasons": []}
    payload = access.load_minute(code, date)
    rows = payload.get("rows") or []
    bars, problems = _validated_bars(rows, date, ENTRY_CLOCKS)
    if bars is None:
        out["feature_reasons"].extend("entry_window:" + p for p in problems)
        return out
    by_time = {str(b["time"]): b for b in bars}
    close10 = float(bars[-1]["close"])
    row0930 = next((r for r in rows if str(r.get("time") or "") == f"{date} 09:30:00"), None)
    open_price = _num(row0930.get("open")) if row0930 else None
    if open_price is not None and open_price > 0:
        out["entry_open_source"] = "0930_open"
    else:
        open_price = float(bars[0]["open"])
        out["entry_open_source"] = "0935_open_fallback"
    if open_price is not None and open_price > 0:
        out["morning_return"] = close10 / open_price - 1.0
    else:
        out["feature_reasons"].append("invalid_open")
    row0945 = by_time.get(f"{date} 09:45:00")
    c0945 = _num(row0945.get("close")) if row0945 else None
    if c0945 is not None and c0945 > 0:
        out["late_momentum_15m"] = close10 / c0945 - 1.0
    high30 = max(float(b["high"]) for b in bars)
    low30 = min(float(b["low"]) for b in bars)
    if high30 > low30:
        out["range_position_30m"] = (close10 - low30) / (high30 - low30)
        out["upper_shadow_30m"] = (high30 - close10) / (high30 - low30)
    else:
        out["feature_reasons"].append("zero_range_30m")
    vwap = _vwap_of_bars(bars)
    if vwap is not None and vwap > 0:
        out["vwap_deviation"] = close10 / vwap - 1.0
    else:
        out["feature_reasons"].append("invalid_vwap")
    # 过去 5 个交易日同窗口 volume 比值
    cal = [d for d in trading_days if d < date]
    prior = cal[-5:] if len(cal) >= 5 else []
    if len(prior) == 5:
        vols = []
        ok = True
        for pd in prior:
            prows = access.load_minute(code, pd).get("rows") or []
            pbars, pprobs = _validated_bars(prows, pd, ENTRY_CLOCKS)
            if pbars is None:
                ok = False
                break
            vols.append(sum(float(b["volume"]) for b in pbars))
        cur_vol = sum(float(b["volume"]) for b in bars)
        mean_vol = (sum(vols) / len(vols)) if vols else 0.0
        if ok and mean_vol > 0:
            out["volume_confirm"] = cur_vol / mean_vol
        else:
            out["feature_reasons"].append("prior5_volume_incomplete")
    else:
        out["feature_reasons"].append("insufficient_calendar_for_prior5")
    return out


def compute_path_labels(access: H.HistoricalDataAccess, code: str, entry_date: str,
                        entry_price: float, exit_date: str, exit_reason: str,
                        entry_clock: str = "10:00") -> dict:
    """路径标签：MFE/MAE/首次+2%/pop/sl5/净收益；只用 entry<=t<=exit 的条形路径。"""
    out = {"mfe_until_frozen_exit": None, "mae_until_frozen_exit": None,
           "low_mfe": None, "hit_2pct_before_exit": None,
           "time_to_first_2pct": None, "path_status": "not_run/insufficient_data",
           "path_reasons": []}
    cal = access.trading_days()
    if entry_date not in cal:
        out["path_reasons"].append("entry_date_not_in_calendar")
        return out
    idx_entry = cal.index(entry_date)
    try:
        idx_exit = cal.index(str(exit_date))
    except ValueError:
        out["path_reasons"].append("exit_date_not_in_calendar")
        return out
    if idx_exit < idx_entry:
        out["path_reasons"].append("exit_before_entry")
        return out
    dates = cal[idx_entry:idx_exit + 1]
    entry_dt = datetime.strptime(f"{entry_date} {entry_clock}:00", "%Y-%m-%d %H:%M:%S")
    expected_by_date = {}
    if dates:
        # 入场日只取入场时刻之后的已发生棒；D+1 及以后按冻结退出时点截断
        if entry_clock == "10:00":
            expected_by_date[dates[0]] = list(AFTER_ENTRY_CLOCKS)
        elif entry_clock == "10:30":
            expected_by_date[dates[0]] = list(AFTER_ENTRY_CLOCKS[AFTER_ENTRY_CLOCKS.index("10:35"):])
        elif entry_clock == "10:15":
            expected_by_date[dates[0]] = list(AFTER_ENTRY_CLOCKS[AFTER_ENTRY_CLOCKS.index("10:20"):])
        else:
            expected_by_date[dates[0]] = list(AFTER_ENTRY_CLOCKS)
        for d in dates[1:-1]:
            expected_by_date[d] = list(FULL_DAY_HOLD_CLOCKS)
        if len(dates) >= 2:
            if exit_reason == "pop_sell":
                expected_by_date[dates[-1]] = list(C.E1_CLOCKS)
            else:
                expected_by_date[dates[-1]] = list(C.DAY_CLOCKS)
    all_rows = []
    for d in dates:
        clocks = expected_by_date.get(d) or []
        if not clocks:
            continue
        payload = access.load_minute(code, d)
        bars, problems = _validated_bars(payload.get("rows") or [], d, clocks)
        if bars is None:
            out["path_reasons"].extend(f"{d}:" + p for p in problems)
            return out
        all_rows.extend(bars)
    if not all_rows:
        out["path_reasons"].append("empty_path")
        return out
    highs = [float(b["high"]) for b in all_rows]
    lows = [float(b["low"]) for b in all_rows]
    mfe = max(max(highs) / float(entry_price) - 1.0, 0.0)
    mae = min(min(lows) / float(entry_price) - 1.0, 0.0)
    first_2 = None
    target = float(entry_price) * 1.02
    for b in all_rows:
        if float(b["high"]) >= target:
            bt = H.parse_dt(str(b.get("time")))
            if bt is not None:
                first_2 = (bt - entry_dt).total_seconds() / 60.0
            break
    out.update({
        "mfe_until_frozen_exit": mfe, "mae_until_frozen_exit": mae,
        "low_mfe": bool(mfe < 0.02), "hit_2pct_before_exit": bool(mfe >= 0.02),
        "time_to_first_2pct": first_2, "path_status": "complete",
    })
    return out


def compute_candidate_outcome(row: dict, root: Path, minute_payload: dict,
                              daily_payload: dict, trading_days: list[str],
                              sim_time: str = SIM_TIME) -> dict:
    """temp=40 冻结退出的全候选路径标签（只读历史缓存）。"""
    date, code = str(row["date"]), str(row["code"])
    entry_price = _num(row.get("entry_price"))
    out = {
        "outcome_status": "not_run/insufficient_data",
        "exit_date": None, "exit_reason": None, "exit_price": None,
        "frozen_net_return": None, "mfe_until_frozen_exit": None,
        "mae_until_frozen_exit": None, "low_mfe": None,
        "hit_2pct_before_exit": None, "pop_label": None, "sl5_label": None,
        "time_to_first_2pct": None, "entry_to_exit_days": None,
        "outcome_reasons": [],
    }
    if entry_price is None or entry_price <= 0:
        out["outcome_reasons"].append("invalid_entry_price")
        return out
    qty = 100
    notional = entry_price * qty
    entry = {
        "code": code, "entry_date": date, "entry_price": float(entry_price),
        "qty": qty, "buy_notional": notional,
        "entry_fee": notional * FEE_BUY,
        "prev_close": _num(row.get("prev_close")), "ma20": _num(row.get("ma20")),
        "dev20": _num(row.get("dev20")), "entry_status": "filled",
    }
    access = _raw_access(root, code, minute_payload, daily_payload, sim_time)
    tr = H.replay_trade_historical(entry, access, trading_days, temp=TEMP)
    out["outcome_status"] = tr.get("round_trip_status")
    out["outcome_reasons"] = list(tr.get("reasons") or [])
    if tr.get("round_trip_status") != "closed_data_complete":
        return out
    out.update({
        "exit_date": tr.get("exit_date"), "exit_reason": tr.get("exit_reason"),
        "exit_price": _num(tr.get("exit_price")),
        "frozen_net_return": _num(tr.get("net_return_pct")),
        "pop_label": tr.get("exit_reason") == "pop_sell",
        "sl5_label": tr.get("exit_reason") == "sl5_deep",
    })
    try:
        out["entry_to_exit_days"] = trading_days.index(str(tr["exit_date"])) - trading_days.index(date)
    except ValueError:
        out["entry_to_exit_days"] = None
    path = compute_path_labels(access, code, date, float(entry_price),
                               str(tr["exit_date"]), str(tr["exit_reason"]),
                               entry_clock="10:00")
    if path.get("path_status") != "complete":
        out["outcome_status"] = "insufficient_path_data"
        out["outcome_reasons"].extend(path.get("path_reasons") or [])
        return out
    out.update(path)
    return out


def _load_pool_rows(root: Path):
    hist = root / HIST_RUN_REL
    pool_dir = hist / "qualified_pool"
    audit_path = hist / "daily_data_audit.csv"
    hist_dates = sorted(p.stem for p in pool_dir.glob("*.csv"))
    audit = {}
    if audit_path.exists():
        with audit_path.open(encoding="utf-8-sig", newline="") as f:
            audit = {r["date"]: r for r in csv.DictReader(f)}
    all_dates = sorted(set(hist_dates) | set(audit))
    rows = []
    for date in hist_dates:
        with (pool_dir / f"{date}.csv").open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                row = dict(r)
                row["date"] = date
                row["frozen_hist_date_status"] = (audit.get(date) or {}).get("status")
                for k in ("gap", "entry_price", "prev_close", "ma20", "dev20"):
                    row[k] = _num(r.get(k))
                rows.append(row)
    return rows, hist_dates, all_dates, audit


def _load_hist_equity(root: Path):
    hist = root / HIST_RUN_REL
    rows = []
    p = hist / "cohort_daily_equity.csv"
    if p.exists():
        with p.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    out = defaultdict(list)
    for r in rows:
        out[(r.get("entry_date"), r.get("arm"))].append({
            "date": r.get("date"), "status": r.get("status"),
            "cash": _num(r.get("cash")), "market_value": _num(r.get("market_value")),
            "total_equity": _num(r.get("total_equity")),
        })
    for k in out:
        out[k].sort(key=lambda x: str(x.get("date")))
    return out


def _load_hist_trades(root: Path):
    hist = root / HIST_RUN_REL
    p = hist / "trades.csv"
    if not p.exists():
        return []
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _mean(vals):
    vals = [float(v) for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def _median(vals):
    vals = sorted(float(v) for v in vals if v is not None)
    if not vals:
        return None
    n = len(vals)
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0


def _paired_t(vals):
    vals = [float(v) for v in vals if v is not None]
    if len(vals) < 2:
        return None
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)
    if var <= 0:
        return None
    return mean / math.sqrt(var / len(vals))


def _sign(x):
    if x is None:
        return 0
    if x > 0:
        return 1
    if x < 0:
        return -1
    return 0


def compute_factor_stats(factor: str, group: str, panel: list[dict],
                         valid_rows: list[dict]) -> dict:
    """按入场日聚簇的方向、分位、时间块与去最大贡献日统计。"""
    # valid_rows: rows with non-null factor and low_mfe
    by_date = defaultdict(list)
    for r in valid_rows:
        by_date[str(r["date"])].append(r)
    daily = []
    for date in sorted(by_date):
        rows = by_date[date]
        if len(rows) < 4:
            continue
        rows = sorted(rows, key=lambda r: (float(r[factor]), str(r["code"])))
        k = max(1, int(math.ceil(len(rows) / 3.0)))
        low, high = rows[:k], rows[-k:]
        def rate(rs, key):
            vals = [_num(x.get(key)) for x in rs]
            vals = [v for v in vals if v is not None]
            return sum(vals) / len(vals) if vals else None
        high_lm = rate(high, "low_mfe")
        low_lm = rate(low, "low_mfe")
        high_pop = rate(high, "pop_label")
        low_pop = rate(low, "pop_label")
        high_hit = rate(high, "hit_2pct_before_exit")
        low_hit = rate(low, "hit_2pct_before_exit")
        high_sl5 = rate(high, "sl5_label")
        low_sl5 = rate(low, "sl5_label")
        if high_lm is None or low_lm is None:
            continue
        d = {
            "date": date, "n": len(rows),
            "size": len(valid_rows),
            "spread_low_mfe": high_lm - low_lm,
            "spread_pop": (high_pop - low_pop) if high_pop is not None and low_pop is not None else None,
            "spread_hit": (high_hit - low_hit) if high_hit is not None and low_hit is not None else None,
            "spread_sl5": (high_sl5 - low_sl5) if high_sl5 is not None and low_sl5 is not None else None,
            "high_low_mfe_rate": high_lm, "low_low_mfe_rate": low_lm,
            "high_pop_rate": high_pop, "low_pop_rate": low_pop,
            "high_hit_rate": high_hit, "low_hit_rate": low_hit,
            "high_sl5_rate": high_sl5, "low_sl5_rate": low_sl5,
        }
        d["good_low_mfe"] = -d["spread_low_mfe"]
        d["good_pop"] = d["spread_pop"]
        d["good_hit"] = d["spread_hit"]
        d["good_sl5"] = -d["spread_sl5"] if d["spread_sl5"] is not None else None
        daily.append(d)
    if not daily:
        return {"factor": factor, "group": group, "valid_candidates": len(valid_rows),
                "valid_dates": 0, "coverage_rate": len(valid_rows) / len(panel) if panel else None,
                "direction_stable_exploratory": False,
                "exploratory_direction_stable": False,
                "status": "DISCOVERY_NEGATIVE"}
    def med(key):
        return _median([x.get(key) for x in daily])
    def win_rate(key):
        vals = [x.get(key) for x in daily if x.get(key) is not None]
        return (sum(1 for v in vals if v > 0) / len(vals)) if vals else None
    # 时间块稳定：固定 E1/E2/E3
    block_summary = {}
    for name, start, end in BLOCKS:
        sub = [x for x in daily if start <= x["date"] <= end]
        block_summary[name] = {
            "dates": len(sub),
            "median_good_low_mfe": _median([x["good_low_mfe"] for x in sub]),
            "median_good_pop": _median([x["good_pop"] for x in sub]),
            "median_spread_low_mfe": _median([x["spread_low_mfe"] for x in sub]),
        }
    promising_blocks = sum(1 for v in block_summary.values()
                           if v["median_good_low_mfe"] is not None and v["median_good_low_mfe"] > 0)
    # 去除最大正贡献日（对 good_low_mfe）
    good_lm = sorted([(x["good_low_mfe"], x["date"]) for x in daily if x["good_low_mfe"] is not None])
    excl = None
    if len(good_lm) >= 2:
        keep = [v for v, _ in good_lm[:-1]]
        excl = _median(keep)
    elif len(good_lm) == 1:
        excl = 0.0
    stable = promising_blocks >= 2 and (excl is not None and excl > 0)
    good_candidates = [r for r in valid_rows if r.get("low_mfe") is not None]
    return {
        "factor": factor, "group": group,
        "valid_candidates": len(valid_rows),
        "valid_dates": len(daily),
        "coverage_rate": (len(valid_rows) / len(panel)) if panel else None,
        "low_mfe_good_median": med("good_low_mfe"),
        "low_mfe_direction_win_rate": win_rate("good_low_mfe"),
        "low_mfe_spread_median": med("spread_low_mfe"),
        "pop_good_median": med("good_pop"),
        "pop_direction_win_rate": win_rate("good_pop"),
        "pop_spread_median": med("spread_pop"),
        "hit2_good_median": med("good_hit"),
        "hit2_direction_win_rate": win_rate("good_hit"),
        "sl5_good_median": med("good_sl5"),
        "sl5_direction_win_rate": win_rate("good_sl5"),
        "median_low_mfe_rate_high": med("high_low_mfe_rate"),
        "median_low_mfe_rate_low": med("low_low_mfe_rate"),
        "median_pop_rate_high": med("high_pop_rate"),
        "median_pop_rate_low": med("low_pop_rate"),
        "median_hit2_rate_high": med("high_hit_rate"),
        "median_hit2_rate_low": med("low_hit_rate"),
        "median_sl5_rate_high": med("high_sl5_rate"),
        "median_sl5_rate_low": med("low_sl5_rate"),
        "promising_blocks": promising_blocks,
        "block_summary": block_summary,
        "excl_max_date_good_low_mfe_median": excl,
        "direction_stable_exploratory": bool(stable),
        "exploratory_direction_stable": bool(stable),
        "status": "DISCOVERY_PROMISING" if stable else "DISCOVERY_NEGATIVE",
        "daily": daily,
    }


def _baseline_selected(pool_rows, date):
    rows = [r for r in pool_rows if r.get("date") == date]
    if not rows:
        return []
    sel = H._w50().select_arms(rows, top_n=TOP_N, min_gap=0.0)["gap_descending"]
    for i, r in enumerate(sel, 1):
        r["selection_rank"] = i
        r["entry_date"] = date
    return sel


def _confirm_delayed(row, root, minute_payload, daily_payload, date, variant):
    code = str(row["code"])
    clocks = CONFIRM_1030_CLOCKS if variant == "10:30" else CONFIRM_1015_CLOCKS
    entry_clock = clocks[-1]
    base_clocks = tuple(f"09:{m:02d}" for m in range(35, 60, 5)) + ("10:00",) + clocks
    access = _raw_access(root, code, minute_payload, daily_payload, f"{date} {entry_clock}:00")
    payload = access.load_minute(code, date)
    rows = payload.get("rows") or []
    conf_bars, probs = _validated_bars(rows, date, clocks)
    if conf_bars is None:
        return {"ok": False, "data_ok": False, "reasons": ["confirm_" + p for p in probs]}
    all_bars, probs2 = _validated_bars(rows, date, base_clocks)
    if all_bars is None:
        return {"ok": False, "data_ok": False, "reasons": ["visible_vwap_" + p for p in probs2]}
    close10 = float(all_bars[-1 - len(conf_bars)]["close"])
    entry_close = float(conf_bars[-1]["close"])
    vwap = _vwap_of_bars(all_bars)
    if vwap is None or vwap <= 0:
        return {"ok": False, "data_ok": False, "reasons": ["visible_vwap_invalid"]}
    last_bar = conf_bars[-1]
    one_price = len({float(last_bar[k]) for k in ("open", "high", "low", "close")}) == 1
    confirmed = (entry_close >= close10 and entry_close >= vwap and not one_price)
    reason = ""
    if one_price:
        reason = "one_price_bar_unexecutable"
    elif entry_close < close10:
        reason = "close_below_1000"
    elif entry_close < vwap:
        reason = "close_below_vwap"
    return {"ok": confirmed, "data_ok": True, "reason": reason,
            "entry_price": entry_close, "close_1000": close10, "vwap": vwap,
            "entry_bar": last_bar, "confirm_clocks": clocks,
            "entry_clock": entry_clock}


def _load_candidate_outcome_map(root):
    p = root / OUT_REL / "outcome_panel.csv"
    if not p.exists():
        return {}
    out = {}
    with p.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            out[(r.get("date"), r.get("code"))] = r
    return out


def _overlay_eod_close(payload: dict, day: str):
    rows = payload.get("rows") if isinstance(payload, dict) else []
    matches = [r for r in (rows or []) if isinstance(r, dict)
               and str(r.get("time")) == f"{day} 15:00:00"]
    if len(matches) != 1 or C.bar_problem(matches[0]):
        return None
    try:
        close = float(matches[0]["close"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return close if math.isfinite(close) and close > 0 else None


def _uniform_overlay_baseline(date: str, selected: list[dict],
                               outcome_map: dict, trading_days: list[str],
                               payload_by_code: dict):
    """统一 overlay 基线臂：归档 10:00 入选价与冻结数量分配；退出/EOD 用同一 overlay。"""
    start = Decimal(str(STARTING_CASH))
    fee_buy = Decimal(str(FEE_BUY))
    fee_sell = Decimal(str(FEE_SELL))
    single = Decimal(str(SINGLE_BUDGET))
    headroom = Decimal(str(CASH_HEADROOM))
    cash = start
    budget_left = start
    daily_left = start
    fills = []
    for row in selected:
        price = _num(row.get("entry_price"))
        if price is None or price <= 0:
            continue
        p = Decimal(str(price))
        cap = min(single, daily_left, budget_left * headroom)
        qty = int((cap / p / 100).to_integral_value(rounding=ROUND_DOWN)) * 100
        if qty < 100:
            continue
        buy = p * qty
        fee = buy * fee_buy
        if buy + fee > cash:
            continue
        cash -= buy + fee
        budget_left -= buy
        daily_left -= buy
        fills.append({"code": str(row["code"]), "qty": qty, "entry_price": price,
                      "buy_notional": buy, "entry_fee": fee})
    if not fills:
        return {"return": 0.0, "final_equity": float(start), "turnover": Decimal(0),
                "daily": {str(date): float(start)}, "fills": [], "status": "complete"}
    for fill in fills:
        out = outcome_map.get((date, fill["code"])) or {}
        exit_date = out.get("exit_date")
        exit_price = _num(out.get("exit_price"))
        if not exit_date or exit_price is None or exit_price <= 0:
            return {"status": "insufficient_data", "reason": f"baseline_outcome_missing:{fill['code']}"}
        sell = Decimal(str(exit_price)) * fill["qty"]
        sell_fee = sell * fee_sell
        cash_proceeds = sell - sell_fee
        net_pnl = cash_proceeds - fill["buy_notional"] - fill["entry_fee"]
        fill.update({"exit_date": str(exit_date), "exit_price": exit_price,
                     "sell_notional": sell, "sell_fee": sell_fee,
                     "cash_proceeds": cash_proceeds, "net_pnl": net_pnl})
    final_equity = start + sum((f["net_pnl"] for f in fills), Decimal(0))
    base_return = float(final_equity / start - 1)
    turnover = sum((f["buy_notional"] + f["sell_notional"] for f in fills), Decimal(0))
    last_exit = max(f["exit_date"] for f in fills)
    days = [d for d in trading_days if str(date) <= d <= last_exit]
    daily_cash = start - sum((f["buy_notional"] + f["entry_fee"] for f in fills), Decimal(0))
    daily = {}
    for day in days:
        market = Decimal(0)
        for fill in fills:
            if fill["exit_date"] == day:
                daily_cash += fill["cash_proceeds"]
            elif fill["exit_date"] > day:
                close = _overlay_eod_close(payload_by_code.get(fill["code"]) or {}, day)
                if close is None:
                    return {"status": "insufficient_data",
                            "reason": f"baseline_eod_missing:{fill['code']}:{day}"}
                market += Decimal(str(close)) * fill["qty"]
        daily[day] = float(daily_cash + market)
    return {"return": base_return, "final_equity": float(final_equity), "turnover": turnover,
            "daily": daily, "fills": fills, "status": "complete"}


def run_delayed_experiment(root: Path, pool_rows, hist_equity, hist_trades,
                           trading_days, outcome_map, overlay_root=None):
    hist_dates = sorted({r["date"] for r in pool_rows})
    with (root / HIST_RUN_REL / "daily_data_audit.csv").open(
            encoding="utf-8-sig", newline="") as f:
        hist_audit = {r["date"]: r for r in csv.DictReader(f)}
    eligible_dates = sorted([d for d, r in hist_audit.items() if r.get("status") == "eligible"])
    rows_out = []
    cohort_rows = []
    summary = {}
    for variant, window_label in (("10:30", "delayed_1030_main"), ("10:15", "delayed_1015_sensitivity")):
        pair_day_rows = []
        pair_return_rows = []
        for date in eligible_dates:
            selected = _baseline_selected(pool_rows, date)
            if not selected:
                continue
            # 读取候选 outcome map 仅用于 baseline low MFE/pop 诊断
            selected_payloads = {}
            confirmed = []
            skipped = []
            data_problems = []
            for r in selected:
                code = str(r["code"])
                raw_payload = _load_minute_payload(root, code, overlay_root)
                selected_payloads[code] = raw_payload
                dp = _daily_path(root, code)
                daily_payload = _load_json(dp) if dp.exists() else {}
                res = _confirm_delayed(r, root, raw_payload, daily_payload, date, variant)
                base_out = outcome_map.get((date, code)) or {}
                base_label = {
                    "low_mfe": _bool(base_out.get("low_mfe")),
                    "pop_label": _bool(base_out.get("pop_label")),
                    "sl5_label": _bool(base_out.get("sl5_label")),
                    "hit_2pct_before_exit": _bool(base_out.get("hit_2pct_before_exit")),
                    "frozen_net_return": _num(base_out.get("frozen_net_return")),
                    "mfe_until_frozen_exit": _num(base_out.get("mfe_until_frozen_exit")),
                }
                if not res.get("data_ok"):
                    data_problems.extend(res.get("reasons") or ["confirm_data_missing"])
                    continue
                if res.get("ok"):
                    confirmed.append((r, res))
                else:
                    skipped.append((r, res))
                rows_out.append({
                    "entry_date": date, "variant": variant, "code": code,
                    "rank": r.get("selection_rank"), "baseline_selected": True,
                    "confirmed": bool(res.get("ok")),
                    "baseline_entry_price": r.get("entry_price"),
                    "delayed_entry_price": res.get("entry_price"),
                    "price_change_pct": ((res.get("entry_price") / r.get("entry_price") - 1.0) * 100.0
                                         if res.get("entry_price") and r.get("entry_price") else None),
                    "confirm_reason": res.get("reason") or "",
                    "baseline_low_mfe": base_label.get("low_mfe"),
                    "baseline_pop": base_label.get("pop_label"),
                    "baseline_sl5": base_label.get("sl5_label"),
                    "baseline_hit2": base_label.get("hit_2pct_before_exit"),
                    "baseline_frozen_net_return": base_label.get("frozen_net_return"),
                    "delayed_qty": None, "delayed_exit_date": None,
                    "delayed_exit_reason": None, "delayed_net_return_pct": None,
                    "delayed_low_mfe": None, "delayed_pop": None, "delayed_sl5": None,
                    "status": "confirmed" if res.get("ok") else "skipped_no_trade",
                    "reasons": res.get("reason") or "",
                })
            if data_problems:
                cohort_rows.append({"entry_date": date, "variant": variant,
                                    "status": "insufficient_data",
                                    "reasons": sorted(set(data_problems)),
                                    "baseline_return": None, "delayed_return": None,
                                    "delta": None, "original_entries": len(selected),
                                    "confirmed_entries": len(confirmed),
                                    "skipped_entries": len(skipped)})
                continue
            # delayed allocation / replay
            conf_rows = []
            for r, res in confirmed:
                rr = dict(r)
                rr["entry_price"] = res["entry_price"]
                rr["entry_bar"] = res["entry_bar"]
                rr["entry_price_source"] = f"confirm_{variant}_close"
                conf_rows.append(rr)
            if conf_rows:
                entries, cash_after = H._w50().allocate_entries(
                    conf_rows, STARTING_CASH, single_budget=SINGLE_BUDGET,
                    daily_budget=DAILY_BUDGET, cash_headroom=CASH_HEADROOM)
            else:
                entries, cash_after = [], STARTING_CASH
            delayed_trades = []
            delayed_bad = []
            for e in entries:
                if e.get("entry_status") == "filled" and int(e.get("qty") or 0) > 0:
                    mp_payload = _load_minute_payload(root, str(e["code"]), overlay_root)
                    dp_payload = _load_json(_daily_path(root, str(e["code"])))
                    acc = _raw_access(root, str(e["code"]), mp_payload, dp_payload, SIM_TIME)
                    tr = H.replay_trade_historical(e, acc, trading_days, temp=TEMP)
                    delayed_trades.append(tr)
                    if tr.get("round_trip_status") == "not_run/insufficient_data":
                        delayed_bad.append(f"{e['code']}:" + "|".join(tr.get("reasons") or []))
                    if tr.get("round_trip_status") == "closed_data_complete":
                        path = compute_path_labels(
                            acc, str(e["code"]), date, float(e["entry_price"]),
                            str(tr["exit_date"]), str(tr["exit_reason"]), entry_clock=variant)
                        for prow in rows_out:
                            if (prow["entry_date"] == date and prow["variant"] == variant
                                    and str(prow["code"]) == str(e["code"])):
                                prow.update({
                                    "delayed_qty": e.get("qty"),
                                    "delayed_exit_date": tr.get("exit_date"),
                                    "delayed_exit_reason": tr.get("exit_reason"),
                                    "delayed_net_return_pct": tr.get("net_return_pct"),
                                    "delayed_low_mfe": path.get("low_mfe"),
                                    "delayed_pop": tr.get("exit_reason") == "pop_sell",
                                    "delayed_sl5": tr.get("exit_reason") == "sl5_deep",
                                    "delayed_mfe": path.get("mfe_until_frozen_exit"),
                                })
                else:
                    tr = dict(e)
                    tr.update({"round_trip_status": "not_applicable/no_fill",
                               "exit_date": None, "exit_reason": None, "exit_price": None,
                               "cash_proceeds": None, "net_pnl": None,
                               "net_return_pct": None,
                               "reasons": ["entry_not_filled:" + str(e.get("entry_status"))]})
                    delayed_trades.append(tr)
            if delayed_bad:
                cohort_rows.append({"entry_date": date, "variant": variant,
                                    "status": "insufficient_data",
                                    "reasons": sorted(set(delayed_bad)),
                                    "baseline_return": None, "delayed_return": None,
                                    "delta": None, "original_entries": len(selected),
                                    "confirmed_entries": len(confirmed),
                                    "skipped_entries": len(skipped)})
                continue
            del_equity = H.build_cohort_equity(date, f"delayed_{variant}", STARTING_CASH,
                                               entries, delayed_trades, trading_days, SIM_TIME)
            base_uniform = None
            if overlay_root is not None:
                base_uniform = _uniform_overlay_baseline(
                    date, selected, outcome_map, trading_days, selected_payloads)
                if base_uniform.get("status") != "complete":
                    cohort_rows.append({"entry_date": date, "variant": variant,
                                        "status": "insufficient_data",
                                        "reasons": [base_uniform.get("reason") or "baseline_uniform_failed"],
                                        "baseline_return": None, "delayed_return": None,
                                        "delta": None, "original_entries": len(selected),
                                        "confirmed_entries": len(confirmed),
                                        "skipped_entries": len(skipped)})
                    continue
                base_eq = [{"date": d, "total_equity": v}
                           for d, v in sorted(base_uniform["daily"].items())]
                base_last = {"total_equity": base_uniform["final_equity"]}
                base_ret = base_uniform["return"]
                base_notional = float(base_uniform["turnover"])
                baseline_mode = "uniform_overlay"
            else:
                base_eq = hist_equity.get((date, "gap_descending")) or []
                base_last = base_eq[-1] if base_eq else {}
                base_ret = (float(base_last.get("total_equity")) / STARTING_CASH - 1.0
                            if base_last.get("total_equity") is not None else None)
                base_trades_day = [t for t in hist_trades
                                   if t.get("entry_date") == date
                                   and t.get("arm") == "gap_descending"
                                   and t.get("round_trip_status") == "closed_data_complete"]
                base_notional = sum((_num(t.get("buy_notional")) or 0.0)
                                    + (_num(t.get("sell_notional")) or 0.0)
                                    for t in base_trades_day)
                baseline_mode = "hist005_cache"
            del_last = del_equity[-1] if del_equity else {}
            del_ret = (float(del_last.get("total_equity")) / STARTING_CASH - 1.0
                       if del_last.get("total_equity") is not None else None)
            if base_ret is None or del_ret is None or del_last.get("status") != "complete":
                cohort_rows.append({"entry_date": date, "variant": variant,
                                    "status": "insufficient_data",
                                    "reasons": ["cohort_equity_not_complete"],
                                    "baseline_return": base_ret, "delayed_return": del_ret,
                                    "delta": None, "original_entries": len(selected),
                                    "confirmed_entries": len(confirmed),
                                    "skipped_entries": len(skipped)})
                continue
            delta = del_ret - base_ret
            # 成本情景：在原冻结成本之上，对基线与延迟臂成交名义额各加 10bp/20bp 每侧
            del_notional = sum((_num(t.get("buy_notional")) or 0.0)
                               + (_num(t.get("sell_notional")) or 0.0)
                               for t in delayed_trades
                               if t.get("round_trip_status") == "closed_data_complete")
            base_total_equity = float(base_last.get("total_equity"))
            del_total_equity = float(del_last.get("total_equity"))
            cost_scen = {}
            for cost in (0.001, 0.002):
                b_adj = (base_total_equity - base_notional * cost) / STARTING_CASH - 1.0
                d_adj = (del_total_equity - del_notional * cost) / STARTING_CASH - 1.0
                cost_scen[cost] = d_adj - b_adj
            # 逐日权益差
            base_dates = [str(r.get("date")) for r in base_eq if r.get("total_equity") is not None]
            del_by_date = {str(r.get("date")): r for r in del_equity}
            dates = sorted(set(base_dates) | set(del_by_date))
            # baseline 提前退出后 carry forward，delayed 同理
            def carry(rows_map, dates_):
                last = None
                out = []
                for d in dates_:
                    if d in rows_map and rows_map[d].get("total_equity") is not None:
                        last = float(rows_map[d]["total_equity"])
                    out.append(last)
                return out
            asc_map = {str(r["date"]): r for r in base_eq}
            base_vals = carry(asc_map, dates)
            del_vals = carry(del_by_date, dates)
            day_deltas = []
            for d, bv, dv in zip(dates, base_vals, del_vals):
                if bv is not None and dv is not None:
                    day_deltas.append({"date": d, "baseline_return": bv / STARTING_CASH - 1.0,
                                       "delayed_return": dv / STARTING_CASH - 1.0,
                                       "delta_day": dv / STARTING_CASH - bv / STARTING_CASH})
            pair_day_rows.append({
                "entry_date": date, "variant": variant,
                "original_entries": len(selected),
                "confirmed_entries": len(confirmed),
                "skipped_entries": len(skipped),
                "baseline_return": base_ret, "delayed_return": del_ret,
                "baseline_mode": baseline_mode,
                "delta_final": delta,
                "delta_10bp": cost_scen[0.001], "delta_20bp": cost_scen[0.002],
                "worst_day_delta": min((x["delta_day"] for x in day_deltas), default=None),
                "avg_price_change_pct": _mean([
                    (r["delayed_entry_price"] / r["baseline_entry_price"] - 1.0) * 100.0
                    for r in rows_out if r["entry_date"] == date and r["variant"] == variant
                    and r["confirmed"] and _num(r["delayed_entry_price"]) and _num(r["baseline_entry_price"])]),
                "baseline_low_mfe": sum(1 for r in rows_out if r["entry_date"] == date
                                        and r["variant"] == variant and r.get("baseline_low_mfe") is True),
                "delayed_low_mfe_entered": sum(1 for r in rows_out if r["entry_date"] == date
                                               and r["variant"] == variant and r["confirmed"]
                                               and r.get("delayed_low_mfe") is True),
                "baseline_pop": sum(1 for r in rows_out if r["entry_date"] == date
                                    and r["variant"] == variant and r.get("baseline_pop") is True),
                "delayed_pop_entered": sum(1 for r in rows_out if r["entry_date"] == date
                                           and r["variant"] == variant and r["confirmed"]
                                           and r.get("delayed_pop") is True),
                "skipped_baseline_pop": sum(1 for r in rows_out if r["entry_date"] == date
                                            and r["variant"] == variant and not r["confirmed"]
                                            and r.get("baseline_pop") is True),
                "baseline_sl5": sum(1 for r in rows_out if r["entry_date"] == date
                                    and r["variant"] == variant and r.get("baseline_sl5") is True),
                "delayed_sl5_entered": sum(1 for r in rows_out if r["entry_date"] == date
                                           and r["variant"] == variant and r["confirmed"]
                                           and r.get("delayed_sl5") is True),
                "day_deltas": day_deltas,
            })
            cohort_rows.append({"entry_date": date, "variant": variant,
                                "status": "eligible", "reasons": [],
                                "baseline_mode": baseline_mode,
                                "baseline_return": base_ret, "delayed_return": del_ret,
                                "delta": delta, "original_entries": len(selected),
                                "confirmed_entries": len(confirmed),
                                "skipped_entries": len(skipped)})
        status_by_date = {r["entry_date"]: r["status"] for r in cohort_rows
                          if r["variant"] == variant}
        paired_dates = {r["entry_date"] for r in pair_day_rows}
        for r in rows_out:
            if r["variant"] == variant:
                r["cohort_day_status"] = status_by_date.get(r["entry_date"], "")
                r["in_paired_stats"] = r["entry_date"] in paired_dates
        paired_confirmed = [r for r in rows_out
                            if r["variant"] == variant
                            and r["entry_date"] in paired_dates
                            and r["confirmed"]
                            and _num(r.get("price_change_pct")) is not None]
        weighted_price_change = _mean([_num(r["price_change_pct"]) for r in paired_confirmed])
        day_equal_price_change = _mean([r["avg_price_change_pct"] for r in pair_day_rows])
        deltas = [r["delta_final"] for r in pair_day_rows]
        summary[variant] = {
            "window": window_label,
            "baseline_mode": ("uniform_overlay" if overlay_root is not None else "hist005_cache"),
            "both_arms_same_source": bool(overlay_root is not None),
            "paired_days": len(pair_day_rows),
            "original_entries": sum(r["original_entries"] for r in pair_day_rows),
            "confirmed_entries": sum(r["confirmed_entries"] for r in pair_day_rows),
            "skipped_entries": sum(r["skipped_entries"] for r in pair_day_rows),
            "insufficient_days": sum(1 for r in cohort_rows if r["variant"] == variant
                                     and r["status"] == "insufficient_data"),
            "mean_delta_final": _mean(deltas),
            "median_delta_final": _median(deltas),
            "paired_t": _paired_t(deltas),
            "mean_delta_10bp": _mean([r["delta_10bp"] for r in pair_day_rows]),
            "mean_delta_20bp": _mean([r["delta_20bp"] for r in pair_day_rows]),
            "worst_day_delta": min((d["delta_day"] for r in pair_day_rows for d in r["day_deltas"]),
                                   default=None),
            "mean_avg_price_change_pct": day_equal_price_change,
            "day_equal_weight_avg_price_change_pct": day_equal_price_change,
            "confirm_count_weighted_avg_price_change_pct": weighted_price_change,
            "confirm_price_change_n": len(paired_confirmed),
            "baseline_low_mfe": sum(r["baseline_low_mfe"] for r in pair_day_rows),
            "delayed_low_mfe_entered": sum(r["delayed_low_mfe_entered"] for r in pair_day_rows),
            "baseline_pop": sum(r["baseline_pop"] for r in pair_day_rows),
            "delayed_pop_entered": sum(r["delayed_pop_entered"] for r in pair_day_rows),
            "skipped_baseline_pop": sum(r["skipped_baseline_pop"] for r in pair_day_rows),
            "baseline_sl5": sum(r["baseline_sl5"] for r in pair_day_rows),
            "delayed_sl5_entered": sum(r["delayed_sl5_entered"] for r in pair_day_rows),
            "time_blocks": {
                name: {
                    "days": sum(1 for r in pair_day_rows if start <= r["entry_date"] <= end),
                    "mean_delta": _mean([r["delta_final"] for r in pair_day_rows
                                         if start <= r["entry_date"] <= end]),
                } for name, start, end in BLOCKS},
            "excl_max_delta_mean": _mean(sorted(deltas)[:-1]) if len(deltas) > 1 else (0.0 if deltas else None),
            "cohorts": pair_day_rows,
        }
    return rows_out, cohort_rows, summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", default=None)
    ap.add_argument("--simulation-time", default=SIM_TIME)
    ap.add_argument("--minute-overlay", default=None,
                    help="可选研究修复分钟目录（只补缺失/非法棒，不改原缓存）")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    out = Path(args.out).resolve() if args.out else (root / OUT_REL)
    out.mkdir(parents=True, exist_ok=True)
    overlay_root = Path(args.minute_overlay).resolve() if args.minute_overlay else None

    pool_rows, hist_dates, all_dates, hist_audit = _load_pool_rows(root)
    # Step 1 candidate panel / outcomes
    candidates = []
    by_code = defaultdict(list)
    for r in pool_rows:
        code = str(r["code"])
        by_code[code].append(r)
    trading_days = parse_trading_days(root, args.simulation_time)
    # board median inputs
    for code in sorted(by_code):
        minute_payload = _load_minute_payload(root, code, overlay_root)
        dp = _daily_path(root, code)
        daily_payload = _load_json(dp) if dp.exists() else {}
        for row in by_code[code]:
            date = str(row["date"])
            feat_access = _raw_access(root, code, minute_payload, daily_payload,
                                       f"{date} 10:00:00")
            base = compute_base_features(row, feat_access, trading_days)
            outcome = compute_candidate_outcome(row, root, minute_payload, daily_payload,
                                                trading_days, args.simulation_time)
            rec = dict(row)
            rec.update(base)
            rec.update(outcome)
            # candidate panel fields
            rec["is_selected_asc"] = None
            rec["is_selected_desc"] = None
            candidates.append(rec)
    # board median/breadth per date/board
    board_groups = defaultdict(list)
    for r in candidates:
        if r.get("morning_return") is not None:
            board_groups[(r["date"], str(r.get("board") or ""))].append(r)
    board_stats = {}
    for key, rs in board_groups.items():
        vals = [r["morning_return"] for r in rs]
        board_stats[key] = {
            "n": len(vals), "median": _median(vals),
            "breadth": sum(1 for v in vals if v > 0) / len(vals) if vals else None,
        }
    for r in candidates:
        key = (r["date"], str(r.get("board") or ""))
        bs = board_stats.get(key)
        mr = r.get("morning_return")
        if bs and bs["n"] >= 2 and mr is not None and bs["median"] is not None:
            r["rel_to_board"] = mr - bs["median"]
            r["board_morning_median"] = bs["median"]
            r["board_morning_breadth"] = bs["breadth"]
        else:
            r["rel_to_board"] = None
            r["board_morning_median"] = None
            r["board_morning_breadth"] = None
            if mr is not None:
                r.setdefault("feature_reasons", []).append("board_group_lt2")
    # candidate/outcome panels
    cand_fields = ["date", "code", "name", "board", "gap", "entry_price", "prev_close",
                   "ma20", "dev20", "entry_price_source", "entry_open_source",
                   "hist_date_status",
                   "morning_return", "late_momentum_15m", "range_position_30m",
                   "upper_shadow_30m", "vwap_deviation", "volume_confirm",
                   "rel_to_board", "board_morning_median", "board_morning_breadth",
                   "feature_reasons"]
    out_fields = ["date", "code", "name", "board", "outcome_status", "exit_date",
                  "exit_reason", "exit_price", "frozen_net_return",
                  "mfe_until_frozen_exit", "mae_until_frozen_exit", "low_mfe",
                  "hit_2pct_before_exit", "pop_label", "sl5_label",
                  "time_to_first_2pct", "entry_to_exit_days", "outcome_reasons"]
    _write_csv(out / "candidate_panel.csv", cand_fields, candidates)
    _write_csv(out / "outcome_panel.csv", out_fields, candidates)
    # coverage by date
    by_date = defaultdict(list)
    for r in candidates:
        by_date[r["date"]].append(r)
    cov_rows = []
    board_events = H.load_board_filter_events(root / "t_io" / "logs" / "auto_backtrace.jsonl")
    pit_audits = {}
    for date in sorted(set(all_dates) | set(hist_dates)):
        rs = by_date.get(date, [])
        labeled = [r for r in rs if r.get("outcome_status") == "closed_data_complete"
                   and r.get("low_mfe") is not None]
        missing = Counter()
        for r in rs:
            if r.get("outcome_status") != "closed_data_complete":
                for why in (r.get("outcome_reasons") or ["unknown"]):
                    missing[str(why).split(":")[0]] += 1
        hist_row = hist_audit.get(date) or {}
        if not rs:
            pit = {"status": "not_applicable_zero_candidates", "reasons": [], "qualified_n": 0,
                   "pool_codes": []}
        else:
            pit = _archive_pit_audit(root, date, board_events)
            if (pit.get("status") == "eligible_pending_outcomes"
                    and sorted(str(r.get("code")) for r in rs) != pit.get("pool_codes")):
                pit = dict(pit)
                pit["status"] = "insufficient_data"
                pit["reasons"] = list(pit.get("reasons") or []) + ["qualified_pool_set_mismatch"]
        pit_audits[date] = pit
        label_complete = bool(rs) and len(labeled) == len(rs)
        strict_complete = bool(label_complete and pit.get("status") == "eligible_pending_outcomes"
                               and int(pit.get("qualified_n") or 0) == len(rs))
        strict_reason = ""
        if label_complete and not strict_complete:
            strict_reason = str(pit.get("reasons") or pit.get("status") or "upstream_pit_not_eligible")
        cov_rows.append({
            "date": date,
            "hist_date_status": hist_row.get("status"),
            "pit_archive_status": pit.get("status"),
            "pit_archive_reasons": pit.get("reasons"),
            "archive_qualified_n": pit.get("qualified_n"),
            "candidate_n": len(rs), "labeled_n": len(labeled),
            "complete_day": label_complete,
            "strict_pit_complete_day": strict_complete,
            "strict_pit_exclusion_reason": strict_reason,
            "outcome_missing_n": len(rs) - len(labeled),
            "missing_reasons": dict(missing.most_common(8)),
            "morning_feature_n": sum(1 for r in rs if r.get("morning_return") is not None),
            "volume_confirm_n": sum(1 for r in rs if r.get("volume_confirm") is not None),
            "rel_to_board_n": sum(1 for r in rs if r.get("rel_to_board") is not None),
        })
    _write_csv(out / "coverage_by_date.csv", [
        "date", "hist_date_status", "pit_archive_status", "pit_archive_reasons",
        "archive_qualified_n", "candidate_n", "labeled_n", "complete_day",
        "strict_pit_complete_day", "strict_pit_exclusion_reason",
        "outcome_missing_n", "missing_reasons", "morning_feature_n",
        "volume_confirm_n", "rel_to_board_n"], cov_rows)
    complete_days = [r["date"] for r in cov_rows if r["complete_day"]]
    strict_complete_days = [r["date"] for r in cov_rows if r["strict_pit_complete_day"]]
    strict_excluded = [{"date": r["date"],
                        "reason": r["strict_pit_exclusion_reason"]}
                       for r in cov_rows if r["complete_day"] and not r["strict_pit_complete_day"]]
    coverage_summary = {
        "candidate_dates": len(cov_rows),
        "candidate_rows": len(candidates),
        "outcome_labeled_rows": sum(r["labeled_n"] for r in cov_rows),
        "outcome_labeled_rate": (sum(r["labeled_n"] for r in cov_rows) / len(candidates)) if candidates else None,
        "label_complete_days": len(complete_days),
        "label_complete_day_dates": complete_days,
        "complete_days": len(complete_days),
        "complete_day_dates": complete_days,
        "strict_pit_complete_days": len(strict_complete_days),
        "strict_pit_complete_day_dates": strict_complete_days,
        "strict_pit_excluded_label_complete_dates": strict_excluded,
        "main_sample_status": ("strict_pit_complete_days_ge_20" if len(strict_complete_days) >= 20
                               else "coverage_only_lt_20_strict_pit_complete_days"),
        "missing_status_counts": dict(Counter(r.get("outcome_status") for r in candidates)),
        "missing_reason_counts": dict(Counter(
            str(why).split(":")[0] for r in candidates
            if r.get("outcome_status") != "closed_data_complete"
            for why in (r.get("outcome_reasons") or ["unknown"])).most_common(20)),
        "note": ("候选级辅助样本可用于覆盖与假设观察；正式主样本必须同时满足上游PIT审计eligible与"
                 "当日全部reason=ok候选必要标签闭合。标签完整日=%d，严格PIT完整日=%d；"
                 "不足20时不做正式因子有效性结论。" % (len(complete_days), len(strict_complete_days))),
    }
    _write_json(out / "coverage_summary.json", coverage_summary)
    # factor registry / analysis
    labeled = [r for r in candidates if r.get("low_mfe") is not None]
    factor_rows = []
    factor_objs = {}
    experiments = []
    code_hash = _sha256_file(Path(__file__).resolve())
    manifest_hash = _sha256_file(root / HIST_RUN_REL / "run_manifest.json")
    pool_files = sorted((root / HIST_RUN_REL / "qualified_pool").glob("*.csv"))
    ph = hashlib.sha256()
    for pf in pool_files:
        ph.update(pf.name.encode("utf-8"))
        ph.update((_sha256_file(pf) or "").encode("utf-8"))
    pool_manifest_hash = ph.hexdigest()
    overlay_manifest_hash = (
        _sha256_file(_overlay_manifest_path(overlay_root)) if overlay_root else None)
    # Step 0 冻结输入清单与哈希
    input_manifest = {
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "hist_run": str(HIST_RUN_REL).replace("\\", "/"),
        "hist_manifest_sha256": manifest_hash,
        "hist_config_sha256": _sha256_file(root / HIST_RUN_REL / "config.json"),
        "qualified_pool_files": len(pool_files),
        "qualified_pool_manifest_sha256": pool_manifest_hash,
        "script_sha256": code_hash,
        "minute_overlay": (str(overlay_root).replace("\\", "/") if overlay_root else None),
        "minute_overlay_manifest_sha256": overlay_manifest_hash,
        "simulation_time": args.simulation_time,
        "frozen": {"temp": TEMP, "top_n": TOP_N, "starting_cash": STARTING_CASH,
                   "single_budget": SINGLE_BUDGET, "daily_budget": DAILY_BUDGET,
                   "cash_headroom": CASH_HEADROOM, "blocks": [list(b) for b in BLOCKS]},
    }
    _write_json(out / "input_manifest.json", input_manifest)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    strict_set = set(strict_complete_days)
    main_panel = [r for r in candidates if r["date"] in strict_set]
    main_labeled = [r for r in labeled if r["date"] in strict_set]
    formal_scope = len(strict_complete_days) >= 20
    for factor, group, formula, hyp in FACTOR_REGISTRY:
        aux_valid = [r for r in labeled if r.get(factor) is not None
                     and math.isfinite(float(r.get(factor)))]
        aux_stats = compute_factor_stats(factor, group, candidates, aux_valid)
        main_valid = [r for r in main_labeled if r.get(factor) is not None
                      and math.isfinite(float(r.get(factor)))]
        main_stats = compute_factor_stats(factor, group, main_panel, main_valid)
        if formal_scope:
            stats = dict(main_stats)
            stats["analysis_scope"] = "strict_pit_main_sample"
            stats["auxiliary_valid_candidates"] = aux_stats.get("valid_candidates")
            stats["auxiliary_valid_dates"] = aux_stats.get("valid_dates")
            stats["auxiliary_low_mfe_good_median"] = aux_stats.get("low_mfe_good_median")
            stats["auxiliary_pop_good_median"] = aux_stats.get("pop_good_median")
            stats["strict_main_valid_candidates"] = main_stats.get("valid_candidates")
            stats["strict_main_valid_dates"] = main_stats.get("valid_dates")
            stable = bool(stats.get("direction_stable_exploratory"))
            pop_ok = (stats.get("pop_good_median") is not None
                      and stats.get("pop_good_median") >= 0)
            hit_ok = (stats.get("hit2_good_median") is not None
                      and stats.get("hit2_good_median") >= 0)
            stats["formal_screen_candidate"] = bool(stable and pop_ok and hit_ok)
            stats["formal_quality_checks"] = {
                "cross_block_and_excl_max": stable,
                "pop_not_worse": pop_ok,
                "hit2_not_worse": hit_ok,
                "cost_20bp": "NOT_TESTED_NO_FROZEN_VETO_RULE",
            }
            stats["status"] = "DISCOVERY_PROMISING" if stats["formal_screen_candidate"] else "DISCOVERY_NEGATIVE"
            stats["formal_status_reason"] = ("strict_main_screen_passed_cost_not_tested"
                                             if stats["formal_screen_candidate"]
                                             else "strict_main_screen_failed")
        else:
            stats = dict(aux_stats)
            stats["analysis_scope"] = "candidate_auxiliary_only"
            stats["strict_main_valid_candidates"] = main_stats.get("valid_candidates")
            stats["strict_main_valid_dates"] = main_stats.get("valid_dates")
            stats["auxiliary_valid_candidates"] = aux_stats.get("valid_candidates")
            stats["auxiliary_valid_dates"] = aux_stats.get("valid_dates")
            stats["auxiliary_low_mfe_good_median"] = aux_stats.get("low_mfe_good_median")
            stats["auxiliary_pop_good_median"] = aux_stats.get("pop_good_median")
            stats["strict_main_low_mfe_good_median"] = main_stats.get("low_mfe_good_median")
            stats["strict_main_pop_good_median"] = main_stats.get("pop_good_median")
            stats["formal_screen_candidate"] = False
            stats["status"] = "BLOCKED_DATA"
            stats["formal_status_reason"] = "strict_pit_complete_days_lt_20_observation_only"
        stats["exploratory_direction_stable"] = bool(stats.get("direction_stable_exploratory"))
        factor_objs[factor] = stats
        factor_rows.append({k: v for k, v in stats.items() if k != "daily"})
        experiments.append({
            "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_A_{factor}",
            "hypothesis": hyp, "feature_or_rule": f"{factor}: {formula}",
            "window": "09:35-10:00", "threshold": "tercile_high_vs_low",
            "sample_start": min([r["date"] for r in candidates], default=None),
            "sample_end": max([r["date"] for r in candidates], default=None),
            "coverage": {"analysis_scope": stats.get("analysis_scope"),
                         "valid_candidates": stats.get("valid_candidates"),
                         "valid_dates": stats.get("valid_dates"),
                         "coverage_rate": stats.get("coverage_rate"),
                         "label_complete_days": len(complete_days),
                         "strict_pit_complete_days": len(strict_complete_days)},
            "result_status": stats.get("status"),
            "key_metrics": {k: v for k, v in stats.items() if k != "daily"},
            "code_sha256": code_hash, "input_manifest_sha256": manifest_hash,
            "created_at": now,
        })
    _write_csv(out / "factor_registry.csv", [
        "factor", "group", "formula", "hypothesis"], [
        {"factor": f, "group": g, "formula": fm, "hypothesis": h}
        for f, g, fm, h in FACTOR_REGISTRY])
    _write_csv(out / "factor_summary.csv", [
        "factor", "group", "valid_candidates", "valid_dates", "coverage_rate",
        "low_mfe_good_median", "low_mfe_direction_win_rate", "low_mfe_spread_median",
        "pop_good_median", "pop_direction_win_rate", "pop_spread_median",
        "hit2_good_median", "hit2_direction_win_rate", "sl5_good_median",
        "sl5_direction_win_rate", "median_low_mfe_rate_high", "median_low_mfe_rate_low",
        "median_pop_rate_high", "median_pop_rate_low", "median_hit2_rate_high",
        "median_hit2_rate_low", "median_sl5_rate_high", "median_sl5_rate_low",
        "promising_blocks", "excl_max_date_good_low_mfe_median",
        "direction_stable_exploratory", "exploratory_direction_stable",
        "analysis_scope", "strict_main_valid_candidates", "strict_main_valid_dates",
        "auxiliary_valid_candidates", "auxiliary_valid_dates",
        "auxiliary_low_mfe_good_median", "auxiliary_pop_good_median",
        "strict_main_low_mfe_good_median", "strict_main_pop_good_median",
        "formal_screen_candidate", "formal_quality_checks",
        "formal_status_reason", "status"], factor_rows)
    # C prior-EOD sector features explicitly blocked/unavailable (do not fabricate)
    sector_breadth = _load_json(root / "stock_hunter" / "data" / "sector_breadth.json")
    sb_days = sorted((sector_breadth.get("days") or {}).keys())
    sb_overlap = [d for d in sb_days if "2026-10-19" <= d <= "2026-12-17"]
    experiments.append({
        "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_C_prior_eod_sector",
        "hypothesis": "前一完整EOD板块排名/热度变化解释低MFE",
        "feature_or_rule": "prior_eod_sector_rank/heat_change/heat_age",
        "window": "EOD_previous_day", "threshold": None,
        "sample_start": "2026-10-19", "sample_end": "2026-12-17",
        "coverage": {"sector_breadth_days_overlap": len(sb_overlap),
                     "sample_dates": len((hist_audit or {})),
                     "sector_breadth_updated_at": sector_breadth.get("updated_at")},
        "result_status": "BLOCKED_DATA",
        "key_metrics": {"reason": "sector_breadth_file_ends_2026-11-27_and_taxonomy_not_reconciled_to_PIT_board",
                        "overlap_days": len(sb_overlap)},
        "code_sha256": code_hash, "input_manifest_sha256": manifest_hash,
        "created_at": now,
    })
    # B delayed entry
    hist_equity = _load_hist_equity(root)
    hist_trades = _load_hist_trades(root)
    outcome_map = {(r["date"], str(r["code"])): r for r in candidates}
    # reload outcome map from dict rows works with bools/numbers
    delayed_rows, delayed_cohorts, delayed_summary = run_delayed_experiment(
        root, pool_rows, hist_equity, hist_trades, trading_days, outcome_map, overlay_root)
    _write_csv(out / "delayed_entry_pairs.csv", [
        "entry_date", "variant", "code", "rank", "baseline_selected", "confirmed",
        "baseline_entry_price", "delayed_entry_price", "price_change_pct",
        "confirm_reason", "baseline_low_mfe", "baseline_pop", "baseline_sl5",
        "baseline_hit2", "baseline_frozen_net_return", "delayed_qty",
        "delayed_exit_date", "delayed_exit_reason", "delayed_net_return_pct",
        "delayed_low_mfe", "delayed_pop", "delayed_sl5", "delayed_mfe",
        "status", "reasons", "cohort_day_status", "in_paired_stats"], delayed_rows)
    _write_csv(out / "delayed_entry_cohorts.csv", [
        "entry_date", "variant", "status", "reasons", "baseline_return",
        "delayed_return", "delta", "original_entries", "confirmed_entries",
        "skipped_entries"], delayed_cohorts)
    for variant, label in (("10:30", "delayed_1030_main"), ("10:15", "delayed_1015_sensitivity")):
        s = delayed_summary.get(variant) or {}
        experiments.append({
            "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_B_{variant}",
            "hypothesis": "10:00假突破可用等待确认规避；确认入场价更差但低MFE减少后费后结果改善",
            "feature_or_rule": f"delayed_entry_{variant}: 10:00 baseline selected frozen; "
                               f"confirm {('10:05-10:30' if variant == '10:30' else '10:05-10:15')} "
                               "close>=10:00 close and >=visible VWAP; not one-price",
            "window": variant, "threshold": "close>=10:00close & close>=vwap",
            "sample_start": min([c.get("entry_date") for c in delayed_cohorts if c.get("variant") == variant and c.get("status") == "eligible"], default=None),
            "sample_end": max([c.get("entry_date") for c in delayed_cohorts if c.get("variant") == variant and c.get("status") == "eligible"], default=None),
            "coverage": {"paired_days": s.get("paired_days"),
                         "original_entries": s.get("original_entries"),
                         "confirmed_entries": s.get("confirmed_entries"),
                         "skipped_entries": s.get("skipped_entries"),
                         "insufficient_days": s.get("insufficient_days"),
                         "paired_days_lt_20_observation_only": bool((s.get("paired_days") or 0) < 20)},
            "result_status": "DISCOVERY_NEGATIVE",
            "key_metrics": {k: v for k, v in s.items() if k != "cohorts"},
            "code_sha256": code_hash, "input_manifest_sha256": manifest_hash,
            "created_at": now,
        })
    # D not launched if complete days <20 or A/C has no formal stable factor
    stable_factors = [f for f, st in factor_objs.items()
                      if st.get("analysis_scope") == "strict_pit_main_sample"
                      and st.get("formal_screen_candidate")]
    d_detail = ("NOT_STARTED_COMPLETE_DAYS_LT_20" if len(strict_complete_days) < 20
                else ("NOT_STARTED_NO_FORMAL_STABLE_AC_FACTOR" if not stable_factors
                      else "NOT_STARTED_PENDING_PREREG_AND_20BP_COST_RULE"))
    d_status = ("BLOCKED_DATA" if len(strict_complete_days) < 20
                else ("NOT_STARTED_NO_FORMAL_STABLE_AC_FACTOR" if not stable_factors
                      else "DISCOVERY_PROMISING"))
    experiments.append({
        "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_D_veto",
        "hypothesis": "最多两个入场前因子可减少低MFE/SL5且保留pop",
        "feature_or_rule": "low_mfe_veto_two_factor_placeholder",
        "window": "entry", "threshold": None,
        "sample_start": "2026-10-19", "sample_end": "2026-12-17",
        "coverage": {"label_complete_days": len(complete_days),
                     "strict_pit_complete_days": len(strict_complete_days),
                     "stable_factors_exploratory": stable_factors},
        "result_status": d_status,
        "key_metrics": {"reason": "完整日不足20或A/C无稳定跨时间方向，不启动D，避免硬造策略",
                        "detail": d_detail},
        "code_sha256": code_hash, "input_manifest_sha256": manifest_hash,
        "created_at": now,
    })
    # Coverage status and no nominations due complete days <20
    status_a = "BLOCKED_DATA" if len(strict_complete_days) < 20 else (
        "DISCOVERY_PROMISING" if any(st.get("status") == "DISCOVERY_PROMISING"
                                     for st in factor_objs.values())
        else "DISCOVERY_NEGATIVE")
    status_b = ("DISCOVERY_NEGATIVE"
                if any((delayed_summary.get(v) or {}).get("paired_days", 0) > 0
                       for v in ("10:30", "10:15")) else "BLOCKED_DATA")
    summary = {
        "schema": "osc-entry-quality-discovery.v1",
        "generated_at": now,
        "simulation_time": args.simulation_time,
        "hist_run": str(HIST_RUN_REL).replace("\\", "/"),
        "coverage_summary": coverage_summary,
        "complete_days": len(complete_days),
        "label_complete_days": len(complete_days),
        "strict_pit_complete_days": len(strict_complete_days),
        "strict_pit_complete_day_dates": strict_complete_days,
        "strict_pit_excluded_label_complete_dates": strict_excluded,
        "factor_count_tested": len(FACTOR_REGISTRY),
        "experiment_count": len(experiments),
        "factors": {k: {kk: vv for kk, vv in v.items() if kk != "daily"}
                    for k, v in factor_objs.items()},
        "status_A": status_a,
        "status_C": status_a if len(strict_complete_days) >= 20 else "BLOCKED_DATA",
        "status_C_prior_eod": "BLOCKED_DATA",
        "status_B": status_b,
        "status_D": d_status,
        "status_A_exploratory_note": (
            ("严格PIT主样本 %d 日（标签完整日 %d）：正式因子状态按 strict_pit_main_sample 口径输出；"
             "未达到 20bp 成本冻结规则前不启动 D。"
             % (len(strict_complete_days), len(complete_days)))
            if len(strict_complete_days) >= 20 else
            ("标签完整日 %d、严格PIT完整日 %d 均 < 20：仅候选级辅助样本观察；"
             "range_position_30m 探索性跨块/去最大日为正但不得称因子有效或提名。"
             % (len(complete_days), len(strict_complete_days)))),
        "status_B_exploratory_note": ("配对 %d 日、确认 %d 笔；pop 从 %d 流失到确认后 pop %d，"
                                      "费后均值 %.4f%%（t=%.3f），按 B 方向规则判 DISCOVERY_NEGATIVE；"
                                      "样本 <20 日仅探索观察。"
                                      % ((delayed_summary.get("10:30") or {}).get("paired_days", 0),
                                         (delayed_summary.get("10:30") or {}).get("confirmed_entries", 0),
                                         (delayed_summary.get("10:30") or {}).get("baseline_pop", 0),
                                         (delayed_summary.get("10:30") or {}).get("delayed_pop_entered", 0),
                                         100.0 * ((delayed_summary.get("10:30") or {}).get("mean_delta_final") or 0.0),
                                         (delayed_summary.get("10:30") or {}).get("paired_t") or 0.0)),
        "status_D_detail": d_detail,
        "minute_overlay": (str(overlay_root).replace("\\", "/") if overlay_root else None),
        "input_hashes": {
            "script_sha256": code_hash,
            "hist_manifest_sha256": manifest_hash,
            "hist_config_sha256": _sha256_file(root / HIST_RUN_REL / "config.json"),
            "qualified_pool_manifest_sha256": pool_manifest_hash,
            "hist_manifest_rel": str(HIST_RUN_REL / "run_manifest.json").replace("\\", "/"),
            "minute_overlay_manifest_sha256": overlay_manifest_hash,
        },
        "experiment_status_counts": dict(Counter(e.get("result_status") for e in experiments)),
        "delayed_summary": delayed_summary,
        "not_started_or_blocked": {
            "prior_eod_sector": "BLOCKED_DATA: sector_breadth.json ends 2026-11-27 and taxonomy not reconciled to PIT board; no heat age, no imputation",
            "D_low_mfe_veto": d_status if d_status == d_detail else (d_status + ": " + d_detail),
            "complex_sell_side": "NOT_AUTHORIZED_THIS_ROUND",
        },
        "nominations": [],
        "nomination_note": (
            ("标签完整日 %d、严格PIT完整日 %d 均 < 20，main_sample_status=%s；"
             "按任务书只输出覆盖报告与探索观察，不输出因子有效结论，不提名正式 challenger。"
             % (len(complete_days), len(strict_complete_days),
                coverage_summary.get("main_sample_status")))
            if len(strict_complete_days) < 20 else
            ("严格PIT完整日 %d、标签完整日 %d；正式因子结果按 strict_pit_main_sample 输出；"
             "未完成 20bp 成本冻结规则前 nominations 仍为空，不授权生产。"
             % (len(strict_complete_days), len(complete_days)))),
        "production_change_authorized": False,
        "research_only": True,
        "boundary": "探索性研究，不是生产改造或晋级；不构成生产放行或预期收益承诺。",
    }
    _write_json(out / "summary.json", summary)
    # append experiments.jsonl (all attempts, including blocked/not started)
    exp_path = out / "experiments.jsonl"
    with exp_path.open("a", encoding="utf-8") as f:
        for e in experiments:
            f.write(json.dumps(_json_safe(e), ensure_ascii=False, sort_keys=True,
                               allow_nan=False) + "\n")
    print(json.dumps({"out": str(out), "candidate_rows": len(candidates),
                      "label_complete_days": len(complete_days),
                      "strict_pit_complete_days": len(strict_complete_days),
                      "status_A": status_a, "status_B": status_b,
                      "status_C_prior_eod": "BLOCKED_DATA", "status_D": d_status,
                      "delayed": {v: {k: s.get(k) for k in ("paired_days", "original_entries",
                                                            "confirmed_entries", "skipped_entries",
                                                            "mean_delta_final", "paired_t")}
                                     for v, s in delayed_summary.items()}},
                     ensure_ascii=False, indent=2))
    return 0


def parse_trading_days(root: Path, sim_time: str):
    payload = _load_json(root / "t_io" / "cache" / "daily_kline" / "index_sh000001.json")
    cutoff = str(sim_time)[:10]
    return sorted({str(r.get("date"))[:10] for r in payload.get("rows") or []
                   if str(r.get("date") or "")[:10] <= cutoff})


if __name__ == "__main__":
    raise SystemExit(main())
