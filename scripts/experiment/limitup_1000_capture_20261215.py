# -*- coding: utf-8 -*-
"""10:00 时点能否提前抓到当日涨停 —— 30 分钟面板只读分析（2026-12-15，owner 线索）。

## 问题

现行策略在 10:00「站上分时均价」买入。owner 的线索：最大的遗憾是抓不到涨停板，
如果能抓到若干个、运气好遇到连板，收益会明显提升。本脚本回答三个问题：

  Q1 当天收盘涨停的票，在 10:00 是什么状态？有多少是 10:00 还买得到（未封板）的？
  Q2 在 10:00「可买入」的票里，当日涨停的比例是多少？按 10:00 涨幅、量能、是否超跌分桶后能否提高？
  Q3 从 10:00 买入这些票，到当日收盘、次日 10:00、次日收盘、5 日后的收益分别是多少？
     其中当日封板的那部分，次日连板率与次日收益是多少？

## 数据与口径

- 面板：`t_io/cache/tushare_mins/{code}_30min.json`（约 4400 只，每只约 100 个交易日的滚动窗口）。
  柱标签为**结束时间**：`10:00` 柱 = 09:30~10:00，正是策略 10:00 决策用的那一根。
- 分析窗：2026-08-03 ~ 2026-11-30（这段每日覆盖 4000 只以上；12 月覆盖不全，不用）。
- 昨收 = 该票上一交易日的 `15:00` 柱收盘，且要求上一行确实是交易日历上的上一交易日。
- 涨停判定：收盘价 ≥ round(昨收 × (1 + 限额), 2)，限额按主板 10% / 创业板·科创板 20% / 北交所 30%。
  ST（5%）无法从面板识别，按 10% 口径不会被计为涨停（与 11-15 涨停介入研究同口径）。
- 10:00 均价线：面板没有成交额，用 (最高+最低+收盘)/3 近似分时均价，**与生产的 VWAP 不完全相同**。
- 超跌：昨收 < 此前 20 个交易日收盘的均值（与策略预筛的「昨收<MA20」同义）。
- 收益均为毛收益，未扣费；「次日 10:00 卖」用次日 `10:00` 柱收盘近似。

## 运行

    python scripts/experiment/limitup_1000_capture_20261215.py            # 全流程（约 1~2 分钟）
    python scripts/experiment/limitup_1000_capture_20261215.py --report   # 只用已落盘的表重出报告

产物：`t_io/validation/limitup_1000_capture_20261215/`（`stock_days.npz` 逐股票·日表、`summary.json`）。
只读生产数据，不下单、不改任何参数。
"""
from __future__ import annotations

import collections
import datetime as _dt
import glob
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PANEL = os.path.join(ROOT, "t_io", "cache", "tushare_mins")
CAL_FP = os.path.join(ROOT, "t_io", "cache", "daily_kline", "index_sh000001.json")
OUT = os.path.join(ROOT, "t_io", "validation", "limitup_1000_capture_20261215")
START, END = "2026-08-03", "2026-11-30"
AFTER_10 = ("10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00")
FEE_ROUNDTRIP = 0.0015          # 与 11-15 研究同口径：印花税 + 佣金滑点

FIELDS = ("date", "code", "g10", "open_gap", "gap_held", "above_vw", "weak", "vol_ratio",
          "sealed10", "sealed_T", "touched_after", "r_10_close", "r_10_high",
          "r_t1_open", "r_t1_hi", "r_t1_10c", "sealed_T1", "r_t1_close", "r_t5_close",
          "prev_sealed", "r_close_T1open", "s1_10", "r_t2_open", "r_t2_close", "s_T2",
          "px", "dev20", "n_lu20", "ret_prev", "amp_prev", "r_t3_close", "r_t4_close")


def _limit_ratio(code: str) -> float:
    if code.startswith(("300", "301", "302", "688", "689")):
        return 0.20
    if code.startswith(("4", "8", "920")):
        return 0.30
    return 0.10


def _limit_px(pc: float, ratio: float) -> float:
    return round(pc * (1.0 + ratio) + 1e-9, 2)


def _calendar():
    with open(CAL_FP, encoding="utf-8") as f:
        rows = (json.load(f) or {}).get("rows") or []
    days = sorted({str(r.get("date"))[:10] for r in rows if isinstance(r, dict) and r.get("date")})
    idx = {d: i for i, d in enumerate(days)}
    return days, idx


def build_table() -> np.ndarray:
    days_cal, idx = _calendar()
    recs = []
    files = sorted(glob.glob(os.path.join(PANEL, "*_30min.json")))
    codes = [os.path.basename(p).split("_")[0] for p in files]
    keep = [p for p, c in zip(files, codes)
            if not (c.startswith("000") and c.endswith(".SH"))
            and not (c.startswith("399") and c.endswith(".SZ"))]
    for fp in keep:
        code = os.path.basename(fp).split("_")[0]
        ratio = _limit_ratio(code[:6])
        try:
            with open(fp, encoding="utf-8") as f:
                rows = (json.load(f) or {}).get("rows") or []
        except Exception:
            continue
        by_day = {}
        for r in rows:
            lab = str(r.get("time"))[11:16]
            if lab == "09:30":                       # 仅指数有这一根
                continue
            by_day.setdefault(str(r.get("time"))[:10], {})[lab] = r
        days = sorted(by_day)
        closes = []
        for i, d in enumerate(days):
            cur = by_day[d]
            c15 = (cur.get("15:00") or {}).get("close")
            closes.append(c15)
            if d < START or d > END or i < 21:
                continue
            b = cur.get("10:00")
            if not b or c15 is None:
                continue
            pi = idx.get(d)
            if pi is None or pi == 0:
                continue
            prev_cal = days_cal[pi - 1]
            if days[i - 1] != prev_cal:
                continue                                # 上一行不是上一交易日 ⇒ 昨收不可信
            pc = closes[i - 1]
            if not pc:
                continue
            hist = closes[i - 20:i]
            if any((c is None) for c in hist) or len(hist) != 20:
                continue
            ma20 = sum(hist) / 20.0
            n_lu20 = sum(1 for k in range(i - 20, i)
                         if closes[k] is not None and closes[k - 1]
                         and closes[k] >= _limit_px(closes[k - 1], ratio) - 1e-6)
            _pb = by_day[days[i - 1]]
            _his = [float(x["high"]) for x in _pb.values() if x.get("high") is not None]
            _los = [float(x["low"]) for x in _pb.values() if x.get("low") is not None]
            amp_prev = ((max(_his) - min(_los)) / pc) if (_his and _los and min(_los) > 0) else np.nan
            lp = _limit_px(pc, ratio)
            try:
                o, h, lo, c, v = (float(b["open"]), float(b["high"]), float(b["low"]),
                                  float(b["close"]), float(b.get("volume") or 0.0))
                c15 = float(c15)
            except (TypeError, ValueError):
                continue
            if min(o, h, lo, c) <= 0:
                continue
            highs_after = []
            for lab in AFTER_10:
                x = cur.get(lab)
                if x and x.get("high") is not None:
                    highs_after.append(float(x["high"]))
            vols = []
            for k in range(i - 20, i):
                x = by_day[days[k]].get("10:00")
                if x and x.get("volume") is not None:
                    vols.append(float(x["volume"]))
            vr = (v / (sum(vols) / len(vols))) if (len(vols) >= 15 and sum(vols) > 0 and v > 0) else np.nan
            sealed_T = c15 >= lp - 1e-6
            # 前一日是否涨停
            pc_prev = closes[i - 2] if i >= 2 else None
            lp_prev = _limit_px(pc_prev, ratio) if pc_prev else None
            prev_sealed = int(bool(lp_prev) and pc >= lp_prev - 1e-6)
            rec = {"date": d, "code": code, "g10": c / pc - 1.0, "open_gap": o / pc - 1.0,
                   "gap_held": int(lo >= pc * 0.999), "above_vw": int(c > (h + lo + c) / 3.0),
                   "weak": int(pc < ma20), "vol_ratio": vr,
                   "sealed10": int(c >= lp - 1e-6), "sealed_T": int(sealed_T),
                   "touched_after": int(bool(highs_after) and max(highs_after) >= lp - 1e-6),
                   "r_10_close": c15 / c - 1.0,
                   "r_10_high": (max(highs_after) / c - 1.0) if highs_after else np.nan,
                   "r_t1_open": np.nan, "r_t1_hi": np.nan, "r_t1_10c": np.nan,
                   "sealed_T1": -1, "r_t1_close": np.nan, "r_t5_close": np.nan,
                   "prev_sealed": prev_sealed, "r_close_T1open": np.nan,
                   "s1_10": -1, "r_t2_open": np.nan, "r_t2_close": np.nan, "s_T2": -1,
                   "px": c, "dev20": pc / ma20 - 1.0, "n_lu20": n_lu20,
                   "r_t3_close": np.nan, "r_t4_close": np.nan,
                   "ret_prev": (pc / closes[i - 2] - 1.0) if closes[i - 2] else np.nan,
                   "amp_prev": amp_prev}
            # 次日 / 后几日
            if pi + 1 < len(days_cal) and i + 1 < len(days) and days[i + 1] == days_cal[pi + 1]:
                nxt = by_day[days[i + 1]]
                n10, n15 = nxt.get("10:00"), nxt.get("15:00")
                if n10 and n15 and n15.get("close") is not None:
                    lp1 = _limit_px(c15, ratio)
                    rec["r_t1_open"] = float(n10["open"]) / c - 1.0
                    rec["r_t1_hi"] = float(n10["high"]) / c - 1.0
                    rec["r_t1_10c"] = float(n10["close"]) / c - 1.0
                    rec["r_t1_close"] = float(n15["close"]) / c - 1.0
                    rec["sealed_T1"] = int(float(n15["close"]) >= lp1 - 1e-6)
                    rec["r_close_T1open"] = float(n10["open"]) / c15 - 1.0      # 打板隔夜（昨收→今开）
                    rec["s1_10"] = int(float(n10["close"]) >= lp1 - 1e-6)        # 次日 10:00 仍封板
                    if i + 2 < len(days) and days[i + 2] == days_cal[pi + 2]:
                        d2 = by_day[days[i + 2]]
                        n2o, n2c = d2.get("10:00"), d2.get("15:00")
                        if n2o and n2c and n2c.get("close") is not None:
                            rec["r_t2_open"] = float(n2o["open"]) / c - 1.0
                            rec["r_t2_close"] = float(n2c["close"]) / c - 1.0
                            rec["s_T2"] = int(float(n2c["close"]) >= _limit_px(float(n15["close"]), ratio) - 1e-6)
                    if i + 5 < len(days) and days[i + 5] == days_cal[pi + 5]:
                        c5 = by_day[days[i + 5]].get("15:00", {}).get("close")
                        if c5 is not None:
                            rec["r_t5_close"] = float(c5) / c - 1.0
                    for _k in (3, 4):
                        if i + _k < len(days) and days[i + _k] == days_cal[pi + _k]:
                            _ck = by_day[days[i + _k]].get("15:00", {}).get("close")
                            if _ck is not None:
                                rec["r_t%d_close" % _k] = float(_ck) / c - 1.0
            recs.append(rec)
    return recs


def to_arrays(recs):
    n = len(recs)
    dates = np.array([r["date"] for r in recs])
    codes = np.array([r["code"] for r in recs])
    arr = {k: np.array([r[k] for r in recs], dtype=float) for k in FIELDS[2:]}
    return dates, codes, arr


def _m(x):
    x = x[~np.isnan(x)]
    return (float(x.mean()) if len(x) else float("nan"), int(len(x)),
            float((x > 0).mean()) if len(x) else float("nan"))


def _fmt(x):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "NA"
    return "%+.2f%%" % (x * 100.0)


def report(dates, codes, a):
    out = {}
    print("=" * 96)
    print("10:00 时点抓涨停 · 分析窗 %s ~ %s" % (START, END))
    print("股票·日样本 %d 个，覆盖 %d 只股票、%d 个交易日" % (
        len(dates), len(set(codes)), len(set(dates))))
    print("=" * 96)

    # ---------- Q1：当日收盘涨停的票，10:00 时是什么状态 ----------
    sT = a["sealed_T"] == 1
    print("\n【Q1】当日收盘涨停的 %d 个股票·日，在 10:00 的状态" % int(sT.sum()))
    q1 = collections.OrderedDict()
    q1["10:00 已封板（买不到）"] = sT & (a["sealed10"] == 1)
    q1["10:00 涨幅 8%~涨停价（几乎买不到/追高）"] = sT & (a["sealed10"] == 0) & (a["g10"] >= 0.08)
    q1["10:00 涨幅 4%~8%"] = sT & (a["sealed10"] == 0) & (a["g10"] >= 0.04) & (a["g10"] < 0.08)
    q1["10:00 涨幅 0%~4%"] = sT & (a["sealed10"] == 0) & (a["g10"] >= 0.0) & (a["g10"] < 0.04)
    q1["10:00 还在昨收下方"] = sT & (a["sealed10"] == 0) & (a["g10"] < 0.0)
    q1r = {}
    for k, m in q1.items():
        pct = 100.0 * m.sum() / max(1, sT.sum())
        mc, n, _ = _m(a["r_10_close"][m])
        print("  %-34s %7d 个  占 %5.1f%%   10:00 买入→当日收盘 平均 %s" % (k, int(m.sum()), pct, _fmt(mc)))
        q1r[k] = {"n": int(m.sum()), "share_pct": round(pct, 2), "r_10_close_mean": mc}
    out["Q1"] = {"sealed_T_total": int(sT.sum()), "by_10am_state": q1r}

    # ---------- Q2：10:00 可买入的票里，当日涨停比例 ----------
    buyable = (a["sealed10"] == 0) & (a["gap_held"] == 1) & (a["g10"] > 0) & (a["above_vw"] == 1)
    print("\n【Q2】10:00 可买入且满足策略形态（未封板、缺口守住、站上昨收、站上均价线）的股票·日：%d 个" % int(buyable.sum()))
    base = a["sealed_T"].mean()
    print("  全样本当日涨停率 %.2f%%；该形态下的涨停率 %.2f%%" % (base * 100, buyable.sum() and 100 * a["sealed_T"][buyable].mean()))
    out["Q2"] = {"base_seal_rate": round(float(base), 5),
                 "shape_seal_rate": round(float(a["sealed_T"][buyable].mean()), 5),
                 "shape_n": int(buyable.sum()), "rows": []}
    print("  %-26s %8s %9s %12s %14s %14s %14s" % (
        "分桶", "样本", "当日涨停率", "10点→当日收", "→次日10点卖", "→次日收盘", "→5日收盘"))
    buckets = collections.OrderedDict()
    edges = [(0.0, 0.02), (0.02, 0.04), (0.04, 0.06), (0.06, 0.08), (0.08, 1.0)]
    for lo, hi in edges:
        buckets["10:00 涨幅 %.0f%%~%.0f%%" % (lo * 100, min(hi, 0.099) * 100)] = buyable & (a["g10"] >= lo) & (a["g10"] < hi)
    buckets["其中：超跌（昨收<MA20）"] = buyable & (a["weak"] == 1)
    buckets["其中：非超跌"] = buyable & (a["weak"] == 0)
    for lo, hi in ((0, 1.0), (1.0, 2.0), (2.0, 3.5), (3.5, 99)):
        buckets["其中：10:00 量比 %.1f~%.1f" % (lo, min(hi, 9))] = buyable & (a["vol_ratio"] >= lo) & (a["vol_ratio"] < hi)
    buckets["其中：前一日已涨停（连板候选）"] = buyable & (a["prev_sealed"] == 1)
    buckets["其中：前一日未涨停"] = buyable & (a["prev_sealed"] == 0)
    for k, m in buckets.items():
        n = int(m.sum())
        if n == 0:
            continue
        seal = 100.0 * a["sealed_T"][m].mean()
        c0, n0, _ = _m(a["r_10_close"][m])
        c1, n1, w1 = _m(a["r_t1_10c"][m])
        c2, n2, _ = _m(a["r_t1_close"][m])
        c5, n5, w5 = _m(a["r_t5_close"][m])
        print("  %-26s %8d %8.2f%% %12s %14s %14s %14s" % (k, n, seal, _fmt(c0), _fmt(c1), _fmt(c2), _fmt(c5)))
        out["Q2"]["rows"].append({"bucket": k, "n": n, "seal_rate_pct": round(seal, 3),
                                  "r_10_close": c0, "r_t1_10c": c1, "r_t1_close": c2, "r_t5_close": c5,
                                  "win_t1_10c": w1, "win_t5": w5})

    # ---------- Q3：抓到板之后 ----------
    print("\n【Q3】10:00 买入、当日封板的那部分（真正『抓到的涨停』）")
    caught = buyable & sT
    rows = [("全部", caught)]
    rows += [("10:00 涨幅 %.0f%%~%.0f%%" % (lo * 100, min(hi, 0.099) * 100), caught & (a["g10"] >= lo) & (a["g10"] < hi))
             for lo, hi in edges]
    out["Q3"] = {"caught_n": int(caught.sum()), "rows": []}
    print("  %-22s %7s %12s %12s %10s %12s %12s %12s" % (
        "", "样本", "10点→当日收", "昨收→次日开", "次日连板率", "→次日10点卖", "→次日收盘", "→5日收盘"))
    for k, m in rows:
        n = int(m.sum())
        if n == 0:
            continue
        c0, _, _ = _m(a["r_10_close"][m])
        go, _, _ = _m(a["r_close_T1open"][m])
        seal1 = 100.0 * a["sealed_T1"][m][a["sealed_T1"][m] >= 0].mean() if (a["sealed_T1"][m] >= 0).any() else float("nan")
        c1, n1, w1 = _m(a["r_t1_10c"][m])
        c2, n2, _ = _m(a["r_t1_close"][m])
        c5, n5, w5 = _m(a["r_t5_close"][m])
        print("  %-22s %7d %12s %12s %9.1f%% %12s %14s %12s" % (k, n, _fmt(c0), _fmt(go), seal1, _fmt(c1), _fmt(c2), _fmt(c5)))
        out["Q3"]["rows"].append({"bucket": k, "n": n, "r_10_close": c0, "r_close_T1open": go,
                                  "seal_T1_rate_pct": round(seal1, 2) if seal1 == seal1 else None,
                                  "r_t1_10c": c1, "r_t1_close": c2, "r_t5_close": c5,
                                  "win_t1_10c": w1, "win_t5": w5})

    # ---------- 对照：现行策略形态（超跌 + 可买入）整体表现 ----------
    print("\n【对照】同一形态下『超跌票』与『非超跌票』的整体表现（不只看涨停的那些）")
    print("  %-22s %7s %10s %12s %14s %14s %14s" % ("", "样本", "当日涨停率", "10点→当日收", "→次日10点卖", "→次日收盘", "→5日收盘"))
    out["contrast"] = []
    for k, m in (("超跌（昨收<MA20）", buyable & (a["weak"] == 1)), ("非超跌", buyable & (a["weak"] == 0))):
        n = int(m.sum())
        seal = 100.0 * a["sealed_T"][m].mean()
        c0, _, _ = _m(a["r_10_close"][m])
        c1, n1, w1 = _m(a["r_t1_10c"][m])
        c2, n2, _ = _m(a["r_t1_close"][m])
        c5, n5, w5 = _m(a["r_t5_close"][m])
        print("  %-22s %7d %9.2f%% %12s %14s %14s %14s" % (k, n, seal, _fmt(c0), _fmt(c1), _fmt(c2), _fmt(c5)))
        out["contrast"].append({"bucket": k, "n": n, "seal_rate_pct": round(seal, 3), "r_10_close": c0,
                                "r_t1_10c": c1, "win_t1_10c": w1, "r_t1_close": c2, "r_t5_close": c5, "win_t5": w5})

    # ---------- 按月稳定性 ----------
    print("\n【稳定性】同一形态（可买入）逐月的当日涨停率与『10点买入→次日10点卖』平均收益")
    out["by_month"] = []
    months = sorted({d[:7] for d in dates})
    for mo in months:
        m = buyable & np.array([d[:7] == mo for d in dates])
        mw = m & (a["weak"] == 1)
        if m.sum() < 200:
            continue
        c1, n1, w1 = _m(a["r_t1_10c"][m])
        c1w, n1w, w1w = _m(a["r_t1_10c"][mw])
        print("  %s  全部 n=%5d 涨停率 %5.2f%% 次日10点 %s (胜率 %2.0f%%) | 超跌 n=%5d 涨停率 %5.2f%% 次日10点 %s (胜率 %2.0f%%)" % (
            mo, int(m.sum()), 100 * a["sealed_T"][m].mean(), _fmt(c1), 100 * w1,
            int(mw.sum()), 100 * a["sealed_T"][mw].mean(), _fmt(c1w), 100 * w1w))
        out["by_month"].append({"month": mo, "n": int(m.sum()), "seal_rate_pct": round(100 * float(a["sealed_T"][m].mean()), 3),
                                "r_t1_10c": c1, "win_t1_10c": w1, "weak_n": int(mw.sum()),
                                "weak_seal_rate_pct": round(100 * float(a["sealed_T"][mw].mean()), 3) if mw.sum() else None,
                                "weak_r_t1_10c": c1w, "weak_win_t1_10c": w1w})
    out["meta"] = {"window": [START, END], "stock_days": int(len(dates)), "stocks": int(len(set(codes))),
                   "trading_days": int(len(set(dates))), "fee_roundtrip_assumed": FEE_ROUNDTRIP,
                   "vwap_proxy": "(high+low+close)/3 of the 10:00 bar (panel has no amount)",
                   "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    return out


def _pop_rule_ret(a):
    """按现行卖出规则近似：次日 10:00 最高价 ≥ 入场价×1.03 ⇒ 按 10:00 价卖；否则拿到 5 日后收盘。
    不含 SL5 止损与 5 日到期之前的其它分支，只是近似。"""
    pop = a["r_t1_hi"] >= 0.03
    ret = np.where(pop, a["r_t1_10c"], a["r_t5_close"])
    ret[np.isnan(ret)] = np.nan
    return ret, pop


def report_extra(dates, a):
    out = {}
    buyable = (a["sealed10"] == 0) & (a["gap_held"] == 1) & (a["g10"] > 0) & (a["above_vw"] == 1)
    weak = a["weak"] == 1
    print("\n【Q4】10:00 已经封板的票（打板路线，能否成交取决于排队）")
    s10 = a["sealed10"] == 1
    print("  %-26s %7s %10s %11s %11s %12s %12s" % ("", "样本", "封住到收盘", "→次日开盘", "→次日10点", "→次日收盘", "次日再封板"))
    out["Q4"] = []
    for k, m in (("10:00 已封板 全部", s10), ("  其中 封住到收盘", s10 & (a["sealed_T"] == 1)),
                 ("  其中 盘中炸板", s10 & (a["sealed_T"] == 0))):
        n = int(m.sum())
        if n == 0:
            continue
        hold = 100.0 * a["sealed_T"][m].mean()
        o, _, wo = _m(a["r_t1_open"][m])
        c1, n1, w1 = _m(a["r_t1_10c"][m])
        c2, n2, _ = _m(a["r_t1_close"][m])
        s1 = a["sealed_T1"][m]
        seal1 = 100.0 * s1[s1 >= 0].mean() if (s1 >= 0).any() else float("nan")
        print("  %-26s %7d %9.1f%% %11s %12s %12s %11.1f%%" % (k, n, hold, _fmt(o), _fmt(c1), _fmt(c2), seal1))
        out["Q4"].append({"bucket": k.strip(), "n": n, "hold_to_close_pct": round(hold, 2), "r_t1_open": o,
                          "r_t1_10c": c1, "win_t1_10c": w1, "r_t1_close": c2,
                          "seal_T1_rate_pct": round(seal1, 2) if seal1 == seal1 else None})

    print("\n【Q5】按现行卖出规则近似（次日 10:00 冲高 ≥3% 就卖，否则拿到第 5 日）后的每笔收益")
    ret, pop = _pop_rule_ret(a)
    print("  %-34s %7s %8s %10s %10s %14s" % ("", "样本", "冲高卖出率", "毛收益", "胜率", "扣往返成本后"))
    out["Q5"] = []

    def _q5(k, m):
        n = int(m.sum())
        r = ret[m & ~np.isnan(ret)]
        if len(r) < 30:
            return
        mean = float(r.mean())
        print("  %-34s %7d %7.1f%% %10s %9.1f%% %14s" % (
            k, len(r), 100.0 * float(pop[m & ~np.isnan(ret)].mean()), _fmt(mean), 100.0 * float((r > 0).mean()),
            _fmt(mean - FEE_ROUNDTRIP)))
        out["Q5"].append({"bucket": k, "n": int(len(r)), "pop_rate_pct": round(100.0 * float(pop[m & ~np.isnan(ret)].mean()), 2),
                          "mean_gross": mean, "win": float((r > 0).mean()), "mean_net": mean - FEE_ROUNDTRIP})

    _q5("10:00 可买入形态 全部", buyable)
    for lo, hi in ((0.0, 0.02), (0.02, 0.04), (0.04, 0.06), (0.06, 0.08), (0.08, 1.0)):
        _q5("  10:00 涨幅 %.0f%%~%.0f%%" % (lo * 100, min(hi, 0.099) * 100), buyable & (a["g10"] >= lo) & (a["g10"] < hi))
    _q5("  超跌 全部", buyable & weak)
    for lo, hi in ((0.0, 0.03), (0.03, 0.05), (0.05, 0.07), (0.07, 1.0)):
        _q5("    超跌 × 10:00 涨幅 %.0f%%~%.0f%%" % (lo * 100, min(hi, 0.099) * 100), buyable & weak & (a["g10"] >= lo) & (a["g10"] < hi))
    _q5("  打板：10:00 已封板且当日封住", s10 & (a["sealed_T"] == 1))

    print("\n【Q6】超跌票里『10:00 涨幅 × 量比』交叉（格内样本 ≥300 才列）")
    print("  %-30s %7s %9s %12s %14s" % ("", "样本", "当日涨停率", "→次日10点卖", "现行卖出规则近似"))
    out["Q6"] = []
    for glo, ghi in ((0.0, 0.03), (0.03, 0.06), (0.06, 1.0)):
        for vlo, vhi in ((0.0, 0.8), (0.8, 1.5), (1.5, 2.5), (2.5, 99)):
            m = buyable & weak & (a["g10"] >= glo) & (a["g10"] < ghi) & (a["vol_ratio"] >= vlo) & (a["vol_ratio"] < vhi)
            n = int(m.sum())
            if n < 300:
                continue
            seal = 100.0 * a["sealed_T"][m].mean()
            c1, _, _ = _m(a["r_t1_10c"][m])
            r = ret[m & ~np.isnan(ret)]
            pr = float(r.mean()) if len(r) >= 30 else float("nan")
            print("  涨幅 %.0f~%.0f%% × 量比 %.1f~%.1f   %7d %8.2f%% %12s %14s" % (
                glo * 100, min(ghi, 0.099) * 100, vlo, min(vhi, 9), n, seal, _fmt(c1), _fmt(pr)))
            out["Q6"].append({"g10": [glo, ghi], "vol_ratio": [vlo, vhi], "n": n, "seal_rate_pct": round(seal, 3),
                              "r_t1_10c": c1, "pop_rule_ret": pr})

    # ---------- Q7：按当日 10:00 可知的市场状态挑日子 ----------
    print("\n【Q7】用『当天 10:00 已知的全市场状态』挑日子（状态在 10:00 决策时就能算出来）")
    dsec = {}
    dup = collections.defaultdict(list)
    for i, d in enumerate(dates):
        dup[d].append(i)
    for d, ii in dup.items():
        ii = np.array(ii)
        dsec[d] = int((a["sealed10"][ii] == 1).sum())
    nsec = np.array([dsec[d] for d in dates])
    out["Q7"] = []
    for name, key, edges in (("当日 10:00 已封板家数", nsec, (0, 15, 25, 40, 60, 100000)),
                             ("当日 10:00 已封板家数（超跌形态）", nsec, (0, 15, 25, 40, 60, 100000))):
        only_weak = name.endswith("）")
        print("  按%s分桶%s" % (name.replace("（超跌形态）", ""), "（只看超跌形态）" if only_weak else "（10:00 可买入形态）"))
        print("  %-16s %4s %7s %9s %12s %10s %14s" % ("", "天数", "样本", "当日涨停率", "→次日10点卖", "胜率", "现行卖出规则近似"))
        for lo, hi in zip(edges[:-1], edges[1:]):
            m = buyable & (weak if only_weak else True) & (key >= lo) & (key < hi)
            n = int(m.sum())
            if n < 300:
                continue
            nd = len({dates[i] for i in np.nonzero(m)[0]})
            seal = 100.0 * a["sealed_T"][m].mean()
            c1, n1, w1 = _m(a["r_t1_10c"][m])
            r = ret[m & ~np.isnan(ret)]
            pr = float(r.mean()) if len(r) >= 30 else float("nan")
            lab = ("%d~%d" % (lo, hi - 1)) if hi < 100000 else ("≥%d" % lo)
            print("  %-16s %4d %7d %8.2f%% %12s %9.1f%% %14s" % (lab, nd, n, seal, _fmt(c1), 100 * w1, _fmt(pr)))
            out["Q7"].append({"feature": name, "bucket": lab, "days": nd, "n": n, "seal_rate_pct": round(seal, 3),
                              "r_t1_10c": c1, "win_t1_10c": w1, "pop_rule_ret": pr})
    out.update(report_ride(a))
    out.update(report_features(a))
    out.update(report_depth(a, dates))
    return out


def _full_rule_ret(a, target=0.03):
    """现行规则完整近似：次日 10:00 最高价 ≥ 入场价×(1+目标) ⇒ 10:00 价卖；
    否则每个交易日 14:50 检查——仅深超跌（dev20<−7%）且收盘 < 入场价×0.95 ⇒ 当日收盘止损；
    都没触发 ⇒ 第 5 个交易日到期按收盘卖。未计入 Tcombo 的温度分层（+2% / +5% / 3 日到期）。"""
    pop = a["r_t1_hi"] >= target
    r = np.where(pop, a["r_t1_10c"], np.nan)
    deep = a["dev20"] < -0.07
    for k in (1, 2, 3, 4):
        rk = a["r_t%d_close" % k]
        stop = deep & (rk < -0.05)
        r = np.where(np.isnan(r) & stop, rk, r)
    r = np.where(np.isnan(r) & ~np.isnan(a["r_t5_close"]), a["r_t5_close"], r)
    return r, pop


def report_depth(a, dates):
    print("\n【Q10】超跌深浅：计入止损与到期之后的每笔收益，以及逐月稳定性")
    out = {"rows": [], "by_month": []}
    buyable = (a["sealed10"] == 0) & (a["gap_held"] == 1) & (a["g10"] > 0) & (a["above_vw"] == 1) & (a["weak"] == 1)
    ret, pop = _full_rule_ret(a)
    months = np.array([d[:7] for d in dates])
    depth = (("低于MA20 0%~3%", -0.03, 0.0), ("低于MA20 3%~7%", -0.07, -0.03),
             ("低于MA20 7%~15%", -0.15, -0.07), ("低于MA20 ≥15%", -9, -0.15))
    print("  %-28s %7s %9s %10s %10s %12s %12s %10s" % (
        "", "样本", "当日封板率", "冲高卖出率", "止损率", "毛收益", "扣成本后", "胜率"))
    for lab, lo, hi in depth:
        m = buyable & (a["dev20"] >= lo) & (a["dev20"] < hi) & ~np.isnan(ret)
        n = int(m.sum())
        if n < 200:
            continue
        r = ret[m]
        stopped = (~pop[m]) & (a["dev20"][m] < -0.07) & np.any(
            np.array([a["r_t%d_close" % k][m] < -0.05 for k in (1, 2, 3, 4)]), axis=0)
        print("  %-28s %7d %8.2f%% %9.1f%% %9.1f%% %12s %12s %9.1f%%" % (
            lab, n, 100.0 * float(a["sealed_T"][m].mean()), 100.0 * float(pop[m].mean()),
            100.0 * float(stopped.mean()), _fmt(float(r.mean())), _fmt(float(r.mean()) - FEE_ROUNDTRIP),
            100.0 * float((r > 0).mean())))
        out["rows"].append({"bucket": lab, "n": n, "seal_rate_pct": round(100.0 * float(a["sealed_T"][m].mean()), 3),
                            "pop_rate_pct": round(100.0 * float(pop[m].mean()), 2),
                            "stop_rate_pct": round(100.0 * float(stopped.mean()), 2),
                            "gross": float(r.mean()), "net": float(r.mean()) - FEE_ROUNDTRIP, "win": float((r > 0).mean())})
    print("  逐月（毛收益 / 胜率）：")
    for mo in sorted(set(months)):
        line = "    %s " % mo
        rec = {"month": mo}
        for lab, lo, hi in depth:
            m = buyable & (a["dev20"] >= lo) & (a["dev20"] < hi) & ~np.isnan(ret) & (months == mo)
            n = int(m.sum())
            if n < 100:
                line += " | %-14s n=%4d    NA   " % (lab.replace("低于MA20 ", ""), n)
                continue
            r = ret[m]
            line += " | %-12s n=%4d %s 胜%3.0f%%" % (lab.replace("低于MA20 ", ""), n, _fmt(float(r.mean())), 100.0 * float((r > 0).mean()))
            rec[lab] = {"n": n, "gross": float(r.mean()), "win": float((r > 0).mean())}
        print(line)
        out["by_month"].append(rec)
    print("  超跌 × 10:00 涨幅 交叉（毛收益 / 样本）：")
    out["cross_gap"] = []
    for lab, lo, hi in depth:
        line = "    %-16s" % lab
        rec = {"depth": lab}
        for glo, ghi in ((0.0, 0.03), (0.03, 0.05), (0.05, 0.07), (0.07, 1.0)):
            m = buyable & (a["dev20"] >= lo) & (a["dev20"] < hi) & (a["g10"] >= glo) & (a["g10"] < ghi) & ~np.isnan(ret)
            n = int(m.sum())
            if n < 150:
                line += " | n<150        "
                continue
            r = ret[m]
            line += " | %s n=%4d" % (_fmt(float(r.mean())), n)
            rec["g10_%.0f_%.0f" % (glo * 100, min(ghi, 0.099) * 100)] = {"n": n, "gross": float(r.mean())}
        print(line)
        out["cross_gap"].append(rec)
    return {"Q10": out}


def report_ride(a):
    """Q8：次日 10:00 仍然封板的持仓，『立刻卖』与『留着等连板』哪个好。"""
    print("\n【Q8】次日 10:00 仍封板的持仓：立刻卖 vs 留着等连板（收益均相对 10:00 买入价）")
    out = {}
    buyable = (a["sealed10"] == 0) & (a["gap_held"] == 1) & (a["g10"] > 0) & (a["above_vw"] == 1)
    groups = (("10:00 买入、当日封板", buyable & (a["sealed_T"] == 1)),
              ("10:00 已封板且当日封住（打板）", (a["sealed10"] == 1) & (a["sealed_T"] == 1)),
              ("全部 10:00 可买入形态（不限当日是否封板）", buyable))
    print("  %-24s %-14s %6s %12s %12s %12s %12s %10s" % (
        "", "次日10:00状态", "样本", "次日10点卖", "拿到次日收", "次日开盘卖*", "拿到第2日收", "次日仍封板"))
    out["rows"] = []
    for k, m in groups:
        for lab, sub in (("仍封板", m & (a["s1_10"] == 1)), ("未封板", m & (a["s1_10"] == 0))):
            n = int(sub.sum())
            if n == 0:
                continue
            c1, _, _ = _m(a["r_t1_10c"][sub])
            c2, n2, _ = _m(a["r_t1_close"][sub])
            o2, n3, _ = _m(a["r_t2_open"][sub])
            c3, n4, _ = _m(a["r_t2_close"][sub])
            s1 = a["sealed_T1"][sub]
            hold = 100.0 * s1[s1 >= 0].mean() if (s1 >= 0).any() else float("nan")
            print("  %-24s %-14s %6d %12s %12s %12s %12s %9.1f%%" % (k, lab, n, _fmt(c1), _fmt(c2), _fmt(o2), _fmt(c3), hold))
            out["rows"].append({"group": k, "s1_10": lab, "n": n, "r_t1_10c": c1, "r_t1_close": c2,
                                "r_t2_open": o2, "r_t2_close": c3, "hold_T1_pct": round(hold, 2) if hold == hold else None})
        # 规则对比：仍封板则留到第 2 日开盘卖 / 留到当日收盘卖
        has = m & ~np.isnan(a["r_t1_10c"]) & ~np.isnan(a["r_t2_open"]) & (a["s1_10"] >= 0)
        base = a["r_t1_10c"][has]
        ride_open = np.where(a["s1_10"][has] == 1, a["r_t2_open"][has], a["r_t1_10c"][has])
        ride_close = np.where(a["s1_10"][has] == 1, a["r_t1_close"][has], a["r_t1_10c"][has])
        print("  %-24s 规则对比 n=%d：全部次日10:00卖 %s | 封板则留到第2日开盘 %s | 封板则留到当日收盘 %s" % (
            "", len(base), _fmt(float(base.mean())), _fmt(float(ride_open.mean())), _fmt(float(ride_close.mean()))))
        out.setdefault("rules", []).append({"group": k, "n": int(len(base)), "sell_at_t1_10": float(base.mean()),
                                            "ride_to_t2_open": float(ride_open.mean()), "ride_to_t1_close": float(ride_close.mean())})
    print("  （*『次日开盘卖』指第 2 个交易日的开盘，即留着过一夜之后卖）")
    return {"Q8": out}


def report_features(a):
    """Q9：常见的『抓板』判别因素，能否在提高封板率的同时不降低平均收益。"""
    print("\n【Q9】判别因素：封板率与每笔收益是否同向")
    out = {"rows": []}
    buyable = (a["sealed10"] == 0) & (a["gap_held"] == 1) & (a["g10"] > 0) & (a["above_vw"] == 1)
    ret, pop = _pop_rule_ret(a)

    def row(label, m):
        n = int(m.sum())
        if n < 300:
            return
        r = ret[m & ~np.isnan(ret)]
        if len(r) < 200:
            return
        seal = 100.0 * float(a["sealed_T"][m].mean())
        c1, _, w1 = _m(a["r_t1_10c"][m])
        print("  %-40s %7d %8.2f%% %12s %12s %9.1f%%" % (
            label, n, seal, _fmt(c1), _fmt(float(r.mean())), 100.0 * float((r > 0).mean())))
        out["rows"].append({"bucket": label, "n": n, "seal_rate_pct": round(seal, 3), "r_t1_10c": c1,
                            "pop_rule_ret": float(r.mean()), "win_pop_rule": float((r > 0).mean())})

    print("  %-40s %7s %9s %12s %12s %9s" % ("", "样本", "当日封板率", "→次日10点卖", "现行卖出规则", "胜率"))
    for name, base in (("全部 10:00 可买入形态", buyable), ("超跌形态", buyable & (a["weak"] == 1))):
        print("  -- %s --" % name)
        for lab, m in (("近20日涨停 0 次", (a["n_lu20"] == 0)), ("近20日涨停 1 次", (a["n_lu20"] == 1)),
                       ("近20日涨停 2 次", (a["n_lu20"] == 2)), ("近20日涨停 ≥3 次", (a["n_lu20"] >= 3))):
            row("  " + lab, base & m)
        for lab, lo, hi in (("股价 <5 元", 0, 5), ("股价 5~10 元", 5, 10), ("股价 10~20 元", 10, 20),
                            ("股价 20~50 元", 20, 50), ("股价 ≥50 元", 50, 1e9)):
            row("  " + lab, base & (a["px"] >= lo) & (a["px"] < hi))
        for lab, lo, hi in (("昨日涨幅 <−5%", -1, -0.05), ("昨日涨幅 −5%~0", -0.05, 0.0),
                            ("昨日涨幅 0~+5%", 0.0, 0.05), ("昨日涨幅 ≥+5%", 0.05, 1)):
            row("  " + lab, base & (a["ret_prev"] >= lo) & (a["ret_prev"] < hi))
        for lab, lo, hi in (("昨日振幅 <3%", 0, 0.03), ("昨日振幅 3%~6%", 0.03, 0.06),
                            ("昨日振幅 6%~10%", 0.06, 0.10), ("昨日振幅 ≥10%", 0.10, 9)):
            row("  " + lab, base & (a["amp_prev"] >= lo) & (a["amp_prev"] < hi))
        for lab, lo, hi in (("低于MA20  0%~3%", -0.03, 0.0), ("低于MA20  3%~7%", -0.07, -0.03),
                            ("低于MA20  7%~15%", -0.15, -0.07), ("低于MA20 ≥15%", -9, -0.15)):
            row("  " + lab, base & (a["weak"] == 1) & (a["dev20"] >= lo) & (a["dev20"] < hi))
    return {"Q9": out}


def main():
    os.makedirs(OUT, exist_ok=True)
    npz = os.path.join(OUT, "stock_days.npz")
    if "--report" in sys.argv[1:] and os.path.exists(npz):
        z = np.load(npz, allow_pickle=False)
        dates, codes = z["dates"], z["codes"]
        a = {k: z[k] for k in FIELDS[2:]}
    else:
        recs = build_table()
        dates, codes, a = to_arrays(recs)
        np.savez_compressed(npz, dates=dates, codes=codes, **a)
    out = report(dates, codes, a)
    out.update(report_extra(dates, a))
    with open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("\n产物 ->", OUT)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
