# -*- coding: utf-8 -*-
"""箱体突破·后续挖掘：回踩确认 + 市场/情绪/动量 regime（2026-12-05）。

上一轮判词：55MA 多头 + 箱体突破 + 量能 1.5×，绝对正但同日超额 −0.41pp（10 日，t −4.4），
量能是反指，卖出规则救不了中位。本轮只测两个“按建议继续挖”的方向：

  A. 突破后回踩箱顶不破再买（pullback-hold）：
     信号日 t 之后 10 个交易日内，首次出现 low ≤ 箱顶×1.01 且 close ≥ 箱顶×0.995，
     次日开盘入场；同 10 日持有。与“立即买”做同事件配对。
  B. regime 条件（信号日 t 可得）：
     ① 情绪温度 composite_temp.sent_ma：≤40 / 40–60 / >60；
     ② 上证 20 日收益：≤−5% / −5~0 / 0~+5% / >+5%；
     ③ 个股 60 日动量：<0 / 0–20% / >20%。
     看各桶的 10 日超额能否 >0 且 t>2。

成功判据（预注册）：n≥200 的桶，10 日超额 >0 且 t>2。否则继续判负。

信号定义、数据、基准、成本与上一轮完全一致（复用 `box_breakout_55ma_volume_20261205` 的工具函数）。

运行：python scripts/experiment/box_breakout_followup_20261205.py [--all]
"""
import argparse
import glob
import json
import os
import sys

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts", "experiment"))
import box_breakout_55ma_volume_20261205 as B  # noqa: E402

DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
COMP = os.path.join(ROOT, "t_io", "index_regime", "composite_temp.json")
IDX = os.path.join(DAILY, "index_sh000001.json")
OUT = os.path.join(ROOT, "t_io", "validation", "box_breakout_55ma", "followup.json")

COST = B.COST
W, BOX_MIN, BOX_MAX = B.W, B.BOX_MIN, B.BOX_MAX
BRK_MIN, BRK_MAX, VOL_K, GAP_MAX, MA_N = B.BRK_MIN, B.BRK_MAX, B.VOL_K, B.GAP_MAX, B.MA_N
PB_DAYS, PB_TOL, PB_HOLD_TOL, HOLD = 10, 0.01, 0.005, 10


def load_index():
    rows = json.load(open(IDX, encoding="utf-8"))["rows"]
    dates = [r["date"] for r in rows]
    c = np.array([r["close"] for r in rows], dtype=float)
    ma20 = B.rolling_mean(c, 20)
    ma60 = B.rolling_mean(c, 60)
    out = {}
    for i, d in enumerate(dates):
        if i < 61:
            continue
        out[d] = {"ret20": float(c[i] / c[i - 20] - 1.0),
                  "vs_ma20": float(c[i] / ma20[i] - 1.0),
                  "vs_ma60": float(c[i] / ma60[i] - 1.0)}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--json", default=OUT)
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(DAILY, "*.json")))
    files = [f for f in files if os.path.basename(f)[0] not in ("4", "8", "i")
             and not os.path.basename(f).startswith("index_")]
    if not args.all:
        files = [files[i] for i in np.linspace(0, len(files) - 1, 1500).astype(int)]

    comp = json.load(open(COMP, encoding="utf-8"))
    cal = sorted(comp)
    didx = {d: i for i, d in enumerate(cal)}
    nd = len(cal)
    bsum = np.zeros(nd)
    bcnt = np.zeros(nd)
    idx = load_index()

    events = []
    loaded = 0
    for fp in files:
        try:
            rows = json.loads(open(fp, encoding="utf-8").read()).get("rows") or []
        except Exception:
            continue
        if len(rows) < 300:
            continue
        dates = [r["date"] for r in rows]
        o = np.array([r["open"] for r in rows], dtype=float)
        hi = np.array([r["high"] for r in rows], dtype=float)
        lo = np.array([r["low"] for r in rows], dtype=float)
        c = np.array([r["close"] for r in rows], dtype=float)
        v = np.array([r["volume"] for r in rows], dtype=float)
        n = len(c)
        if np.any(~np.isfinite(c)) or np.nanmax(c) <= 0:
            continue
        if np.any(np.abs(np.diff(c) / c[:-1]) > 0.35):
            continue
        loaded += 1

        ma55 = B.rolling_mean(c, MA_N)
        vma20 = B.rolling_mean(v, 20)
        btop = B.rolling_max_prev(hi, W)
        bbot = B.rolling_min_prev(lo, W)

        di = np.array([didx.get(d, -1) for d in dates], dtype=int)
        m = n - HOLD + 1
        if m > 0:
            r = c[HOLD - 1:] / o[:m] - 1.0
            ok = (di[:m] >= 0) & np.isfinite(r)
            if ok.any():
                bsum += np.bincount(di[:m][ok], weights=r[ok], minlength=nd)
                bcnt += np.bincount(di[:m][ok], minlength=nd)

        with np.errstate(invalid="ignore", divide="ignore"):
            height = btop / bbot - 1.0
            brk = c / btop - 1.0
            day_chg = c / np.roll(c, 1) - 1.0
            volr = v / vma20
            slope5 = (ma55 - np.roll(ma55, 5)) / ma55

        valid = (np.isfinite(ma55) & np.isfinite(btop) & np.isfinite(bbot)
                 & np.isfinite(volr) & np.isfinite(height) & (vma20 > 0))
        base = (valid & (height >= BOX_MIN) & (height <= BOX_MAX)
                & (brk >= BRK_MIN) & (brk <= BRK_MAX) & (day_chg <= B.DAY_CHG_MAX))
        bull = (c > ma55) & (slope5 >= -0.001)
        mask = base & bull & (volr >= VOL_K)

        for t in np.where(mask)[0]:
            t = int(t)
            if t < W + 60 or t + 2 >= n:
                continue
            top, bot = btop[t], bbot[t]
            if np.count_nonzero(hi[t - W:t] >= top * 0.98) < 2:
                continue
            if np.count_nonzero(lo[t - W:t] <= bot * 1.02) < 2:
                continue
            if np.any(c[t - 20:t] > top * (1 + BRK_MIN)):
                continue
            e = t + 1
            px = o[e]
            if px <= 0 or (px / c[t] - 1.0) > GAP_MAX:
                continue

            ret_imm = B.arm_hold(e, px, c, n, HOLD)
            if ret_imm is None:
                continue

            # 回踩：t+1..t+10 内首次 low 回到箱顶附近且收盘仍站上
            pb = None
            for j in range(t + 1, min(n - 1, t + 1 + PB_DAYS)):
                if lo[j] <= top * (1 + PB_TOL) and c[j] >= top * (1 - PB_HOLD_TOL):
                    e2 = j + 1
                    r2 = B.arm_hold(e2, o[e2], c, n, HOLD)
                    if r2 is not None and o[e2] > 0:
                        pb = {"date": dates[e2], "depth": float(lo[j] / top - 1.0),
                              "delay": j - t, "ret": r2}
                    break

            d_t = dates[t]
            sent = (comp.get(d_t) or {}).get("sent_ma")
            i_s = didx.get(d_t)
            sent_slope = None
            if i_s is not None and i_s >= 5 and sent is not None:
                prev_sent = (comp.get(cal[i_s - 5]) or {}).get("sent_ma")
                if prev_sent is not None:
                    sent_slope = sent - prev_sent
            code = os.path.basename(fp)[:-5]
            amt20 = float(np.mean(c[t - 19:t + 1] * v[t - 19:t + 1] * 100.0))  # 量纲≈元（v 多按手）
            ev = {"code": code, "date": dates[e], "sig_date": d_t,
                  "imm": ret_imm, "pb": pb, "sent": sent, "sent_slope": sent_slope,
                  "idx": idx.get(d_t), "mom60": float(c[t] / c[t - 60] - 1.0),
                  "board": ("创业板" if code.startswith("30") else
                            "科创板" if code.startswith("68") else "主板"),
                  "close_pos": float((c[t] - lo[t]) / (hi[t] - lo[t])) if hi[t] > lo[t] else 0.5,
                  "amt20": amt20,
                  "dist55": float(c[t] / ma55[t] - 1.0)}
            events.append(ev)

    def bench(d):
        i = didx.get(d)
        if i is None or bcnt[i] <= 0:
            return None
        return bsum[i] / bcnt[i]

    def stats(vals, excess_dates=None):
        if not vals:
            return {"n": 0}
        s = B.summarize(vals)
        if excess_dates is not None:
            ex = [v - bench(d) for v, d in zip(vals, excess_dates) if bench(d) is not None]
            s["excess"] = B.summarize(ex)
        return s

    full = [e for e in events if e["imm"] is not None]
    imm_vals = [e["imm"] - COST for e in full]
    imm_dates = [e["date"] for e in full]
    report = {"meta": {"loaded": loaded, "signals": len(full), "hold": HOLD, "cost": COST},
              "immediate": stats(imm_vals, imm_dates),
              "pullback": {}, "regime": {}, "paired": {}}

    # 回踩臂
    pbs = [e for e in full if e["pb"]]
    report["pullback"]["fill_rate"] = len(pbs) / len(full) if full else 0
    report["pullback"]["stats"] = stats([e["pb"]["ret"] - COST for e in pbs],
                                        [e["pb"]["date"] for e in pbs])
    report["pullback"]["by_depth"] = {}
    for lab, lo_b, hi_b in (("0~1%", -0.01, 0.0), ("1~3%", -0.03, -0.01), ("<-3%", -1.0, -0.03)):
        sub = [e for e in pbs if lo_b <= e["pb"]["depth"] < hi_b or
               (lab == "<-3%" and e["pb"]["depth"] <= -0.03)]
        report["pullback"]["by_depth"][lab] = stats([e["pb"]["ret"] - COST for e in sub],
                                                    [e["pb"]["date"] for e in sub])
    report["paired"]["n"] = len(pbs)
    report["paired"]["imm"] = stats([e["imm"] - COST for e in pbs], [e["date"] for e in pbs])
    report["paired"]["delta"] = B.summarize([e["pb"]["ret"] - e["imm"] for e in pbs])

    # regime 桶
    def bucket_stats(keyfn, buckets):
        out = {}
        for lab in buckets:
            sub = [e for e in full if keyfn(e) == lab]
            out[lab] = stats([e["imm"] - COST for e in sub], [e["date"] for e in sub])
        return out

    def sent_bucket(e):
        v = e["sent"]
        if v is None:
            return "NA"
        return "<=40" if v <= 40 else ("40-60" if v <= 60 else ">60")

    def idx_bucket(e):
        v = e["idx"]
        if not v:
            return "NA"
        r = v["ret20"]
        return "<=-5%" if r <= -0.05 else ("-5~0" if r <= 0 else ("0~5%" if r <= 0.05 else ">5%"))

    def mom_bucket(e):
        m = e["mom60"]
        return "<0" if m < 0 else ("0-20%" if m < 0.20 else ">20%")

    def sent_slope_bucket(e):
        v = e["sent_slope"]
        return "NA" if v is None else ("up" if v > 0 else "down")

    def board_bucket(e):
        return e["board"]

    def closepos_bucket(e):
        p = e["close_pos"]
        return "<0.5" if p < 0.5 else ("0.5-0.7" if p < 0.7 else ">=0.7")

    def amt_bucket(e):
        a = e["amt20"]
        return "<1e8" if a < 1e8 else ("1e8-1e9" if a < 1e9 else ">1e9")

    def dist_bucket(e):
        d = e["dist55"]
        return "<3%" if d < 0.03 else ("3-10%" if d < 0.10 else ">10%")

    report["regime"]["sent"] = bucket_stats(sent_bucket, ["<=40", "40-60", ">60", "NA"])
    report["regime"]["sent_slope"] = bucket_stats(sent_slope_bucket, ["up", "down", "NA"])
    report["regime"]["board"] = bucket_stats(board_bucket, ["主板", "创业板", "科创板"])
    report["regime"]["close_pos"] = bucket_stats(closepos_bucket, ["<0.5", "0.5-0.7", ">=0.7"])
    report["regime"]["amt20"] = bucket_stats(amt_bucket, ["<1e8", "1e8-1e9", ">1e9"])
    report["regime"]["dist55"] = bucket_stats(dist_bucket, ["<3%", "3-10%", ">10%"])
    report["regime"]["index20"] = bucket_stats(idx_bucket, ["<=-5%", "-5~0", "0~5%", ">5%", "NA"])
    report["regime"]["mom60"] = bucket_stats(mom_bucket, ["<0", "0-20%", ">20%"])

    os.makedirs(os.path.dirname(args.json), exist_ok=True)
    json.dump(report, open(args.json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def show(name, s):
        if not s or not s.get("n"):
            print("%-24s n=0" % name)
            return
        ex = s.get("excess") or {}
        print("%-24s n=%5d mean %+6.2f%% med %+6.2f%% win %5.1f%% t=%5.2f | excess %+6.2f%% t=%5.2f" % (
            name, s["n"], 100 * s["mean"], 100 * s["median"], 100 * s["win"], s["t"] or 0,
            100 * ex.get("mean", 0), ex.get("t") or 0))

    print("loaded %d signals %d" % (loaded, len(full)))
    show("immediate h10", report["immediate"])
    print("pullback fill %.1f%%" % (100 * report["pullback"]["fill_rate"]))
    show("pullback h10", report["pullback"]["stats"])
    for k, s in report["pullback"]["by_depth"].items():
        show("pb depth " + k, s)
    print("paired n=%d" % report["paired"]["n"])
    show("paired immediate", report["paired"]["imm"])
    print("paired delta mean %+.2f%% med %+.2f%% t=%5.2f" % (
        100 * report["paired"]["delta"]["mean"], 100 * report["paired"]["delta"]["median"],
        report["paired"]["delta"]["t"] or 0))
    for g in ("sent", "sent_slope", "index20", "mom60", "board", "close_pos", "amt20", "dist55"):
        print("-- regime", g)
        for k, s in report["regime"][g].items():
            show("%s %s" % (g, k), s)
    print("wrote", args.json)


if __name__ == "__main__":
    main()
