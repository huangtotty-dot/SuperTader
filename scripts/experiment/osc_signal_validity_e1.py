# -*- coding: utf-8 -*-
"""超跌+跳空信号有效性矩阵 · E1 生产口径（2026-12-07）。

回答核心问题：**OSC 的「超跌+跳空反弹」信号，在生产口径（10:00 gap + 10:00 棒 close 触 pop）下，
到底在哪些市场环境里有正费后 edge、哪些没有？**

维度（三层）：
  1. 温度 sent_ma（composite_temp.json，全覆盖）：冷 ≤40 / 平衡 40-60 / 热 >60；
  2. 大盘 regime（index_regime traces，仅 2026-08-12 起）：uni_down / range / uni_up；
  3. 二维 regime × 温度（仅 regime 有覆盖的窗口）。

对每个候选（过板块替身 + G8 + 10:00 站上昨收）算 A 出场（E1 pop/SL5/到期）费后收益，
按维度分桶输出 n / 均% / 胜率% / pop率%。C 臂（10:00 无条件卖）同表对照。

⚠️ 覆盖边界：30min 数据 2026-01 起（199 交易日）；regime traces 2026-08-12 起（~80 交易日）；
composite_temp 全历史。三层交集以最短板为准，报告里逐层标注 n。

产物：t_io/validation/osc_signal_validity_e1.json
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
REGIME_GLOB = os.path.join(_ROOT, "t_io", "index_regime", "traces", "index_regime_*.jsonl")
OUT_DIR = os.path.join(_ROOT, "t_io", "validation")

LU_PCT = 0.095
BOARD_TOP_N = 5
BASE_GAPCAP = 0.08
_30MAP: dict = {}


def _limit_of(code):
    return 0.195 if code[:3] in ("300", "688") else 0.095


def _net_ret(b, s):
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


def load_regime_map():
    reg = {}
    for fp in glob.glob(REGIME_GLOB):
        day = os.path.basename(fp)[len("index_regime_"):len("index_regime_") + 10]
        morn = eod = None
        try:
            for ln in open(fp, encoding="utf-8"):
                r = json.loads(ln)
                if r.get("mode") == "morning" and morn is None:
                    morn = r
                elif r.get("mode") == "eod":
                    eod = r
        except Exception:
            continue
        pick = morn or eod
        if pick and pick.get("regime") in ("range", "uni_up", "uni_down"):
            reg[day] = pick["regime"]
    return reg


def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    sent = {d: v.get("sent_ma") for d, v in json.load(open(TEMP_FP, encoding="utf-8")).items()}
    regime_map = load_regime_map()
    idx_rows = json.load(open(os.path.join(CACHE, "index_sh000300.json"), encoding="utf-8")).get("rows") or []
    cal = sorted(set(sent.keys()) | {r["date"] for r in idx_rows if r.get("date")})
    cal_pos = {d: i for i, d in enumerate(cal)}
    print(f"temp 覆盖 {len(sent)} 天；regime 覆盖 {len(regime_map)} 天 [{min(regime_map) or '-'}~{max(regime_map) or '-'}]")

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
        t = sent.get(prev_d)
        k = pol_tcombo(t)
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
        recs.append({"date": r["date"], "temp": t, "regime": regime_map.get(r["date"]),
                     "a_ret": a_ret, "a_why": a_why,
                     "c_ret": _net_ret(entry, c1000_1)})
    print(f"E1 有效候选 {len(recs)} 条")

    def temp_bucket(t):
        if t is None:
            return "无temp"
        if t <= 40:
            return "冷≤40"
        if t <= 60:
            return "平衡40-60"
        return "热>60"

    def agg(rs):
        n = len(rs)
        if not n:
            return None
        a = sum(x["a_ret"] for x in rs) / n
        c = sum(x["c_ret"] for x in rs) / n
        win = sum(1 for x in rs if x["a_ret"] > 0) / n * 100
        pop = sum(1 for x in rs if x["a_why"] == "pop_sell") / n * 100
        return {"n": n, "A均%": round(a, 2), "C均%": round(c, 2),
                "胜率%": round(win, 1), "pop率%": round(pop, 1)}

    out = {"n_total": len(recs)}

    def print_row(label, r):
        if r:
            print(f"{label:<22} n={r['n']:>4}  A均={r['A均%']:+6.2f}%  C均={r['C均%']:+6.2f}%  "
                  f"胜率={r['胜率%']:>4.0f}%  pop={r['pop率%']:>4.0f}%")
        return r

    print("\n=== ① 按温度（全覆盖）===")
    out["by_temp"] = {}
    for b in ("冷≤40", "平衡40-60", "热>60", "无temp"):
        out["by_temp"][b] = print_row(b, agg([x for x in recs if temp_bucket(x["temp"]) == b]))

    print("\n=== ② 按 regime（仅 08-12 起）===")
    out["by_regime"] = {}
    for b in ("uni_down", "range", "uni_up", "无regime"):
        out["by_regime"][b] = print_row(b, agg([x for x in recs if x["regime"] == b]))

    print("\n=== ③ regime × 温度 二维矩阵（A均% / n / 胜率%）===")
    out["matrix"] = {}
    for rg in ("uni_down", "range", "uni_up"):
        row = {}
        for tb in ("冷≤40", "平衡40-60", "热>60"):
            r = agg([x for x in recs if x["regime"] == rg and temp_bucket(x["temp"]) == tb])
            row[tb] = r
            if r:
                print(f"{rg:>8} × {tb:<10}  A均={r['A均%']:+6.2f}%  n={r['n']:>4}  胜率={r['胜率%']:>4.0f}%")
        out["matrix"][rg] = row

    with open(os.path.join(OUT_DIR, "osc_signal_validity_e1.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\n产物 {OUT_DIR}/osc_signal_validity_e1.json（总 {time.time() - t0:.0f}s）")


if __name__ == "__main__":
    main()
