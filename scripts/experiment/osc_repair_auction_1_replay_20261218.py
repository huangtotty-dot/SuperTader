# -*- coding: utf-8 -*-
"""OSC REPAIR-AUCTION-1：首次浮盈回撤修复失败状态机与 RA1 两阶段冻结研究。

严格两阶段隔离：
  --stage train   只读取 TRAIN 入场日（<=2026-11-13）的候选与 overlay 路径，不读取 VALIDATION 标签；
                  输出 train/ 产物与 train_freeze.json。
  --stage validate 仅当 TRAIN 有因子提名时运行；先核对 train_freeze_hash 与代码/配置/输入哈希，
                  再读取 VALIDATION 入场日（>=2026-11-16）的候选/overlay。
本脚本不读取 outcome_panel（strict_pit_complete_day 已保证全部标签闭合），避免 TRAIN 阶段接触 VALIDATION 标签。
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

from core import osc_repair_auction_1 as C  # noqa: E402
from core import osc_highpoint_engine as V0  # noqa: E402
from core import osc_attack_state_1 as ATK  # noqa: E402  (仅 overlap audit control)
from core import osc_attack_state_1 as _ATK_CORE  # noqa: E402

OUT_REL = Path("t_io/validation/osc_repair_auction_1_20261218")
TASK_BOOK = Path("doc/research/2026-12-18_OSC_REPAIR-AUCTION-1_首次回撤修复失败_探索任务书_DeepSeek.md")
REPAIRED_DIR = Path("t_io/validation/osc_entry_quality_discovery_20261218_repaired")
CAND_PANEL = REPAIRED_DIR / "candidate_panel.csv"
COVERAGE_SUMMARY = REPAIRED_DIR / "coverage_summary.json"
REPAIRED_MANIFEST = REPAIRED_DIR / "input_manifest.json"
COMMON_P1 = Path("t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv")
OVERLAY_DIR = Path("t_io/validation/osc_entry_quality_repair_20261218")
OVERLAY_MIN = OVERLAY_DIR / "minutes"
OVERLAY_MANIFEST = OVERLAY_DIR / "repair_manifest.json"
TRAIN_END = "2026-11-13"
VAL_START = "2026-11-16"
NUMERIC_DECIMALS = 12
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


def _round_float(v, digits=NUMERIC_DECIMALS):
    try:
        x = float(v)
        if not math.isfinite(x):
            return None
        return round(x, digits)
    except (TypeError, ValueError, OverflowError):
        return None


def _csv_value(v):
    if v is None:
        return "NA"
    if isinstance(v, (bool, np.bool_)):
        return "true" if bool(v) else "false"
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return _round_float(v)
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
            return _round_float(v)
        if isinstance(v, dict):
            return {str(k): clean(x) for k, x in sorted(v.items())}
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
    arr = sorted(float(v) for v in vals if v is not None and math.isfinite(float(v)))
    if len(arr) < 2:
        return [None, None]
    rng = random.Random(seed)
    means = []
    for _ in range(n):
        s = 0.0
        for _ in range(len(arr)):
            s += arr[rng.randrange(len(arr))]
        means.append(s / len(arr))
    means.sort()
    return [means[int(0.025 * n)], means[min(n - 1, int(0.975 * n))]]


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


def build_novelty():
    rows = [
        {"comparator": "V0~V4", "old_definition": "RSI/MACD/EMA/ATR/VWAP及EOD板块排名；R1-R4复杂高点/趋势/板块共振/目标滞涨",
         "old_inputs": "旧技术指标+EOD板块", "new_definition": "首次浮盈回撤后的第一段修复 episode；R1修复比例/R2方向成交量份额/R3中位收复失败次数/R4确认后破低/R5固定修复分",
         "differences": "条件路径限定首次回撤修复，只用价格结构与方向成交量，不用旧技术指标/板块；不是旧规则换名",
         "rules_identical": False, "old_indicators_main_feature": False, "novelty_pass": True},
        {"comparator": "BE1", "old_definition": "P1残差；armed后close<=entry*(1+成本)保本线退出",
         "old_inputs": "个股high/close、成本线", "new_definition": "修复失败状态：repair_ratio<0.5、up_volume_share<0.5、失败收复/确认后破低；非保本线",
         "differences": "BE1是成本保本；RA1/repair factors是回撤低点修复质量与方向成交量",
         "rules_identical": False, "old_indicators_main_feature": False, "novelty_pass": True},
        {"comparator": "J1", "old_definition": "行业板块成员below-VWAP广度×个股giveback>=1%",
         "old_inputs": "PIT板块成员、intraday VWAP", "new_definition": "只用个股价格结构首次回撤修复 episode；无板块成员/VWAP",
         "differences": "J1依赖不可恢复板块成员；RA1只研究首次回撤后的修复路径",
         "rules_identical": False, "old_indicators_main_feature": False, "novelty_pass": True},
        {"comparator": "COHORT C1", "old_definition": "同入场日OSC候选cohort below-entry share/delta×个股giveback",
         "old_inputs": "同期候选cohort", "new_definition": "无候选组；只看本持仓首次回撤修复 episode",
         "differences": "C1因cohort覆盖阻断；repair-auction不使用同批候选",
         "rules_identical": False, "old_indicators_main_feature": False, "novelty_pass": True},
        {"comparator": "ATTACK F1~F6/AS1", "old_definition": "全持有期攻击状态分：突破保持/HH-HL/上攻效率/无新高/固定分/分数衰减；AS1状态触发",
         "old_inputs": "全持有期5min价格结构", "new_definition": "只在首次浮盈回撤后的第一段已确认修复 episode 内评价；R1修复比例、R2方向成交量份额、R3中位收复失败、R4确认后破低、R5修复分",
         "differences": "ATTACK已关闭且不翻转；repair-auction改变研究对象为回撤-反弹-修复/失败条件路径，新增相对确认低点/固定中位/方向成交量",
         "rules_identical": False, "old_indicators_main_feature": False, "novelty_pass": True},
    ]
    return rows


def build_causality():
    return [
        {"field": "anchor_high", "inputs": "D+1..t running high at first close<=H*0.99 after armed",
         "latest_input_time": "t_close", "future_used": False, "notes": "frozen at episode start; no later H change"},
        {"field": "provisional_low / low_age", "inputs": "low[start..j] each completed bar",
         "latest_input_time": "t_low", "future_used": False, "notes": "updates only on strict new low; confirm at low_age>=3"},
        {"field": "repair_low / mid_level", "inputs": "provisional_low and anchor_high at first low_age>=3",
         "latest_input_time": "t_confirm_close", "future_used": False,
         "notes": "frozen at confirmation; later lower low never rewrites repair_low/mid_level"},
        {"field": "repair_ratio (R1)", "inputs": "close[t], repair_low, anchor_high",
         "latest_input_time": "t_close", "future_used": False,
         "notes": "denominator anchor_high-repair_low must be >0"},
        {"field": "up_volume_share (R2)", "inputs": "volume[j], close[j], close[j-1] for j=confirm..t; j-1 may be before confirm",
         "latest_input_time": "t_close/volume", "future_used": False,
         "notes": "flat bars excluded; zero directional denominator invalid not 0.5"},
        {"field": "failed_reclaim_count (R3)", "inputs": "reclaim_state[j]=close[j]>=mid_level from confirm onward",
         "latest_input_time": "t_close", "future_used": False,
         "notes": "counts true->false transitions; initial false not counted; pre-confirm crossing ignored"},
        {"field": "new_low_after_confirmation (R4)", "inputs": "low[j] after confirm only",
         "latest_input_time": "t_low", "future_used": False,
         "notes": "irreversible true if low<repair_low after confirm; confirm bar itself not retroactively checked"},
        {"field": "repair_score (R5)", "inputs": "clip(R1,0,1), R2, exp(-R3), 0/1 from R4",
         "latest_input_time": "t_close", "future_used": False,
         "notes": "any invalid component -> score invalid; fixed equal weights"},
        {"field": "forward_close_return_30m", "inputs": "close[t+6]/close[t]-1; same-day t+1..t+6",
         "latest_input_time": "t+6_close", "future_used": True, "notes": "label only; starts strictly at t+1"},
        {"field": "forward_high_return_30m / adverse / full_repair", "inputs": "high/low[t+1..t+6], anchor_high",
         "latest_input_time": "t+6", "future_used": True, "notes": "labels only; not used in current features"},
        {"field": "RA1 signal", "inputs": "confirmed episode state at t; next bar open execution; P1 target priority",
         "latest_input_time": "t_close", "future_used": False, "notes": "D+1 10:00前禁用；不按固定时钟卖出"},
    ]


def _prepare_stage_candidates(root: Path, stage: str):
    cs = _load_json(root / COVERAGE_SUMMARY)
    strict = sorted(cs.get("strict_pit_complete_day_dates") or [])
    if len(strict) != 23:
        raise AssertionError("strict dates must be 23")
    if stage == "train":
        dates = [d for d in strict if d <= TRAIN_END]
    else:
        dates = [d for d in strict if d >= VAL_START]
    rows = _load_csv(root / CAND_PANEL)
    selected = []
    for r in rows:
        if str(r["date"]) not in set(dates):
            continue
        item = dict(r)
        item["code"] = str(r["code"]).zfill(6)
        selected.append(item)
    return dates, selected


def process_candidates(root: Path, calendar: list[str], candidates: list[dict]):
    by_code = defaultdict(list)
    for c in candidates:
        by_code[c["code"]].append(c)
    coverage_rows = []
    episode_rows = []
    events = []
    confirmed_episode_keys = set()
    for code in sorted(by_code):
        by_day = load_overlay_code(root, code)
        for c in by_code[code]:
            date = str(c["date"])
            board = c.get("board")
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
            invalid_reason = "|".join(dict.fromkeys(reasons))
            ep = None
            event_n = 0
            if path_status == "valid":
                built = C.build_repair_state_events(entry_ref, req_days, bars_by_day,
                                                    code=code, entry_date=date,
                                                    actual_exit_date=None,
                                                    outcome_status="strict_pit_closed_complete")
                if built.get("status") != "valid":
                    path_status = "invalid"
                    invalid_reason = str(built.get("reason") or "repair_build_invalid")
                else:
                    ep = built.get("episode") or {}
                    evs = built.get("events") or []
                    # pop proxy / board attached for slices; no outcome_panel read (strict isolation)
                    e1 = (bars_by_day.get(req_days[0]) or []) if req_days else []
                    e1_high = None
                    for r in e1:
                        if isinstance(r, dict) and str(r.get("time") or "")[11:16] in C.POP_DAY_CLOCKS:
                            h = _num(r.get("high"))
                            if h is not None:
                                e1_high = h if e1_high is None else max(e1_high, h)
                    pop_proxy = bool(e1_high is not None and e1_high >= entry_ref * 1.02)
                    # ATTACK control series only for overlap audit
                    atk_series = _ATK_CORE.build_attack_series(entry_ref, req_days, bars_by_day)
                    atk_by_time = {x["event_time"]: x for x in (atk_series.get("bars") or [])}
                    # old indicators only for overlap audit
                    old_rows = []
                    for day in req_days:
                        for r in bars_by_day.get(day) or []:
                            if isinstance(r, dict) and C.valid_bar(r):
                                old_rows.append({k: r.get(k) for k in ("time", "open", "high", "low", "close", "volume")})
                    old_df = V0.prepare_bars(old_rows) if old_rows else None
                    old_by_time = ({str(r["time"]): r for r in old_df.to_dict("records")}
                                   if old_df is not None else {})
                    for e in evs:
                        item = dict(e)
                        item["board"] = board
                        item["pop_proxy"] = pop_proxy
                        item["invalid_reason"] = e.get("invalid_reason")
                        old = old_by_time.get(str(e.get("event_time")))
                        if old:
                            e8, e21 = _num(old.get("ema8")), _num(old.get("ema21"))
                            macd = _num(old.get("macd_hist"))
                            rsi = _num(old.get("rsi14"))
                            vwap = _num(old.get("vwap"))
                            item.update({
                                "old_ema_trend": (e8 - e21) if e8 is not None and e21 is not None else None,
                                "old_macd_hist": macd, "old_rsi14": rsi,
                                "old_atr_pct": _num(old.get("atr_pct")),
                                "old_vwap_dev": (float(e["close"]) / vwap - 1.0) if vwap and vwap > 0 else None,
                                "old_vol_ratio": _num(old.get("vol_ratio")),
                                "old_bull": (bool(e8 > e21 and macd > 0 and rsi >= 50)
                                             if None not in (e8, e21, macd, rsi) else None),
                            })
                        else:
                            item.update({"old_ema_trend": None, "old_macd_hist": None,
                                         "old_rsi14": None, "old_atr_pct": None,
                                         "old_vwap_dev": None, "old_vol_ratio": None,
                                         "old_bull": None})
                        atk = atk_by_time.get(str(e.get("event_time"))) or {}
                        item.update({
                            "attack_F1": atk.get("breakout_hold_30m"),
                            "attack_F2": atk.get("hh_hl_state_30m"),
                            "attack_F3": atk.get("attack_efficiency_30m"),
                            "attack_F4": atk.get("no_new_high_bars"),
                            "attack_F5": atk.get("attack_score"),
                            "attack_F6": atk.get("attack_score_delta_30m"),
                        })
                        events.append(item)
                    event_n = len(evs)
                    if ep.get("valid_episode"):
                        confirmed_episode_keys.add((date, code))
            cov = {
                "code": code, "entry_date": date, "name": c.get("name"), "board": board,
                "reference_price": entry_ref, "reference_price_source": ref_source,
                "required_dates": req_days, "required_clocks_per_day": "46(09:35..14:50)",
                "path_status": path_status, "missing_dates_n": len(vc["missing_dates"]) + (1 if missing_future else 0),
                "missing_bars_n": vc["missing_bars_n"], "duplicate_bars_n": vc["duplicate_bars_n"],
                "invalid_bars_n": vc["invalid_bars_n"], "missing_1500_tail_n": vc["missing_1500_tail_n"],
                "open_censored": False, "armed_event_n": event_n,
                "invalid_reason": invalid_reason,
            }
            coverage_rows.append(cov)
            er = {
                "candidate_code": code, "entry_date": date, "board": board,
                "reference_price": entry_ref, "path_status": path_status,
                "episode_started": bool(ep.get("episode_started")) if ep else False,
                "anchor_high": ep.get("anchor_high") if ep else None,
                "episode_start_index": ep.get("start_index") if ep else None,
                "episode_start_time": ep.get("start_time") if ep else None,
                "provisional_low": ep.get("provisional_low") if ep else None,
                "low_age_final": ep.get("low_age") if ep else None,
                "repair_confirmed": bool(ep.get("repair_confirmed")) if ep else False,
                "repair_low": ep.get("repair_low") if ep else None,
                "mid_level": ep.get("mid_level") if ep else None,
                "repair_confirm_index": ep.get("repair_confirm_index") if ep else None,
                "repair_confirm_time": ep.get("repair_confirm_time") if ep else None,
                "episode_end_index": ep.get("end_index") if ep else None,
                "episode_end_time": ep.get("end_time") if ep else None,
                "episode_end_reason": ep.get("end_reason") if ep else (
                    path_status if path_status != "valid" else None),
                "valid_episode": bool(ep.get("valid_episode")) if ep else False,
                "new_low_after_confirmation": ep.get("new_low_after_confirmation") if ep else None,
                "failed_reclaim_count_final": ep.get("failed_reclaim_count") if ep else None,
                "up_volume_share_final": ep.get("up_volume_share") if ep else None,
                "repair_events_n": event_n,
                "invalid_reason": invalid_reason,
            }
            episode_rows.append(er)
    return coverage_rows, episode_rows, events, confirmed_episode_keys


def evaluate_factors(events, confirmed_episode_keys, daily_ic_rows, block_defs):
    if not events:
        return [], [], {}, []
    by_factor = {}
    for factor in FACTORS:
        raw = RAW[factor]
        exp = EXPECTED_DIR[factor]
        valid = [e for e in events if _num(e.get(raw)) is not None
                 and _num(e.get("forward_close_return_30m")) is not None]
        event_n = len(valid)
        path_n = len({(e["candidate_code"], e["entry_date"]) for e in valid})
        episode_n = len({(e["candidate_code"], e["entry_date"]) for e in valid})
        state_dates_n = len({e["event_date"] for e in valid})
        entry_dates_n = len({e["entry_date"] for e in valid})
        event_clusters_n = len({(e["candidate_code"], e["entry_date"], e["event_date"]) for e in valid})
        pooled_ic, pooled_n = _spearman([e.get(raw) for e in valid],
                                        [e.get("forward_close_return_30m") for e in valid])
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
                "direction_match": bool(ic is not None and ic * exp > 0),
            })
        valid_ics = [(d, x["ic"]) for d, x in sorted(daily.items()) if x["ic"] is not None]
        eff_dates = len(valid_ics)
        ics_sorted = sorted(x for _, x in valid_ics)
        ics = [x for _, x in valid_ics]
        mean_ic = (sum(ics) / len(ics)) if ics else None
        med_ic = C.median(ics)
        win_rate = (sum(1 for x in ics if x * exp > 0) / len(ics)) if ics else None
        cluster_t = C.tstat(ics)
        cluster_p = None
        if len(ics) >= 2 and float(np.std(ics, ddof=1)) > 0:
            try:
                cluster_p = float(ttest_1samp(ics, 0.0).pvalue)
            except Exception:
                cluster_p = None
        ci = _bootstrap_ci(ics)
        blocks = {}
        block_matches = 0
        for bname, start, end in block_defs:
            bics = [x for d, x in valid_ics if start <= d <= end]
            b_events = [e for e in valid if start <= str(e["entry_date"]) <= end]
            bpool, _ = _spearman([e.get(raw) for e in b_events],
                                 [e.get("forward_close_return_30m") for e in b_events])
            bmean = (sum(bics) / len(bics)) if bics else None
            bmed = C.median(bics)
            match = bool(bmean is not None and bmean * exp > 0)
            if match:
                block_matches += 1
            blocks[bname] = {"dates_n": len(bics), "mean_ic": bmean, "median_ic": bmed,
                             "pooled_ic": bpool, "direction_match": match, "events_n": len(b_events)}
        # remove max positive contribution entry date
        if valid_ics:
            max_pos = max(valid_ics, key=lambda t: (exp * t[1], t[0]))
            remaining = [x for d, x in valid_ics if d != max_pos[0]]
            excl_mean = (sum(remaining) / len(remaining)) if remaining else None
        else:
            max_pos = (None, None)
            excl_mean = None
        excl_not_reversed = bool(excl_mean is not None and excl_mean * exp >= 0)
        # slices
        def _subset_ic(pred):
            sub = [e for e in valid if pred(e)]
            return _spearman([e.get(raw) for e in sub],
                             [e.get("forward_close_return_30m") for e in sub])[0], len(sub)
        pop_ic, pop_n = _subset_ic(lambda e: bool(e.get("pop_proxy")))
        nonpop_ic, nonpop_n = _subset_ic(lambda e: not bool(e.get("pop_proxy")))
        cons_ic, cons_n = _subset_ic(lambda e: str(e.get("board")) == "大消费")
        noncons_ic, noncons_n = _subset_ic(lambda e: str(e.get("board")) != "大消费")
        # overlap audit: old signals + ATTACK
        controls = {
            "old_ema_trend": "old_ema_trend", "old_macd_hist": "old_macd_hist",
            "old_rsi14": "old_rsi14", "old_atr_pct": "old_atr_pct",
            "old_vwap_dev": "old_vwap_dev", "old_vol_ratio": "old_vol_ratio",
            "attack_F1": "attack_F1", "attack_F2": "attack_F2",
            "attack_F3": "attack_F3", "attack_F4": "attack_F4",
            "attack_F5": "attack_F5", "attack_F6": "attack_F6",
        }
        overlap_rows = []
        max_abs_old_corr = 0.0
        max_abs_attack_corr = 0.0
        for cname, col in controls.items():
            corr, n = _spearman([e.get(raw) for e in valid], [e.get(col) for e in valid])
            vals = sorted([_num(e.get(col)) for e in valid if _num(e.get(col)) is not None])
            med = (vals[len(vals) // 2] if len(vals) % 2 else
                   (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2.0) if vals else None
            high = [e for e in valid if _num(e.get(col)) is not None and _num(e.get(col)) > med] if med is not None else []
            low = [e for e in valid if _num(e.get(col)) is not None and _num(e.get(col)) <= med] if med is not None else []
            hi_ic, hi_n = _spearman([e.get(raw) for e in high],
                                    [e.get("forward_close_return_30m") for e in high])
            lo_ic, lo_n = _spearman([e.get(raw) for e in low],
                                    [e.get("forward_close_return_30m") for e in low])
            inc = bool(hi_ic is not None and lo_ic is not None
                       and hi_ic * exp > 0 and lo_ic * exp > 0)
            if corr is not None:
                if cname.startswith("old_"):
                    max_abs_old_corr = max(max_abs_old_corr, abs(corr))
                else:
                    max_abs_attack_corr = max(max_abs_attack_corr, abs(corr))
            overlap_rows.append({
                "factor": factor, "control": cname, "control_column": col,
                "spearman_corr": corr, "finite_n": n,
                "high_stratum_ic": hi_ic, "high_stratum_n": hi_n,
                "low_stratum_ic": lo_ic, "low_stratum_n": lo_n,
                "incremental_same_direction": inc,
                "old_high_synonym": bool(cname.startswith("old_") and corr is not None
                                         and abs(corr) >= 0.85),
                "notes": "old/ATTACK control only; not used in RA1",
            })
        # old_bull composite true/false
        bull = [e for e in valid if e.get("old_bull") is True]
        bear = [e for e in valid if e.get("old_bull") is False]
        bull_ic, bull_n = _spearman([e.get(raw) for e in bull],
                                    [e.get("forward_close_return_30m") for e in bull])
        bear_ic, bear_n = _spearman([e.get(raw) for e in bear],
                                    [e.get("forward_close_return_30m") for e in bear])
        old_bull_inc = bool(bull_ic is not None and bear_ic is not None
                            and bull_ic * exp > 0 and bear_ic * exp > 0)
        overlap_rows.append({
            "factor": factor, "control": "old_bull_composite",
            "control_column": "old_ema_trend>0 & old_macd_hist>0 & old_rsi14>=50",
            "spearman_corr": None, "finite_n": bull_n + bear_n,
            "high_stratum_ic": bull_ic, "high_stratum_n": bull_n,
            "low_stratum_ic": bear_ic, "low_stratum_n": bear_n,
            "incremental_same_direction": old_bull_inc,
            "old_high_synonym": False,
            "notes": "old_bull true/false strata both must match expected direction",
        })
        attack_controls = [r for r in overlap_rows if r["control"].startswith("attack_F")]
        attack_inc_n = sum(1 for r in attack_controls if r["incremental_same_direction"])
        highly_syn = bool(max_abs_old_corr >= 0.85 or max_abs_attack_corr >= 0.85)
        overlap_pass = bool((not highly_syn) and old_bull_inc
                            and attack_inc_n >= 4)
        by_factor[factor] = {
            "event_n": event_n, "independent_path_n": path_n,
            "confirmed_episode_n": len(confirmed_episode_keys),
            "state_dates_n": state_dates_n, "entry_dates_n": entry_dates_n,
            "event_clusters_n": event_clusters_n,
            "effective_entry_dates_n": eff_dates,
            "pooled_spearman_ic": pooled_ic, "pooled_event_n": pooled_n,
            "entry_date_mean_ic": mean_ic, "entry_date_median_ic": med_ic,
            "direction_win_rate": win_rate, "cluster_t": cluster_t,
            "cluster_p_two_sided": cluster_p, "bootstrap_ci95": ci,
            "blocks": blocks, "block_matches": block_matches,
            "excl_max_entry_date": max_pos[0],
            "excl_max_entry_date_mean_ic": excl_mean,
            "excl_max_not_reversed": excl_not_reversed,
            "pop": {"pooled_ic": pop_ic, "events_n": pop_n},
            "nonpop": {"pooled_ic": nonpop_ic, "events_n": nonpop_n},
            "consumer": {"pooled_ic": cons_ic, "events_n": cons_n},
            "nonconsumer": {"pooled_ic": noncons_ic, "events_n": noncons_n},
            "max_abs_old_corr": max_abs_old_corr,
            "max_abs_attack_corr": max_abs_attack_corr,
            "old_bull_incremental": old_bull_inc,
            "old_bull_bull_ic": bull_ic, "old_bull_bear_ic": bear_ic,
            "attack_controls_incremental_n": attack_inc_n,
            "old_signal_overlap_pass": overlap_pass,
            "highly_synonymous": highly_syn,
            "overlap_rows": overlap_rows,
        }
    pvals = [by_factor[f]["cluster_p_two_sided"] for f in FACTORS]
    qs = _bh_fdr(pvals, C.FDR_Q)
    for f, q in zip(FACTORS, qs):
        by_factor[f]["fdr_q_bh"] = q
        by_factor[f]["fdr_pass_q_0_10"] = bool(q is not None and q <= C.FDR_Q)
    nominated = []
    for f in FACTORS:
        m = by_factor[f]
        exp = EXPECTED_DIR[f]
        mean_ic = m["entry_date_mean_ic"]
        pooled = m["pooled_spearman_ic"]
        insufficient = (m["effective_entry_dates_n"] < C.MIN_TRAIN_ENTRY_DATES
                        or m["confirmed_episode_n"] < C.MIN_TRAIN_CONFIRMED_EPISODES)
        # main direction MUST use entry-date clustered mean IC; pooled opposite cannot nominate
        primary_dir_ok = bool(mean_ic is not None and mean_ic * exp > 0)
        pooled_cluster_not_opposite = not (pooled is not None and mean_ic is not None
                                           and pooled * mean_ic < 0)
        conditions = {
            "effective_entry_dates_ge_6_and_confirmed_episodes_ge_20": not insufficient,
            "primary_direction_entry_date_mean_matches_expected": primary_dir_ok,
            "pooled_and_cluster_not_opposite": bool(pooled_cluster_not_opposite),
            "fdr_q_le_0_10": bool(m["fdr_pass_q_0_10"]),
            "excl_max_not_reversed": bool(m["excl_max_not_reversed"]),
            "old_signal_and_attack_overlap_new_info": bool(m["old_signal_overlap_pass"]),
        }
        if insufficient:
            status = "INSUFFICIENT_EVIDENCE"
        elif m["highly_synonymous"] and not m["old_signal_overlap_pass"]:
            status = "NO_NEW_INFORMATION"
        elif all(conditions.values()):
            status = "NOMINATED"
            nominated.append(f)
        else:
            status = "DISCOVERY_NEGATIVE"
        m["conditions"] = conditions
        m["factor_status"] = status
    return FACTORS, [by_factor[f] for f in FACTORS], by_factor, nominated


def _factor_summary_fields():
    return [
        "factor", "expected_direction", "event_n", "independent_path_n",
        "confirmed_episode_n", "state_dates_n", "entry_dates_n", "event_clusters_n",
        "effective_entry_dates_n", "pooled_spearman_ic", "entry_date_mean_ic",
        "entry_date_median_ic", "direction_win_rate", "cluster_t",
        "cluster_p_two_sided", "bootstrap_ci95_low", "bootstrap_ci95_high",
        "fdr_q_bh", "fdr_pass_q_0_10", "excl_max_entry_date",
        "excl_max_entry_date_mean_ic", "excl_max_not_reversed",
        "block_E1_dates_n", "block_E2_dates_n", "block_E3_dates_n",
        "block_E1_mean_ic", "block_E2_mean_ic", "block_E3_mean_ic",
        "block_matches", "pop_pooled_ic", "nonpop_pooled_ic",
        "consumer_pooled_ic", "nonconsumer_pooled_ic",
        "max_abs_old_corr", "max_abs_attack_corr", "old_bull_incremental",
        "attack_controls_incremental_n", "old_signal_overlap_pass",
        "highly_synonymous", "factor_status",
    ]


def _summarize_factor_rows(factors, by_factor):
    out = []
    for f in factors:
        m = by_factor[f]
        blocks = m["blocks"]
        out.append({
            "factor": f, "expected_direction": EXPECTED_DIR[f],
            "event_n": m["event_n"], "independent_path_n": m["independent_path_n"],
            "confirmed_episode_n": m["confirmed_episode_n"],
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
            "excl_max_entry_date": m["excl_max_entry_date"],
            "excl_max_entry_date_mean_ic": m["excl_max_entry_date_mean_ic"],
            "excl_max_not_reversed": m["excl_max_not_reversed"],
            "block_E1_dates_n": (blocks.get("E1") or {}).get("dates_n"),
            "block_E2_dates_n": (blocks.get("E2") or {}).get("dates_n"),
            "block_E3_dates_n": (blocks.get("E3") or {}).get("dates_n"),
            "block_E1_mean_ic": (blocks.get("E1") or {}).get("mean_ic"),
            "block_E2_mean_ic": (blocks.get("E2") or {}).get("mean_ic"),
            "block_E3_mean_ic": (blocks.get("E3") or {}).get("mean_ic"),
            "block_matches": m["block_matches"],
            "pop_pooled_ic": m["pop"]["pooled_ic"], "nonpop_pooled_ic": m["nonpop"]["pooled_ic"],
            "consumer_pooled_ic": m["consumer"]["pooled_ic"],
            "nonconsumer_pooled_ic": m["nonconsumer"]["pooled_ic"],
            "max_abs_old_corr": m["max_abs_old_corr"],
            "max_abs_attack_corr": m["max_abs_attack_corr"],
            "old_bull_incremental": m["old_bull_incremental"],
            "attack_controls_incremental_n": m["attack_controls_incremental_n"],
            "old_signal_overlap_pass": m["old_signal_overlap_pass"],
            "highly_synonymous": m["highly_synonymous"],
            "factor_status": m["factor_status"],
        })
    return out


def _factor_definition_hash():
    cfg = C.config()
    payload = {k: cfg[k] for k in (
        "version", "factors", "factor_expected_direction", "labels",
        "arm_high_return", "drawdown_start_threshold", "low_age_confirm",
        "lookback_and_label_bars", "label_horizon_bars",
        "repair_score_formula", "ra1_conditions", "first_confirmed_episode_only",
        "future_labels_same_day_only", "fdr_q")}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _ra1_rule_hash():
    cfg = C.config()
    payload = {"version": cfg["version"], "ra1_conditions": cfg["ra1_conditions"],
               "early_pop_window": cfg["early_pop_window"],
               "p1_target_priority": cfg["p1_target_priority"],
               "single_exit_only": cfg["single_exit_only"],
               "next_bar_open_only": cfg["next_bar_open_only"],
               "locked_sell_rule": cfg["locked_sell_rule"],
               "roundtrip_cost": cfg["roundtrip_cost"], "tick": cfg["tick"],
               "event_min_changed": cfg["event_min_changed"],
               "event_min_exit_days": cfg["event_min_exit_days"],
               "event_min_entry_dates": cfg["event_min_entry_dates"]}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _write_empty_perf(out: Path):
    _write_csv(out / "signals.csv", [
        "code", "entry_date", "held_trading_day", "bar_time", "signal_time",
        "execution", "status", "rules", "close", "episode_started",
        "repair_confirmed", "in_episode", "bars_since_confirm", "repair_ratio",
        "up_volume_share", "failed_reclaim_count", "new_low_after_confirmation",
        "repair_score", "episode_started_ok", "close_above_entry_ok",
        "since_confirm_ok", "repair_ratio_ok", "up_volume_ok", "failure_evidence_ok"], [])
    _write_csv(out / "pairs.csv", [
        "code", "entry_date", "board", "entry_price", "actual_exit_date",
        "actual_reason", "a_net", "p1_net", "h_exit_date", "h_exit_time",
        "h_price", "h_reason", "h_signal_time", "h_net", "h_delta_pp",
        "h_minus_p1_pp", "impact_weight"], [])
    _write_csv(out / "exit_audit.csv", [
        "code", "entry_date", "board", "signal_time", "execution_bar_time",
        "h_exit_date", "h_exit_time", "h_price", "h_reason", "p1_price",
        "p1_exit_date", "p1_exit_time", "p1_target_forgone", "future_max_close",
        "future_max_high", "opportunity_loss_pp"], [])


def _write_stage_common(out_dir: Path, root_out: Path, stage: str,
                        coverage_rows, episode_rows, events, daily_ic_rows,
                        factor_rows, overlap_rows, nominations_payload,
                        input_manifest, cfg_hash, meta):
    fields_state = [
        "candidate_code", "entry_date", "event_date", "event_time", "day_bar_idx",
        "global_bar_idx", "armed", "entry_reference", "H_t", "close",
        "anchor_high", "repair_low", "mid_level", "repair_confirm_index",
        "repair_confirm_time", "bars_since_confirm", "repair_ratio",
        "repair_ratio_clipped", "up_volume_share", "up_volume", "down_volume",
        "failed_reclaim_count", "new_low_after_confirmation", "repair_score",
        "feature_status", "invalid_reason",
        "forward_close_return_30m", "forward_high_return_30m",
        "forward_adverse_from_anchor_30m", "forward_full_repair_30m",
        "board", "pop_proxy", "old_ema_trend", "old_macd_hist", "old_rsi14",
        "old_atr_pct", "old_vwap_dev", "old_vol_ratio", "old_bull",
        "attack_F1", "attack_F2", "attack_F3", "attack_F4", "attack_F5", "attack_F6",
    ]
    _write_csv(out_dir / "coverage_by_candidate.csv",
               list(coverage_rows[0].keys()) if coverage_rows else ["code", "entry_date", "path_status"],
               coverage_rows)
    _write_csv(out_dir / "repair_episodes.csv",
               list(episode_rows[0].keys()) if episode_rows else ["candidate_code", "entry_date"],
               episode_rows)
    _write_csv(out_dir / "repair_state_events.csv", fields_state, events)
    _write_csv(out_dir / "factor_daily_ic.csv", [
        "factor", "entry_date", "event_n", "candidate_path_n", "state_dates_n",
        "spearman_ic", "expected_sign", "direction_match"], daily_ic_rows)
    _write_csv(out_dir / "factor_summary.csv", _factor_summary_fields(), factor_rows)
    if overlap_rows:
        _write_csv(out_dir / "old_signal_overlap.csv", list(overlap_rows[0].keys()), overlap_rows)
    else:
        _write_csv(out_dir / "old_signal_overlap.csv", ["factor", "control"], [])
    _write_json(out_dir / "factor_nominations.json", nominations_payload)
    _write_json(out_dir / "config.json", {**C.config(), "config_sha256": cfg_hash})
    _write_json(out_dir / "input_manifest.json", {
        "schema": C.SCHEMA, "version": C.VERSION, "stage": stage,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "files": input_manifest,
    })
    # copy shared artifacts to root output for required top-level inventory without overwriting stage dirs
    root_out.mkdir(parents=True, exist_ok=True)
    for name in ("config.json", "input_manifest.json", "novelty_audit.csv",
                 "feature_causality_audit.csv", "coverage_by_candidate.csv",
                 "repair_episodes.csv", "repair_state_events.csv", "factor_daily_ic.csv",
                 "factor_summary.csv", "old_signal_overlap.csv", "factor_nominations.json"):
        src = out_dir / name
        dst = root_out / name
        if src.exists() and src != dst:
            dst.write_bytes(src.read_bytes())


def run_train(root: Path, out_dir: Path):
    root_out = out_dir.parent
    cfg = C.config()
    cfg_hash = C.config_hash(cfg)
    calendar = _calendar(root)
    dates, candidates = _prepare_stage_candidates(root, "train")
    coverage_rows, episode_rows, events, confirmed_keys = process_candidates(
        root, calendar, candidates)
    novelty = build_novelty()
    causality = build_causality()
    _write_csv(out_dir / "novelty_audit.csv", list(novelty[0].keys()), novelty)
    _write_csv(out_dir / "feature_causality_audit.csv",
               list(causality[0].keys()), causality)
    daily_ic_rows = []
    factors, factor_rows, by_factor, nominated = evaluate_factors(
        events, confirmed_keys, daily_ic_rows, C.TRAIN_BLOCKS)
    factor_rows = _summarize_factor_rows(factors, by_factor) if factors else []
    overlap_rows = []
    for f in factors:
        overlap_rows.extend(by_factor[f]["overlap_rows"])
    nominations_payload = {
        "schema": C.SCHEMA + ".train-nominations",
        "stage": "train",
        "factors": {f: {"status": by_factor[f]["factor_status"],
                        "conditions": by_factor[f]["conditions"],
                        "entry_date_mean_ic": by_factor[f]["entry_date_mean_ic"],
                        "pooled_spearman_ic": by_factor[f]["pooled_spearman_ic"],
                        "cluster_t": by_factor[f]["cluster_t"],
                        "cluster_p_two_sided": by_factor[f]["cluster_p_two_sided"],
                        "fdr_q_bh": by_factor[f]["fdr_q_bh"],
                        "excl_max_not_reversed": by_factor[f]["excl_max_not_reversed"],
                        "old_signal_overlap_pass": by_factor[f]["old_signal_overlap_pass"]}
                    for f in factors} if factors else {},
        "factor_nominations": nominated,
        "a_stage_status": ("factor_nominations" if nominated else
                           ("INSUFFICIENT_EVIDENCE" if factors and all(
                               by_factor[f]["factor_status"] == "INSUFFICIENT_EVIDENCE"
                               for f in factors) else "DISCOVERY_NEGATIVE")),
    }
    # input hashes: no outcome_panel read; candidate panel has no outcome labels
    input_paths = [root / TASK_BOOK, root / CAND_PANEL, root / COVERAGE_SUMMARY,
                   root / REPAIRED_MANIFEST, root / OVERLAY_MANIFEST,
                   root / "core/osc_repair_auction_1.py",
                   root / "scripts/experiment/osc_repair_auction_1_replay_20261218.py"]
    input_manifest = {str(p.relative_to(root)).replace("\\", "/"): _sha256(p)
                      for p in input_paths}
    input_manifest["overlay_files"] = len(list((root / OVERLAY_MIN).glob("*_5min.json")))
    input_manifest["overlay_manifest_sha256"] = _sha256(root / OVERLAY_MANIFEST)
    input_manifest["config_sha256"] = cfg_hash
    input_manifest["outcome_panel_read"] = False
    input_manifest["train_dates"] = dates
    _write_stage_common(out_dir, root_out, "train", coverage_rows, episode_rows,
                        events, daily_ic_rows, factor_rows, overlap_rows,
                        nominations_payload, input_manifest, cfg_hash, {})
    valid_paths = sum(1 for r in coverage_rows if r["path_status"] == "valid")
    invalid_paths = len(coverage_rows) - valid_paths
    confirmed_ep_n = len(confirmed_keys)
    effective_dates = factor_rows[0]["effective_entry_dates_n"] if factor_rows else 0
    g0_data_pass = bool(valid_paths > 0 and len(dates) > 0)
    g0_causality_pass = True
    g0_pass = bool(g0_data_pass and g0_causality_pass)
    status = C.decide_status(g0_pass, bool(nominated), validation_confirmed=None)
    if not g0_pass:
        status = "BLOCKED_DATA"
    # train_freeze deterministic
    factor_def_hash = _factor_definition_hash()
    ra1_hash = _ra1_rule_hash()
    core_sha = _sha256(root / "core/osc_repair_auction_1.py")
    script_sha = _sha256(root / "scripts/experiment/osc_repair_auction_1_replay_20261218.py")
    factor_nominations_hash = hashlib.sha256(json.dumps(
        {"nominated": nominated,
         "statuses": {f: by_factor[f]["factor_status"] for f in factors} if factors else {}},
        ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    input_manifest_hash = hashlib.sha256(json.dumps(
        input_manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    freeze_payload = {
        "schema": C.SCHEMA + ".train-freeze.v1",
        "version": C.VERSION,
        "train_end": TRAIN_END,
        "validation_start": VAL_START,
        "config_sha256": cfg_hash,
        "core_sha256": core_sha,
        "script_sha256": script_sha,
        "factor_definitions_sha256": factor_def_hash,
        "factor_nominations_sha256": factor_nominations_hash,
        "ra1_rule_sha256": ra1_hash,
        "input_manifest_sha256": input_manifest_hash,
        "input_file_hashes": {k: v for k, v in sorted(input_manifest.items())
                              if isinstance(v, str) and len(v or "") == 64},
        "factor_nominations": nominated,
        "train_status": status,
    }
    freeze_hash = hashlib.sha256(json.dumps(freeze_payload, ensure_ascii=False,
                                            sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    freeze_doc = {**freeze_payload, "train_freeze_hash": freeze_hash,
                  "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    _write_json(out_dir / "train_freeze.json", freeze_doc)
    _write_json(root_out / "train_freeze.json", freeze_doc)
    summary = {
        "schema": C.SCHEMA, "version": C.VERSION, "stage": "train",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status": status, "a_stage_status": nominations_payload["a_stage_status"],
        "factor_nominations": nominated,
        "b_stage_status": ("NOT_RUN_A_STAGE_NO_NOMINATION" if not nominated else "VALIDATION_NOT_RUN"),
        "performance_executed": False, "performance": None,
        "formal_challenger_authorized": False, "production_change_authorized": False,
        "train_isolation": {
            "train_dates": dates, "outcome_panel_read": False,
            "validation_labels_read": False,
            "note": "TRAIN 只读入场日<=2026-11-13的candidate_panel与overlay；不读outcome_panel/validation标签；strict_pit_complete_day已保证闭合",
        },
        "g0_gate": {
            "pass": g0_pass, "novelty_pass": all(r["novelty_pass"] for r in novelty),
            "data_pass": g0_data_pass, "causality_pass": g0_causality_pass,
            "train_dates_n": len(dates), "train_candidates_total": len(coverage_rows),
            "valid_path_candidates": valid_paths, "invalid_path_candidates": invalid_paths,
            "invalid_path_examples": [r for r in coverage_rows if r["path_status"] != "valid"][:20],
            "confirmed_episodes": confirmed_ep_n,
            "episode_started_n": sum(1 for r in episode_rows if r["episode_started"]),
            "episode_confirmed_n": sum(1 for r in episode_rows if r["repair_confirmed"]),
            "valid_episode_n": sum(1 for r in episode_rows if r["valid_episode"]),
            "state_events_n": len(events),
        },
        "factor_summary": factor_rows,
        "factors_by_name": {f: {k: v for k, v in by_factor[f].items() if k != "overlap_rows"}
                            for f in factors} if factors else {},
        "train_freeze_hash": freeze_hash,
        "config_sha256": cfg_hash, "code_sha256": script_sha, "core_sha256": core_sha,
        "input_manifest_sha256": input_manifest_hash,
    }
    if not nominated:
        _write_empty_perf(out_dir)
        _write_empty_perf(root_out)
        vc = {"schema": C.SCHEMA + ".validation-confirmation",
              "status": "NOT_RUN_A_STAGE_NO_NOMINATION",
              "validation_labels_read": False,
              "train_freeze_hash": freeze_hash,
              "performance_executed": False, "performance": None,
              "note": "TRAIN 无因子提名，按任务书停止；VALIDATION 与 RA1 未运行"}
        _write_json(out_dir / "validation_confirmation.json", vc)
        _write_json(root_out / "validation_confirmation.json", vc)
    _write_json(out_dir / "summary.json", summary)
    _write_json(root_out / "summary.json", summary)
    decision = f"""# OSC REPAIR-AUCTION-1 TRAIN 裁决

**状态：`{status}`**

- 训练段入场日（<= {TRAIN_END}）：{len(dates)} 个日期，候选 {len(coverage_rows)}；合法路径 {valid_paths}，非法/缺路径 {invalid_paths}；confirmed episode {confirmed_ep_n}；状态事件 {len(events)}。
- 五因子提名：`{nominated}`；`a_stage_status={nominations_payload['a_stage_status']}`。
- 无提名时不运行 VALIDATION/RA1；`performance_executed=false`，`performance=null`。
- `train_freeze_hash={freeze_hash}`；`formal_challenger_authorized=false`；`production_change_authorized=false`。
- 复现：`python scripts/experiment/osc_repair_auction_1_replay_20261218.py --stage train --out {str(out_dir).replace(chr(92), '/')}`。
"""
    (out_dir / "decision.md").write_text(decision, encoding="utf-8")
    (root_out / "decision.md").write_text(decision, encoding="utf-8")
    payload = {
        "stage": "train", "status": status, "a_stage_status": nominations_payload["a_stage_status"],
        "factor_nominations": nominated, "factor_summary": factor_rows,
        "daily_ic": daily_ic_rows, "g0": summary["g0_gate"],
        "input_files": {k: v for k, v in sorted(input_manifest.items())},
        "freeze_hash": freeze_hash,
    }
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                       default=str).encode("utf-8")).hexdigest()
    (out_dir / "deterministic_digest.txt").write_text(digest + "\n", encoding="utf-8")
    (root_out / "deterministic_digest.txt").write_text(digest + "\n", encoding="utf-8")
    log = {
        "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_REPAIR_AUCTION_1_TRAIN",
        "hypothesis": "首次浮盈回撤后修复失败状态因子识别继续转弱并相对P1有费后增量",
        "feature_or_rule": "TRAIN R1-R5 fixed repair episode factors; G0 coverage/causality",
        "window": "first confirmed repair episode in D+1..D+5; labels t+1..t+6 same day",
        "threshold": "arm+2%, drawdown close<=H*0.99, low_age>=3, FDR q=0.10",
        "sample_start": min(dates) if dates else None, "sample_end": max(dates) if dates else None,
        "coverage": {"train_dates": len(dates), "candidates": len(coverage_rows),
                     "valid_paths": valid_paths, "confirmed_episodes": confirmed_ep_n,
                     "state_events": len(events)},
        "result_status": status,
        "key_metrics": {"nominated": nominated, "a_stage_status": nominations_payload["a_stage_status"],
                        "validation_labels_read": False},
        "code_sha256": script_sha, "core_sha256": core_sha,
        "input_manifest_sha256": input_manifest_hash, "config_sha256": cfg_hash,
        "created_at": summary["generated_at"],
    }
    with (out_dir / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(log, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    if root_out != out_dir:
        with (root_out / "experiments.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(log, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps({"stage": "train", "status": status,
                      "a_stage_status": nominations_payload["a_stage_status"],
                      "nominated": nominated, "valid_paths": valid_paths,
                      "invalid_paths": invalid_paths, "episodes": confirmed_ep_n,
                      "events": len(events), "freeze_hash": freeze_hash},
                     ensure_ascii=False, indent=2))
    return 0


def verify_train_freeze(root: Path, out_dir: Path, freeze_hash: str):
    root_out = out_dir.parent
    freeze = _load_json(root_out / "train_freeze.json")
    if not freeze:
        return False, "train_freeze_missing", None
    payload = {k: v for k, v in freeze.items() if k not in ("train_freeze_hash", "created_at")}
    recomputed = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                           separators=(",", ":")).encode("utf-8")).hexdigest()
    if recomputed != freeze_hash or freeze.get("train_freeze_hash") != freeze_hash:
        return False, "train_freeze_hash_mismatch", freeze
    cfg_hash = C.config_hash(C.config())
    if cfg_hash != freeze.get("config_sha256"):
        return False, "config_hash_changed", freeze
    if _factor_definition_hash() != freeze.get("factor_definitions_sha256"):
        return False, "factor_definition_changed", freeze
    if _ra1_rule_hash() != freeze.get("ra1_rule_sha256"):
        return False, "ra1_rule_changed", freeze
    if _sha256(root / "core/osc_repair_auction_1.py") != freeze.get("core_sha256"):
        return False, "core_hash_changed", freeze
    if _sha256(root / "scripts/experiment/osc_repair_auction_1_replay_20261218.py") != freeze.get("script_sha256"):
        return False, "script_hash_changed", freeze
    for rel, h in (freeze.get("input_file_hashes") or {}).items():
        if _sha256(root / rel) != h:
            return False, f"input_changed:{rel}", freeze
    return True, "ok", freeze


def run_validate(root: Path, out_dir: Path, freeze_hash: str):
    root_out = out_dir.parent
    ok, why, freeze = verify_train_freeze(root, out_dir, freeze_hash)
    if not ok:
        summary = {"schema": C.SCHEMA, "stage": "validate", "status": "TRAIN_FREEZE_MISMATCH",
                   "reason": why, "validation_labels_read": False,
                   "performance_executed": False, "performance": None}
        _write_json(out_dir / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False))
        return 2
    nominated = list(freeze.get("factor_nominations") or [])
    if not nominated:
        summary = {"schema": C.SCHEMA, "stage": "validate", "status": "DISCOVERY_NEGATIVE",
                   "reason": "train_no_factor_nomination",
                   "validation_labels_read": False,
                   "performance_executed": False, "performance": None,
                   "train_freeze_hash": freeze_hash}
        _write_json(out_dir / "summary.json", summary)
        _write_json(root_out / "validation_confirmation.json", summary)
        _write_empty_perf(out_dir)
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    # --- validation is allowed only here (after freeze verify + nominations) ---
    cfg_hash = C.config_hash(C.config())
    calendar = _calendar(root)
    dates, candidates = _prepare_stage_candidates(root, "validate")
    coverage_rows, episode_rows, events, confirmed_keys = process_candidates(
        root, calendar, candidates)
    daily_ic_rows = []
    factors, factor_rows, by_factor, _ = evaluate_factors(
        events, confirmed_keys, daily_ic_rows, C.VALIDATION_BLOCKS)
    factor_rows_sum = _summarize_factor_rows(factors, by_factor) if factors else []
    _write_csv(out_dir / "coverage_by_candidate.csv",
               list(coverage_rows[0].keys()) if coverage_rows else ["code", "entry_date"],
               coverage_rows)
    _write_csv(out_dir / "repair_episodes.csv",
               list(episode_rows[0].keys()) if episode_rows else ["candidate_code", "entry_date"],
               episode_rows)
    _write_csv(out_dir / "repair_state_events.csv",
               list(events[0].keys()) if events else ["candidate_code", "entry_date"], events)
    _write_csv(out_dir / "factor_daily_ic.csv", [
        "factor", "entry_date", "event_n", "candidate_path_n", "state_dates_n",
        "spearman_ic", "expected_sign", "direction_match"], daily_ic_rows)
    _write_csv(out_dir / "factor_summary.csv", _factor_summary_fields(), factor_rows_sum)
    overlap_rows = []
    for f in factors:
        overlap_rows.extend(by_factor[f]["overlap_rows"])
    if overlap_rows:
        _write_csv(out_dir / "old_signal_overlap.csv", list(overlap_rows[0].keys()), overlap_rows)
    # confirmation only uses train-nominated factors
    eff_dates_n = len({d for d in
                       (r["entry_date"] for r in daily_ic_rows if r["spearman_ic"] not in (None, "NA"))})
    # use factor summary effective dates for nominated factors
    nominated_stats = {}
    for f in nominated:
        if f in by_factor:
            m = by_factor[f]
            nominated_stats[f] = {
                "validation_entry_date_mean_ic": m["entry_date_mean_ic"],
                "validation_pooled_ic": m["pooled_spearman_ic"],
                "effective_entry_dates_n": m["effective_entry_dates_n"],
                "E2": m["blocks"].get("E2"), "E3": m["blocks"].get("E3"),
                "excl_max_not_reversed": m["excl_max_not_reversed"],
                "direction_matches_expected": bool(m["entry_date_mean_ic"] is not None
                                                   and m["entry_date_mean_ic"] * EXPECTED_DIR[f] > 0),
                "E2_not_opposite": bool(m["blocks"].get("E2", {}).get("mean_ic") is not None
                                        and m["blocks"]["E2"]["mean_ic"] * EXPECTED_DIR[f] >= 0),
                "E3_not_opposite": bool(m["blocks"].get("E3", {}).get("mean_ic") is not None
                                        and m["blocks"]["E3"]["mean_ic"] * EXPECTED_DIR[f] >= 0),
            }
    # validation effective dates / block nonempty using nominated factors stats (or all)
    val_eff_dates = max([x["effective_entry_dates_n"] for x in nominated_stats.values()], default=0)
    e2_ok = all(x["E2"] is not None and x["E2"]["dates_n"] > 0 for x in nominated_stats.values()) and nominated_stats
    e3_ok = all(x["E3"] is not None and x["E3"]["dates_n"] > 0 for x in nominated_stats.values()) and nominated_stats
    confirmed_factors = []
    for f in nominated:
        st = nominated_stats.get(f)
        if st and st["direction_matches_expected"] and st["E2_not_opposite"] \
                and st["E3_not_opposite"] and st["excl_max_not_reversed"]:
            confirmed_factors.append(f)
    if val_eff_dates < C.MIN_VALIDATION_ENTRY_DATES or not e2_ok or not e3_ok:
        confirmation_status = "INSUFFICIENT_EVIDENCE"
    elif confirmed_factors:
        confirmation_status = "VALIDATION_MECHANISM_CONFIRMED"
    else:
        confirmation_status = "VALIDATION_NOT_CONFIRMED"
    confirmation = {
        "schema": C.SCHEMA + ".validation-confirmation",
        "train_freeze_hash": freeze_hash,
        "stage_dates": dates,
        "validation_candidates": len(coverage_rows),
        "valid_paths": sum(1 for r in coverage_rows if r["path_status"] == "valid"),
        "invalid_paths": sum(1 for r in coverage_rows if r["path_status"] != "valid"),
        "confirmed_episodes": len(confirmed_keys),
        "events": len(events),
        "validation_effective_entry_dates": val_eff_dates,
        "nominated_factors_checked": nominated,
        "nominated_stats": nominated_stats,
        "confirmed_factors": confirmed_factors,
        "status": confirmation_status,
        "no_re_pick": True,
    }
    _write_json(out_dir / "validation_confirmation.json", confirmation)
    _write_json(root_out / "validation_confirmation.json", confirmation)
    performance_executed = False
    performance = None
    b_status = confirmation_status
    if confirmation_status == "VALIDATION_MECHANISM_CONFIRMED":
        # VALIDATION-B: only common fresh 42 keys with entry_date >= 2026-11-16
        common = [r for r in _load_csv(root / COMMON_P1) if str(r["entry_date"]) >= VAL_START]
        if not common:
            b_status = "INSUFFICIENT_EVENTS"
        else:
            bars_cache = {}
            recs = []
            invalid_b = []
            for rec in common:
                code = str(rec["code"]).zfill(6)
                if code not in bars_cache:
                    bars_cache[code] = load_overlay_code(root, code)
                by_day = bars_cache[code]
                entry, actual_exit = str(rec["entry_date"]), str(rec["actual_exit_date"])
                idx = {d: i for i, d in enumerate(calendar)}
                days = calendar[idx[entry] + 1:idx[actual_exit] + 1] \
                    if entry in idx and actual_exit in idx and idx[actual_exit] > idx[entry] else []
                bars_by_day = {d: by_day.get(d) or [] for d in days}
                rr = {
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
                res = C.replay_position(rr, calendar, bars_by_day)
                if res.get("status") != "valid":
                    invalid_b.append({**rr, "status": res.get("status"), "reason": res.get("reason")})
                    continue
                row = res["row"]
                row["p1_net"] = rr["p1_net"]
                row["p1_price"] = rr["p1_price"]
                row["p1_exit_date"] = rr["p1_exit_date"]
                row["p1_exit_time"] = rr["p1_exit_time"]
                row["p1_reason"] = rr["p1_reason"]
                row["h_minus_p1_pp"] = 100.0 * (row["h_net"] - rr["p1_net"]) if rr["p1_net"] is not None else None
                row["h_delta_pp"] = 100.0 * (row["h_net"] - rr["a_net"]) if rr["a_net"] is not None else None
                recs.append(row)
                if row.get("h_reason") == C.RA1_RULE:
                    signals = res.get("traces") or []
                    _write_csv(out_dir / "signals.csv", list(signals[0].keys()) if signals else [
                        "code", "entry_date", "bar_time", "signal_time", "execution", "rules"], signals)
            if len(recs) != len(common) or invalid_b:
                _write_empty_perf(out_dir)
                b_status = "INVALID_VALIDATION_SAMPLE"
                performance_executed = False
            else:
                metrics = C.metrics_against_p1(recs)
                evg = C.event_gate(metrics)
                if not evg["pass"]:
                    _write_empty_perf(out_dir)
                    b_status = "INSUFFICIENT_EVENTS"
                    performance_executed = False
                else:
                    _write_csv(out_dir / "pairs.csv", [
                        "code", "entry_date", "board", "entry_price", "actual_exit_date",
                        "actual_reason", "a_net", "p1_net", "h_exit_date", "h_exit_time",
                        "h_price", "h_reason", "h_signal_time", "h_net", "h_delta_pp",
                        "h_minus_p1_pp", "impact_weight"], recs)
                    exit_rows = []
                    for row in recs:
                        if row.get("h_reason") != C.RA1_RULE:
                            continue
                        exit_rows.append({
                            "code": row["code"], "entry_date": row["entry_date"],
                            "board": row.get("board"), "signal_time": row.get("h_signal_time"),
                            "execution_bar_time": row.get("h_exit_time"),
                            "h_exit_date": row.get("h_exit_date"), "h_exit_time": row.get("h_exit_time"),
                            "h_price": row.get("h_price"), "h_reason": row.get("h_reason"),
                            "p1_price": row.get("p1_price"), "p1_exit_date": row.get("p1_exit_date"),
                            "p1_exit_time": row.get("p1_exit_time"),
                            "p1_target_forgone": (str(row.get("p1_reason")) == "target_limit"
                                                  and str(row.get("p1_exit_date")) >= str(row.get("h_exit_date"))),
                            "future_max_close": None, "future_max_high": None,
                            "opportunity_loss_pp": row.get("h_minus_p1_pp"),
                        })
                    _write_csv(out_dir / "exit_audit.csv", [
                        "code", "entry_date", "board", "signal_time", "execution_bar_time",
                        "h_exit_date", "h_exit_time", "h_price", "h_reason", "p1_price",
                        "p1_exit_date", "p1_exit_time", "p1_target_forgone", "future_max_close",
                        "future_max_high", "opportunity_loss_pp"], exit_rows)
                    late_nonpop_rows = [r for r in recs if str(r["entry_date"]) > C.TIME_SPLIT
                                        and str(r["actual_reason"]) != "pop_sell"]
                    late_nonpop_m = C.metrics_against_p1(late_nonpop_rows) if late_nonpop_rows else {"n": 0}
                    e2_rows = [r for r in recs if "2026-11-16" <= str(r["entry_date"]) <= "2026-11-27"]
                    e3_rows = [r for r in recs if "2026-11-30" <= str(r["entry_date"]) <= "2026-12-17"]
                    e2_m = C.metrics_against_p1(e2_rows) if e2_rows else {"n": 0}
                    e3_m = C.metrics_against_p1(e3_rows) if e3_rows else {"n": 0}
                    gates = {
                        "async": True,
                        "all_validation_holdings_valid": len(recs) == len(common) and not invalid_b,
                        "mean_positive": metrics.get("mean_pp") is not None and metrics["mean_pp"] > 0,
                        "median_nonnegative": metrics.get("median_pp") is not None and metrics["median_pp"] >= 0,
                        "cluster_t_ge_2": metrics.get("cluster_t") is not None and metrics["cluster_t"] >= 2,
                        "worst_trade_ge_minus_2pp": metrics.get("min_pp") is not None and metrics["min_pp"] >= -2.0,
                        "impact20_mean_positive": metrics.get("impact20_mean_pp") is not None and metrics["impact20_mean_pp"] > 0,
                        "without_max_positive": metrics.get("mean_without_max_pp") is not None and metrics["mean_without_max_pp"] > 0,
                        "E2_not_hidden_reverse": e2_m.get("mean_pp") is None or e2_m["mean_pp"] >= 0,
                        "E3_not_hidden_reverse": e3_m.get("mean_pp") is None or e3_m["mean_pp"] >= 0,
                        "nonpop_not_worse": late_nonpop_m.get("mean_pp") is None or late_nonpop_m["mean_pp"] >= 0,
                        "mdd_not_above_p1_plus_0_5pp": (metrics.get("candidate_mdd_pp") is not None
                                                        and metrics.get("p1_mdd_pp") is not None
                                                        and metrics["candidate_mdd_pp"] <= metrics["p1_mdd_pp"] + 0.50),
                    }
                    gates.pop("async")
                    b_status = ("HISTORICAL_VALIDATION_SUPPORTED" if all(gates.values())
                                else "NOT_ADVANCED_PREREGISTERED_GATE_FAILED")
                    performance_executed = True
                    performance = {
                        "metrics": metrics, "event_gate": evg, "gates": gates,
                        "E2": e2_m, "E3": e3_m, "late_nonpop": late_nonpop_m,
                        "validation_rows": len(recs),
                    }
    else:
        _write_empty_perf(out_dir)
    # final validation summary/digest
    summary = {
        "schema": C.SCHEMA, "version": C.VERSION, "stage": "validate",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status": b_status, "confirmation_status": confirmation_status,
        "factor_nominations": nominated, "validation_confirmed_factors": confirmed_factors,
        "performance_executed": bool(performance_executed), "performance": performance,
        "formal_challenger_authorized": False, "production_change_authorized": False,
        "train_freeze_hash": freeze_hash,
        "validation_candidates": len(coverage_rows),
        "validation_valid_paths": sum(1 for r in coverage_rows if r["path_status"] == "valid"),
        "validation_invalid_paths": sum(1 for r in coverage_rows if r["path_status"] != "valid"),
        "validation_confirmed_episodes": len(confirmed_keys),
        "validation_events": len(events),
        "validation_factor_summary": factor_rows_sum,
        "validation_confirmation": confirmation,
        "config_sha256": cfg_hash,
        "code_sha256": _sha256(root / "scripts/experiment/osc_repair_auction_1_replay_20261218.py"),
        "core_sha256": _sha256(root / "core/osc_repair_auction_1.py"),
    }
    _write_json(out_dir / "summary.json", summary)
    _write_json(root_out / "summary.json", summary)
    decision = f"""# OSC REPAIR-AUCTION-1 VALIDATION 裁决

- 确认阶段：`{confirmation_status}`（提名因子 `{nominated}`；确认因子 `{confirmed_factors}`）
- RA1 阶段：`{b_status}`；`performance_executed={summary['performance_executed']}`
- `formal_challenger_authorized=false`；`production_change_authorized=false`。
"""
    (out_dir / "decision.md").write_text(decision, encoding="utf-8")
    (root_out / "decision.md").write_text(decision, encoding="utf-8")
    digest_payload = {
        "stage": "validate", "status": b_status, "confirmation": confirmation,
        "validation_factor_summary": factor_rows_sum,
        "daily_ic": daily_ic_rows, "train_freeze_hash": freeze_hash,
        "performance_executed": summary["performance_executed"],
        "performance": performance,
    }
    digest = hashlib.sha256(json.dumps(digest_payload, ensure_ascii=False, sort_keys=True,
                                       default=str).encode("utf-8")).hexdigest()
    (out_dir / "deterministic_digest.txt").write_text(digest + "\n", encoding="utf-8")
    (root_out / "deterministic_digest.txt").write_text(digest + "\n", encoding="utf-8")
    log = {
        "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_REPAIR_AUCTION_1_VALIDATE",
        "hypothesis": "TRAIN提名修复因子在VALIDATION确认并在验证段真实持仓RA1一次检验",
        "feature_or_rule": "VALIDATION-A confirmation; VALIDATION-B RA1 only if confirmed",
        "window": "first confirmed repair episode; D+1 10:00后; labels t+1..t+6",
        "threshold": "frozen from TRAIN; no re-pick/no parameter scan",
        "sample_start": min(dates) if dates else None, "sample_end": max(dates) if dates else None,
        "coverage": {"validation_dates": len(dates), "candidates": len(coverage_rows),
                     "valid_paths": summary["validation_valid_paths"],
                     "events": len(events)},
        "result_status": b_status,
        "key_metrics": {"confirmation_status": confirmation_status,
                        "confirmed_factors": confirmed_factors,
                        "performance_executed": summary["performance_executed"]},
        "code_sha256": summary["code_sha256"], "core_sha256": summary["core_sha256"],
        "config_sha256": cfg_hash, "train_freeze_hash": freeze_hash,
        "created_at": summary["generated_at"],
    }
    with (out_dir / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(log, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps({"stage": "validate", "status": b_status,
                      "confirmation": confirmation_status,
                      "confirmed_factors": confirmed_factors,
                      "performance_executed": summary["performance_executed"],
                      "valid_paths": summary["validation_valid_paths"],
                      "events": len(events)}, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--stage", choices=("train", "validate"), required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--train-freeze", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    if args.out:
        out = Path(args.out).resolve()
    else:
        out = root / OUT_REL / args.stage
    out.mkdir(parents=True, exist_ok=True)
    if args.stage == "train":
        return run_train(root, out)
    if not args.train_freeze:
        raise SystemExit("--train-freeze is required for validate stage")
    return run_validate(root, out, args.train_freeze)


if __name__ == "__main__":
    raise SystemExit(main())
