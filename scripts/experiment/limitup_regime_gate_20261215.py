# -*- coding: utf-8 -*-
"""深超跌 × 大盘闸门（2026-12-15，owner 要求把样本期拉长后验证）。

## 问题

上一轮（`limitup_1000_capture_20261215.py`，只有 80 个交易日）发现：10:00 买入的深超跌票平均收益好于浅超跌，
但亏损集中在 2026 年 10 月单边下跌的那段。本脚本用约 7 年半的样本回答：

  Q1 各种大盘状态下，超跌信号（分深浅）的每笔收益各是多少？大盘闸门（单边下行时不买）能避开亏损吗？
  Q2 闸门能不能**事先**避开：最差的那批交易日里，有多少在开盘前就被判成了单边下行？
  Q3 单边下跌开始之前和结束之后，深超跌信号表现如何（闸门有没有滞后）？
  Q4 拉到 7 年半，深超跌是否仍然好于浅超跌，各年是否稳定？

## 口径

- 数据：`fetch_min30_long_20261215.py` 抓的 30 分钟线按日汇总（10:00 这一根柱 + 全天），约 2019-09 起。
- 大盘状态：`regime_replay_long_20261215.py` 用策略自己的判定引擎逐日回放，每个判定只用前一交易日及之前的数据。
- 10:00 可买入形态：10:00 未封板、最低价不低于昨收、收盘高于昨收、收盘高于分时均价（这里用成交额 / 成交量，是真实均价）。
- 超跌：昨收低于此前 20 个交易日收盘的均值。深浅按昨收低于该均值的幅度分档。
- 每笔收益：按现行卖出规则近似（次日 10:00 冲高 3% 卖；否则仅深超跌在收盘跌破入场价 5% 时止损；第 5 个交易日到期）。
  毛收益，未扣费。未计入按情绪温度调整目标价和持有天数的部分。
- 同一天会有很多只票同时满足条件，它们的涨跌高度相关。因此除逐笔平均外，另算「先把同一天的票取平均，再对各天取平均」，
  显著性按交易日个数计算。

## 运行

    python scripts/experiment/limitup_regime_gate_20261215.py

产物：`t_io/validation/limitup_regime_20261215/` 下的 `stock_days_shape.npz`、`summary.json`、`daily_series.csv`。
只读研究目录，不改任何生产数据或参数。
"""
from __future__ import annotations

import glob
import json
import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "t_io", "validation", "limitup_regime_20261215")
DAILY = os.path.join(OUT, "min30_daily")
START, END = 20190902, 20261215
FEE = 0.0015
FIELDS = ("date", "g10", "open_gap", "weak", "dev20", "vol_ratio", "sealed10", "sealed_T",
          "r_10_close", "r_t1_hi", "r_t1_10c", "r_t1_open", "r_t1_close", "r_t2_close",
          "r_t3_close", "r_t4_close", "r_t5_close", "r_t2_open", "s1_10", "n_lu20")


def _limit_ratio(code: str) -> float:
    if code.startswith(("300", "301", "302", "688", "689")):
        return 0.20
    if code.startswith(("4", "8", "920")):
        return 0.30
    return 0.10


def _lp(pc, ratio):
    return np.round(pc * (1.0 + ratio) + 1e-9, 2)


def _calendar():
    df = pd.read_csv(os.path.join(OUT, "index_000001_daily_long.csv"))
    days = sorted(int(str(x).replace("-", "")[:8]) for x in df["date"])
    return {d: i for i, d in enumerate(days)}, days


def build(cal):
    files = sorted(glob.glob(os.path.join(DAILY, "*__*.npz")))
    if "--include-extra" in sys.argv:
        files += sorted(glob.glob(os.path.join(OUT, "min30_daily_extra", "*__*.npz")))
    by_code = {}
    for fp in files:
        by_code.setdefault(os.path.basename(fp).split("__")[0], []).append(fp)
    parts = []
    all_cnt = {}
    n_used = 0
    for k, (code, fps) in enumerate(sorted(by_code.items())):
        ratio = _limit_ratio(code)
        try:
            fps = [fp for fp in fps if "c" in np.load(fp).files]       # 某段没有任何数据 ⇒ 只有 date 一列，跳过
            if not fps:
                continue
            zs = [np.load(fp) for fp in fps]
            z = {key: np.concatenate([x[key] for x in zs]) for key in zs[0].files}
            df = pd.DataFrame({key: z[key] for key in z})
        except Exception:
            continue
        df = df.drop_duplicates("date").sort_values("date").reset_index(drop=True)
        if len(df) < 25:
            continue
        df = df[(df["date"] >= 20190601) & (df["date"] <= END)].reset_index(drop=True)
        if len(df) < 25:
            continue
        pos = df["date"].map(cal).astype(float)
        nxt_ok = (pos.shift(-1) - pos) == 1
        prev_ok = (pos - pos.shift(1)) == 1
        c, o = df["c"].astype(float), df["o"].astype(float)
        bh, bc = df["b_h"].astype(float), df["b_c"].astype(float)
        pc = c.shift(1)
        ma20 = c.shift(1).rolling(20).mean()
        ok = prev_ok & pc.notna() & ma20.notna() & (df["b_v"].astype(float) > 0)
        lp = _lp(pc, ratio)
        in_win = (df["date"] >= START) & (df["date"] <= END)
        sealed_T = c >= lp - 1e-6
        # 全样本计数（算基准封板率）
        m_all = ok & in_win & (df["date"] <= END)
        for d, s in zip(df["date"][m_all].tolist(), sealed_T[m_all].tolist()):
            a = all_cnt.setdefault(int(d), [0, 0])
            a[0] += 1
            a[1] += int(s)
        shape = ok & in_win & (df["b_l"].astype(float) >= pc * 0.999) & (bc > pc) & \
            (bc > df["b_a"].astype(float) / df["b_v"].astype(float)) & (bc < lp - 1e-6)
        sealed10 = ok & in_win & (bc >= lp - 1e-6)
        sel = shape | sealed10
        if not sel.any():
            continue
        n_used += 1
        vwap = df["b_a"].astype(float) / df["b_v"].astype(float)
        vol20 = df["b_v"].astype(float).shift(1).rolling(20).mean()
        n_lu = pd.Series(0, index=df.index, dtype=float)
        lim_hits = (c >= _lp(c.shift(1), ratio) - 1e-6).astype(float)
        n_lu[:] = lim_hits.shift(1).rolling(20, min_periods=1).sum()
        rec = {"date": df["date"].astype(np.int32),
               "g10": bc / pc - 1.0, "open_gap": o / pc - 1.0, "weak": (pc < ma20).astype(float),
               "dev20": pc / ma20 - 1.0, "vol_ratio": df["b_v"].astype(float) / vol20,
               "sealed10": sealed10.astype(float), "sealed_T": sealed_T.astype(float),
               "r_10_close": c / bc - 1.0,
               "r_t1_hi": bh.shift(-1) / bc - 1.0, "r_t1_10c": bc.shift(-1) / bc - 1.0,
               "r_t1_open": o.shift(-1) / bc - 1.0, "r_t1_close": c.shift(-1) / bc - 1.0,
               "r_t2_close": c.shift(-2) / bc - 1.0, "r_t3_close": c.shift(-3) / bc - 1.0,
               "r_t4_close": c.shift(-4) / bc - 1.0, "r_t5_close": c.shift(-5) / bc - 1.0,
               "r_t2_open": o.shift(-2) / bc - 1.0,
               "s1_10": (bc.shift(-1) >= _lp(c, ratio) - 1e-6).astype(float),
               "n_lu20": n_lu}
        # 第 k 日之后的数据必须是相隔 k 个交易日的那一行
        for k in (2, 3, 4, 5):
            adj = ((pos.shift(-k) - pos) == k)
            rec["r_t%d_close" % k] = rec["r_t%d_close" % k].where(adj)
        rec["r_t2_open"] = rec["r_t2_open"].where((pos.shift(-2) - pos) == 2)
        adj1 = nxt_ok
        for key in ("r_t1_hi", "r_t1_10c", "r_t1_open", "r_t1_close", "s1_10"):
            rec[key] = rec[key].where(adj1)
        rec["s1_10"] = rec["s1_10"].where(adj1, -1.0)
        out = pd.DataFrame(rec)[sel]
        out["code"] = code
        parts.append(out.astype({f: "float32" for f in FIELDS[1:]}))
        if (k + 1) % 1000 == 0:
            print("  ... 已处理 %d/%d 只" % (k + 1, len(by_code)), flush=True)
    tab = pd.concat(parts, ignore_index=True)
    print("[表] 使用 %d 只股票，形态股票·日 %d 个（其中 10:00 已封板 %d 个）" % (
        n_used, len(tab), int(tab["sealed10"].sum())))
    return tab, all_cnt


def full_rule(a, target=0.03):
    pop = a["r_t1_hi"] >= target
    r = np.where(pop, a["r_t1_10c"], np.nan)
    deep = a["dev20"] < -0.07
    for k in (1, 2, 3, 4):
        rk = a["r_t%d_close" % k]
        r = np.where(np.isnan(r) & deep & (rk < -0.05), rk, r)
    r = np.where(np.isnan(r) & ~np.isnan(a["r_t5_close"]), a["r_t5_close"], r)
    return r


RG_CN = {"uni_down": "单边下行", "range": "震荡", "uni_up": "单边上行"}


def _t(x):
    x = np.asarray(x, dtype=float)
    x = x[~np.isnan(x)]
    if len(x) < 3:
        return float("nan")
    sd = x.std(ddof=1)
    return float(x.mean() / (sd / np.sqrt(len(x)))) if sd > 0 else float("nan")


def _f(x):
    return "NA" if x is None or (isinstance(x, float) and np.isnan(x)) else "%+.2f%%" % (x * 100.0)


def main():
    cal, cal_days = _calendar()
    npz = os.path.join(OUT, "stock_days_shape_extra.npz" if "--include-extra" in sys.argv
                       else "stock_days_shape.npz")
    cnt_fp = os.path.join(OUT, "all_counts_extra.json" if "--include-extra" in sys.argv else "all_counts.json")
    if "--rebuild" in sys.argv or not os.path.exists(npz):
        tab, all_cnt = build(cal)
        tab.to_pickle(npz.replace(".npz", ".pkl"))
        json.dump(all_cnt, open(cnt_fp, "w"))
    else:
        tab = pd.read_pickle(npz.replace(".npz", ".pkl"))
        all_cnt = {int(k): v for k, v in json.load(open(cnt_fp)).items()}
    reg = pd.read_csv(os.path.join(OUT, "regime_pit.csv"))
    reg["date"] = pd.to_datetime(reg["date"]).dt.strftime("%Y%m%d").astype(int)
    rmap = dict(zip(reg["date"], reg["regime"]))
    tab["regime"] = tab["date"].map(rmap)
    tab = tab[tab["regime"].isin(["uni_down", "range", "uni_up"])].copy()
    tab["ret"] = full_rule(tab)
    buyable = tab["sealed10"] == 0
    weak = tab["weak"] == 1
    deep = tab["dev20"] < -0.07
    vdeep = tab["dev20"] < -0.15
    out = {"meta": {"start": int(START), "end": int(END), "shape_rows": int(len(buyable)),
                    "days": int(tab["date"].nunique()), "generated": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")}}
    d0, d1 = int(tab["date"].min()), int(tab["date"].max())
    print("=" * 100)
    print("深超跌 × 大盘闸门 · 样本 %d ~ %d · %d 个交易日 · 10:00 可买入股票·日 %d 个" % (
        d0, d1, tab["date"].nunique(), int(buyable.sum())))
    print("=" * 100)

    # ---------- 大盘状态分布 ----------
    rdays = reg[(reg["date"] >= d0) & (reg["date"] <= d1)]
    dist = rdays["regime"].value_counts().to_dict()
    print("\n【大盘状态分布（开盘前的判定）】", dist)
    out["regime_dist"] = dist
    out["by_year"] = []
    print("  逐年单边下行的天数占比：", end="")
    for y, g in rdays.groupby(rdays["date"] // 10000):
        share = 100.0 * (g["regime"] == "uni_down").mean()
        out["by_year"].append({"year": int(y), "days": int(len(g)), "uni_down_pct": round(share, 1)})
        print(" %d年 %d/%d" % (y, int((g["regime"] == "uni_down").sum()), len(g)), end=";")
    print()

    # ---------- Q1：状态 × 深浅 ----------
    def daystat(m):
        s = tab[m].groupby("date")["ret"].mean()
        s = s[~s.isna()]
        return s

    print("\n【Q1】各大盘状态下的每笔收益（现行卖出规则近似，毛收益）")
    print("  %-26s %9s %6s %9s %11s %13s %8s %8s" % ("", "股票·日", "交易日", "当日封板率", "逐笔平均", "按日平均", "t值", "胜率(按日)"))
    out["Q1"] = []
    groups = [("全部超跌", buyable & weak), ("  浅超跌 0~7%", buyable & weak & ~deep),
              ("  深超跌 ≥7%", buyable & weak & deep), ("  深超跌 ≥15%", buyable & weak & vdeep)]
    for name, m in groups:
        for rg in ("uni_down", "range", "uni_up"):
            mm = m & (tab["regime"] == rg)
            n = int(mm.sum())
            if n < 100:
                continue
            s = daystat(mm)
            r = tab["ret"][mm].dropna()
            print("  %-26s %9d %6d %8.2f%% %11s %13s %8.2f %7.0f%%" % (
                "%s @ %s" % (name, RG_CN[rg]), n, len(s), 100.0 * float(tab["sealed_T"][mm].mean()), _f(float(r.mean())),
                _f(float(s.mean())), _t(s), 100.0 * float((s > 0).mean())))
            out["Q1"].append({"group": name.strip(), "regime": rg, "n": n, "days": int(len(s)),
                              "seal_rate_pct": round(100.0 * float(tab["sealed_T"][mm].mean()), 3),
                              "row_mean": float(r.mean()), "day_mean": float(s.mean()), "t": _t(s),
                              "day_win": float((s > 0).mean())})

    # ---------- Q4：逐年 ----------
    print("\n【Q4】逐年：按日平均收益（全部超跌 / 深超跌≥15%），以及加闸门后")
    print("  %6s %5s %12s %12s %14s %14s" % ("年份", "交易日", "全部超跌", "加闸门后", "深超跌≥15%", "深超跌+闸门"))
    out["Q4"] = []
    for y, g in tab.groupby(tab["date"] // 10000):
        row = [int(y)]
        for m in (buyable & weak, buyable & weak & (tab["regime"] != "uni_down"),
                  buyable & weak & vdeep, buyable & weak & vdeep & (tab["regime"] != "uni_down")):
            mm = m & (tab["date"] // 10000 == y)
            s = daystat(mm)
            row.append(float(s.mean()) if len(s) >= 20 else float("nan"))
        print("  %6d %5d %12s %12s %14s %14s" % (row[0], int(((tab["date"] // 10000) == y).sum()), _f(row[1]), _f(row[2]), _f(row[3]), _f(row[4])))
        out["Q4"].append({"year": row[0], "all": row[1], "all_gated": row[2], "deep15": row[3], "deep15_gated": row[4]})

    # ---------- 整体对比 ----------
    print("\n【整体】各种做法的按日平均收益（每个交易日等权，年化 = 日均 × 243）")
    print("  %-34s %6s %11s %12s %9s %12s" % ("", "交易日", "按日平均", "全年累计", "t值", "最差月份"))
    print("  （全年累计 = 按日平均 × 243，是逐笔等权收益的简单相加，不是账户收益率；最差月份 = 按日平均最差的一个月）")
    out["overall"] = []
    variants = [("现行：全部超跌，不加闸门", buyable & weak),
                ("全部超跌 + 大盘闸门", buyable & weak & (tab["regime"] != "uni_down")),
                ("只做深超跌≥7%，不加闸门", buyable & weak & deep),
                ("只做深超跌≥7% + 大盘闸门", buyable & weak & deep & (tab["regime"] != "uni_down")),
                ("只做深超跌≥15%，不加闸门", buyable & weak & vdeep),
                ("只做深超跌≥15% + 大盘闸门", buyable & weak & vdeep & (tab["regime"] != "uni_down")),
                ("只做浅超跌 0~7% + 大盘闸门", buyable & weak & ~deep & (tab["regime"] != "uni_down"))]
    for name, m in variants:
        s = daystat(m)
        if len(s) < 20:
            continue
        mo = s.groupby(s.index // 100).mean()
        print("  %-34s %6d %11s %12s %9.2f %12s" % (name, len(s), _f(float(s.mean())), _f(float(s.mean()) * 243), _t(s), _f(float(mo.min()))))
        out["overall"].append({"variant": name, "days": int(len(s)), "day_mean": float(s.mean()),
                               "annual": float(s.mean()) * 243, "t": _t(s), "worst_month": float(mo.min())})

    # ---------- Q2：闸门拦住了多少最差交易日 ----------
    print("\n【Q2】最差的交易日里，有多少在开盘前就被判成了单边下行")
    out["Q2"] = []
    for name, m in (("全部超跌", buyable & weak), ("深超跌≥7%", buyable & weak & deep)):
        s = daystat(m)
        for k in (20, 40, 80):
            worst = s.nsmallest(k)
            hit = sum(1 for d in worst.index if rmap.get(int(d)) == "uni_down")
            all_ud = sum(1 for d in s.index if rmap.get(int(d)) == "uni_down")
            print("  %-10s 最差 %2d 天：其中 %2d 天开盘前被判为单边下行（占 %.0f%%）；单边下行占全部交易日的 %.0f%%；"
                  "这 %d 天的日均收益 %s" % (
                      name, k, hit, 100.0 * hit / k, 100.0 * all_ud / len(s), k, _f(float(worst.mean()))))
            nxt = 0
            for d in worst.index:
                i2 = cal.get(int(d))
                if i2 is not None and i2 + 1 < len(cal_days) and rmap.get(cal_days[i2 + 1]) == "uni_down":
                    nxt += 1
            print("  %-10s 最差 %2d 天：其中到**次日**开盘前才被判为单边下行 %2d 天（%.0f%%）" % (name, k, nxt, 100.0 * nxt / k))
            out["Q2"].append({"group": name, "k": k, "gated": hit, "gated_next_morning": nxt,
                              "base_pct": round(100.0 * all_ud / len(s), 1), "worst_mean": float(worst.mean())})

    # ---------- Q3：单边下行段前后的表现 ----------
    print("\n【Q3】每一段单边下行：开始前 10 天 / 段内 / 结束后 10 天（按日平均收益）")
    print("  %-12s %-12s %4s %12s %12s %12s %10s %10s %10s" % ("开始", "结束", "天数", "段内(深≥15%)", "段内(浅)", "之前10天(深)", "之后10天(深)", "之前(浅)", "之后(浅)"))
    out["Q3"] = []
    reg_list = rdays["regime"].tolist()
    reg_dates = rdays["date"].tolist()
    i = 0
    while i < len(reg_list):
        if reg_list[i] != "uni_down":
            i += 1
            continue
        j = i
        while j + 1 < len(reg_list) and reg_list[j + 1] == "uni_down":
            j += 1
        if j - i + 1 >= 3:
            seg = set(reg_dates[i:j + 1])
            before = set(reg_dates[max(0, i - 10):i])
            after = set(reg_dates[j + 1:j + 11])
            vals = []
            for m in (buyable & weak & vdeep, buyable & weak & ~deep):
                s = daystat(m)
                vals += [float(s[s.index.isin(seg)].mean()) if s.index.isin(seg).any() else float("nan"),
                         float(s[s.index.isin(before)].mean()) if s.index.isin(before).any() else float("nan"),
                         float(s[s.index.isin(after)].mean()) if s.index.isin(after).any() else float("nan")]
            print("  %10d %12d %4d %12s %12s %12s %10s %10s %10s" % (
                reg_dates[i], reg_dates[j], j - i + 1, _f(vals[0]), _f(vals[3]), _f(vals[1]), _f(vals[2]), _f(vals[4]), _f(vals[5])))
            out["Q3"].append({"start": reg_dates[i], "end": reg_dates[j], "days": j - i + 1,
                              "in_deep15": vals[0], "in_shallow": vals[3], "before_deep15": vals[1],
                              "after_deep15": vals[2], "before_shallow": vals[4], "after_shallow": vals[5]})
        i = j + 1

    # ---------- Q5：开盘时就知道的指数涨跌 ----------
    ix = pd.read_csv(os.path.join(OUT, "index_000001_daily_long.csv")).sort_values("date")
    cl = ix["close"].astype(float).reset_index(drop=True)
    ix["d"] = pd.to_datetime(ix["date"]).dt.strftime("%Y%m%d").astype(int).reset_index(drop=True)
    ix["r1"] = (cl.shift(1) / cl.shift(2) - 1.0).reset_index(drop=True)      # 前一交易日的涨跌
    ix["r5"] = (cl.shift(1) / cl.shift(6) - 1.0).reset_index(drop=True)      # 前 5 个交易日的累计涨跌
    m1, m5 = dict(zip(ix["d"], ix["r1"])), dict(zip(ix["d"], ix["r5"]))
    tab["ix_r1"] = tab["date"].map(m1)
    tab["ix_r5"] = tab["date"].map(m5)
    print("\n【Q5】不用状态标签，只看开盘时已知的指数涨跌（按日平均收益 / 交易日数）")
    print("  %-28s %14s %14s %14s %14s" % ("", "交易日", "全部超跌", "深超跌≥15%", "浅超跌"))
    out["Q5"] = []
    for title, col, edges in (("上证指数前一交易日涨跌", "ix_r1", ((-1, -0.02), (-0.02, -0.005), (-0.005, 0.005), (0.005, 0.02), (0.02, 1))),
                              ("上证指数前 5 个交易日累计涨跌", "ix_r5", ((-1, -0.05), (-0.05, -0.02), (-0.02, 0.02), (0.02, 0.05), (0.05, 1)))):
        print("  -- %s --" % title)
        for lo, hi in edges:
            mk = buyable & weak & (tab[col] >= lo) & (tab[col] < hi)
            s = daystat(mk)
            if len(s) < 10:
                continue
            sd = daystat(mk & vdeep)
            ss = daystat(mk & ~deep)
            lab = "%.1f%% ~ %.1f%%" % (lo * 100, hi * 100) if abs(hi) < 0.5 else ("%s%.1f%% 以上" % ("≥" if lo > 0 else "≥", lo * 100) if hi >= 1 else "%.1f%% 以下" % (hi * 100))
            print("  %-28s %14d %14s %14s %14s" % (lab, len(s), _f(float(s.mean())), _f(float(sd.mean())) if len(sd) >= 10 else "NA", _f(float(ss.mean())) if len(ss) >= 10 else "NA"))
            out["Q5"].append({"feature": title, "bucket": lab, "days": int(len(s)), "all": float(s.mean()),
                              "deep15": float(sd.mean()) if len(sd) >= 10 else None, "shallow": float(ss.mean()) if len(ss) >= 10 else None})

    # ---------- Q6：按策略的选法近似（每天只选跳空幅度最大的 4 只） ----------
    sel = tab[buyable & weak & (tab["open_gap"] <= 0.08)].sort_values(["date", "g10"], ascending=[True, False])
    top = sel.groupby("date").head(4)
    print("\n【Q6】按策略的选法近似：每个交易日只在超跌且可买入的票里选 10:00 涨幅最大的 4 只（开盘跳空不超过 8%）")
    print("  %-26s %6s %9s %12s %8s %9s" % ("", "交易日", "平均每天", "按日平均", "t值", "胜率(按日)"))
    out["Q6"] = []
    for rg in ("uni_down", "range", "uni_up"):
        s6 = top[top["regime"] == rg].groupby("date")["ret"].mean().dropna()
        if len(s6) < 10:
            continue
        print("  %-26s %6d %9.1f %12s %8.2f %8.0f%%" % ("@ " + RG_CN[rg], len(s6), float(top[top["regime"] == rg].groupby("date").size().mean()),
                                                  _f(float(s6.mean())), _t(s6), 100.0 * float((s6 > 0).mean())))
        out["Q6"].append({"regime": rg, "days": int(len(s6)), "day_mean": float(s6.mean()), "t": _t(s6)})
    for name, m in (("不加闸门", top), ("加大盘闸门", top[top["regime"] != "uni_down"])):
        s6 = m.groupby("date")["ret"].mean().dropna()
        print("  %-26s %6d %9s %12s %8.2f %8.0f%%" % (name, len(s6), "", _f(float(s6.mean())), _t(s6), 100.0 * float((s6 > 0).mean())))
        out["Q6"].append({"variant": name, "days": int(len(s6)), "day_mean": float(s6.mean()), "t": _t(s6)})

    # ---------- 2026 年逐月 ----------
    print("\n【2026 年逐月】按日平均收益")
    print("  %-8s %5s %9s %12s %14s %12s" % ("月份", "交易日", "单边下行", "全部超跌", "深超跌≥15%", "浅超跌"))
    out["y2026"] = []
    s_all, s_d, s_s = daystat(buyable & weak), daystat(buyable & weak & vdeep), daystat(buyable & weak & ~deep)
    for ym in sorted({int(d) // 100 for d in tab["date"] if int(d) >= 20260100}):
        g26 = rdays[(rdays["date"] // 100) == ym]
        f = lambda s: _f(float(s[[int(x) // 100 == ym for x in s.index]].mean()))
        print("  %-8d %5d %9d %12s %14s %12s" % (ym, len(g26), int((g26["regime"] == "uni_down").sum()),
                                               f(s_all), f(s_d), f(s_s)))
        out["y2026"].append({"month": ym, "uni_down_days": int((g26["regime"] == "uni_down").sum())})

    ser = pd.DataFrame({"all": s_all, "deep15": s_d, "shallow": s_s})
    ser["regime"] = [rmap.get(int(d)) for d in ser.index]
    ser.to_csv(os.path.join(OUT, "daily_series.csv"), encoding="utf-8")
    with open(os.path.join(OUT, "summary_gate_extra.json" if "--include-extra" in sys.argv
                           else "summary_gate.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)
    print("\n产物 ->", OUT)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
