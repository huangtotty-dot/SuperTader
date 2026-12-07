# -*- coding: utf-8 -*-
"""综合情绪温度（composite_temp.sent_ma）买侧闸门实验 + 延迟损耗量化（2026-12-07）。

owner 提议：用综合情绪温度判定买卖（替代 index_regime 的 uni_down/range/uni_up 闸）。
本脚本测三件事（E1 口径，生产持有池 = 每日 gap10 降序 top-4）：
  ① 温度 level 分桶的费后收益（该在哪个温度区间买）；
  ② 温度 slope5（方向）分桶 —— 分离「涨向峰」与「峰后跌」；
  ③ level × slope 二维矩阵 —— 量化 MA3 滞后导致的延迟损耗（hot 但 slope<0 是峰后接盘）。

延迟口径：10:00 买入时只能用**昨日**的 sent_ma（prev_d，与生产 Tcombo 同源），而 sent_ma 本身是
MA3 ⇒ 实际约滞后市场 2~3 天。「hot + slope<0」= 峰后接盘，正是延迟损耗的载体。

产物：t_io/validation/composite_temp_gate_e1/summary.json
"""
from __future__ import annotations

import glob
import importlib.util as _ilu
import json
import os
import sys
import time
from collections import Counter, defaultdict

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

_spec = _ilu.spec_from_file_location(
    "osc_prescreen_offline",
    os.path.join(_ROOT, "execution", "auto", "oversold_gap_confirm", "prescreen.py"))
_mod = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
full_market_meta = _mod.full_market_meta
universe_board_map = _mod.universe_board_map

from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK  # noqa: E402

CACHE = os.path.join(_ROOT, "t_io", "cache", "daily_kline")
D30 = os.path.join(_ROOT, "t_io", "cache", "tushare_mins")
TEMP_FP = os.path.join(_ROOT, "t_io", "index_regime", "composite_temp.json")
OUT_DIR = os.path.join(_ROOT, "t_io", "validation", "composite_temp_gate_e1")

LU_PCT = 0.095
BOARD_TOP_N = 5
TOP_N = 4
BASE_GAPCAP = 0.08
_30MAP: dict = {}


def _limit_of(code):
    return 0.195 if code[:3] in ("300", "688") else 0.095


def pol_tcombo(t):
    if t is not None and t <= 40:
        return (0.02, 3, -0.03, True)
    if t is not None and t > 60:
        return (0.05, 5, -0.05, False)
    return (0.03, 5, -0.05, False)


def _load30(code):
    if code in _30MAP:
        return _30MAP[code]
    out = {}
    for fp in glob.glob(os.path.join(D30, f"{code}.*_30min.json")):
        try:
            x = json.load(open(fp, encoding="utf-8"))
        except Exception:
            continue
        for r in (x.get("rows") or []):
            day = r["time"][:10]
            hm = r["time"][11:16]
            d = out.setdefault(day, {})
            if hm == "10:00":
                d["c1000"] = float(r["close"])
                d["h1000"] = float(r["high"])
            elif hm == "15:00":
                d["c1500"] = float(r["close"])
    _30MAP[code] = out
    return out


def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    raw = json.load(open(TEMP_FP, encoding="utf-8"))
    sent = {d: v.get("sent_ma") for d, v in raw.items()}
    # slope5：sent_ma 的 5 日斜率（点/日），序列按日期升序
    ds = sorted(d for d, v in sent.items() if v is not None)
    val = [sent[d] for d in ds]
    slope = {}
    for i, d in enumerate(ds):
        if i >= 5 and val[i - 5] is not None:
            slope[d] = round((val[i] - val[i - 5]) / 5.0, 3)
    idx_rows = json.load(open(os.path.join(CACHE, "index_sh000300.json"), encoding="utf-8")).get("rows") or []
    cal = sorted(set(ds) | {r["date"] for r in idx_rows if r.get("date")})
    cal_pos = {d: i for i, d in enumerate(cal)}

    meta = full_market_meta()
    bmap = universe_board_map(full_market=True)
    lu_cnt = defaultdict(Counter)
    cand = []
    for code in sorted(meta.keys()):
        fp = os.path.join(CACHE, f"{code}.json")
        if not os.path.exists(fp):
            continue
        try:
            rows = [r for r in (json.load(open(fp, encoding="utf-8")) or {}).get("rows") or [] if r.get("date")]
        except Exception:
            continue
        rows.sort(key=lambda r: r["date"])
        if len(rows) < 30:
            continue
        dts = [r["date"] for r in rows]
        o = [float(r["open"]) for r in rows]
        c = [float(r["close"]) for r in rows]
        board = bmap.get(code, "")
        for i in range(21, len(rows)):
            d = dts[i]
            if d < "2026-01-01":
                continue
            chg = c[i] / c[i - 1] - 1.0
            if board and chg >= LU_PCT:
                lu_cnt[d][board] += 1
            ma20 = sum(c[i - 20:i]) / 20.0
            if not (c[i - 1] < ma20):
                continue
            if not (o[i] > c[i - 1] and c[i] > c[i - 1]):
                continue
            cand.append({"date": d, "code": code, "board": board, "prev_close": c[i - 1],
                         "dev20": c[i - 1] / ma20 - 1.0})
    print(f"扫描 {time.time() - t0:.0f}s，粗候选 {len(cand)} 条")

    def board_ok(date, board):
        i = cal_pos.get(date)
        if i is None or i < 1 or not board:
            return False
        return board in [b for b, _ in lu_cnt.get(cal[i - 1], Counter()).most_common(BOARD_TOP_N)]

    _30 = {}
    for r in cand:
        _30.setdefault(r["code"], _load30(r["code"]))

    recs = []
    for r in cand:
        if not board_ok(r["date"], r["board"]):
            continue
        b = _30[r["code"]]
        d0 = b.get(r["date"])
        if not d0 or "c1000" not in d0:
            continue
        entry = d0["c1000"]
        if not (entry > r["prev_close"]):
            continue
        gap10 = entry / r["prev_close"] - 1.0
        if gap10 > BASE_GAPCAP:
            continue
        later = [d for d in cal if d > r["date"]]
        if not later:
            continue
        d1 = later[0]
        b1 = b.get(d1)
        if not b1 or "c1000" not in b1:
            continue
        c1000_1 = b1["c1000"]
        h1000_1 = b1.get("h1000", c1000_1)
        prev_d = cal[cal_pos.get(r["date"], 1) - 1]
        k = pol_tcombo(sent.get(prev_d))
        a_ret = a_why = None
        if k[0] is not None and h1000_1 >= entry * (1 + k[0]):
            a_ret, a_why = (c1000_1 * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0, "pop_sell"
        else:
            for hold in range(1, k[1] + 1):
                if hold >= len(later):
                    break
                dd = later[hold]
                close = (b.get(dd) or {}).get("c1500")
                if close is None:
                    break
                if k[3] and r["dev20"] < -0.07 and close < entry * (1 + k[2]):
                    a_ret, a_why = (close * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0, "sl5_deep"
                    break
                if hold == k[1]:
                    a_ret, a_why = (close * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0, "horizon_expired"
        if a_ret is None:
            continue
        t = sent.get(prev_d)
        sl = slope.get(prev_d)
        recs.append({"date": r["date"], "gap10": gap10, "temp": t, "slope5": sl,
                     "a_ret": a_ret, "a_why": a_why,
                     "c_ret": (c1000_1 * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0})
    print(f"E1 有效候选 {len(recs)} 条")

    by_day = defaultdict(list)
    for x in recs:
        by_day[x["date"]].append(x)
    held = []
    for _d, lst in by_day.items():
        held.extend(sorted(lst, key=lambda x: -x["gap10"])[:TOP_N])
    print(f"生产持有池 {len(held)} 笔")

    def tb(t):
        if t is None:
            return "无temp"
        if t <= 40:
            return "冷≤40"
        if t <= 50:
            return "40-50"
        if t <= 60:
            return "50-60"
        if t <= 70:
            return "60-70"
        return "热>70"

    def agg(rs):
        n = len(rs)
        if not n:
            return None
        return {"n": n, "A均%": round(sum(x["a_ret"] for x in rs) / n, 2),
                "胜率%": round(sum(1 for x in rs if x["a_ret"] > 0) / n * 100, 1)}

    out = {"n": len(held)}
    print("\n=== ① 综合温度 level（E1 费后，持有池）===")
    out["by_level"] = {}
    for b in ("冷≤40", "40-50", "50-60", "60-70", "热>70", "无temp"):
        r = agg([x for x in held if tb(x["temp"]) == b])
        out["by_level"][b] = r
        if r:
            print(f"{b:<10} n={r['n']:>4}  A均={r['A均%']:+6.2f}%  胜率={r['胜率%']:>4.0f}%")

    print("\n=== ② 温度 slope5 方向（分离涨向峰 vs 峰后跌）===")
    out["by_slope"] = {}
    for b, fn in (("升 slope≥0", lambda x: x["slope5"] is not None and x["slope5"] >= 0),
                  ("降 slope<0", lambda x: x["slope5"] is not None and x["slope5"] < 0),
                  ("无slope", lambda x: x["slope5"] is None)):
        r = agg([x for x in held if fn(x)])
        out["by_slope"][b] = r
        if r:
            print(f"{b:<10} n={r['n']:>4}  A均={r['A均%']:+6.2f}%  胜率={r['胜率%']:>4.0f}%")

    print("\n=== ③ level × slope 二维（延迟损耗载体：hot+降=峰后接盘）===")
    out["matrix"] = {}
    for lvl in ("冷≤40", "50-60", "热>70"):
        for sl in ("升", "降"):
            rs = [x for x in held if tb(x["temp"]) == lvl and
                  x["slope5"] is not None and ((x["slope5"] >= 0) == (sl == "升"))]
            r = agg(rs)
            out["matrix"][f"{lvl}×{sl}"] = r
            if r:
                print(f"{lvl:<6} × {sl:<2}  n={r['n']:>4}  A均={r['A均%']:+6.2f}%  胜率={r['胜率%']:>4.0f}%")

    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\n产物 {OUT_DIR}/summary.json（总 {time.time() - t0:.0f}s）")


if __name__ == "__main__":
    main()
