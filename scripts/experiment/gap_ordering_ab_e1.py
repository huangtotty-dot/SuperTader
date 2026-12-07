# -*- coding: utf-8 -*-
"""gap 排序 A/B 对照 · E1 口径重跑（2026-12-07）。

与 gap_ordering_ab.py（E0 首跑）的差别：**用生产口径的 10:00 gap + 10:00 棒 close 触 pop**。
  · gap = 10:00 棒 close / 昨收 − 1（不是开盘跳空 open/昨收）；
  · 入场价 = 10:00 棒 close（不是 open）；
  · pop 判定 = D+1 的 10:00 棒 close ≥ 入场×(1+pop)（E1），不是 D+1 全天 high（E0）；
  · SL5 / 到期 用 15:00 棒 close（日收盘）。

数据源：
  · 日线 `t_io/cache/daily_kline/{code}.json`（超跌+跳空信号、MA20、dev20、涨停板块）；
  · 30min `t_io/cache/tushare_mins/{code}.{EX}_30min.json`（10:00 / 15:00 棒）。
  ⚠️ 30min 覆盖约 2026-01 ~ 2026-12（199 交易日、~4000 只/日），比 E0 的 2023-08 起窗口短；
  覆盖不足的候选自动跳过（有 10:00 棒才计入），故样本量少于 E0，但口径正确。

产物：t_io/validation/gap_ordering_ab/summary_e1.json
"""
from __future__ import annotations

import glob
import importlib.util as _ilu
import json
import os
import random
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
OUT_DIR = os.path.join(_ROOT, "t_io", "validation", "gap_ordering_ab")

LU_PCT = 0.095
BOARD_TOP_N = 5
TOP_N = 4
BASE_GAPCAP = 0.08

BARS: dict = {}
_30MAP: dict = {}          # code -> {date: {"c1000":.., "c1500":..}}


def _limit_of(code: str) -> float:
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
    """code → {date: {"c1000","c1500"}}。30min 棒按 END 标注：10:00 棒=09:30~10:00（close=10:00 价），
    15:00 棒=14:30~15:00（close=收盘）。文件名带交易所后缀，按 glob 匹配。"""
    if code in _30MAP:
        return _30MAP[code]
    hits = glob.glob(os.path.join(D30, f"{code}.*_30min.json"))
    out = {}
    for fp in hits:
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
            elif hm == "15:00":
                d["c1500"] = float(r["close"])
    _30MAP[code] = out
    return out


def main():
    t0 = time.time()
    random.seed(42)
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
    print(f"扫描 {time.time() - t0:.0f}s，粗候选(2026 起) {len(cand)} 条")

    def board_ok(date, board):
        i = cal_pos.get(date)
        if i is None or i < 1 or not board:
            return False
        return board in [b for b, _ in lu_cnt.get(cal[i - 1], Counter()).most_common(BOARD_TOP_N)]

    # 预读所有候选的 30min（避免逐条磁盘 IO）
    _30map = {}
    for r in cand:
        if r["code"] not in _30map:
            _30map[r["code"]] = _load30(r["code"])

    records = []
    for r in cand:
        if not board_ok(r["date"], r["board"]):
            continue
        b = _30map[r["code"]]
        d0 = b.get(r["date"])
        if not d0 or "c1000" not in d0:
            continue
        entry = d0["c1000"]
        if not (entry > r["prev_close"]):
            continue                      # 站上昨收（三条件之一）
        gap10 = entry / r["prev_close"] - 1.0
        if gap10 > BASE_GAPCAP:
            continue                      # G8
        k = pol_tcombo(sent.get(cal[cal_pos.get(r["date"], 1) - 1]))
        later = [d for d in cal if d > r["date"]]
        if not later:
            continue
        d1 = later[0]
        b1 = b.get(d1)
        if not b1 or "c1000" not in b1:
            continue
        c1000_1 = b1["c1000"]
        if k[0] is not None and c1000_1 >= entry * (1 + k[0]):
            ret, why = _net_ret(entry, entry * (1 + k[0])), "pop_sell"
        else:
            ret, why = None, "open_end"
            for hold in range(1, k[1] + 1):
                if hold >= len(later):
                    break
                dd = later[hold]
                bd = b.get(dd)
                close = bd.get("c1500") if bd else None
                if close is None:
                    break
                if k[3] and r["dev20"] < -0.07 and close < entry * (1 + k[2]):
                    ret, why = _net_ret(entry, close), "sl5_deep"
                    break
                if hold == k[1]:
                    ret, why = _net_ret(entry, close), "horizon_expired"
        if ret is None:
            continue
        records.append({"date": r["date"], "code": r["code"], "gap10": gap10, "ret": ret, "why": why})
    print(f"有 10:00 gap + E1 出场的候选 {len(records)} 条")

    by_day = defaultdict(list)
    for x in records:
        by_day[x["date"]].append(x)

    def summ(sel):
        rets, pop, exp, exploss = [], 0, 0, 0
        for _d, lst in by_day.items():
            for x in sel(lst)[:TOP_N]:
                rets.append(x["ret"])
                pop += (x["why"] == "pop_sell")
                exp += (x["why"] == "horizon_expired")
                exploss += (x["why"] == "horizon_expired" and x["ret"] < 0)
        n = len(rets)
        if not n:
            return None
        return {"n": n, "均%": round(sum(rets) / n, 2),
                "胜率%": round(sum(1 for x in rets if x > 0) / n * 100, 1),
                "pop率%": round(pop / n * 100, 1),
                "到期亏占比%": round(exploss / exp * 100, 1) if exp else None}

    rules = {"gap10降序top4(现行)": lambda l: sorted(l, key=lambda x: -x["gap10"]),
             "gap10升序top4": lambda l: sorted(l, key=lambda x: x["gap10"]),
             "随机top4": lambda l: random.sample(l, min(TOP_N, len(l)))}
    out = {"results": {}}
    print(f"\n{'规则':<20}{'n':>7}{'均%':>8}{'胜率%':>8}{'pop率%':>8}{'到期亏%':>8}")
    for name, fn in rules.items():
        r = summ(fn)
        if not r:
            continue
        out["results"][name] = r
        print(f"{name:<20}{r['n']:>7}{r['均%']:>+8}{r['胜率%']:>8}{r['pop率%']:>8}"
              f"{(str(r['到期亏占比%']) if r['到期亏占比%'] is not None else '-'):>8}")

    print("\n=== 10:00 gap 分位 × E1 费后收益（全候选） ===")
    qual = {}
    for name, lo, hi in [("0~2%", 0, 0.02), ("2~4%", 0.02, 0.04), ("4~5%", 0.04, 0.05),
                         ("5~6%", 0.05, 0.06), ("6~8%", 0.06, 0.08)]:
        rs = [x for x in records if lo <= x["gap10"] < hi]
        if not rs:
            continue
        n = len(rs)
        mean = sum(x["ret"] for x in rs) / n
        win = sum(1 for x in rs if x["ret"] > 0) / n * 100
        qual[name] = {"n": n, "均%": round(mean, 2), "胜率%": round(win, 1)}
        print(f"{name}: n={n:4d} 均={mean:+5.2f}% 胜率={win:4.0f}%")
    out["signal_quality_by_gap10"] = qual

    with open(os.path.join(OUT_DIR, "summary_e1.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\n产物 {OUT_DIR}/summary_e1.json（总 {time.time() - t0:.0f}s）")


if __name__ == "__main__":
    main()
