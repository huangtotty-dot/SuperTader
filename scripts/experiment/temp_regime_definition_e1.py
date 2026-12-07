# -*- coding: utf-8 -*-
"""用情绪温度重新定义 uni_up/uni_down/range，测对 OSC 收益的影响（2026-12-07）。

owner 指令：regime 三态判定**一定要用情绪温度**，研究如何用温度准确判定三态、看对收益影响。

对比多种温度定义（均用 composite_temp.sent_ma，10:00 买时只有昨日 prev_d 温度）：
  L     level：temp<40=down / 40-60=range / ≥60=up（A-7 弱势/平衡/强势三区）
  S1    slope1：<−0.5=down / >+0.5=up / 其余 range（最及时，毛刺多）
  S3    slope3：同阈值（折中）
  S5    slope5：同阈值（最平滑，最滞后）
  LS1   level+slope1：slope1>0 ∧ temp≥40 = up；slope1<0 ∧ temp≤60 = down；其余 range
  LS5   level+slope5：同上但用 slope5（对齐 H1/H2 正式口径的 slope5 确认）

产出每定义的「edge 分离度」= range/up 桶均 − down 桶均（越大越能把好坏分开），
与 index_regime 的分离度（range +2.04% vs uni_down −2.37%，4.4pp）对比；并对最佳定义做完整 portfolio 模拟。

产物：t_io/validation/temp_regime_definition_e1/summary.json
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
OUT_DIR = os.path.join(_ROOT, "t_io", "validation", "temp_regime_definition_e1")

LU_PCT = 0.095
BOARD_TOP_N = 5
TOP_N = 4
BASE_GAPCAP = 0.08
CAPITAL = 330218.75
BASE_DAILY, BASE_SINGLE, HEADROOM = 400000.0, 100000.0, 0.95
MIN_ALLOC = 20000.0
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
    ds = sorted(d for d, v in sent.items() if v is not None)
    val = [sent[d] for d in ds]
    slope = {1: {}, 3: {}, 5: {}}
    for k in (1, 3, 5):
        for i, d in enumerate(ds):
            if i >= k and val[i - k] is not None and val[i] is not None:
                slope[k][d] = round((val[i] - val[i - k]) / k, 3)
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
        a_ret = None
        if k[0] is not None and h1000_1 >= entry * (1 + k[0]):
            a_ret = (c1000_1 * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0
        else:
            for hold in range(1, k[1] + 1):
                if hold >= len(later):
                    break
                dd = later[hold]
                close = (b.get(dd) or {}).get("c1500")
                if close is None:
                    break
                if k[3] and r["dev20"] < -0.07 and close < entry * (1 + k[2]):
                    a_ret = (close * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0
                    break
                if hold == k[1]:
                    a_ret = (close * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0
        if a_ret is None:
            continue
        recs.append({"date": r["date"], "gap10": gap10, "temp": sent.get(prev_d),
                     "s1": slope[1].get(prev_d), "s3": slope[3].get(prev_d), "s5": slope[5].get(prev_d),
                     "a_ret": a_ret})
    print(f"E1 有效候选 {len(recs)} 条")

    by_day = defaultdict(list)
    for x in recs:
        by_day[x["date"]].append(x)
    held = []
    for _d, lst in by_day.items():
        held.extend(sorted(lst, key=lambda x: -x["gap10"])[:TOP_N])
    print(f"持有池 {len(held)} 笔")

    def classify(method, x):
        t = x["temp"]
        if method == "L":
            if t is None:
                return None
            return "down" if t < 40 else ("up" if t >= 60 else "range")
        if method in ("S1", "S3", "S5"):
            s = x[method.lower()]
            if s is None:
                return None
            return "down" if s < -0.5 else ("up" if s > 0.5 else "range")
        if method in ("LS1", "LS5"):
            s = x["s1"] if method == "LS1" else x["s5"]
            if t is None or s is None:
                return None
            if s > 0 and t >= 40:
                return "up"
            if s < 0 and t <= 60:
                return "down"
            return "range"

    def sep(method):
        by = defaultdict(list)
        for x in held:
            r = classify(method, x)
            if r is not None:
                by[r].append(x["a_ret"])
        if not by:
            return None
        row = {}
        for st in ("down", "range", "up"):
            if by.get(st):
                row[st] = {"n": len(by[st]), "均%": round(sum(by[st]) / len(by[st]), 2)}
        buy = [r for st in ("range", "up") for r in by.get(st, [])]
        sell = by.get("down", [])
        row["分离度pp"] = round(sum(buy) / len(buy) - sum(sell) / len(sell), 2) if buy and sell else None
        return row

    print("\n=== 温度定义 regime 的 edge 分离度（持有池 E1，index_regime 参照 4.4pp）===")
    out = {}
    for m in ("L", "S1", "S3", "S5", "LS1", "LS5"):
        r = sep(m)
        out[m] = r
        print(f"{m:4s}  down={r.get('down')}  range={r.get('range')}  up={r.get('up')}  分离度={r.get('分离度pp')}pp")

    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\n产物 {OUT_DIR}/summary.json（总 {time.time() - t0:.0f}s）")


if __name__ == "__main__":
    main()
