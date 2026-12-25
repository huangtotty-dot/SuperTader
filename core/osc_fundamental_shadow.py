# -*- coding: utf-8 -*-
"""OSC 高候选日基本面过滤 · 前向只读影子（owner 2026-12-22 批准）。

固定规则（不调参、不回填、不改生产）：
  · 样本起点：2026-12-23（自然交易日；之前日期拒绝，禁止历史回填）。
  · 每日 10:00 决策：读取当日 weak_strong_book/decision_{date}.json 的 reason=ok
    股票（问：当日 10:00 合格信号数 signal_n）。
  · 若 signal_n >= 8：
      - 用最新已公告（NOTICE_DATE <= 当日）的财务报告过滤；
      - 主观察臂 profit       = 净利润同比 > 0；
      - 并行臂   profit_margin = 净利润同比 > 0 且 销售毛利率 > 30%；
      - 过滤后仍按 gap 降序取 top4。
  · 若 signal_n < 8：两臂均沿用不过滤 baseline top4（低信号日不过滤）。
  · 次日结算：D+1 10:00 卖、D+1 早盘（09:35~10:00）+3% 目标限价
    （开盘已高按开盘价，否则触及目标按目标价，未触及回退 D+1 10:00 收盘）；
    收益扣买费 9.54bp + 卖费 59.54bp（与离线研究 W50 同口径）。
  · 入口价：D 10:00 5min 收盘（与离线研究同口径）；5min 缺棒时回退
    decision 隐含价 prev_close×(1+gap)，并留痕 source，不静默编造。

数据与边界：
  · 只读：t_io/state/weak_strong_book/{decision,prescreen}_{date}.json、
    t_io/cache/fundamental/eastmoney_yjbb/raw_*.json、日线交易日历；
    次日 5min 通过 core.market_data.http_pool.pooled_get 从东方财富公开 K 线接口读取
    （不复权；失败 pending，不写 0）。
  · 只写：t_io/validation/osc_fundamental_shadow/{records,marks,bars,summary.json}。
  · 不读 gateway、不下单、不写 fills/orders/positions/cash、不推飞书、不改生产参数。

用法：
  python -c "from core.osc_fundamental_shadow import record_and_settle; print(record_and_settle('2026-12-23'))"
  手工刷新财报缓存： python -c "from core.osc_fundamental_shadow import refresh_yjbb_period; print(refresh_yjbb_period('20261231'))"
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
START_DATE = "2026-12-23"
HIGH_SIGNAL_MIN = 8
TOP_N = 4
SLOTS = 4
TARGET_PCT = 0.03
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
SCHEMA = 1
VERSION = "osc-fundamental-shadow-v1"

OUT_REL = Path("t_io") / "validation" / "osc_fundamental_shadow"
FIN_REL = Path("t_io") / "cache" / "fundamental" / "eastmoney_yjbb"
STATE_REL = Path("t_io") / "state" / "weak_strong_book"
CAL_REL = Path("t_io") / "cache" / "daily_kline" / "index_sh000001.json"

ASSET_ARMS = ("baseline", "profit", "profit_margin")
OBS_ARMS = ("profit", "profit_margin")
MEASURES = ("d1_1000", "m_target_3")
D1_CLOCKS = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")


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
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1, allow_nan=False),
                   encoding="utf-8")
    os.replace(tmp, path)


def out_dir(root=ROOT):
    return Path(root) / OUT_REL


def trading_days(root=ROOT):
    payload = _read_json(Path(root) / CAL_REL, {}) or {}
    return sorted({str(r.get("date"))[:10] for r in (payload.get("rows") or [])
                   if isinstance(r, dict) and r.get("date")})


def _norm_code(code):
    s = str(code or "").strip()
    if s.endswith(".SH") or s.endswith(".SZ"):
        s = s[:6]
    return s.zfill(6) if s.isdigit() else s


def _quarter_of(period_date):
    try:
        m = int(str(period_date)[5:7])
    except Exception:
        return 4
    return max(1, min(4, (m + 2) // 3))


def load_fin_panel(as_of, root=ROOT, fin_dir=None):
    """严格 PIT：只取 NOTICE_DATE <= as_of 的最近一期报告。

    返回 (panel, info)；panel[code] = {period, notice_date, report_date,
    profit_yoy, gross_margin, roe_ann, roe_ytd, eps, bps, ...}。
    文件支持 raw_YYYYMMDD.json（东财 RPT_LICO_FN_CPD raw 行）与 yjbb_YYYYMMDD.csv。
    """
    day = str(as_of)[:10]
    base = Path(fin_dir) if fin_dir is not None else Path(root) / FIN_REL
    files = sorted(base.glob("raw_*.json")) + sorted(base.glob("yjbb_*.csv"))
    chosen = {}
    period_counts = {}
    errors = []
    for fp in files:
        try:
            if fp.suffix.lower() == ".json":
                payload = json.loads(fp.read_text(encoding="utf-8-sig"))
                rows = payload.get("rows") if isinstance(payload, dict) else []
                period = str(payload.get("period") or fp.stem.replace("raw_", "")) if isinstance(payload, dict) else fp.stem.replace("raw_", "")
                for r in rows or []:
                    code = _norm_code(r.get("SECURITY_CODE"))
                    if not code.isdigit() or len(code) != 6:
                        continue
                    notice = str(r.get("NOTICE_DATE") or "")[:10]
                    if not notice or notice > day:
                        continue
                    rd = str(r.get("REPORTDATE") or "")[:10]
                    q = _quarter_of(rd or period)
                    roe_ytd = _f(r.get("WEIGHTAVG_ROE"))
                    rec = {
                        "code": code, "period": period, "report_date": rd,
                        "notice_date": notice,
                        "eps": _f(r.get("BASIC_EPS")),
                        "roe_ytd": roe_ytd,
                        "roe_ann": (roe_ytd * 4.0 / q) if roe_ytd is not None else None,
                        "bps": _f(r.get("BPS")),
                        "ocf_ps": _f(r.get("MGJYXJJE")),
                        "gross_margin": _f(r.get("XSMLL")),
                        "rev_yoy": _f(r.get("YSTZ")),
                        "profit_yoy": _f(r.get("SJLTZ")),
                    }
                    key = (str(r.get("REPORTDATE") or period), str(r.get("NOTICE_DATE") or ""))
                    old = chosen.get(code)
                    if old is None or key >= old[0]:
                        chosen[code] = (key, rec)
            else:
                period = fp.stem.split("_")[-1]
                with fp.open(encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f):
                        code = _norm_code(r.get("股票代码"))
                        if not code.isdigit() or len(code) != 6:
                            continue
                        notice = str(r.get("最新公告日期") or "")[:10]
                        if not notice or notice > day:
                            continue
                        rd = f"{period[:4]}-{period[4:6]}-{period[6:]}"
                        q = _quarter_of(rd)
                        roe_ytd = _f(r.get("净资产收益率"))
                        rec = {
                            "code": code, "period": period, "report_date": rd,
                            "notice_date": notice,
                            "eps": _f(r.get("每股收益")),
                            "roe_ytd": roe_ytd,
                            "roe_ann": (roe_ytd * 4.0 / q) if roe_ytd is not None else None,
                            "bps": _f(r.get("每股净资产")),
                            "ocf_ps": _f(r.get("每股经营现金流量")),
                            "gross_margin": _f(r.get("销售毛利率")),
                            "rev_yoy": _f(r.get("营业总收入-同比增长")),
                            "profit_yoy": _f(r.get("净利润-同比增长")),
                        }
                        key = (period, notice)
                        old = chosen.get(code)
                        if old is None or key >= old[0]:
                            chosen[code] = (key, rec)
        except Exception as e:
            errors.append(f"{fp.name}:{type(e).__name__}:{str(e)[:120]}")
    panel = {}
    for code, (_key, rec) in chosen.items():
        panel[code] = rec
        p = rec.get("period") or "unknown"
        period_counts[p] = period_counts.get(p, 0) + 1
    info = {
        "status": "ok" if panel else "missing",
        "fin_dir": str(base), "files": len(files), "matched_all": len(panel),
        "period_counts": period_counts, "errors": errors, "as_of": day,
    }
    return panel, info


def _select_top4(stocks, with_fund=False):
    arr = []
    for s in stocks or []:
        gap = _f(s.get("gap"))
        if gap is None:
            continue
        item = {
            "code": _norm_code(s.get("code")),
            "name": str(s.get("name") or ""),
            "board": str(s.get("board") or ""),
            "gap": gap,
            "entry_price_ref": _round(_f(s.get("entry_price_ref") or s.get("entry_ref"))),
            "prev_close": _round(_f(s.get("prev_close"))),
        }
        if with_fund:
            for k in ("profit_yoy", "gross_margin", "roe_ann", "roe_ytd",
                      "fund_period", "fund_notice_date"):
                if k in s:
                    item[k] = s.get(k)
        arr.append(item)
    arr.sort(key=lambda x: (-x["gap"], x["code"]))
    return arr[:TOP_N]


def _round(v, nd=4):
    return round(v, nd) if v is not None else None


def _load_state_day(root, day):
    state = Path(root) / STATE_REL
    dec = _read_json(state / f"decision_{day}.json")
    pre = _read_json(state / f"prescreen_{day}.json")
    return dec, pre


def _input_hash(dec_path, pre_path):
    h = hashlib.sha256()
    for fp in (Path(dec_path), Path(pre_path)):
        try:
            h.update(fp.read_bytes())
        except Exception:
            h.update(b"<missing>")
    return h.hexdigest()


def build_record(as_of, root=ROOT, fin_dir=None):
    """纯本地构建当日冻结计划；不联网。返回 (record, write_info)。"""
    day = str(as_of or "")[:10]
    days = trading_days(root)
    if not days or day not in days:
        return {"status": "no_action", "reason": "not_trading_day", "as_of": day}, {"written": False}
    if day < START_DATE:
        return {"status": "not_started", "reason": "before_start_date",
                "as_of": day, "start_date": START_DATE}, {"written": False}

    out = out_dir(root)
    state = Path(root) / STATE_REL
    dec_path = state / f"decision_{day}.json"
    pre_path = state / f"prescreen_{day}.json"
    rec_path = out / "records" / f"{day}.json"
    input_hash = _input_hash(dec_path, pre_path)
    existing = _read_json(rec_path)
    if isinstance(existing, dict) and existing.get("input_hash") == input_hash:
        return existing, {"written": False, "idempotent": True}
    if isinstance(existing, dict):
        # records/ 是自然样本周期的冻结记录；晚到 decision/prescreen 只能形成
        # 新的 EOD 审计 revision，不能把 missing/旧 ok 记录改写成另一批样本。
        return existing, {"written": False, "natural_sample_frozen": True,
                          "late_input_observed": True,
                          "existing_input_hash": existing.get("input_hash"),
                          "observed_input_hash": input_hash}

    record = {
        "schema": SCHEMA, "version": VERSION, "date": day,
        "natural": True, "start_date": START_DATE,
        "high_signal_threshold": HIGH_SIGNAL_MIN,
        "recorded_at": _now(), "input_hash": input_hash,
        "decision_generated_at": None, "status": "ok",
        "signal_n": 0, "high_signal": False,
        "fund_data": {"status": "not_required_low_signal"},
        "arms": {a: {"applied": False, "filter": "none" if a == "baseline" else
                     ("profit_yoy>0" if a == "profit" else
                      "profit_yoy>0 AND gross_margin>30"),
                     "n_candidates": 0, "picks": []} for a in ASSET_ARMS},
        "warnings": [],
    }

    dec, pre = _load_state_day(root, day)
    if not isinstance(dec, dict):
        record["status"] = "missing_decision"
        record["warnings"].append("decision_file_missing")
        _atomic_write(rec_path, record)
        return record, {"written": True}
    if not isinstance(pre, dict):
        record["status"] = "missing_prescreen"
        record["warnings"].append("prescreen_file_missing")
        _atomic_write(rec_path, record)
        return record, {"written": True}

    gen = str(dec.get("generated_at") or "")
    record["decision_generated_at"] = gen
    try:
        dt = datetime.strptime(gen, "%Y-%m-%d %H:%M:%S")
        if dt.strftime("%Y-%m-%d") != day or not ("10:00:00" <= dt.strftime("%H:%M:%S") <= "10:30:00"):
            record["warnings"].append("decision_generated_at_outside_10am")
    except Exception:
        record["warnings"].append("decision_generated_at_invalid")
    if str(dec.get("date") or "") != day:
        record["warnings"].append("decision_date_mismatch")
    if str(dec.get("strategy") or "oversold_gap_confirm") != "oversold_gap_confirm":
        record["warnings"].append("decision_strategy_mismatch")

    stocks = dec.get("stocks") if isinstance(dec.get("stocks"), list) else []
    ok = [x for x in stocks if isinstance(x, dict) and x.get("reason") == "ok"]
    declared = (dec.get("funnel") or {}).get("n_tradable")
    if declared is not None and int(declared) != len(ok):
        record["warnings"].append(f"funnel_n_tradable_mismatch:{declared}!={len(ok)}")
    if any(w in record["warnings"] for w in ("decision_generated_at_invalid",
                                             "decision_date_mismatch",
                                             "decision_strategy_mismatch")):
        record["status"] = "invalid_decision"
        _atomic_write(rec_path, record)
        return record, {"written": True}
    if any(w.startswith("funnel_n_tradable_mismatch") for w in record["warnings"]):
        record["status"] = "invalid_decision_funnel"
        _atomic_write(rec_path, record)
        return record, {"written": True}

    candidates = pre.get("candidates") if isinstance(pre.get("candidates"), dict) else {}
    entries = []
    for x in ok:
        code = _norm_code(x.get("code"))
        if not code:
            continue
        gap = _f(x.get("gap"))
        if gap is None:
            record["warnings"].append(f"gap_missing:{code}")
            continue
        pre_rec = candidates.get(code) or {}
        pc = _f(pre_rec.get("prev_close"))
        entry_ref = (pc * (1.0 + gap)) if (pc and pc > 0) else None
        entries.append({
            "code": code, "name": str(x.get("name") or pre_rec.get("name") or ""),
            "board": str(x.get("board") or pre_rec.get("board") or ""),
            "gap": gap, "prev_close": pc, "entry_price_ref": entry_ref,
        })
    signal_n = len(entries)
    record["signal_n"] = signal_n
    record["high_signal"] = signal_n >= HIGH_SIGNAL_MIN
    baseline = _select_top4(entries)
    record["arms"]["baseline"] = {
        "applied": False, "filter": "none", "n_candidates": signal_n, "picks": baseline,
    }
    dpicks = [ _norm_code(p.get("code")) for p in (dec.get("picks") or []) if isinstance(p, dict)]
    record["baseline_matches_decision_picks"] = (set(x["code"] for x in baseline) == set(dpicks))
    if not record["high_signal"]:
        for a in OBS_ARMS:
            record["arms"][a] = {
                "applied": False, "filter": record["arms"][a]["filter"],
                "n_candidates": signal_n, "picks": baseline,
            }
        record["fund_data"] = {"status": "not_required_low_signal"}
        _atomic_write(rec_path, record)
        return record, {"written": True}

    panel, info = load_fin_panel(day, root=root, fin_dir=fin_dir)
    record["fund_data"] = info
    matched = sum(1 for e in entries if e["code"] in panel)
    record["fund_data"]["matched_candidates"] = matched
    record["fund_data"]["total_candidates"] = signal_n
    missing_codes = sorted(e["code"] for e in entries if e["code"] not in panel)
    record["fund_data"]["missing_candidates"] = missing_codes[:50]
    if not panel:
        record["status"] = "fund_data_missing"
        record["warnings"].append("fundamental_cache_empty")
        for a in OBS_ARMS:
            record["arms"][a]["applied"] = True
            record["arms"][a]["picks"] = None
        _atomic_write(rec_path, record)
        return record, {"written": True}

    enriched = []
    for e in entries:
        f = panel.get(e["code"]) or {}
        e2 = dict(e)
        e2.update({
            "profit_yoy": f.get("profit_yoy"),
            "gross_margin": f.get("gross_margin"),
            "roe_ann": f.get("roe_ann"),
            "roe_ytd": f.get("roe_ytd"),
            "fund_period": f.get("period"),
            "fund_notice_date": f.get("notice_date"),
        })
        enriched.append(e2)
    profit_sel = [e for e in enriched
                  if e.get("profit_yoy") is not None and e["profit_yoy"] > 0.0]
    pm_sel = [e for e in profit_sel
              if e.get("gross_margin") is not None and e["gross_margin"] > 30.0]
    record["fund_data"]["profit_pass_n"] = len(profit_sel)
    record["fund_data"]["profit_margin_pass_n"] = len(pm_sel)
    record["arms"]["profit"] = {
        "applied": True, "filter": "profit_yoy>0",
        "n_candidates": len(profit_sel),
        "picks": _select_top4(profit_sel, with_fund=True),
    }
    record["arms"]["profit_margin"] = {
        "applied": True, "filter": "profit_yoy>0 AND gross_margin>30",
        "n_candidates": len(pm_sel),
        "picks": _select_top4(pm_sel, with_fund=True),
    }
    _atomic_write(rec_path, record)
    return record, {"written": True}


def record_day(as_of, root=ROOT, fin_dir=None):
    rec, info = build_record(as_of, root=root, fin_dir=fin_dir)
    if rec.get("status") in ("no_action", "not_started"):
        return {"status": rec.get("status"), "as_of": str(as_of)[:10],
                "reason": rec.get("reason")}
    return {
        "status": rec.get("status"), "as_of": rec.get("date"),
        "signal_n": rec.get("signal_n"), "high_signal": rec.get("high_signal"),
        "fund_status": (rec.get("fund_data") or {}).get("status"),
        "arms": {a: len((rec.get("arms") or {}).get(a, {}).get("picks") or [])
                 for a in ASSET_ARMS},
        "written": bool(info.get("written")),
        "natural_sample_frozen": bool(info.get("natural_sample_frozen")),
        "late_input_observed": bool(info.get("late_input_observed")),
        "observed_input_hash": info.get("observed_input_hash"),
        "warnings": rec.get("warnings") or [],
    }


# ─────────────────────── 次日结算（只读 5min 外部行情） ───────────────────────

def _secid(code):
    c = _norm_code(code)
    return ("1." if c.startswith(("5", "6", "9")) else "0.") + c


def fetch_eastmoney_5min_diagnosed(code, d0, d1, timeout=8):
    """同一东财不复权请求；返回 bars 与可审计诊断，不吞掉失败阶段。"""
    from core.market_data.http_pool import pooled_get
    params = {
        "secid": _secid(code),
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": "5", "fqt": "0",
        "beg": str(d0).replace("-", ""), "end": str(d1).replace("-", ""),
        "lmt": "1000",
    }
    host = "push2his.eastmoney.com"
    path = "/api/qt/stock/kline/get?" + urllib.parse.urlencode(params)
    diag = {"source": "eastmoney_5min", "code": _norm_code(code), "d0": d0, "d1": d1,
            "adjustment": "fqt=0", "category": None, "request_status": "not_run",
            "error_type": None, "error": None, "response_sha256": None,
            "raw_count": 0, "parsed_count": 0, "date_range": None,
            "filtered_reasons": {}, "missing_required": {}, "raw_required": {}}
    try:
        txt = pooled_get(host, path, float(timeout),
                         {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"},
                         encoding="utf-8")
        diag["request_status"] = "ok"
        diag["response_sha256"] = hashlib.sha256(txt.encode("utf-8")).hexdigest()
    except Exception as exc:
        diag.update({"category": "network_error", "request_status": "failed",
                     "error_type": type(exc).__name__, "error": str(exc)[:300]})
        return {}, diag
    if not txt:
        diag["category"] = "response_empty"
        return {}, diag
    try:
        obj = json.loads(txt)
    except (ValueError, TypeError) as exc:
        diag.update({"category": "invalid_json", "error_type": type(exc).__name__,
                     "error": str(exc)[:300]})
        return {}, diag
    if not isinstance(obj, dict):
        diag["category"] = "response_structure_error"
        return {}, diag
    data = obj.get("data")
    if data is None:
        diag["category"] = "empty_data"
        return {}, diag
    if not isinstance(data, dict) or not isinstance(data.get("klines"), list):
        diag["category"] = "response_structure_error"
        return {}, diag
    klines = data["klines"]
    diag["raw_count"] = len(klines)
    if not klines:
        diag["category"] = "empty_klines"
        return {}, diag
    out = {}
    reasons = {"too_few_columns": 0, "invalid_timestamp": 0, "invalid_ohlc": 0}
    stamps = []
    raw_required = {day: set() for day in (d0, d1)}
    for line in klines:
        parts = str(line).split(",")
        stamp = parts[0] if parts else ""
        stamps.append(stamp)
        if len(parts) < 7:
            reasons["too_few_columns"] += 1
            continue
        if len(stamp) < 16:
            reasons["invalid_timestamp"] += 1
            continue
        day, hhmm = stamp[:10], stamp[11:16]
        if day in raw_required:
            raw_required[day].add(hhmm)
        o, c, h, l = _f(parts[1]), _f(parts[2]), _f(parts[3]), _f(parts[4])
        if None in (o, c, h, l) or min(o, c, h, l) <= 0:
            reasons["invalid_ohlc"] += 1
            continue
        out.setdefault(day, {})[hhmm] = {
            "open": o, "close": c, "high": h, "low": l,
            "volume": _f(parts[5]), "amount": _f(parts[6]),
        }
    diag.update({"parsed_count": sum(len(v) for v in out.values()),
                 "date_range": [min(stamps), max(stamps)] if stamps else None,
                 "filtered_reasons": reasons,
                 "raw_required": {day: {clock: clock in raw_required[day]
                                        for clock in (("10:00",) if day == d0 else D1_CLOCKS)}
                                  for day in (d0, d1)},
                 "missing_required": _missing_bar_clocks(out, d0, d1)})
    if not out:
        diag["category"] = "all_rows_invalid"
    elif diag["missing_required"][d1]:
        diag["category"] = "missing_required_bars"
    else:
        diag["category"] = "ok"
    return out, diag


def fetch_eastmoney_5min(code, d0, d1, timeout=8):
    """兼容旧调用：只返回 bars；结算主链使用带诊断的入口。"""
    bars, _ = fetch_eastmoney_5min_diagnosed(code, d0, d1, timeout=timeout)
    return bars


def _missing_bar_clocks(bars, d0, d1):
    """D+1 六棒是结算硬条件；D0 10:00 缺失单列，可走既有 decision_ref 回退。"""
    return {d0: [c for c in ("10:00",)
                 if not isinstance(((bars or {}).get(d0) or {}).get(c), dict)],
            d1: [c for c in D1_CLOCKS
                 if not isinstance(((bars or {}).get(d1) or {}).get(c), dict)]}


def _invalid_bar_fields(bars, d0, d1):
    """缓存也必须验证必要 OHLC，不能只看时间键存在。"""
    invalid = {}
    for day, clocks in ((d0, ("10:00",)), (d1, D1_CLOCKS)):
        for clock in clocks:
            bar = ((bars or {}).get(day) or {}).get(clock)
            if not isinstance(bar, dict):
                continue
            fields = [k for k in ("open", "close", "high", "low")
                      if _f(bar.get(k)) is None or _f(bar.get(k)) <= 0]
            if fields:
                invalid[f"{day} {clock}"] = fields
    return invalid


def _bars_complete_d1(bars, d1):
    day = (bars or {}).get(d1) or {}
    return all(isinstance(day.get(c), dict) for c in D1_CLOCKS)


def _bars_path(root, d0, code):
    return out_dir(root) / "bars" / d0 / f"{_norm_code(code)}.json"


def _get_bars(root, code, d0, d1, fetch_fn=None, diagnostics=None):
    fp = _bars_path(root, d0, code)
    cache_diag = {"path": str(fp), "status": "missing", "used": False, "error": None}
    cached = None
    if fp.exists():
        try:
            cached = json.loads(fp.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, TypeError) as exc:
            cache_diag.update({"status": "unreadable", "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    if isinstance(cached, dict):
        if cached.get("d0") != d0 or cached.get("d1") != d1:
            cache_diag["status"] = "range_mismatch"
        else:
            bars = cached.get("bars") or {}
            missing = _missing_bar_clocks(bars, d0, d1)
            invalid = _invalid_bar_fields(bars, d0, d1)
            if not missing[d1] and not invalid:
                cache_diag.update({"status": "complete", "used": True})
                if diagnostics is not None:
                    diagnostics.append({"code": _norm_code(code), "category": "ok",
                                        "source": "cache", "cache": cache_diag,
                                        "missing_required": missing, "invalid_bar_fields": invalid})
                return bars, "cache"
            cache_diag.update({"status": "invalid_bars" if invalid else "incomplete",
                               "missing_required": missing, "invalid_bar_fields": invalid})
    elif cached is not None:
        cache_diag["status"] = "invalid_payload"
    if fetch_fn is None:
        bars, fetch_diag = fetch_eastmoney_5min_diagnosed(code, d0, d1)
    else:
        fetch_diag = {"source": "injected_fetch", "code": _norm_code(code),
                      "d0": d0, "d1": d1, "category": None,
                      "error_type": None, "error": None}
        try:
            bars = fetch_fn(code, d0, d1) or {}
        except Exception as exc:
            bars = {}
            fetch_diag.update({"category": "fetch_error", "error_type": type(exc).__name__,
                               "error": str(exc)[:300]})
        if not isinstance(bars, dict):
            bars = {}
            fetch_diag["category"] = "invalid_fetch_payload"
        elif not bars and fetch_diag["category"] is None:
            fetch_diag["category"] = "empty_fetch_result"
        elif bars:
            fetch_diag["missing_required"] = _missing_bar_clocks(bars, d0, d1)
            fetch_diag["invalid_bar_fields"] = _invalid_bar_fields(bars, d0, d1)
            fetch_diag["category"] = ("invalid_bars" if fetch_diag["invalid_bar_fields"]
                                      else "missing_required_bars" if fetch_diag["missing_required"][d1]
                                      else "ok")
    fetch_diag["cache"] = cache_diag
    if isinstance(bars, dict) and bars:
        _atomic_write(fp, {"code": _norm_code(code), "d0": d0, "d1": d1,
                           "fetched_at": _now(), "source": "eastmoney_5min", "bars": bars})
    if diagnostics is not None:
        diagnostics.append(fetch_diag)
    return bars, "eastmoney_5min" if bars else "failed"


def _net_return(entry, exit_px):
    if entry is None or exit_px is None or entry <= 0 or exit_px <= 0:
        return None
    return exit_px / entry * (1.0 - FEE_SELL) / (1.0 + FEE_BUY) - 1.0


def _outcome_for_pick(pick, bars, d0, d1):
    day0 = (bars or {}).get(d0) or {}
    day1 = (bars or {}).get(d1) or {}
    if not all(isinstance(day1.get(c), dict) for c in D1_CLOCKS):
        return None
    b1000_d0 = day0.get("10:00")
    entry_5m = _f(b1000_d0.get("close")) if isinstance(b1000_d0, dict) else None
    if entry_5m is not None and entry_5m > 0:
        entry, entry_src = entry_5m, "5min_1000"
    else:
        entry = _f(pick.get("entry_price_ref"))
        entry_src = "decision_ref" if entry and entry > 0 else "missing"
    if not entry or entry <= 0:
        return None
    open_px = _f(day1["09:35"].get("open"))
    c1000 = _f(day1["10:00"].get("close"))
    if open_px is None or c1000 is None or open_px <= 0 or c1000 <= 0:
        return None
    morning_high = max(_f(day1[c].get("high")) or 0.0 for c in D1_CLOCKS)
    target = entry * (1.0 + TARGET_PCT)
    if morning_high >= target:
        px = open_px if open_px >= target else target
        hit, reason = True, "target_3pct"
    else:
        px, hit, reason = c1000, False, "d1_1000"
    return {
        "entry_price": entry, "entry_source": entry_src,
        "entry_price_ref": _round(_f(pick.get("entry_price_ref"))),
        "d1_open": open_px, "d1_morning_high": morning_high,
        "d1_1000_close": c1000, "target_px": target, "target_hit": hit,
        "exit_px": px, "exit_reason": reason,
        "ret_d1_1000": _net_return(entry, c1000),
        "ret_m_target_3": _net_return(entry, px),
    }


def _arm_result(arm, bars, d0, d1):
    picks = arm.get("picks")
    if picks is None:
        return {"status": "data_missing", "picks": [], "daily": None,
                "n_trades": 0, "mean_trade": None}
    out = []
    for p in picks:
        o = _outcome_for_pick(p, bars, d0, d1)
        if o is None:
            return None
        row = {k: p.get(k) for k in ("code", "name", "board", "gap",
                                     "profit_yoy", "gross_margin",
                                     "fund_period", "fund_notice_date")}
        row.update(o)
        out.append(row)
    n = len(out)
    daily = {m: (sum(x["ret_" + m] for x in out) / SLOTS if out else 0.0)
             for m in MEASURES}
    mean_trade = {m: (sum(x["ret_" + m] for x in out) / n if n else None)
                  for m in MEASURES}
    return {"status": "ok", "picks": out, "daily": daily,
            "n_trades": n, "mean_trade": mean_trade}


def _pending_bars_mark(old, attempts, day, d1, missing_codes, bar_diagnostics,
                       missing_clocks, *, invalid_outcome_codes=(), error_category=None):
    """pending 保留本次分类与逐次审计；历史未逐项记录的次数绝不补猜。"""
    old = old if isinstance(old, dict) else {}
    old_history = old.get("attempt_history")
    old_history = old_history if isinstance(old_history, list) else []
    history = list(old_history)
    categories = {str(d.get("code")): d.get("category") or "unknown"
                  for d in bar_diagnostics if isinstance(d, dict)}
    for code in invalid_outcome_codes:
        categories[code] = "outcome_invalid"
    primary = error_category or next((categories[c] for c in missing_codes
                                      if categories.get(c) not in (None, "ok")), "pending_bars")
    now = _now()
    history.append({"attempt": attempts, "at": now, "missing_codes": list(missing_codes),
                    "last_error_category": primary, "last_error_categories": categories,
                    "missing_clocks": missing_clocks, "bar_diagnostics": bar_diagnostics})
    return {
        "schema": SCHEMA, "version": VERSION, "record_date": day,
        "settle_date": d1, "status": "pending_bars",
        "updated_at": now, "attempts": attempts,
        "missing_codes": list(missing_codes), "missing_clocks": missing_clocks,
        "last_error_category": primary, "last_error_categories": categories,
        "invalid_outcome_codes": list(invalid_outcome_codes),
        "bar_diagnostics": bar_diagnostics,
        "attempt_history": history,
        "history_note": ("prior_attempts_not_itemized"
                         if int(old.get("attempts") or 0) > len(old_history) else "complete"),
        "bars_source": "eastmoney_5min", "arms": {},
    }


def settle_record(record_date, as_of, root=ROOT, fetch_fn=None):
    """结算 record_date 的 D+1（D+1 <= as_of）；幂等，缺棒保持 pending。"""
    day = str(record_date)[:10]
    as_of = str(as_of)[:10]
    out = out_dir(root)
    rec = _read_json(out / "records" / f"{day}.json")
    if not isinstance(rec, dict):
        return {"status": "missing_record", "record_date": day}
    if rec.get("status") != "ok":
        return {"status": "skipped_record_status", "record_date": day,
                "record_status": rec.get("status")}
    days = trading_days(root)
    if day not in days:
        return {"status": "not_trading_day", "record_date": day}
    i = days.index(day)
    if i + 1 >= len(days):
        return {"status": "pending_next_day", "record_date": day}
    d1 = days[i + 1]
    if d1 > as_of:
        return {"status": "pending_next_day", "record_date": day, "next_day": d1}
    mark_path = out / "marks" / f"{day}.json"
    old = _read_json(mark_path)
    if isinstance(old, dict) and old.get("status") == "settled":
        return old_out(old)

    arms = rec.get("arms") or {}
    codes = sorted({_norm_code(p.get("code"))
                    for a in ASSET_ARMS for p in (arms.get(a, {}).get("picks") or [])
                    if isinstance(p, dict) and p.get("code")})
    bars_by_code = {}
    bars_sources = {}
    bar_diagnostics = []
    missing = []
    missing_clocks = {}
    for code in codes:
        bars, src = _get_bars(root, code, day, d1, fetch_fn=fetch_fn,
                              diagnostics=bar_diagnostics)
        bars_sources[code] = src
        missing_here = _missing_bar_clocks(bars, d0=day, d1=d1)
        if (not bars or missing_here[d1]
                or _invalid_bar_fields(bars, day, d1)):
            missing.append(code)
            missing_clocks[code] = missing_here
        else:
            bars_by_code[code] = bars
    attempts = int((old or {}).get("attempts") or 0) + 1 if isinstance(old, dict) else 1
    if missing:
        mark = _pending_bars_mark(old, attempts, day, d1, missing, bar_diagnostics,
                                  missing_clocks)
        _atomic_write(mark_path, mark)
        return mark

    # 逐 arm 计算；同一代码共享 bars
    arm_results = {}
    invalid_outcome_codes = set()
    for a in ASSET_ARMS:
        arm = arms.get(a) or {}
        picks = arm.get("picks")
        if picks is None:
            arm_results[a] = {"status": "data_missing", "picks": [], "daily": None,
                              "n_trades": 0, "mean_trade": None}
            continue
        outs = []
        ok_all = True
        for p in picks:
            code = _norm_code(p.get("code"))
            bars = bars_by_code.get(code)
            o = _outcome_for_pick(p, bars, day, d1) if bars else None
            if o is None:
                ok_all = False
                invalid_outcome_codes.add(code)
                break
            row = {k: p.get(k) for k in ("code", "name", "board", "gap",
                                         "profit_yoy", "gross_margin",
                                         "fund_period", "fund_notice_date")}
            row.update(o)
            outs.append(row)
        if not ok_all:
            mark = _pending_bars_mark(
                old, attempts, day, d1, sorted(invalid_outcome_codes), bar_diagnostics,
                {code: _missing_bar_clocks(bars_by_code.get(code), day, d1)
                 for code in invalid_outcome_codes},
                invalid_outcome_codes=sorted(invalid_outcome_codes),
                error_category="outcome_invalid")
            _atomic_write(mark_path, mark)
            return mark
        n = len(outs)
        daily = {m: (sum(x["ret_" + m] for x in outs) / SLOTS if outs else 0.0)
                 for m in MEASURES}
        mean_trade = {m: (sum(x["ret_" + m] for x in outs) / n if n else None)
                      for m in MEASURES}
        arm_results[a] = {
            "applied": bool(arm.get("applied")),
            "filter": arm.get("filter"),
            "n_candidates": arm.get("n_candidates"),
            "picks": outs, "daily": daily, "n_trades": n,
            "mean_trade": mean_trade,
        }
    base_codes = sorted(p.get("code") for p in (arms.get("baseline", {}).get("picks") or []))
    changed = {}
    for a in OBS_ARMS:
        ac = sorted(p.get("code") for p in (arms.get(a, {}).get("picks") or []))
        changed[a] = bool(ac != base_codes)
    mark = {
        "schema": SCHEMA, "version": VERSION, "record_date": day,
        "settle_date": d1, "settled_at": _now(), "status": "settled",
        "attempts": attempts,
        "bars_source": "eastmoney_5min",
        "bars_sources": bars_sources,
        "entry_price_policy": "D 10:00 5min close; fallback decision entry_ref",
        "arms": arm_results,
        "changed_vs_baseline": changed,
        "signal_n": rec.get("signal_n"),
        "high_signal": rec.get("high_signal"),
    }
    _atomic_write(mark_path, mark)
    return old_out(mark)


def old_out(mark):
    return {"status": mark.get("status"), "record_date": mark.get("record_date"),
            "settle_date": mark.get("settle_date"), "arms": {
                a: {"daily": (mark.get("arms", {}).get(a) or {}).get("daily"),
                    "n_trades": (mark.get("arms", {}).get(a) or {}).get("n_trades")}
                for a in ASSET_ARMS}}


def settle_pending(as_of, root=ROOT, fetch_fn=None, lookback=7):
    """结算 as_of 之前最近 lookback 个交易日的未结算记录，重建 summary。"""
    day = str(as_of)[:10]
    days = trading_days(root)
    out = out_dir(root)
    settled = []
    if day in days:
        idx = days.index(day)
        start_i = max(0, idx - int(lookback))
        for i in range(start_i, idx):
            d = days[i]
            if d < START_DATE:
                continue
            rec = _read_json(out / "records" / f"{d}.json")
            if not isinstance(rec, dict) or rec.get("status") != "ok":
                continue
            res = settle_record(d, day, root=root, fetch_fn=fetch_fn)
            settled.append({"record_date": d, "status": (res or {}).get("status")})
    summary = build_summary(root)
    return {"status": "ok", "as_of": day, "settled_attempts": settled,
            "sample": summary.get("sample"), "summary_updated_at": summary.get("updated_at")}


def record_and_settle(as_of, root=ROOT, fin_dir=None, fetch_fn=None):
    rec = record_day(as_of, root=root, fin_dir=fin_dir)
    st = rec.get("status")
    if st in ("no_action", "not_started"):
        return rec
    stl = settle_pending(as_of, root=root, fetch_fn=fetch_fn)
    return {"status": st, "as_of": str(as_of)[:10], "record": rec,
            "settle": stl.get("settled_attempts"), "sample": stl.get("sample")}


# ────────────────────────────── 汇总 ──────────────────────────────

def _cluster_stats(pairs):
    by = {}
    for d, v in pairs:
        if v is None or not math.isfinite(float(v)):
            continue
        by.setdefault(str(d), []).append(float(v))
    if not by:
        return {"n": 0, "n_days": 0, "mean": None, "median": None,
                "win": None, "t": None, "mean_daily": None}
    daily = [sum(vs) / len(vs) for vs in by.values()]
    allv = [v for vs in by.values() for v in vs]
    m = sum(daily) / len(daily)
    t = None
    if len(daily) >= 2:
        var = sum((x - m) ** 2 for x in daily) / (len(daily) - 1)
        if var > 0:
            t = m / math.sqrt(var / len(daily))
    sv = sorted(allv)
    n = len(sv)
    med = sv[n // 2] if n % 2 else (sv[n // 2 - 1] + sv[n // 2]) / 2.0
    return {
        "n": len(allv), "n_days": len(by),
        "mean": sum(allv) / len(allv), "median": med,
        "win": sum(1 for x in allv if x > 0) / len(allv),
        "t": t, "mean_daily": m,
    }


def build_summary(root=ROOT):
    out = out_dir(root)
    recs = []
    for fp in sorted((out / "records").glob("*.json")):
        rec = _read_json(fp)
        if isinstance(rec, dict) and str(rec.get("date") or "") >= START_DATE:
            recs.append(rec)
    recs.sort(key=lambda r: str(r.get("date")))
    issue_days, pending_days, settled_days = [], [], []
    high_recorded = 0
    low_recorded = 0
    no_signal_days = 0
    matched_recs = []
    for rec in recs:
        d = rec.get("date")
        if rec.get("status") != "ok":
            issue_days.append({"date": d, "status": rec.get("status"),
                               "warnings": rec.get("warnings") or []})
            continue
        if rec.get("high_signal"):
            high_recorded += 1
        else:
            low_recorded += 1
        if int(rec.get("signal_n") or 0) == 0:
            no_signal_days += 1
        mark = _read_json(out / "marks" / f"{d}.json")
        if isinstance(mark, dict) and mark.get("status") == "settled":
            settled_days.append(d)
            matched_recs.append((rec, mark))
        elif isinstance(mark, dict) and mark.get("status") == "pending_bars":
            pending_days.append({"date": d, "mark_status": mark.get("status"),
                                 "missing_codes": mark.get("missing_codes") or [],
                                 "attempts": mark.get("attempts"),
                                 "last_error_category": mark.get("last_error_category"),
                                 "last_error_categories": mark.get("last_error_categories")})
        else:
            pending_days.append({"date": d, "mark_status": "not_settled"})

    arms_summary = {}
    for a in OBS_ARMS:
        aout = {"measures": {}, "n_changed_days": 0, "n_changed_win_days": 0,
                "n_arm_empty_days": 0}
        for m in MEASURES:
            diffs = []
            hi_diffs = []
            changed_diffs = []
            base_vals, arm_vals = [], []
            n_filter_days = 0
            for rec, mark in matched_recs:
                b = ((mark.get("arms") or {}).get("baseline") or {})
                x = ((mark.get("arms") or {}).get(a) or {})
                try:
                    bv = float(b["daily"][m]); xv = float(x["daily"][m])
                except Exception:
                    continue
                dv = xv - bv
                diffs.append((rec["date"], dv))
                base_vals.append(bv)
                arm_vals.append(xv)
                if rec.get("high_signal") and x.get("applied"):
                    hi_diffs.append((rec["date"], dv))
                    n_filter_days += 1
                if x.get("applied") and (mark.get("changed_vs_baseline") or {}).get(a):
                    changed_diffs.append((rec["date"], dv))
            aout["measures"][m] = {
                "arm_mean_daily": (sum(arm_vals) / len(arm_vals)) if arm_vals else None,
                "baseline_mean_daily": (sum(base_vals) / len(base_vals)) if base_vals else None,
                "delta_vs_baseline": _cluster_stats(diffs),
                "high_signal_delta": _cluster_stats(hi_diffs),
                "changed_days_delta": _cluster_stats(changed_diffs),
                "n_filter_applied_days": n_filter_days,
            }
        # changed day counts by d1_1000
        ch = [d for rec, mark in matched_recs
              if (mark.get("changed_vs_baseline") or {}).get(a)]
        aout["n_changed_days"] = len(ch)
        if "d1_1000" in aout["measures"]:
            cd = aout["measures"]["d1_1000"]["changed_days_delta"]
            aout["n_changed_win_days"] = sum(
                1 for d in ch
                if any(r["date"] == d and ((mk.get("arms", {}).get(a) or {}).get("daily", {}).get("d1_1000", 0)
                                           - (mk.get("arms", {}).get("baseline") or {}).get("daily", {}).get("d1_1000", 0)) > 0
                       for r, mk in matched_recs))
        aout["n_arm_empty_days"] = sum(
            1 for rec, mark in matched_recs
            if rec.get("high_signal") and int(((mark.get("arms") or {}).get(a) or {}).get("n_trades") or 0) == 0)
        arms_summary[a] = aout

    n_settled = len(settled_days)
    n_high_settled = sum(1 for rec, _ in matched_recs if rec.get("high_signal"))
    n_filter_settled = sum(
        1 for rec, mark in matched_recs
        if rec.get("high_signal")
        and all(((mark.get("arms") or {}).get(a) or {}).get("applied") for a in OBS_ARMS))
    summary = {
        "schema": SCHEMA, "version": VERSION,
        "updated_at": _now(), "start_date": START_DATE,
        "high_signal_threshold": HIGH_SIGNAL_MIN, "top_n": TOP_N,
        "fee_buy": FEE_BUY, "fee_sell": FEE_SELL, "target_pct": TARGET_PCT,
        "sample": {
            "n_recorded": len(recs), "n_settled": n_settled,
            "n_high_signal_recorded": high_recorded,
            "n_high_signal_settled": n_high_settled,
            "n_filter_applied_settled": n_filter_settled,
            "n_low_signal_recorded": low_recorded,
            "n_no_signal_days": no_signal_days,
            "n_issue_days": len(issue_days),
            "n_pending_days": len(pending_days),
            "settled_dates": settled_days,
            "target_days": 30, "min_days_for_review": 20,
            "min_high_signal_days_for_review": 10,
            "review_ready": bool(n_settled >= 20 and n_filter_settled >= 10),
            "production_change_authorized": False,
        },
        "arms": arms_summary,
        "issues": issue_days[:100],
        "pending": pending_days[:100],
        "records": [
            {"date": rec.get("date"), "status": rec.get("status"),
             "signal_n": rec.get("signal_n"), "high_signal": rec.get("high_signal"),
             "fund_data_status": (rec.get("fund_data") or {}).get("status"),
             "arms": {a: {
                 "applied": bool((rec.get("arms", {}).get(a) or {}).get("applied")),
                 "n_candidates": (rec.get("arms", {}).get(a) or {}).get("n_candidates"),
                 "picks": [p.get("code") for p in ((rec.get("arms", {}).get(a) or {}).get("picks") or [])],
             } for a in ASSET_ARMS}}
            for rec in recs
        ],
        "arm_definitions": {
            "baseline": "10:00 reason=ok 全部候选按 gap 降序 top4",
            "profit": "signal_n>=8 时 profit_yoy>0 过滤后再 gap top4；<8 沿用 baseline",
            "profit_margin": "signal_n>=8 时 profit_yoy>0 且 gross_margin>30 过滤后 gap top4；<8 沿用 baseline",
            "entry": "D 10:00 5min close；缺棒回退 decision entry_ref",
            "exit_d1_1000": "D+1 10:00 收盘卖",
            "exit_m_target_3": "D+1 早盘 09:35~10:00 触及 +3% 按目标价（开盘已过按开盘价），未触及回退 D+1 10:00 收盘",
        },
    }
    _atomic_write(out / "summary.json", summary)
    return summary


# ─────────────────────── 可选：刷新东财业绩报表缓存 ───────────────────────

def refresh_yjbb_period(period, root=ROOT, timeout=15):
    """手工刷新指定报告期（YYYYMMDD）到财务缓存；不参与 EOD 链、失败抛错。"""
    from core.market_data.http_pool import pooled_get
    period = str(period)
    rd = f"{period[:4]}-{period[4:6]}-{period[6:]}"
    host = "datacenter-web.eastmoney.com"
    base = {
        "sortColumns": "UPDATE_DATE,SECURITY_CODE", "sortTypes": "-1,-1",
        "pageSize": "500", "pageNumber": "1", "reportName": "RPT_LICO_FN_CPD",
        "columns": "ALL", "filter": f"(REPORTDATE='{rd}')",
    }

    def page(n):
        params = dict(base, pageNumber=str(n))
        path = "/api/data/v1/get?" + urllib.parse.urlencode(params)
        txt = pooled_get(host, path, float(timeout),
                         {"User-Agent": "Mozilla/5.0",
                          "Referer": "https://data.eastmoney.com/"}, encoding="utf-8")
        obj = json.loads(txt)
        res = obj.get("result") or {}
        return res

    first = page(1)
    pages = int(first.get("pages") or 0)
    rows = list(first.get("data") or [])
    if pages > 1:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for res in ex.map(page, range(2, pages + 1)):
                rows.extend(res.get("data") or [])
    fp = Path(root) / FIN_REL / f"raw_{period}.json"
    _atomic_write(fp, {"period": period, "fetched_at": _now(),
                       "report_date": rd, "rows": rows})
    return {"status": "ok", "period": period, "rows": len(rows), "pages": pages,
            "path": str(fp)}
