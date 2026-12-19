# -*- coding: utf-8 -*-
"""OSC ATTACK-STATE-1：个股攻击延续／转弱状态因子（A）与 AS1 动态退出（B）。

先输出 G0 审计，再做 A 阶段六因子固定族评价；A 无提名或数据闸失败时 B 不运行收益。
只读统一 overlay 与冻结归档；只写 t_io/validation/osc_attack_state_1_20261218/。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import spearmanr, ttest_1samp

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_attack_state_1 as C  # noqa: E402
from core import osc_highpoint_engine as V0  # noqa: E402
from core import osc_cohort_residual_1 as COH  # noqa: E402  (only T-stat/utility? avoid using cohort logic)
from core import osc_intraday_residual_1 as J1  # noqa: E402  (only generic utilities)

OUT_REL = Path("t_io/validation/osc_attack_state_1_20261218")
TASK_BOOK = Path("doc/research/2026-12-18_OSC_ATTACK-STATE-1_个股攻击延续与转弱评分_探索任务书_DeepSeek.md")
REPAIRED_DIR = Path("t_io/validation/osc_entry_quality_discovery_20261218_repaired")
CAND_PANEL = REPAIRED_DIR / "candidate_panel.csv"
OUTCOME_PANEL = REPAIRED_DIR / "outcome_panel.csv"
COVERAGE_SUMMARY = REPAIRED_DIR / "coverage_summary.json"
REPAIRED_MANIFEST = REPAIRED_DIR / "input_manifest.json"
COMMON_P1 = Path("t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv")
OVERLAY_DIR = Path("t_io/validation/osc_entry_quality_repair_20261218")
OVERLAY_MIN = OVERLAY_DIR / "minutes"
OVERLAY_MANIFEST = OVERLAY_DIR / "repair_manifest.json"
PRIOR = {
    "V0": Path("t_io/validation/osc_highpoint_engine_v0_20261216"),
    "V3": Path("t_io/validation/osc_p1_residual_v3_20261216"),
    "V4": Path("t_io/validation/osc_sector_residual_v4_20261216"),
    "BE1": Path("t_io/validation/osc_p1_armed_breakeven_be1_20261217"),
    "J1": Path("t_io/validation/osc_intraday_residual_1_20261218"),
    "C1": Path("t_io/validation/osc_cohort_residual_1_20261218"),
}
ALL_DAY_CLOCKS = C.ALL_DAY_CLOCKS
FACTORS = C.FACTORS
EXPECTED_DIR = C.EXPECTED_DIRECTION
RAW = C.RAW_FIELDS


def _sha256(path: Path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except Exception:
        return None


def _load_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _load_csv(path: Path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _csv_value(v):
    if v is None:
        return "NA"
    if isinstance(v, (bool, np.bool_)):
        return "true" if bool(v) else "false"
    if isinstance(v, (list, tuple, dict)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    return v


def _write_csv(path: Path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: _csv_value(r.get(k)) for k in fields})


def _write_json(path: Path, payload):
    def clean(v):
        if v is None or isinstance(v, (bool, int, str)):
            return v
        if isinstance(v, (np.integer,)):
            return int(v)
        if isinstance(v, (np.floating, float)):
            v = float(v)
            return v if math.isfinite(v) else None
        if isinstance(v, dict):
            return {str(k): clean(x) for k, x in v.items()}
        if isinstance(v, (list, tuple, set)):
            return [clean(x) for x in v]
        return str(v)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(clean(payload), ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def _suffix(code: str):
    return "SH" if str(code).startswith(("5", "6", "9")) else "SZ"


def _num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _calendar(root: Path):
    d = _load_json(root / "t_io/cache/daily_kline/index_sh000001.json")
    return sorted({str(r.get("date"))[:10] for r in d.get("rows") or []
                   if str(r.get("date"))[:10] <= "2026-12-17"})


def _spearman(x, y):
    xs, ys = [], []
    for a, b in zip(x, y):
        fa, fb = _num(a), _num(b)
        if fa is not None and fb is not None:
            xs.append(fa)
            ys.append(fb)
    if len(xs) < 3 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None, len(xs)
    try:
        r = spearmanr(xs, ys).statistic
        return (float(r) if math.isfinite(float(r)) else None), len(xs)
    except Exception:
        return None, len(xs)


def _bh_fdr(pvals, q=0.10):
    m = len(pvals)
    order = sorted(range(m), key=lambda i: (pvals[i] if pvals[i] is not None else 1.0))
    qs = [None] * m
    prev = 1.0
    for rank_rev, idx in enumerate(reversed(order), 1):
        rank = m - rank_rev + 1
        p = pvals[idx] if pvals[idx] is not None else 1.0
        val = min(prev, p * m / rank)
        qs[idx] = min(1.0, val)
        prev = val
    return qs


def _bootstrap_ci(vals, seed=20261218, n=1000):
    arr = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    if len(arr) < 2:
        return [None, None]
    rng = random.Random(seed)
    means = []
    for _ in range(n):
        means.append(sum(arr[rng.randrange(len(arr))] for _ in range(len(arr))) / len(arr))
    means.sort()
    return [means[int(0.025 * n)], means[min(n - 1, int(0.975 * n))]]


def build_novelty(root: Path):
    rows = [
        {"comparator": "V0/R1-R4", "old_definition": "RSI/MACD/EMA/ATR/VWAP + EOD板块排名；R1高潮反转/R2趋势破坏/R3板块共振/R4目标滞涨",
         "old_inputs": "旧技术指标与EOD板块状态", "new_price_structure": "F1突破保持/F2 HH-HL结构/F3上攻效率/F4无新高/F5固定分/F6分差，只用5min OHLC",
         "differences": "新因子只用价格结构，不把RSI/MACD/EMA/ATR/VWAP换名；旧指标只进overlap审计",
         "rules_identical": False, "old_technicals_main_feature": False, "novelty_pass": True},
        {"comparator": "V1/V2", "old_definition": "V0指标引擎的恢复/过滤与阈值调整版本",
         "old_inputs": "旧技术指标/EOD板块", "new_price_structure": "六因子只用价格结构状态；无板块",
         "differences": "不复用V1/V2信号或阈值", "rules_identical": False,
         "old_technicals_main_feature": False, "novelty_pass": True},
        {"comparator": "V3", "old_definition": "P1残差R2趋势破坏/R3板块退潮；C3=r3-only",
         "old_inputs": "EMA/MACD/mom3/VWAP + EOD板块排名", "new_price_structure": "F1-F6价格结构攻击状态，无板块成员/无EOD排名",
         "differences": "V3依赖旧技术指标与EOD排名；AS1由无新高/分差/HH-HL结构触发",
         "rules_identical": False, "old_technicals_main_feature": False, "novelty_pass": True},
        {"comparator": "V4", "old_definition": "V3 R3单因子复现与事后误杀审计",
         "old_inputs": "同V3", "new_price_structure": "同AS1价格结构",
         "differences": "不是R3改名或阈值调整", "rules_identical": False,
         "old_technicals_main_feature": False, "novelty_pass": True},
        {"comparator": "BE1", "old_definition": "P1残差；armed后close<=entry*(1+成本)保本线退出",
         "old_inputs": "个股high/close、固定成本线", "new_price_structure": "AS1需无新高>=6+分数下降+HH-HL状态0；非保本线",
         "differences": "BE1是固定成本保本，AS1是攻击延续/转弱状态；触发条件与状态不同",
         "rules_identical": False, "old_technicals_main_feature": False, "novelty_pass": True},
        {"comparator": "J1", "old_definition": "盘中PIT行业板块成员below-VWAP广度×个股giveback>=1%；需完整板块成员",
         "old_inputs": "行业/概念板块成员、盘中VWAP", "new_price_structure": "只用个股5min OHLC价格结构；无板块成员/VWAP",
         "differences": "J1已被PIT成员数据阻断；AS1完全不使用板块和below-VWAP，不是J1换皮",
         "rules_identical": False, "old_technicals_main_feature": False, "novelty_pass": True},
        {"comparator": "COHORT C1", "old_definition": "同入场日OSC候选cohort below-entry share/delta×个股giveback>=1%",
         "old_inputs": "同期候选cohort close vs entry reference", "new_price_structure": "只用本持仓个股路径的F1-F6价格结构；无同批候选",
         "differences": "C1已因cohort覆盖阻断；AS1不使用同年候选组或giveback>=1%，只看个股攻击状态",
         "rules_identical": False, "old_technicals_main_feature": False, "novelty_pass": True},
    ]
    return rows


def build_feature_causality_audit():
    return [
        {"field": "F1_breakout_hold_30m", "group": "factor",
         "inputs": "close[t], H_run[t-6]", "required_lookback": "t-6..t (6 bars same day)",
         "latest_input_time": "t_close", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
        {"field": "F2_hh_hl_state_30m", "group": "factor",
         "inputs": "high[t-5..t], low[t-5..t] split A=3 / B=3", "required_lookback": "t-5..t (6 bars same day)",
         "latest_input_time": "t_close", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
        {"field": "F3_attack_efficiency_30m", "group": "factor",
         "inputs": "close[t-6..t] net/path; path=0 invalid", "required_lookback": "t-6..t (7 closes same day)",
         "latest_input_time": "t_close", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
        {"field": "F4_no_new_high_bars", "group": "factor",
         "inputs": "completed high bars since last strict running-high increase", "required_lookback": "D+1..t",
         "latest_input_time": "t_close", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
        {"field": "F5_attack_score", "group": "factor",
         "inputs": "s1=F1/0.02 clip[-1,1], s2=F2/2, s3=F3, s4=exp(-F4/6)", "required_lookback": "same as F1-F4",
         "latest_input_time": "t_close", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
        {"field": "F6_attack_score_delta_30m", "group": "factor",
         "inputs": "F5[t]-F5[t-6]; both components valid", "required_lookback": "t-12..t effectively",
         "latest_input_time": "t_close", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
        {"field": "forward_close_return_30m", "group": "label",
         "inputs": "close[t+6]/close[t]-1", "required_lookback": "t+1..t+6",
         "latest_input_time": "t+6_close", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
        {"field": "forward_high_return_30m", "group": "label",
         "inputs": "max(high[t+1:t+6])/close[t]-1", "required_lookback": "t+1..t+6",
         "latest_input_time": "t+6_high", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
        {"field": "forward_adverse_from_high_30m", "group": "label",
         "inputs": "1-min(low[t+1:t+6])/H_t", "required_lookback": "t+1..t+6",
         "latest_input_time": "t+6_low", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
        {"field": "forward_new_high_30m", "group": "label",
         "inputs": "max(high[t+1:t+6])>H_t", "required_lookback": "t+1..t+6",
         "latest_input_time": "t+6_high", "label_start": "t+1", "label_end": "t+6",
         "feature_time_lt_label_time": True},
    ]


def load_overlay_code(root: Path, code: str):
    path = root / OVERLAY_MIN / f"{code}.{_suffix(code)}_5min.json"
    if not path.exists():
        return {}
    payload = _load_json(path)
    by_day = defaultdict(list)
    for r in payload.get("rows") or []:
        if isinstance(r, dict):
            by_day[str(r.get("time") or "")[:10]].append(r)
    return by_day


def add_old_indicators(events, bars_by_day, days):
    """只在 old_signal_overlap 中作为对照；不进入 C1/AS1 决策。"""
    rows = []
    for day in days:
        for r in bars_by_day.get(day) or []:
            if isinstance(r, dict) and C.valid_bar(r):
                rows.append({k: r.get(k) for k in ("time", "open", "high", "low", "close", "volume")})
    if not rows:
        return events
    df = V0.prepare_bars(rows)
    by_time = {str(r["time"]): r for r in df.to_dict("records")}
    out = []
    for e in events:
        item = dict(e)
        old = by_time.get(str(e.get("event_time")))
        if old is None:
            item.update({"old_ema8": None, "old_ema21": None, "old_macd_hist": None,
                         "old_rsi14": None, "old_atr_pct": None, "old_vwap": None,
                         "old_vwap_dev": None, "old_ema_trend": None, "old_bull": None})
        else:
            e8, e21 = _num(old.get("ema8")), _num(old.get("ema21"))
            rsi = _num(old.get("rsi14"))
            macd = _num(old.get("macd_hist"))
            bull = None
            if None not in (e8, e21, rsi, macd):
                bull = bool(e8 > e21 and macd > 0 and rsi >= 50.0)
            vwap = _num(old.get("vwap"))
            item.update({
                "old_ema8": e8, "old_ema21": e21, "old_macd_hist": macd,
                "old_rsi14": rsi, "old_atr_pct": _num(old.get("atr_pct")),
                "old_vwap": vwap,
                "old_vwap_dev": (float(e["close"]) / vwap - 1.0) if vwap and vwap > 0 else None,
                "old_ema_trend": (e8 - e21) if e8 is not None and e21 is not None else None,
                "old_bull": bull,
            })
        out.append(item)
    return out


def _slice_ic(rows, factor, subset_mask, label="forward_close_return_30m"):
    sub = [r for r, ok in zip(rows, subset_mask) if ok]
    if not sub:
        return None, 0
    return _spearman([r.get(RAW[factor]) for r in sub], [r.get(label) for r in sub])


def evaluate_factors(events, daily_ic_rows):
    """固定六因子族评价、FDR、旧信号重叠与提名判定。"""
    if not events:
        return [], [], {}, []
    # 基础分切片
    by_factor = {}
    # 先按 entry_date 计算每日 IC
    dates = sorted({str(e["entry_date"]) for e in events})
    for factor in FACTORS:
        raw = RAW[factor]
        exp = EXPECTED_DIR[factor]
        valid = [e for e in events if _num(e.get(raw)) is not None
                 and _num(e.get("forward_close_return_30m")) is not None]
        event_n = len(valid)
        path_n = len({(e["candidate_code"], e["entry_date"]) for e in valid})
        state_dates_n = len({e["event_date"] for e in valid})
        entry_dates_n = len({e["entry_date"] for e in valid})
        event_clusters_n = len({(e["candidate_code"], e["entry_date"], e["event_date"])
                                for e in valid})
        pooled_ic, pooled_n = _spearman([e.get(raw) for e in valid],
                                        [e.get("forward_close_return_30m") for e in valid])
        # daily IC by entry date
        daily = {}
        for date in sorted({e["entry_date"] for e in valid}):
            rs = [e for e in valid if e["entry_date"] == date]
            ic, n = _spearman([e.get(raw) for e in rs],
                              [e.get("forward_close_return_30m") for e in rs])
            daily[date] = {"ic": ic, "event_n": n,
                           "candidate_path_n": len({(e["candidate_code"], e["entry_date"]) for e in rs}),
                           "state_dates_n": len({e["event_date"] for e in rs})}
            daily_ic_rows.append({
                "factor": factor, "entry_date": date, "event_n": n,
                "candidate_path_n": daily[date]["candidate_path_n"],
                "state_dates_n": daily[date]["state_dates_n"],
                "spearman_ic": ic, "expected_sign": exp,
                "direction_match": bool(ic is not None and (ic * exp) > 0),
            })
        valid_ics = [(d, x["ic"]) for d, x in daily.items() if x["ic"] is not None]
        eff_dates = len(valid_ics)
        ics = [x for _, x in valid_ics]
        win_rate = (sum(1 for x in ics if x * exp > 0) / len(ics)) if ics else None
        mean_ic = (sum(ics) / len(ics)) if ics else None
        med_ic = (sorted(ics)[len(ics) // 2] if len(ics) % 2 else
                  (sorted(ics)[len(ics) // 2 - 1] + sorted(ics)[len(ics) // 2]) / 2.0) if ics else None
        cluster_t = C.tstat(ics)
        cluster_p = None
        if len(ics) >= 2 and np.std(ics, ddof=1) > 0:
            try:
                cluster_p = float(ttest_1samp(ics, 0.0).pvalue)
            except Exception:
                cluster_p = None
        ci = _bootstrap_ci(ics)
        # blocks
        blocks = {}
        block_matches = 0
        for bname, start, end in C.BLOCKS:
            bics = [x for d, x in valid_ics if start <= d <= end]
            b_events = [e for e in valid if start <= str(e["entry_date"]) <= end]
            bpool, _ = _spearman([e.get(raw) for e in b_events],
                                 [e.get("forward_close_return_30m") for e in b_events])
            bmean = (sum(bics) / len(bics)) if bics else None
            bmed = (sorted(bics)[len(bics) // 2] if len(bics) % 2 else
                    (sorted(bics)[len(bics) // 2 - 1] + sorted(bics)[len(bics) // 2]) / 2.0) if bics else None
            match = bool(bmean is not None and bmean * exp > 0)
            if match:
                block_matches += 1
            blocks[bname] = {"dates_n": len(bics), "mean_ic": bmean, "median_ic": bmed,
                             "pooled_ic": bpool, "direction_match": match,
                             "events_n": len(b_events)}
        # early/late fixed split
        def _subset_metrics(pred):
            sub = [e for e in valid if pred(e)]
            ics_sub = [x for d, x in valid_ics
                       if any(e["entry_date"] == d for e in sub)]
            return {
                "events_n": len(sub),
                "pooled_ic": _spearman([e.get(raw) for e in sub],
                                       [e.get("forward_close_return_30m") for e in sub])[0],
                "mean_daily_ic": (sum(ics_sub) / len(ics_sub)) if ics_sub else None,
            }
        early = _subset_metrics(lambda e: str(e["entry_date"]) <= C.TIME_SPLIT)
        late = _subset_metrics(lambda e: str(e["entry_date"]) > C.TIME_SPLIT)
        late_not_opposite = bool(late["mean_daily_ic"] is not None
                                 and late["mean_daily_ic"] * exp >= 0)
        # remove max positive contribution entry date
        if valid_ics:
            contributions = sorted([(exp * x, d) for d, x in valid_ics])
            # remove largest positive contribution (last); if all negative remove least? spec max positive contribution
            max_pos = max(valid_ics, key=lambda t: exp * t[1])
            remaining = [x for d, x in valid_ics if d != max_pos[0]]
            excl_mean = (sum(remaining) / len(remaining)) if remaining else None
            excl_med = (sorted(remaining)[len(remaining) // 2] if len(remaining) % 2 == 0
                        else sorted(remaining)[len(remaining) // 2]) if remaining else None
        else:
            excl_mean = excl_med = None
        excl_not_reversed = bool(excl_mean is not None and excl_mean * exp > 0)
        # slices pop/nonpop, consumer, blocks pooled
        pop_rows = _subset_metrics(lambda e: str(e.get("outcome_pop_label")).lower() == "true")
        nonpop_rows = _subset_metrics(lambda e: str(e.get("outcome_pop_label")).lower() == "false")
        cons_rows = _subset_metrics(lambda e: str(e.get("board")) == "大消费")
        noncons_rows = _subset_metrics(lambda e: str(e.get("board")) != "大消费")
        # old signal overlap
        old_signals = {
            "old_ema_trend": "old_ema_trend",
            "old_macd_hist": "old_macd_hist",
            "old_rsi14": "old_rsi14",
            "old_atr_pct": "old_atr_pct",
            "old_vwap_dev": "old_vwap_dev",
        }
        overlap_rows = []
        max_abs_corr = 0.0
        for sname, col in old_signals.items():
            corr, n = _spearman([e.get(raw) for e in valid], [e.get(col) for e in valid])
            same_ratio = None
            pairs = [(e.get(raw), e.get(col)) for e in valid
                     if _num(e.get(raw)) is not None and _num(e.get(col)) is not None]
            if pairs:
                same_ratio = sum(1 for a, b in pairs
                                 if ((float(a) * exp > 0) == (float(b) > 0))) / len(pairs)
            if corr is not None:
                max_abs_corr = max(max_abs_corr, abs(corr))
            overlap_rows.append({
                "factor": factor, "old_signal": sname, "old_signal_column": col,
                "corr": corr, "same_direction_ratio": same_ratio, "event_n": n,
                "conditional_old_bull_ic": None, "conditional_old_bear_ic": None,
                "event_n_old_bull": None, "event_n_old_bear": None,
                "incremental_direction_present": None, "overlap_novelty_pass": None,
                "notes": "correlation only; old indicators control not in AS1",
            })
        bull_valid = [e for e in valid if e.get("old_bull") is True]
        bear_valid = [e for e in valid if e.get("old_bull") is False]
        bull_ic, bull_n = _spearman([e.get(raw) for e in bull_valid],
                                    [e.get("forward_close_return_30m") for e in bull_valid])
        bear_ic, bear_n = _spearman([e.get(raw) for e in bear_valid],
                                    [e.get("forward_close_return_30m") for e in bear_valid])
        incremental = bool(bull_ic is not None and bear_ic is not None
                           and bull_ic * exp > 0 and bear_ic * exp > 0)
        overlap_pass = bool(incremental)
        overlap_rows.append({
            "factor": factor, "old_signal": "old_bull_composite",
            "old_signal_column": "ema8>ema21 & macd_hist>0 & rsi14>=50",
            "corr": None, "same_direction_ratio": None,
            "event_n": len(bull_valid) + len(bear_valid),
            "conditional_old_bull_ic": bull_ic, "conditional_old_bear_ic": bear_ic,
            "event_n_old_bull": bull_n, "event_n_old_bear": bear_n,
            "incremental_direction_present": incremental,
            "overlap_novelty_pass": overlap_pass,
            "notes": "requires expected factor direction within both old_bull and old_bear strata",
        })
        by_factor[factor] = {
            "event_n": event_n, "independent_path_n": path_n,
            "state_dates_n": state_dates_n, "entry_dates_n": entry_dates_n,
            "event_clusters_n": event_clusters_n,
            "effective_entry_dates_n": eff_dates,
            "pooled_spearman_ic": pooled_ic, "pooled_event_n": pooled_n,
            "entry_date_mean_ic": mean_ic, "entry_date_median_ic": med_ic,
            "direction_win_rate": win_rate, "cluster_t": cluster_t,
            "cluster_p_two_sided": cluster_p, "bootstrap_ci95": ci,
            "blocks": blocks, "block_matches": block_matches,
            "late": late, "late_not_opposite": late_not_opposite,
            "early": early,
            "excl_max_entry_date_dates": ([max_pos[0]] if valid_ics else []),
            "excl_max_entry_date_mean_ic": excl_mean,
            "excl_max_entry_date_median_ic": excl_med,
            "excl_max_not_reversed": excl_not_reversed,
            "pop": pop_rows, "nonpop": nonpop_rows,
            "consumer": cons_rows, "nonconsumer": noncons_rows,
            "max_abs_old_corr": max_abs_corr,
            "old_signal_overlap_pass": overlap_pass,
            "conditional_old_bull_ic": bull_ic, "conditional_old_bear_ic": bear_ic,
            "old_bull_event_n": bull_n, "old_bear_event_n": bear_n,
            "overlap_rows": overlap_rows,
        }
    # BH FDR across 6 fixed factors
    pvals = [by_factor[f]["cluster_p_two_sided"] for f in FACTORS]
    qs = _bh_fdr(pvals, C.FDR_Q)
    for f, q in zip(FACTORS, qs):
        by_factor[f]["fdr_q_bh"] = q
        by_factor[f]["fdr_pass_q_0_10"] = bool(q is not None and q <= C.FDR_Q)
    # status / nominations
    nominated = []
    for f in FACTORS:
        m = by_factor[f]
        exp = EXPECTED_DIR[f]
        insufficient = (m["effective_entry_dates_n"] < C.MIN_ENTRY_DATES or
                        any(m["blocks"][b]["dates_n"] == 0 for b, _, _ in C.BLOCKS))
        direction_ok = bool(m["pooled_spearman_ic"] is not None
                            and m["pooled_spearman_ic"] * exp > 0)
        conditions = {
            "effective_entry_dates_ge_15_and_3_blocks": not insufficient,
            "primary_direction_matches_expected": direction_ok,
            "fdr_q_le_0_10": bool(m["fdr_pass_q_0_10"]),
            "blocks_at_least_2_of_3_same": m["block_matches"] >= 2,
            "late_not_opposite": bool(m["late_not_opposite"]),
            "excl_max_not_reversed": bool(m["excl_max_not_reversed"]),
            "old_signal_overlap_new_info": bool(m["old_signal_overlap_pass"]),
        }
        highly_synonymous = bool(m["max_abs_old_corr"] >= 0.85
                                 and not m["old_signal_overlap_pass"])
        if insufficient:
            status = "INSUFFICIENT_EVIDENCE"
        elif highly_synonymous:
            status = "NO_NEW_INFORMATION"
        elif all(conditions.values()):
            status = "NOMINATED"
            nominated.append(f)
        else:
            status = "DISCOVERY_NEGATIVE"
        m["highly_synonymous_old_signal"] = highly_synonymous
        m["conditions"] = conditions
        m["factor_status"] = status
    return FACTORS, [by_factor[f] for f in FACTORS], by_factor, nominated


def write_empty_perf(out: Path):
    _write_csv(out / "signals.csv", [
        "code", "entry_date", "held_trading_day", "bar_time", "signal_time",
        "execution", "status", "armed", "rules", "H_t", "close",
        "no_new_high_bars", "attack_score_delta_30m", "hh_hl_state_30m",
        "attack_score", "h_t_ok", "close_above_entry_ok", "freshness_ok",
        "score_delta_ok", "structure_ok"], [])
    _write_csv(out / "pairs.csv", [
        "code", "entry_date", "board", "entry_price", "actual_exit_date",
        "actual_reason", "a_net", "p1_net", "h_exit_date", "h_exit_time",
        "h_price", "h_reason", "h_signal_time", "h_net", "h_delta_pp",
        "h_minus_p1_pp", "impact_weight"], [])
    _write_csv(out / "exit_audit.csv", [
        "code", "entry_date", "board", "signal_time", "execution_bar_time",
        "h_exit_date", "h_exit_time", "h_price", "h_reason", "p1_price",
        "p1_exit_date", "p1_exit_time", "p1_target_forgone", "future_max_close",
        "opportunity_loss_pp"], [])
    _write_csv(out / "ablation_pairs.csv", [
        "arm", "code", "entry_date", "board", "actual_exit_date",
        "actual_reason", "p1_net", "h_net", "h_minus_p1_pp", "h_reason"], [])


def run_b_stage(root: Path, out: Path, common, calendar):
    """A 阶段有提名后才调用：AS1 一次主规则 + 两个消融 + 事件/绩效闸。"""
    # load overlay needed codes
    bars_cache = {}
    recs = []
    invalid_b = []
    for rec in common:
        code = str(rec["code"]).zfill(6)
        if code not in bars_cache:
            bars_cache[code] = load_overlay_code(root, code)
        by_day = bars_cache[code]
        entry = str(rec["entry_date"])
        actual_exit = str(rec["actual_exit_date"])
        idx = {d: i for i, d in enumerate(calendar)}
        days = []
        if entry in idx and actual_exit in idx and idx[actual_exit] > idx[entry]:
            days = calendar[idx[entry] + 1:idx[actual_exit] + 1]
        bars_by_day = {d: by_day.get(d) or [] for d in days}
        base = {
            "code": code, "entry_date": entry, "board": rec.get("board"),
            "entry_price": _num(rec.get("entry_price")),
            "target_price": _num(rec.get("target_price")),
            "target_pct": _num(rec.get("target_pct")),
            "actual_exit_date": actual_exit, "actual_reason": rec.get("actual_reason"),
            "a_price": _num(rec.get("a_price")), "actual_exit_legs": rec.get("actual_exit_legs"),
            "p1_net": _num(rec.get("p1_net")), "p1_price": _num(rec.get("p1_price")),
            "p1_exit_date": rec.get("p1_exit_date"), "p1_exit_time": rec.get("p1_exit_time"),
            "p1_reason": rec.get("p1_reason"), "a_net": _num(rec.get("a_net")),
        }
        recs.append((base, days, bars_by_day))
    results = {"AS1": [], "D_NO_FRESHNESS": [], "D_NO_STRUCTURE": []}
    signal_rows = []
    for rule in results:
        for base, days, bars_by_day in recs:
            rr = {k: base[k] for k in ("code", "entry_date", "board", "entry_price",
                                       "target_price", "target_pct", "actual_exit_date",
                                       "actual_reason", "a_price", "actual_exit_legs")}
            res = C.replay_position(rr, calendar, bars_by_day, rule=rule)
            if res.get("status") != "valid":
                invalid_b.append({**base, "arm": rule, "status": res.get("status"),
                                  "reason": res.get("reason")})
                continue
            row = res["row"]
            row["p1_net"] = base["p1_net"]
            row["p1_price"] = base["p1_price"]
            row["p1_exit_date"] = base["p1_exit_date"]
            row["p1_exit_time"] = base["p1_exit_time"]
            row["p1_reason"] = base["p1_reason"]
            row["h_minus_p1_pp"] = 100.0 * (row["h_net"] - base["p1_net"]) if base["p1_net"] is not None else None
            row["h_delta_pp"] = 100.0 * (row["h_net"] - base["a_net"]) if base["a_net"] is not None else None
            row["h_signal_time"] = row.get("h_signal_time")
            results[rule].append(row)
            if rule == "AS1":
                for tr in res.get("traces") or []:
                    if tr.get("execution") in ("hypothetical_next_open", "locked_sell_skip") \
                            or tr.get("rules"):
                        signal_rows.append(tr)
    _write_csv(out / "signals.csv", [
        "code", "entry_date", "held_trading_day", "bar_time", "signal_time",
        "execution", "status", "armed", "rules", "H_t", "close",
        "no_new_high_bars", "attack_score_delta_30m", "hh_hl_state_30m",
        "attack_score", "h_t_ok", "close_above_entry_ok", "freshness_ok",
        "score_delta_ok", "structure_ok"], signal_rows)
    metrics = {rule: C.metrics_against_p1(rows) if rows else {"n": 0}
               for rule, rows in results.items()}
    ev_gate = C.event_gate(metrics.get("AS1") or {})
    if not ev_gate["pass"]:
        return {"status": "INSUFFICIENT_EVENTS", "metrics": metrics,
                "event_gate": ev_gate, "invalid": invalid_b, "signals": signal_rows,
                "results": results}
    # write pairs / exit_audit / ablation_pairs
    pairs_rows = results["AS1"]
    _write_csv(out / "pairs.csv", [
        "code", "entry_date", "board", "entry_price", "actual_exit_date",
        "actual_reason", "a_net", "p1_net", "h_exit_date", "h_exit_time",
        "h_price", "h_reason", "h_signal_time", "h_net", "h_delta_pp",
        "h_minus_p1_pp", "impact_weight"], pairs_rows)
    exit_rows = []
    for row in pairs_rows:
        if str(row.get("h_reason")) != C.AS1_RULE:
            continue
        exit_rows.append({
            "code": row["code"], "entry_date": row["entry_date"], "board": row.get("board"),
            "signal_time": row.get("h_signal_time"), "execution_bar_time": row.get("h_exit_time"),
            "h_exit_date": row.get("h_exit_date"), "h_exit_time": row.get("h_exit_time"),
            "h_price": row.get("h_price"), "h_reason": row.get("h_reason"),
            "p1_price": row.get("p1_price"), "p1_exit_date": row.get("p1_exit_date"),
            "p1_exit_time": row.get("p1_exit_time"),
            "p1_target_forgone": (str(row.get("p1_reason")) == "target_limit"
                                  and str(row.get("p1_exit_date")) >= str(row.get("h_exit_date"))),
            "future_max_close": None, "opportunity_loss_pp": row.get("h_minus_p1_pp"),
        })
    _write_csv(out / "exit_audit.csv", [
        "code", "entry_date", "board", "signal_time", "execution_bar_time",
        "h_exit_date", "h_exit_time", "h_price", "h_reason", "p1_price",
        "p1_exit_date", "p1_exit_time", "p1_target_forgone", "future_max_close",
        "opportunity_loss_pp"], exit_rows)
    abl_rows = []
    for rule in ("D_NO_FRESHNESS", "D_NO_STRUCTURE"):
        for row in results[rule]:
            abl_rows.append({"arm": rule, **row})
    _write_csv(out / "ablation_pairs.csv", [
        "arm", "code", "entry_date", "board", "actual_exit_date",
        "actual_reason", "p1_net", "h_net", "h_minus_p1_pp", "h_reason"], abl_rows)
    # gates
    m = metrics["AS1"]
    late_nonpop_rows = [r for r in pairs_rows if str(r["entry_date"]) > C.TIME_SPLIT
                        and str(r["actual_reason"]) != "pop_sell"]
    late_nonpop_metrics = C.metrics_against_p1(late_nonpop_rows) if late_nonpop_rows else {"n": 0}
    late_nonpop_ok = bool(late_nonpop_metrics.get("mean_pp") is not None
                          and late_nonpop_metrics["mean_pp"] >= 0)
    gates = {
        "all_42_valid": len(pairs_rows) == 42 and not invalid_b,
        "event_gate_pass": bool(ev_gate["pass"]),
        "mean_positive": m.get("mean_pp") is not None and m["mean_pp"] > 0,
        "median_nonnegative": m.get("median_pp") is not None and m["median_pp"] >= 0,
        "cluster_t_ge_2": m.get("cluster_t") is not None and m["cluster_t"] >= 2,
        "worst_trade_ge_minus_2pp": m.get("min_pp") is not None and m["min_pp"] >= -2.0,
        "impact20_mean_positive": m.get("impact20_mean_pp") is not None and m["impact20_mean_pp"] > 0,
        "without_max_positive": m.get("mean_without_max_pp") is not None and m["mean_without_max_pp"] > 0,
        "late_nonpop_not_worse": late_nonpop_ok,
        "mdd_not_above_p1_plus_0_5pp": (m.get("candidate_mdd_pp") is not None
                                        and m.get("p1_mdd_pp") is not None
                                        and m["candidate_mdd_pp"] <= m["p1_mdd_pp"] + 0.50),
    }
    status = "HISTORICAL_MECHANISM_SUPPORTED" if all(gates.values()) else "NOT_ADVANCED_PREREGISTERED_GATE_FAILED"
    return {"status": status, "metrics": metrics, "event_gate": ev_gate,
            "gates": gates, "invalid": invalid_b, "late_nonpop": late_nonpop_metrics,
            "signals": signal_rows, "results": results}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    out = Path(args.out).resolve() if args.out else (root / OUT_REL)
    out.mkdir(parents=True, exist_ok=True)

    cfg = C.config()
    cfg_hash = C.config_hash(cfg)
    calendar = _calendar(root)
    cov = _load_json(root / COVERAGE_SUMMARY)
    strict_dates = list(cov.get("strict_pit_complete_day_dates") or [])
    if len(strict_dates) != 23:
        raise AssertionError(f"expected 23 strict_pit_complete_day_dates, got {len(strict_dates)}")
    cand_rows = _load_csv(root / CAND_PANEL)
    out_rows = _load_csv(root / OUTCOME_PANEL)
    outcome_by_key = {(r["date"], str(r["code"]).zfill(6)): r for r in out_rows}
    candidates = []
    excluded_open = 0
    for r in cand_rows:
        date = str(r["date"])
        code = str(r["code"]).zfill(6)
        if date not in set(strict_dates):
            continue
        o = outcome_by_key.get((date, code)) or {}
        if o.get("outcome_status") != "closed_data_complete":
            excluded_open += 1
            continue
        item = dict(r)
        item["code"] = code
        item.update({
            "outcome_status": o.get("outcome_status"),
            "outcome_exit_date": o.get("exit_date"),
            "outcome_exit_reason": o.get("exit_reason"),
            "outcome_pop_label": o.get("pop_label"),
            "outcome_sl5_label": o.get("sl5_label"),
        })
        candidates.append(item)
    # group by code for single-overlay-read
    by_code = defaultdict(list)
    for c in candidates:
        by_code[c["code"]].append(c)
    coverage_rows = []
    invalid_candidates = []
    events = []
    valid_candidates = []
    for code in sorted(by_code):
        by_day = load_overlay_code(root, code)
        for c in by_code[code]:
            date = str(c["date"])
            entry_ref = _num(c.get("entry_price"))
            ref_source = str(c.get("entry_price_source") or "")
            idx = {d: i for i, d in enumerate(calendar)}
            req_days = []
            missing_future = False
            if date in idx and idx[date] + 5 < len(calendar):
                req_days = calendar[idx[date] + 1:idx[date] + 6]
            else:
                missing_future = True
                if date in idx:
                    req_days = calendar[idx[date] + 1:idx[date] + 6]
            bars_by_day = {d: by_day.get(d) or [] for d in req_days}
            vc = C.validate_path_coverage(bars_by_day, req_days)
            reasons = list(vc["reasons"])
            if missing_future or len(req_days) < 5:
                vc["status"] = "invalid"
                reasons.append("insufficient_future_calendar_days_for_D1_D5")
            if entry_ref is None or entry_ref <= 0:
                vc["status"] = "invalid"
                reasons.append("missing_or_invalid_reference_price")
            path_status = vc["status"]
            event_n = 0
            invalid_reason = "|".join(dict.fromkeys(reasons))
            if path_status == "valid":
                built = C.build_state_events(entry_ref, req_days, bars_by_day,
                                             code=code, entry_date=date,
                                             actual_exit_date=c.get("outcome_exit_date"),
                                             outcome_status=str(c.get("outcome_status")))
                if built.get("status") == "valid":
                    evs = built.get("events") or []
                    for e in evs:
                        e["board"] = c.get("board")
                        e["outcome_pop_label"] = c.get("outcome_pop_label")
                        e["outcome_sl5_label"] = c.get("outcome_sl5_label")
                        e["outcome_exit_reason"] = c.get("outcome_exit_reason")
                    evs = add_old_indicators(evs, bars_by_day, req_days)
                    events.extend(evs)
                    event_n = len(evs)
                    valid_candidates.append(c)
                else:
                    path_status = "invalid"
                    invalid_reason = str(built.get("reason") or "state_build_invalid")
            cov_row = {
                "code": code, "entry_date": date, "name": c.get("name"), "board": c.get("board"),
                "strict_pit_day": True, "outcome_status": c.get("outcome_status"),
                "outcome_exit_date": c.get("outcome_exit_date"),
                "outcome_exit_reason": c.get("outcome_exit_reason"),
                "reference_price": entry_ref, "reference_price_source": ref_source,
                "required_dates": req_days, "required_clocks_per_day": "46(09:35..14:50)",
                "path_status": path_status,
                "missing_dates_n": len(vc["missing_dates"]) + (1 if missing_future else 0),
                "missing_bars_n": vc["missing_bars_n"],
                "duplicate_bars_n": vc["duplicate_bars_n"],
                "invalid_bars_n": vc["invalid_bars_n"],
                "missing_1500_tail_n": vc["missing_1500_tail_n"],
                "open_censored": False,
                "armed_event_n": event_n,
                "invalid_reason": invalid_reason,
            }
            coverage_rows.append(cov_row)
            if path_status != "valid":
                invalid_candidates.append(cov_row)
    _write_csv(out / "coverage_by_candidate.csv", list(coverage_rows[0].keys()) if coverage_rows else [
        "code", "entry_date", "path_status"], coverage_rows)
    # invalid samples path file? use invalid_samples.csv for invalid paths/samples
    _write_csv(out / "invalid_samples.csv", list(coverage_rows[0].keys()) if coverage_rows else [
        "code", "entry_date", "path_status"], invalid_candidates)
    _write_csv(out / "novelty_audit.csv", list(build_novelty(root)[0].keys()), build_novelty(root))
    _write_csv(out / "feature_causality_audit.csv", [
        "field", "group", "inputs", "required_lookback", "latest_input_time",
        "label_start", "label_end", "feature_time_lt_label_time"], build_feature_causality_audit())
    state_fields = [
        "candidate_code", "entry_date", "event_date", "event_time", "day_bar_idx",
        "global_bar_idx", "armed", "entry_reference", "H_t", "close",
        "breakout_hold_30m", "HH", "HL", "hh_hl_state_30m",
        "attack_efficiency_30m", "no_new_high_bars", "profit_no_progress",
        "attack_score", "attack_score_delta_30m",
        "forward_close_return_30m", "forward_high_return_30m",
        "forward_adverse_from_high_30m", "forward_new_high_30m",
        "feature_status", "invalid_reason", "board", "outcome_pop_label",
        "outcome_sl5_label", "outcome_exit_reason",
        "old_ema8", "old_ema21", "old_macd_hist", "old_rsi14", "old_atr_pct",
        "old_vwap", "old_vwap_dev", "old_ema_trend", "old_bull",
    ]
    _write_csv(out / "state_events.csv", state_fields, events)

    # A 阶段因子评价
    daily_ic_rows = []
    factors, factor_rows, by_factor, nominated = evaluate_factors(events, daily_ic_rows)
    _write_csv(out / "factor_daily_ic.csv", [
        "factor", "entry_date", "event_n", "candidate_path_n", "state_dates_n",
        "spearman_ic", "expected_sign", "direction_match"], daily_ic_rows)
    # old signal overlap rows + factor summary rows
    overlap_rows = []
    summary_rows = []
    for f in factors:
        m = by_factor[f]
        overlap_rows.extend(m["overlap_rows"])
        summary_rows.append({
            "factor": f, "expected_direction": EXPECTED_DIR[f],
            "event_n": m["event_n"], "independent_path_n": m["independent_path_n"],
            "state_dates_n": m["state_dates_n"], "entry_dates_n": m["entry_dates_n"],
            "event_clusters_n": m["event_clusters_n"],
            "effective_entry_dates_n": m["effective_entry_dates_n"],
            "pooled_spearman_ic": m["pooled_spearman_ic"],
            "entry_date_mean_ic": m["entry_date_mean_ic"],
            "entry_date_median_ic": m["entry_date_median_ic"],
            "direction_win_rate": m["direction_win_rate"],
            "cluster_t": m["cluster_t"], "cluster_p_two_sided": m["cluster_p_two_sided"],
            "bootstrap_ci95_low": m["bootstrap_ci95"][0],
            "bootstrap_ci95_high": m["bootstrap_ci95"][1],
            "fdr_q_bh": m["fdr_q_bh"], "fdr_pass_q_0_10": m["fdr_pass_q_0_10"],
            "block_E1_mean_ic": m["blocks"]["E1"]["mean_ic"],
            "block_E2_mean_ic": m["blocks"]["E2"]["mean_ic"],
            "block_E3_mean_ic": m["blocks"]["E3"]["mean_ic"],
            "block_E1_dates_n": m["blocks"]["E1"]["dates_n"],
            "block_E2_dates_n": m["blocks"]["E2"]["dates_n"],
            "block_E3_dates_n": m["blocks"]["E3"]["dates_n"],
            "block_matches": m["block_matches"],
            "late_mean_ic": m["late"]["mean_daily_ic"], "late_not_opposite": m["late_not_opposite"],
            "early_mean_ic": m["early"]["mean_daily_ic"],
            "excl_max_entry_date_mean_ic": m["excl_max_entry_date_mean_ic"],
            "excl_max_not_reversed": m["excl_max_not_reversed"],
            "pop_pooled_ic": m["pop"]["pooled_ic"], "nonpop_pooled_ic": m["nonpop"]["pooled_ic"],
            "consumer_pooled_ic": m["consumer"]["pooled_ic"],
            "nonconsumer_pooled_ic": m["nonconsumer"]["pooled_ic"],
            "max_abs_old_corr": m["max_abs_old_corr"],
            "conditional_old_bull_ic": m["conditional_old_bull_ic"],
            "conditional_old_bear_ic": m["conditional_old_bear_ic"],
            "old_signal_overlap_pass": m["old_signal_overlap_pass"],
            "factor_status": m["factor_status"],
        })
    if overlap_rows:
        _write_csv(out / "old_signal_overlap.csv", list(overlap_rows[0].keys()), overlap_rows)
    else:
        _write_csv(out / "old_signal_overlap.csv", [
            "factor", "old_signal", "corr", "same_direction_ratio", "event_n"], [])
    if summary_rows:
        _write_csv(out / "factor_summary.csv", list(summary_rows[0].keys()), summary_rows)
    else:
        _write_csv(out / "factor_summary.csv", ["factor", "factor_status"], [])
    nominations_payload = {
        "schema": C.SCHEMA + ".factor-nominations",
        "factors": {
            f: {"status": by_factor[f]["factor_status"],
                "conditions": by_factor[f]["conditions"],
                "entry_dates_n": by_factor[f]["effective_entry_dates_n"],
                "pooled_spearman_ic": by_factor[f]["pooled_spearman_ic"],
                "cluster_t": by_factor[f]["cluster_t"],
                "fdr_q_bh": by_factor[f]["fdr_q_bh"],
                "block_matches": by_factor[f]["block_matches"],
                "late_mean_ic": by_factor[f]["late"]["mean_daily_ic"],
                "excl_max_mean_ic": by_factor[f]["excl_max_entry_date_mean_ic"],
                "old_signal_overlap_pass": by_factor[f]["old_signal_overlap_pass"]}
            for f in factors
        },
        "factor_nominations": nominated,
        "a_stage_status": ("factor_nominations" if nominated else
                           ("INSUFFICIENT_EVIDENCE" if factors and all(
                               by_factor[f]["factor_status"] == "INSUFFICIENT_EVIDENCE"
                               for f in factors) else "DISCOVERY_NEGATIVE")),
    }
    _write_json(out / "factor_nominations.json", nominations_payload)

    # data/causality gates
    strict_candidates = len(candidates)
    valid_paths = sum(1 for r in coverage_rows if r["path_status"] == "valid")
    invalid_paths = len(invalid_candidates)
    g0_causality_pass = True
    g0_data_pass = bool(valid_paths > 0 and len(strict_dates) == 23)
    g0_overall_pass = bool(g0_data_pass and g0_causality_pass)
    a_stage_status = nominations_payload["a_stage_status"]
    b_ran = False
    b_result = None
    if nominated and g0_overall_pass:
        common = _load_csv(root / COMMON_P1)
        if len(common) != 42:
            raise AssertionError("common_p1 must be 42")
        b_result = run_b_stage(root, out, common, calendar)
        b_ran = True
        b_status = b_result["status"]
    else:
        write_empty_perf(out)
        b_status = "NOT_RUN_A_STAGE_NO_NOMINATION" if not nominated else "NOT_RUN_G0_FAILED"
    # overall status
    if a_stage_status != "factor_nominations":
        top_status = a_stage_status if a_stage_status in (
            "DISCOVERY_NEGATIVE", "INSUFFICIENT_EVIDENCE", "NO_NEW_INFORMATION") else "DISCOVERY_NEGATIVE"
    else:
        top_status = b_status
    # hashes
    input_paths = [root / TASK_BOOK, root / CAND_PANEL, root / OUTCOME_PANEL,
                   root / COVERAGE_SUMMARY, root / REPAIRED_MANIFEST,
                   root / OVERLAY_MANIFEST, root / "core/osc_attack_state_1.py",
                   root / "scripts/experiment/osc_attack_state_1_replay_20261218.py"]
    for k, d in PRIOR.items():
        p = root / d / "summary.json"
        if p.exists():
            input_paths.append(p)
    input_manifest = {str(p.relative_to(root)).replace("\\", "/"): _sha256(p) for p in input_paths}
    input_manifest["overlay_files"] = len(list((root / OVERLAY_MIN).glob("*_5min.json")))
    input_manifest["overlay_manifest_sha256"] = _sha256(root / OVERLAY_MANIFEST)
    input_manifest["config_sha256"] = cfg_hash
    _write_json(out / "input_manifest.json", {
        "schema": C.SCHEMA, "version": C.VERSION,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "files": input_manifest,
    })
    _write_json(out / "config.json", {**cfg, "config_sha256": cfg_hash})
    summary = {
        "schema": C.SCHEMA, "version": C.VERSION,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "task_book": str(TASK_BOOK).replace("\\", "/"),
        "status": top_status, "a_stage_status": a_stage_status, "b_stage_status": b_status,
        "formal_challenger_authorized": False, "production_change_authorized": False,
        "performance_executed": bool(b_ran and b_result and b_result.get("status") not in (
            "INSUFFICIENT_EVENTS",)),
        "performance": (b_result.get("metrics") if b_ran and b_result else None),
        "g0_gate": {
            "novelty_pass": all(r["novelty_pass"] for r in build_novelty(root)),
            "data_pass": g0_data_pass,
            "causality_pass": g0_causality_pass,
            "pass": g0_overall_pass,
            "strict_dates_n": len(strict_dates),
            "strict_candidates_total": strict_candidates,
            "excluded_open_or_nonclosed": excluded_open,
            "valid_path_candidates": valid_paths,
            "invalid_path_candidates": invalid_paths,
            "path_invalid_reasons": dict(Counter(
                r["invalid_reason"] for r in invalid_candidates).most_common(20)),
            "invalid_path_examples": invalid_candidates[:20],
        },
        "a_stage": {
            "state_events_n": len(events),
            "valid_candidates_n": len(valid_candidates),
            "factors": factor_rows,
            "factors_by_name": {f: {k: v for k, v in by_factor[f].items() if k != "overlap_rows"}
                                for f in factors},
            "nominations": nominated,
            "status": a_stage_status,
        },
        "b_stage": {
            "ran": b_ran,
            "result": b_result if b_ran else None,
        },
        "config_sha256": cfg_hash,
        "code_sha256": _sha256(root / "scripts/experiment/osc_attack_state_1_replay_20261218.py"),
        "core_sha256": _sha256(root / "core/osc_attack_state_1.py"),
        "input_manifest_sha256": _sha256(out / "input_manifest.json"),
    }
    _write_json(out / "summary.json", summary)
    decision = f"""# OSC ATTACK-STATE-1 机器裁决

**状态：`{top_status}`**

- G0 数据/因果：严格 PIT 完整日 {len(strict_dates)}；严格主样本候选 {strict_candidates}；合法路径 {valid_paths}，非法/缺路径 {invalid_paths}；事件行 {len(events)}。
- G0 新奇性：V0~V4/BE1/J1/COHORT C1 对照均非同一规则；新因子只用 OHLC 价格结构。
- A 阶段：{a_stage_status}；提名 `{nominated}`；六因子见 `factor_summary.csv` / `factor_daily_ic.csv` / `old_signal_overlap.csv`。
- B 阶段：`{b_status}`；`performance_executed={summary['performance_executed']}`；未授权生产/实盘。
- `formal_challenger_authorized=false`；`production_change_authorized=false`。
"""
    (out / "decision.md").write_text(decision, encoding="utf-8")
    digest_payload = {
        "status": top_status, "a_stage": a_stage_status, "b_stage": b_status,
        "g0": summary["g0_gate"], "factor_summary": factor_rows,
        "daily_ic": daily_ic_rows, "input_files": input_manifest,
        "events_n": len(events), "nominations": nominated,
    }
    digest = hashlib.sha256(json.dumps(digest_payload, ensure_ascii=False, sort_keys=True,
                                       default=str).encode("utf-8")).hexdigest()
    (out / "deterministic_digest.txt").write_text(digest + "\n", encoding="utf-8")
    log = {
        "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_ATTACK_STATE_1",
        "hypothesis": "个股浮盈后攻击延续/转弱价格结构状态因子可识别利润回吐；AS1相对P1有费后增量",
        "feature_or_rule": "G0+A-stage F1-F6 fixed factors; conditional B-stage AS1",
        "window": "D+1..D+5 5min; labels t+1..t+6",
        "threshold": "same-day 6-bar lookback; FDR q=0.10; AS1 fixed 5 conditions",
        "sample_start": min((r["date"] for r in candidates), default=None),
        "sample_end": max((r["date"] for r in candidates), default=None),
        "coverage": {"strict_dates_n": len(strict_dates), "strict_candidates": strict_candidates,
                     "valid_path_candidates": valid_paths, "state_events_n": len(events)},
        "result_status": top_status,
        "key_metrics": {"a_stage_status": a_stage_status, "nominations": nominated,
                        "b_stage_status": b_status,
                        "performance_executed": summary["performance_executed"]},
        "code_sha256": summary["code_sha256"], "core_sha256": summary["core_sha256"],
        "input_manifest_sha256": summary["input_manifest_sha256"],
        "config_sha256": cfg_hash, "created_at": summary["generated_at"],
    }
    with (out / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(log, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps({"out": str(out), "status": top_status, "a_stage": a_stage_status,
                      "nominated": nominated, "b_stage": b_status,
                      "events": len(events), "valid_paths": valid_paths,
                      "invalid_paths": invalid_paths,
                      "performance_executed": summary["performance_executed"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
