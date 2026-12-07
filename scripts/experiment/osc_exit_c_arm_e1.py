# -*- coding: utf-8 -*-
"""C 臂（D+1 10:00 无条件全卖）全样本反事实 · E1 口径（2026-12-07）。

把 12-05 深挖的 51 笔 C−A 对照，扩到 E1 口径的全候选样本：
  · A（现行）= 生产出场：D+1 早盘高（10:00 棒 high）≥ 目标价 → 10:00 市价卖；否则 SL5（仅深超跌）/5 日到期。
  · C（反事实）= D+1 10:00 无条件全卖，卖价 = 10:00 棒 close（px_10am_ref 同源）。
  · 取价口径与 §10.6 一致：C 用 10:00 参照价；B 未做（本脚本只测 C−A，B 无增量已由 12-05 裁决）。

数据：日线 `daily_kline/{code}.json` + 30min `tushare_mins/{code}.{EX}_30min.json`（10:00/15:00 棒）。
样本 = 每日 gap10 降序 top-4（生产实际持有的票池），约 396 笔。

产物：t_io/validation/osc_exit_high/c_arm_e1_summary.json + 控制台。
"""
from __future__ import annotations

import glob
import importlib.util as _ilu
import json
import math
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
OUT_DIR = os.path.join(_ROOT, "t_io", "validation", "osc_exit_high")

LU_PCT = 0.095
BOARD_TOP_N = 5
TOP_N = 4
BASE_GAPCAP = 0.08

_30MAP: dict = {}


def _limit_of(code: str) -> float:
    return 0.195 if code[:3] in ("300", "688") else 0.095


def _net_ret(b, s):
    """费后收益率（%）。"""
    return (s * (1 - FEE_SELL_STOCK) - b * (1 + FEE_BUY_STOCK)) / b * 100.0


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


def _paired_t(diffs):
    n = len(diffs)
    if n < 2:
        return None
    m = sum(diffs) / n
    var = sum((x - m) ** 2 for x in diffs) / (n - 1)
    if var <= 0:
        return None
    return m / math.sqrt(var / n)


def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    sent = {d: v.get("sent_ma") for d, v in json.load(open(TEMP_FP, encoding="utf-8")).items()}
    idx_rows = json.load(open(os.path.join(CACHE, "index_sh000300.json"), encoding="utf-8")).get("rows") or []
    cal = sorted(set(sent.keys()) | {r["date"] for r in idx_rows if r.get("date")})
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
                         "dev20": c[i - 1] / ma20 - 1.0, "_i": i})
    print(f"扫描 {time.time() - t0:.0f}s，粗候选 {len(cand)} 条")

    def board_ok(date, board):
        i = cal_pos.get(date)
        if i is None or i < 1 or not board:
            return False
        return board in [b for b, _ in lu_cnt.get(cal[i - 1], Counter()).most_common(BOARD_TOP_N)]

    _30 = {}
    for r in cand:
        _30.setdefault(r["code"], _load30(r["code"]))

    # 逐候选算 A（现行出场）与 C（10:00 无条件卖）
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
        c1000_1 = b1["c1000"]          # D+1 10:00 市价（C 卖价，也是 A pop 卖价）
        h1000_1 = b1.get("h1000", c1000_1)  # D+1 早盘高（10:00 棒 high）
        k = pol_tcombo(sent.get(cal[cal_pos.get(r["date"], 1) - 1]))

        # A 出场（现行）：早盘高 ≥ 目标 → 10:00 市价卖；否则 SL5(深)/到期
        a_ret = a_why = None
        if k[0] is not None and h1000_1 >= entry * (1 + k[0]):
            a_ret, a_why = _net_ret(entry, c1000_1), "pop_sell"
        else:
            for hold in range(1, k[1] + 1):
                if hold >= len(later):
                    break
                dd = later[hold]
                close = (b.get(dd) or {}).get("c1500")
                if close is None:
                    break
                if k[3] and r["dev20"] < -0.07 and close < entry * (1 + k[2]):
                    a_ret, a_why = _net_ret(entry, close), "sl5_deep"
                    break
                if hold == k[1]:
                    a_ret, a_why = _net_ret(entry, close), "horizon_expired"
        if a_ret is None:
            continue
        # C 反事实：D+1 10:00 无条件卖
        c_ret = _net_ret(entry, c1000_1)
        recs.append({"date": r["date"], "code": r["code"], "gap10": gap10,
                     "temp": sent.get(cal[cal_pos.get(r["date"], 1) - 1]),
                     "a_ret": a_ret, "a_why": a_why, "c_ret": c_ret,
                     "diff": c_ret - a_ret})
    print(f"有 A/C 双口径的候选 {len(recs)} 条")

    # 生产实际持有的票池 = 每日 gap10 降序 top-4
    by_day = defaultdict(list)
    for x in recs:
        by_day[x["date"]].append(x)
    held = []
    for _d, lst in by_day.items():
        held.extend(sorted(lst, key=lambda x: -x["gap10"])[:TOP_N])
    print(f"生产持有池（gap10 降序 top-4）{len(held)} 笔")

    def agg(rs, label):
        n = len(rs)
        if not n:
            print(f"{label}: 无样本"); return None
        a = sum(x["a_ret"] for x in rs) / n
        c = sum(x["c_ret"] for x in rs) / n
        diff = sum(x["diff"] for x in rs) / n
        t = _paired_t([x["diff"] for x in rs])
        win = sum(1 for x in rs if x["diff"] > 0) / n * 100
        print(f"{label:<16} n={n:>4}  A均={a:+.2f}%  C均={c:+.2f}%  C−A={diff:+.2f}pp"
              f"  (t={t if t is None else round(t,2)})  胜={win:.0f}%")
        return {"n": n, "A均%": round(a, 2), "C均%": round(c, 2),
                "C−A pp": round(diff, 3), "t": None if t is None else round(t, 2),
                "diff胜率%": round(win, 1)}

    print("\n=== C−A 反事实（生产持有池，E1 口径，费后） ===")
    out = {"n_total": len(held), "overall": agg(held, "全部")}
    print("\n按 A 出场结局分：")
    out["by_a_why"] = {}
    for why in ("pop_sell", "horizon_expired", "sl5_deep"):
        out["by_a_why"][why] = agg([x for x in held if x["a_why"] == why], f"  {why}")
    print("\n按入场温度分（temp 缺失单列）：")
    out["by_temp"] = {}
    for name, fn in (("冷 ≤40", lambda x: x["temp"] is not None and x["temp"] <= 40),
                     ("平衡 40-60", lambda x: x["temp"] is not None and 40 < x["temp"] <= 60),
                     ("热 >60", lambda x: x["temp"] is not None and x["temp"] > 60),
                     ("无temp", lambda x: x["temp"] is None)):
        rs = [x for x in held if fn(x)]
        out["by_temp"][name] = agg(rs, f"  {name}")

    with open(os.path.join(OUT_DIR, "c_arm_e1_summary.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\n产物 {OUT_DIR}/c_arm_e1_summary.json（总 {time.time() - t0:.0f}s）")


if __name__ == "__main__":
    main()
