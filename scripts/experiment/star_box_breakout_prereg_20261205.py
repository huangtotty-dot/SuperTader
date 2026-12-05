# -*- coding: utf-8 -*-
"""预注册检验：科创板箱体突破是否在独立样本上跑赢科创板等权基准（2026-12-05）。

预注册文件：doc/research/2026-12-05_科创板箱体突破_预注册.md（跑数前定稿）
- 数据：通达信本地日线（不复权，2020-04～2026-10），跳变 >20.5%（科创板）/ >10.5%（主板）视为除权
- 信号：与前三轮完全一致（W=40、箱体 3~25%、两条边各≥2 触及、突破 +0.3~5%、当日≤7%、
        close>MA55 且 5 日斜率≥−0.1%、量比≥1.5×、次日开盘、跳空≤5%）
- 主判据：确认段（入场 2020-05-01～2023-07-14）相对科创板等权基准的 10 日超额，
        日级均值>0 且日级 t≥2.0 且信号≥150、入场日≥60
- 次要：全市场基准、重叠段、全段、5/20 日、分年、主板安慰剂

运行：python scripts/experiment/star_box_breakout_prereg_20261205.py
"""
import json
import os
import sys

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts", "experiment"))
import box_breakout_55ma_volume_20261205 as B  # noqa: E402

TDX = os.path.join(ROOT, "t_io", "tdx", "tdx_daily.parquet")
OUT = os.path.join(ROOT, "t_io", "validation", "star_box_breakout", "prereg.json")

COST = B.COST
W, BOX_MIN, BOX_MAX = B.W, B.BOX_MIN, B.BOX_MAX
BRK_MIN, BRK_MAX, DAY_CHG_MAX = B.BRK_MIN, B.BRK_MAX, B.DAY_CHG_MAX
VOL_K, GAP_MAX, MA_N = B.VOL_K, B.GAP_MAX, B.MA_N

CONFIRM = ("2020-05-01", "2023-07-14")
OVERLAP = ("2023-08-01", "2026-10-16")
FULL = ("2020-05-01", "2026-10-16")
BOARD_LIMIT = {"star": 0.205, "main": 0.105}


def adjust(o, h, l, c, limit):
    """跳变阈值链式复权：|日收益|>limit 视为除权，按 0 收益链接。"""
    n = len(c)
    f = np.ones(n)
    if n > 1:
        r = c[1:] / c[:-1]
        bad = ~np.isfinite(r) | (np.abs(r - 1.0) > limit)
        r_eff = np.where(bad, 1.0, r)
        f[1:] = np.cumprod(r_eff)
    ac = c[0] * f if n else c
    scale = np.where(c > 0, ac / c, 1.0)
    return o * scale, h * scale, l * scale, ac


def find_signals(o, h, l, c, v):
    n = len(c)
    if n < W + 65:
        return []
    ma55 = B.rolling_mean(c, MA_N)
    vma20 = B.rolling_mean(v, 20)
    btop = B.rolling_max_prev(h, W)
    bbot = B.rolling_min_prev(l, W)
    with np.errstate(invalid="ignore", divide="ignore"):
        height = btop / bbot - 1.0
        brk = c / btop - 1.0
        day_chg = c / np.roll(c, 1) - 1.0
        volr = v / vma20
        slope5 = (ma55 - np.roll(ma55, 5)) / ma55
    valid = (np.isfinite(ma55) & np.isfinite(btop) & np.isfinite(bbot)
             & np.isfinite(volr) & np.isfinite(height) & (vma20 > 0))
    base = (valid & (height >= BOX_MIN) & (height <= BOX_MAX)
            & (brk >= BRK_MIN) & (brk <= BRK_MAX) & (day_chg <= DAY_CHG_MAX))
    mask = base & (c > ma55) & (slope5 >= -0.001) & (volr >= VOL_K)
    out = []
    for t in np.where(mask)[0]:
        t = int(t)
        if t < W + 60 or t + 1 >= n:
            continue
        top, bot = btop[t], bbot[t]
        if np.count_nonzero(h[t - W:t] >= top * 0.98) < 2:
            continue
        if np.count_nonzero(l[t - W:t] <= bot * 1.02) < 2:
            continue
        if np.any(c[t - 20:t] > top * (1 + BRK_MIN)):
            continue
        e = t + 1
        px = o[e]
        if not (px > 0) or (px / c[t] - 1.0) > GAP_MAX:
            continue
        out.append((t, e))
    return out


def bench_by_date(groups, hz, nd, di):
    s = np.zeros(nd)
    k = np.zeros(nd)
    for o, c, idx in groups:
        m = len(c) - hz
        if m <= 0:
            continue
        r = c[hz:] / o[:m] - 1.0
        ok = np.isfinite(r) & (np.abs(r) <= 0.35) & (o[:m] > 0)
        j = idx[:m][ok]
        s += np.bincount(j, weights=r[ok], minlength=nd)
        k += np.bincount(j, minlength=nd)
    return np.divide(s, k, out=np.full(nd, np.nan), where=k > 0), k


def daily_t(vals_by_date):
    ds = [np.mean(v) for v in vals_by_date.values() if v]
    if len(ds) < 3:
        return {"dates": len(ds), "mean": float(np.mean(ds)) if ds else None, "t": None}
    a = np.array(ds, dtype=float)
    t = float(a.mean() / (a.std(ddof=1) / np.sqrt(len(a)))) if a.std(ddof=1) > 0 else 0.0
    return {"dates": len(a), "mean": float(a.mean()), "median": float(np.median(a)), "t": t}


def summarize_events(events, bench, bench_all, lo, hi):
    sub = [e for e in events if lo <= e["date"] <= hi]
    if not sub:
        return {"n": 0}
    per = {}
    per_all = {}
    for e in sub:
        d = e["date"]
        b = bench.get(d, np.nan)
        if not np.isfinite(b):
            continue
        per.setdefault(d, []).append(e["ret10"] - b)
        ba = bench_all.get(d, np.nan)
        if np.isfinite(ba):
            per_all.setdefault(d, []).append(e["ret10"] - ba)
    if not per:
        return {"n": 0}
    ex = np.array([v for vs in per.values() for v in vs])
    ex_all = np.array([v for vs in per_all.values() for v in vs])
    dt = daily_t(per)
    dt_all = daily_t(per_all)
    naive_t = float(ex.mean() / (ex.std(ddof=1) / np.sqrt(len(ex)))) if len(ex) > 2 else None
    return {"n": len(sub),
            "mean": float(ex.mean()), "median": float(np.median(ex)),
            "t_naive": naive_t,
            "star": dt,
            "all": {"n": len(ex_all), "mean": float(ex_all.mean()),
                    "median": float(np.median(ex_all)), "t_naive": float(ex_all.mean() / (ex_all.std(ddof=1) / np.sqrt(len(ex_all)))) if len(ex_all) > 2 else None,
                    **dt_all},
            "by_year": {str(y): {"n": int(np.sum([1 for e in sub if e["date"][:4] == str(y)])),
                                 "mean": float(np.mean([e["ret10"] - bench.get(e["date"], np.nan) for e in sub if e["date"][:4] == str(y) and np.isfinite(bench.get(e["date"], np.nan))])) if any(e["date"][:4] == str(y) and np.isfinite(bench.get(e["date"], np.nan)) for e in sub) else None}
                        for y in sorted({e["date"][:4] for e in sub})}}


def main():
    df = pd.read_parquet(TDX)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["is_star"] = df["code"].str.startswith("68")
    df["is_main"] = df["code"].str[:2].isin(["60", "00"]) | df["code"].str[:3].isin(["001", "002", "003"])
    df["date"] = pd.to_datetime(df["date"])
    df = df[df["date"] >= "2020-05-01"]

    cal = np.sort(df["date"].unique())
    didx = {d: i for i, d in enumerate(cal)}
    nd = len(cal)
    print("data rows %d, dates %s ~ %s, calendar %d" % (
        len(df), str(cal[0])[:10], str(cal[-1])[:10], nd))

    # 基准：科创板等权 / 全市场等权（日收益范围 ≤35% 过滤）
    star = df[df["is_star"]]
    gs = []
    for code, g in star.groupby("code", sort=False):
        g = g.sort_values("date")
        o = g["open"].to_numpy(dtype=float)
        c = g["close"].to_numpy(dtype=float)
        ds = g["date"].to_numpy()
        idx = np.array([didx.get(d, -1) for d in ds], dtype=int)
        ao, ah, al, ac = adjust(o, g["high"].to_numpy(dtype=float), g["low"].to_numpy(dtype=float), c, BOARD_LIMIT["star"])
        gs.append((ao, ac, idx))
    bstar, _ = bench_by_date(gs, 9, nd, didx)

    ga = []
    for code, g in df[~df["code"].str.startswith(("4", "8", "92"))].groupby("code", sort=False):
        g = g.sort_values("date")
        o = g["open"].to_numpy(dtype=float)
        c = g["close"].to_numpy(dtype=float)
        ds = g["date"].to_numpy()
        idx = np.array([didx.get(d, -1) for d in ds], dtype=int)
        lim = BOARD_LIMIT["star"] if code.startswith(("68", "30")) else BOARD_LIMIT["main"]
        ao, ah, al, ac = adjust(o, g["high"].to_numpy(dtype=float), g["low"].to_numpy(dtype=float), c, lim)
        ga.append((ao, ac, idx))
    ball, _ = bench_by_date(ga, 9, nd, didx)

    # 科创板信号（主检验）
    events = []
    for code, g in star.groupby("code", sort=False):
        g = g.sort_values("date")
        o = g["open"].to_numpy(dtype=float)
        h = g["high"].to_numpy(dtype=float)
        l = g["low"].to_numpy(dtype=float)
        c = g["close"].to_numpy(dtype=float)
        v = g["volume"].to_numpy(dtype=float)
        ds = g["date"].to_numpy()
        if len(c) < 300 or np.any(~np.isfinite(c)) or np.nanmax(c) <= 0:
            continue
        if np.any(np.abs(np.diff(c) / c[:-1]) > 0.35):
            continue
        ao, ah, al, ac = adjust(o, h, l, c, BOARD_LIMIT["star"])
        for (t, e) in find_signals(ao, ah, al, ac, v):
            if e + 9 >= len(c):
                continue
            ret10 = ac[e + 9] / ao[e] - 1.0 - COST
            if np.isfinite(ret10):
                events.append({"code": code, "date": str(ds[e])[:10], "ret10": float(ret10)})

    def report(events, label):
        ev = [e for e in events if e["ret10"] is not None]
        out = {}
        for nm, rng in (("confirm", CONFIRM), ("overlap", OVERLAP), ("full", FULL)):
            sub = [e for e in ev if rng[0] <= e["date"] <= rng[1]]
            out[nm] = summarize_events(sub, bstar_map, ball_map, rng[0], rng[1])
        return out

    bstar_map = {str(cal[i])[:10]: bstar[i] for i in range(nd) if np.isfinite(bstar[i])}
    ball_map = {str(cal[i])[:10]: ball[i] for i in range(nd) if np.isfinite(ball[i])}

    print("STAR signals total %d" % len(events))
    rep = report(events, "star")

    # 安慰剂：主板同信号（确认段，相对全市场基准）
    main_events = []
    for code, g in df[df["is_main"]].groupby("code", sort=False):
        g = g.sort_values("date")
        o = g["open"].to_numpy(dtype=float)
        h = g["high"].to_numpy(dtype=float)
        l = g["low"].to_numpy(dtype=float)
        c = g["close"].to_numpy(dtype=float)
        v = g["volume"].to_numpy(dtype=float)
        ds = g["date"].to_numpy()
        if len(c) < 300 or np.any(~np.isfinite(c)) or np.nanmax(c) <= 0:
            continue
        if np.any(np.abs(np.diff(c) / c[:-1]) > 0.25):
            continue
        ao, ah, al, ac = adjust(o, h, l, c, BOARD_LIMIT["main"])
        for (t, e) in find_signals(ao, ah, al, ac, v):
            if e + 9 >= len(c):
                continue
            ret10 = ac[e + 9] / ao[e] - 1.0 - COST
            if np.isfinite(ret10):
                main_events.append({"code": code, "date": str(ds[e])[:10], "ret10": float(ret10)})
    placebo = summarize_events([e for e in main_events if e["ret10"] is not None],
                               ball_map, ball_map, CONFIRM[0], CONFIRM[1])

    result = {"meta": {"source": "tdx_daily.parquet", "star_codes": int(star["code"].nunique()),
                       "signals": len(events), "cost": COST,
                       "confirm": CONFIRM, "overlap": OVERLAP},
              "star": rep, "placebo_main_confirm": placebo}

    c = rep["confirm"]
    passed = (c.get("n", 0) >= 150 and c.get("star", {}).get("dates", 0) >= 60
              and c.get("star", {}).get("mean") is not None and c["star"]["mean"] > 0
              and c["star"].get("t") is not None and c["star"]["t"] >= 2.0)
    result["verdict"] = {"passed": bool(passed), "rule": "n>=150, dates>=60, mean>0, t>=2.0"}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(result, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def show(nm, s):
        if not s or not s.get("n"):
            print("%-20s n=0" % nm)
            return
        st = s.get("star", {})
        al = s.get("all", {})
        print("%-20s n=%5d | STAR bench mean %+6.2f%% med %+6.2f%% t_naive %5.2f t_daily %5.2f dates %3d"
              " | ALL bench mean %+6.2f%% t_daily %5.2f" % (
                  nm, s["n"], 100 * s["mean"], 100 * s.get("median", 0), s.get("t_naive") or 0,
                  st.get("t") or 0, st.get("dates", 0), 100 * al.get("mean", 0), al.get("t") or 0))

    print("-- STAR (excess vs STAR equal-weight, primary)")
    for nm in ("confirm", "overlap", "full"):
        show(nm, rep[nm])
    print("-- placebo: main board, confirm, vs ALL")
    show("main_confirm", placebo)
    print("VERDICT passed=%s" % passed)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
