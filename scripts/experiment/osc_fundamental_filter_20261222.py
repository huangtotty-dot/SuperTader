# -*- coding: utf-8 -*-
"""OSC 早盘候选很多时加入基本面指标（ROE>15% 等）能否改善收益？（2026-12-22）

问题（owner 2026-12-22）：每天早上候选标的很多的情况下，加入基本面过滤
（例如 ROE>15%）是否对盈利有改善？

研究口径（全离线，只读；不改生产/账本/不下单）：
  · 样本 A（归档生产信号）：`archive_events.csv` 中 baseline 10:00 合格
    + gap_cap<=0.08 的 898 事件 / 25 日（生产 PIT 候选池）。
  · 样本 B（prescreen 扩展）：`prescreen_events.csv` 中 baseline_ok
    + gap_cap<=0.08 的 1,222 事件 / 31 日（更宽候选，用于复验）。
  · 卖出收益直接复用两份 CSV 的 `base10_ret_*`（10:00 买入、扣双边费）：
      主口径 d1_1000 = 次日 10:00 卖；辅助 d1_close = 次日收盘卖、
      m_target_3 = 次日早盘 +3% 目标限价（未触及回退 D+1 10:00）。
  · 基本面数据：东方财富业绩报表（`RPT_LICO_FN_CPD`，经 Akshare
    `stock_yjbb_em`/直连 API 抓取，raw 快照存 fin_raw/）：
      2025Q2/Q3/Q4、2026Q1/Q2/Q3 的 EPS、加权 ROE、BPS、营收同比、净利同比、
      毛利率、每股经营现金流、公告日期（NOTICE_DATE）。
    **严格 PIT**：事件日 D 只使用 `NOTICE_DATE <= D` 的最近一期报告；
    2026Q2 全部在 10-19 前公告，2026Q3 自 10 月中下旬起逐步公告（公告后生效，
    未公告用 Q2），无前视。
  · ROE 口径：
      roe_ytd  = 报告期加权 ROE（累计，%）
      roe_ann  = roe_ytd × 4 / 季度数（年化，主口径，最贴近「ROE>15%」直觉）
      roe_ttm  = (本期累计 EPS + 上年度 EPS − 上年同期 EPS) / 本期 BPS × 100
                 （TTM 近似，用期末 BPS 而非平均净资产，作敏感性）
  · 组合口径：每日按 10:00 gap 降序 top4，每票 100k/日 400k，空槽 0 收益；
    比较「过滤后 top4」相对「不过滤基准 top4」的逐日收益差（按日 cluster t）。
  · “候选很多”交互：按当日 10:00 基准信号数（>=8、>=20）或盘前 prescreen
    候选数（>=样本中位数）分组，比较过滤在高低候选日的增量；并测试
    「只在候选多的日子过滤、其它日照基准」的自适应臂。
"""
from __future__ import annotations

import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts/experiment") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts/experiment"))
import osc_entry_vwap_windows_20261222 as R  # noqa: E402

BASE = ROOT / "t_io/validation/osc_fundamental_filter_20261222"
FIN = BASE / "fin_raw"
TAIL = ROOT / "t_io/validation/osc_tail_buy_nextday_sell_20261222"
PS_DIR = ROOT / "t_io/state/weak_strong_book"
START, END = "2026-10-19", "2026-12-10"
EXCLUDED_DATES = {"2026-10-22"}
RET_COLS = ("d1_1000", "d1_close", "m_target_3", "d1_open")
TOP_N = 4
SLOTS = 4
MISSING = object()


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _raw_csv(period, filename, quarter, notice_mode):
    path = FIN / filename
    out = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            code = str(r.get("股票代码") or "").strip().zfill(6)
            if not code.isdigit() or len(code) != 6:
                continue
            rec = {
                "period": period, "quarter": quarter,
                "code": code, "name": r.get("股票简称", ""),
                "report_date": {"20250630": "2025-06-30", "20250930": "2025-09-30",
                                "20251231": "2025-12-31", "20260331": "2026-03-31",
                                "20260630": "2026-06-30", "20260930": "2026-09-30"}[period],
                "notice_date": str(r.get("最新公告日期") or "")[:10],
                "eps": _f(r.get("每股收益")),
                "roe_ytd": _f(r.get("净资产收益率")),
                "bps": _f(r.get("每股净资产")),
                "ocf_ps": _f(r.get("每股经营现金流量")),
                "gross_margin": _f(r.get("销售毛利率")),
                "rev_yoy": _f(r.get("营业总收入-同比增长")),
                "profit_yoy": _f(r.get("净利润-同比增长")),
                "revenue": _f(r.get("营业总收入-营业总收入")),
                "netprofit": _f(r.get("净利润-净利润")),
            }
            if notice_mode == "fixed_2025q2":
                rec["notice_date"] = "2025-08-31"
            elif notice_mode == "fixed_2025q3":
                rec["notice_date"] = "2025-10-31"
            out[code] = rec
    return out


def _raw_json(period, filename, quarter):
    data = json.loads((FIN / filename).read_text(encoding="utf-8"))
    out = {}
    for r in data.get("rows") or []:
        code = str(r.get("SECURITY_CODE") or "").strip().zfill(6)
        if not code.isdigit() or len(code) != 6:
            continue
        out[code] = {
            "period": period, "quarter": quarter,
            "code": code, "name": r.get("SECURITY_NAME_ABBR", ""),
            "report_date": {"2026Q2": "2026-06-30", "2026Q3": "2026-09-30"}[period],
            "notice_date": str(r.get("NOTICE_DATE") or "")[:10],
            "eps": _f(r.get("BASIC_EPS")),
            "roe_ytd": _f(r.get("WEIGHTAVG_ROE")),
            "bps": _f(r.get("BPS")),
            "ocf_ps": _f(r.get("MGJYXJJE")),
            "gross_margin": _f(r.get("XSMLL")),
            "rev_yoy": _f(r.get("YSTZ")),
            "profit_yoy": _f(r.get("SJLTZ")),
            "revenue": _f(r.get("TOTAL_OPERATE_INCOME")),
            "netprofit": _f(r.get("PARENT_NETPROFIT")),
        }
    return out


def load_reports():
    periods = {}
    periods["2025Q2"] = _raw_csv("20250630", "yjbb_20250630.csv", 2, "fixed_2025q2")
    periods["2025Q3"] = _raw_csv("20250930", "yjbb_20250930.csv", 3, "fixed_2025q3")
    periods["2025Q4"] = _raw_csv("20251231", "yjbb_20251231.csv", 4, "notice")
    periods["2026Q1"] = _raw_csv("20260331", "yjbb_20260331.csv", 1, "notice")
    periods["2026Q2"] = _raw_json("2026Q2", "raw_20260630.json", 2)
    periods["2026Q3"] = _raw_json("2026Q3", "raw_20260930.json", 3)
    return periods


PERIOD_ORDER = ("2026Q3", "2026Q2", "2026Q1", "2025Q4")


def enrich_with_fundamentals(events, periods):
    """给事件并入 PIT 基本面最近一期报告与衍生指标。"""
    eps_2025q2 = {c: r.get("eps") for c, r in periods["2025Q2"].items()}
    eps_2025q3 = {c: r.get("eps") for c, r in periods["2025Q3"].items()}
    eps_2025q4 = {c: r.get("eps") for c, r in periods["2025Q4"].items()}
    out = []
    for e in events:
        code = e["code"]
        D = e["date"]
        chosen = None
        for p in PERIOD_ORDER:
            rec = periods[p].get(code)
            if not rec:
                continue
            notice = rec.get("notice_date")
            if notice and notice <= D:
                chosen = rec
                break
        f = {
            "period": None, "report_date": None, "notice_date": None,
            "eps": None, "roe_ytd": None, "roe_ann": None, "roe_ttm": None,
            "bps": None, "ocf_ps": None, "gross_margin": None,
            "rev_yoy": None, "profit_yoy": None, "revenue": None, "netprofit": None,
        }
        if chosen:
            f.update({k: chosen.get(k) for k in
                      ("period", "report_date", "notice_date", "eps", "roe_ytd",
                       "bps", "ocf_ps", "gross_margin", "rev_yoy", "profit_yoy",
                       "revenue", "netprofit")})
            q = chosen.get("quarter") or 1
            if f["roe_ytd"] is not None:
                f["roe_ann"] = f["roe_ytd"] * 4.0 / q
            p = chosen["period"]
            if p in ("2026Q2", "2026Q3"):
                prior = eps_2025q2.get(code) if p == "2026Q2" else eps_2025q3.get(code)
                ann = eps_2025q4.get(code)
                eps_now = f["eps"]
                if (prior is not None and ann is not None and eps_now is not None
                        and f["bps"] is not None and f["bps"] > 0):
                    f["roe_ttm"] = (eps_now + ann - prior) / f["bps"] * 100.0
        e2 = dict(e)
        e2["fund"] = f
        for k, v in f.items():
            e2["f_" + k] = v
        out.append(e2)
    return out


def load_sample(filename, prefix="base10_ret_"):
    rows = []
    with (TAIL / filename).open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                gap = float(r["gap10"])
            except Exception:
                continue
            if r.get("base_signal") != "True" or gap > 0.08:
                continue
            e = {
                "date": r["date"], "code": str(r["code"]).zfill(6),
                "name": r.get("name", ""), "gap10": gap,
                "prev_close": _f(r.get("prev_close")),
                "ma20": _f(r.get("ma20")),
            }
            for k in RET_COLS:
                e[k] = _f(r.get(prefix + k))
            rows.append(e)
    return rows


def load_prescreen_counts():
    out = {}
    for p in sorted(PS_DIR.glob("prescreen_2026-1*.json")):
        d = p.stem.split("_")[-1]
        if not (START <= d <= END) or d in EXCLUDED_DATES:
            continue
        try:
            x = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        out[d] = int(x.get("candidates_n") or len(x.get("candidates") or {}))
    return out


def _val(e, key):
    v = e.get("f_" + key) if ("f_" + key) in e else e.get(key)
    return v


def filter_fn(name):
    def ok(e):
        if name == "all":
            return True
        r = e["fund"]
        roe_ann = r.get("roe_ann")
        roe_ttm = r.get("roe_ttm")
        roe_ytd = r.get("roe_ytd")
        if name == "roe_ann_gt15":
            return roe_ann is not None and roe_ann > 15.0
        if name == "roe_ttm_gt15":
            return roe_ttm is not None and roe_ttm > 15.0
        if name == "roe_ytd_gt15":
            return roe_ytd is not None and roe_ytd > 15.0
        if name == "roe_ann_gt10":
            return roe_ann is not None and roe_ann > 10.0
        if name == "roe_ann_gt20":
            return roe_ann is not None and roe_ann > 20.0
        if name == "roe_ann_gt0":
            return roe_ann is not None and roe_ann > 0.0
        if name == "profit_yoy_gt0":
            return r.get("profit_yoy") is not None and r["profit_yoy"] > 0.0
        if name == "profit_yoy_gt20":
            return r.get("profit_yoy") is not None and r["profit_yoy"] > 20.0
        if name == "rev_yoy_gt0":
            return r.get("rev_yoy") is not None and r["rev_yoy"] > 0.0
        if name == "rev_yoy_gt20":
            return r.get("rev_yoy") is not None and r["rev_yoy"] > 20.0
        if name == "gross_margin_gt30":
            return r.get("gross_margin") is not None and r["gross_margin"] > 30.0
        if name == "ocf_ps_gt0":
            return r.get("ocf_ps") is not None and r["ocf_ps"] > 0.0
        if name == "quality_roe15_profit":
            return (roe_ann is not None and roe_ann > 15.0
                    and r.get("profit_yoy") is not None and r["profit_yoy"] > 0.0)
        if name == "quality_roe15_margin":
            return (roe_ann is not None and roe_ann > 15.0
                    and r.get("gross_margin") is not None and r["gross_margin"] > 30.0)
        if name == "quality_roe15_all":
            return (roe_ann is not None and roe_ann > 15.0
                    and r.get("profit_yoy") is not None and r["profit_yoy"] > 0.0
                    and r.get("ocf_ps") is not None and r["ocf_ps"] > 0.0)
        if name == "quality_ttm15_profit":
            return (roe_ttm is not None and roe_ttm > 15.0
                    and r.get("profit_yoy") is not None and r["profit_yoy"] > 0.0)
        if name == "quality_profit_margin":
            return (r.get("profit_yoy") is not None and r["profit_yoy"] > 0.0
                    and r.get("gross_margin") is not None and r["gross_margin"] > 30.0)
        raise KeyError(name)
    return ok


FILTERS = [
    ("all", "不过滤（基准）"),
    ("roe_ann_gt15", "ROE(年化)>15%"),
    ("roe_ttm_gt15", "ROE(TTM)>15%"),
    ("roe_ytd_gt15", "ROE(累计报告期)>15%"),
    ("roe_ann_gt10", "ROE(年化)>10%"),
    ("roe_ann_gt20", "ROE(年化)>20%"),
    ("roe_ann_gt0", "ROE(年化)>0"),
    ("profit_yoy_gt0", "净利润同比>0"),
    ("profit_yoy_gt20", "净利润同比>20%"),
    ("rev_yoy_gt0", "营收同比>0"),
    ("rev_yoy_gt20", "营收同比>20%"),
    ("gross_margin_gt30", "毛利率>30%"),
    ("ocf_ps_gt0", "每股经营现金流>0"),
    ("quality_roe15_profit", "ROE年化>15 且 净利同比>0"),
    ("quality_roe15_margin", "ROE年化>15 且 毛利率>30%"),
    ("quality_roe15_all", "ROE年化>15 且 净利同比>0 且 经营现金流>0"),
    ("quality_ttm15_profit", "ROE TTM>15 且 净利同比>0"),
    ("quality_profit_margin", "净利同比>0 且 毛利率>30%"),
]


def event_stats(events, retcol):
    vals, pairs = [], []
    for e in events:
        v = e.get(retcol)
        if v is None:
            continue
        vals.append(v)
        pairs.append((e["date"], v))
    cl = R.cluster_stats(pairs)
    return {
        "n": len(vals), "n_days": cl["n_days"],
        "mean": R._mean(vals), "median": R._median(vals),
        "win": (sum(1 for v in vals if v > 0) / len(vals)) if vals else None,
        "cluster_t": cl["t"],
    }


def daily_portfolio(events, dates, retcol, top_n=TOP_N, slots=SLOTS):
    by = defaultdict(list)
    for e in events:
        v = e.get(retcol)
        if v is None:
            continue
        by[e["date"]].append((e.get("gap10") if e.get("gap10") is not None else -1e9,
                              e["code"], v))
    daily = {}
    trades = []
    for d in dates:
        picks = sorted(by.get(d, []), key=lambda x: (-x[0], x[1]))[:top_n]
        daily[d] = sum(x[2] for x in picks) / slots if picks else 0.0
        for x in picks:
            trades.append({"date": d, "code": x[1], "gap": x[0], "ret": x[2]})
    vals = [daily[d] for d in dates]
    nav, peak, mdd = 1.0, 1.0, 0.0
    for v in vals:
        nav *= (1.0 + v)
        peak = max(peak, nav)
        if peak > 0:
            mdd = min(mdd, nav / peak - 1.0)
    stats = {
        "n_trades": len(trades), "n_active_days": sum(1 for v in vals if abs(v) > 1e-15),
        "n_days": len(dates),
        "mean_daily_all": R._mean(vals),
        "mean_daily_active": R._mean([v for v in vals if abs(v) > 1e-15]),
        "mean_trade": R._mean([x["ret"] for x in trades]),
        "compound_daily": nav - 1.0, "max_drawdown": mdd,
        "win_daily": sum(1 for v in vals if v > 0) / len(vals) if vals else None,
    }
    return stats, daily, trades


def diff_stats(arm_daily, base_daily, dates):
    return R.cluster_stats([(d, arm_daily[d] - base_daily[d]) for d in dates])


def enrich_summary_for_filter(events, dates, retcols, name, fn, daily_by_ret, split_defs,
                              prescreen_counts):
    sel = [e for e in events if fn(e)]
    out = {
        "filter": name, "label": dict(FILTERS)[name],
        "n_events": len(sel), "n_days": len({e["date"] for e in sel}),
        "events_daily": {k: event_stats(sel, k) for k in retcols},
        "portfolio": {},
    }
    for k in retcols:
        stats, daily, trades = daily_portfolio(sel, dates, k)
        stats["delta_vs_baseline"] = diff_stats(daily, daily_by_ret[k], dates)
        # 高/低候选日增量
        stats["splits"] = {}
        for sname, hi_days in split_defs.items():
            lo_days = [d for d in dates if d not in set(hi_days)]
            hi_days = [d for d in dates if d in set(hi_days)]
            stats["splits"][sname] = {
                "n_days": len(hi_days),
                "hi_arm_mean": R._mean([daily[d] for d in hi_days]) if hi_days else None,
                "hi_base_mean": R._mean([daily_by_ret[k][d] for d in hi_days]) if hi_days else None,
                "hi_delta": diff_stats(daily, daily_by_ret[k], hi_days) if hi_days else None,
                "lo_arm_mean": R._mean([daily[d] for d in lo_days]) if lo_days else None,
                "lo_base_mean": R._mean([daily_by_ret[k][d] for d in lo_days]) if lo_days else None,
                "lo_delta": diff_stats(daily, daily_by_ret[k], lo_days) if lo_days else None,
                "adaptive_delta": diff_stats(
                    {d: (daily[d] if d in set(hi_days) else daily_by_ret[k][d]) for d in dates},
                    daily_by_ret[k], dates),
            }
        out["portfolio"][k] = stats
    return out


def roe_buckets(events, retcols):
    edges = [(None, 0.0, "<=0"), (0.0, 10.0, "0~10%"), (10.0, 15.0, "10~15%"),
             (15.0, 20.0, "15~20%"), (20.0, None, ">20%")]
    out = {}
    for key in ("roe_ann", "roe_ttm"):
        rows = {}
        for lo, hi, lab in edges:
            sub = []
            for e in events:
                v = e["fund"].get(key)
                if v is None:
                    continue
                if lo is not None and v <= lo:
                    continue
                if hi is not None and v > hi:
                    continue
                sub.append(e)
            rows[lab] = {
                "n": len(sub), "n_days": len({e["date"] for e in sub}),
                "return": {k: event_stats(sub, k) for k in retcols},
            }
        out[key] = rows
    return out


def main():
    BASE.mkdir(parents=True, exist_ok=True)
    periods = load_reports()
    ps_counts = load_prescreen_counts()

    samples = {}
    for label, fn in (("archive", "archive_events.csv"),
                      ("prescreen", "prescreen_events.csv")):
        evs = load_sample(fn)
        evs = enrich_with_fundamentals(evs, periods)
        dates = sorted({e["date"] for e in evs})
        n_sig = defaultdict(int)
        for e in evs:
            n_sig[e["date"]] += 1
        samples[label] = {"events": evs, "dates": dates, "n_sig": dict(n_sig)}

    summary = {"meta": {
        "start": START, "end": END, "excluded_dates": sorted(EXCLUDED_DATES),
        "ret_cols": list(RET_COLS), "top_n": TOP_N, "slots": SLOTS,
        "financial_source": "Eastmoney RPT_LICO_FN_CPD via Akshare stock_yjbb_em / direct API",
        "financial_periods": list(periods.keys()),
        "note": "PIT: event date only uses latest report with NOTICE_DATE<=date",
    }, "samples": {}}

    for label, s in samples.items():
        evs, dates = s["events"], s["dates"]
        n_sig = s["n_sig"]
        # 检查基本面覆盖
        period_cnt = defaultdict(int)
        fund_valid = 0
        for e in evs:
            if e["fund"].get("period"):
                period_cnt[e["fund"]["period"]] += 1
            if e["fund"].get("roe_ytd") is not None:
                fund_valid += 1
        # 候选很多定义
        med_sig = sorted(n_sig.values())[len(n_sig) // 2]
        pvals = [ps_counts[d] for d in dates if d in ps_counts]
        med_ps = sorted(pvals)[len(pvals) // 2] if pvals else None
        split_defs = {
            "n_signals_ge8": [d for d in dates if n_sig.get(d, 0) >= 8],
            "n_signals_ge20": [d for d in dates if n_sig.get(d, 0) >= 20],
            "n_signals_ge_median": [d for d in dates if n_sig.get(d, 0) >= med_sig],
            "prescreen_ge_median": [d for d in dates if d in ps_counts and ps_counts[d] >= med_ps]
            if med_ps is not None else [],
            "prescreen_ge_500": [d for d in dates if ps_counts.get(d, 0) >= 500],
        }
        s["split_defs"] = split_defs
        base_daily = {}
        base_port = {}
        for k in RET_COLS:
            st, daily, _ = daily_portfolio(evs, dates, k)
            base_daily[k] = daily
            base_port[k] = st
        summary["samples"][label] = {
            "meta": {
                "n_events": len(evs), "n_dates": len(dates),
                "n_codes": len({e["code"] for e in evs}),
                "fund_valid_roe": fund_valid,
                "fund_coverage": fund_valid / len(evs) if evs else None,
                "period_counts": dict(period_cnt),
                "median_signals_per_day": med_sig,
                "median_prescreen_candidates": med_ps,
                "split_day_counts": {k: len(v) for k, v in split_defs.items()},
                "split_dates": split_defs,
            },
            "baseline_portfolio": base_port,
            "baseline_events": {k: event_stats(evs, k) for k in RET_COLS},
            "fund_distribution": {
                "roe_ann": _dist([e["fund"]["roe_ann"] for e in evs]),
                "roe_ttm": _dist([e["fund"]["roe_ttm"] for e in evs]),
                "profit_yoy": _dist([e["fund"]["profit_yoy"] for e in evs]),
                "rev_yoy": _dist([e["fund"]["rev_yoy"] for e in evs]),
                "gross_margin": _dist([e["fund"]["gross_margin"] for e in evs]),
                "ocf_ps": _dist([e["fund"]["ocf_ps"] for e in evs]),
            },
            "roe_buckets": roe_buckets(evs, RET_COLS),
            "filters": {},
        }
        for name, lab in FILTERS:
            fn = filter_fn(name)
            summary["samples"][label]["filters"][name] = enrich_summary_for_filter(
                evs, dates, RET_COLS, name, fn, base_daily, split_defs, ps_counts)
        # 候选数量阈值敏感性 + 改动日统计（d1_1000，自适应：仅在高信号日过滤）
        sens = {}
        for name in ("profit_yoy_gt0", "gross_margin_gt30", "roe_ann_gt15",
                     "quality_profit_margin"):
            fn = filter_fn(name)
            sel = [e for e in evs if fn(e)]
            _, arm_daily, _ = daily_portfolio(sel, dates, "d1_1000")
            rows = {}
            for K in (4, 6, 8, 10, 15, 20, 30):
                hi = {d for d in dates if n_sig.get(d, 0) >= K}
                daily = {d: (arm_daily[d] if d in hi else base_daily["d1_1000"][d])
                         for d in dates}
                diffs = {d: daily[d] - base_daily["d1_1000"][d] for d in dates}
                changed = {d: v for d, v in diffs.items() if abs(v) > 1e-12}
                rows[f"K{K}"] = {
                    "n_hi_days": len(hi),
                    "delta": diff_stats(daily, base_daily["d1_1000"], dates),
                    "n_changed_days": len(changed),
                    "changed_win_days": sum(1 for v in changed.values() if v > 0),
                    "changed_mean": R._mean(list(changed.values())),
                }
            sens[name] = rows
        summary["samples"][label]["adaptive_threshold_sensitivity"] = sens

    # 保存合并事件 CSV
    for label, s in samples.items():
        rows = []
        for e in s["events"]:
            r = {k: e.get(k) for k in ("date", "code", "name", "gap10",
                                       "prev_close", "ma20", *RET_COLS)}
            r.update({k: v for k, v in e["fund"].items()})
            rows.append(r)
        fields = ["date", "code", "name", "gap10", "prev_close", "ma20", *RET_COLS,
                  "period", "report_date", "notice_date", "eps", "roe_ytd", "roe_ann",
                  "roe_ttm", "bps", "ocf_ps", "gross_margin", "rev_yoy", "profit_yoy",
                  "revenue", "netprofit"]
        with (BASE / f"events_{label}_fund.csv").open("w", encoding="utf-8-sig", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            wr.writeheader()
            wr.writerows(rows)

    with (BASE / "summary.json").open("w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    def p(x):
        return "NA" if x is None else f"{100 * x:+.3f}%"

    for label in ("archive", "prescreen"):
        sm = summary["samples"][label]
        print("\n" + "=" * 20, label, "=" * 20)
        m = sm["meta"]
        print("events", m["n_events"], "dates", m["n_dates"], "codes", m["n_codes"],
              "fund_cov", f"{100 * (m['fund_coverage'] or 0):.1f}%",
              "periods", m["period_counts"])
        print("split days", m["split_day_counts"],
              "median sig", m["median_signals_per_day"], "median ps", m["median_prescreen_candidates"])
        for k in RET_COLS:
            b = sm["baseline_events"][k]
            bp = sm["baseline_portfolio"][k]
            print("baseline %-10s event=%s med=%s win=%.1f%% t=%.2f | port daily=%s comp=%s mdd=%s trades=%d" % (
                k, p(b["mean"]), p(b["median"]), 100 * (b["win"] or 0), b["cluster_t"] or 0,
                p(bp["mean_daily_all"]), p(bp["compound_daily"]),
                p(bp["max_drawdown"]), bp["n_trades"]))
        print("fund dist roe_ann", {k: (round(v, 2) if isinstance(v, float) else v)
                                    for k, v in sm["fund_distribution"]["roe_ann"].items()})
        print("\n-- filters (d1_1000 primary) --")
        for name, lab in FILTERS:
            f = sm["filters"][name]
            ev = f["events_daily"]["d1_1000"]
            po = f["portfolio"]["d1_1000"]
            dl = po["delta_vs_baseline"]
            sp = po["splits"]
            print("%-24s n=%3d days=%2d ev=%s t=%.2f | port daily=%s Δ=%s t=%.2f trades=%d act=%d | ge8Δ=%s ge20Δ=%s psMedΔ=%s adaptive_ge8Δ=%s" % (
                name, f["n_events"], f["n_days"], p(ev["mean"]), ev["cluster_t"] or 0,
                p(po["mean_daily_all"]), p(dl["mean"]), dl["t"] or 0,
                po["n_trades"], po["n_active_days"],
                p(sp["n_signals_ge8"]["hi_delta"]["mean"]) if sp["n_signals_ge8"]["hi_delta"] else "NA",
                p(sp["n_signals_ge20"]["hi_delta"]["mean"]) if sp["n_signals_ge20"]["hi_delta"] else "NA",
                p(sp["prescreen_ge_median"]["hi_delta"]["mean"]) if sp["prescreen_ge_median"]["hi_delta"] else "NA",
                p(sp["n_signals_ge8"]["adaptive_delta"]["mean"]) if sp["n_signals_ge8"]["adaptive_delta"] else "NA"))
        print("\n-- ROE ann buckets (event d1_1000 / d1_close / m_target_3) --")
        for lab, b in sm["roe_buckets"]["roe_ann"].items():
            print("%-8s n=%3d | d1_1000=%s d1_close=%s m3=%s" % (
                lab, b["n"], p(b["return"]["d1_1000"]["mean"]),
                p(b["return"]["d1_close"]["mean"]), p(b["return"]["m_target_3"]["mean"])))
        print("\n-- ROE ttm buckets --")
        for lab, b in sm["roe_buckets"]["roe_ttm"].items():
            print("%-8s n=%3d | d1_1000=%s d1_close=%s m3=%s" % (
                lab, b["n"], p(b["return"]["d1_1000"]["mean"]),
                p(b["return"]["d1_close"]["mean"]), p(b["return"]["m_target_3"]["mean"])))

    print("\nsaved", BASE)


def _dist(vals):
    vals = [float(v) for v in vals if v is not None]
    if not vals:
        return {"n": 0}
    out = {"n": len(vals)}
    for q, frac in (("p10", 0.10), ("p25", 0.25), ("median", 0.50), ("p75", 0.75), ("p90", 0.90)):
        vals_s = sorted(vals)
        idx = min(len(vals_s) - 1, max(0, int(round(frac * (len(vals_s) - 1)))))
        out[q] = vals_s[idx]
    out["mean"] = sum(vals) / len(vals)
    out["min"] = min(vals)
    out["max"] = max(vals)
    return out


if __name__ == "__main__":
    main()
