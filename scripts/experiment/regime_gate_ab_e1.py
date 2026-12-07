# -*- coding: utf-8 -*-
"""E1 口径 regime 闸门终审 · 完整 portfolio 模拟（2026-12-07）。

候选㊸ 的 regime_gate_ab.py（E0）把 uni_down 日 pop 率高估成 58%（全天 high 触 pop），
得出「撤闸对」；本脚本用 **E1 口径**（10:00 棒 close 触 pop）+ **完整持仓/现金/预算模拟** 重做，
回答两个问题：
  ① 大盘 uni_down 总闸该不该恢复（uni_down 日空仓 vs 照买）？
  ② uni_up 该不该也空仓（只买 range）？

三臂（其余完全相同 = pack_v2：B40 日 40 万 / 单票 10 万 / headroom 0.95 / 本金 33 万 / Tcombo 出场）：
  闸OFF       照买（现行，候选㊸ 撤闸后）
  闸ON·D      大盘 uni_down 日零 BUY（恢复总闸）
  闸ON·D+U    uni_down 与 uni_up 都零 BUY（只买 range）

⚠️ 边界：regime traces 仅 08-12 起（78 天）；30min 数据 2026-01 起；样本以 regime 覆盖窗口为准。
产物：t_io/validation/regime_gate_ab_e1/summary.json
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
OUT_DIR = os.path.join(_ROOT, "t_io", "validation", "regime_gate_ab_e1")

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


def load_regime_map():
    reg = {}
    for fp in glob.glob(os.path.join(_ROOT, "t_io", "index_regime", "traces", "index_regime_*.jsonl")):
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
    win_lo, win_hi = min(regime_map), max(regime_map)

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
            if d < win_lo:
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

    # 逐候选算：entry(10:00 close) / exit_day / 费后 ret / regime / temp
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
        ret = exit_day = why = None
        if k[0] is not None and h1000_1 >= entry * (1 + k[0]):
            ret = (c1000_1 * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0
            exit_day, why = d1, "pop_sell"
        else:
            for hold in range(1, k[1] + 1):
                if hold >= len(later):
                    break
                dd = later[hold]
                close = (b.get(dd) or {}).get("c1500")
                if close is None:
                    break
                if k[3] and r["dev20"] < -0.07 and close < entry * (1 + k[2]):
                    ret = (close * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0
                    exit_day, why = dd, "sl5_deep"
                    break
                if hold == k[1]:
                    ret = (close * (1 - FEE_SELL_STOCK) - entry * (1 + FEE_BUY_STOCK)) / entry * 100.0
                    exit_day, why = dd, "horizon_expired"
        if ret is None:
            continue
        recs.append({"date": r["date"], "code": r["code"], "gap10": gap10,
                     "regime": regime_map.get(r["date"]), "entry": entry,
                     "ret": ret, "exit_day": exit_day, "why": why})
    print(f"E1 有效候选 {len(recs)} 条")

    # 每日 top-4（gap10 降序）→ 生产信号
    day_sigs = defaultdict(list)
    for x in recs:
        day_sigs[x["date"]].append(x)
    for d in day_sigs:
        day_sigs[d] = sorted(day_sigs[d], key=lambda x: -x["gap10"])[:TOP_N]

    sim_cal = [d for d in cal if win_lo <= d <= win_hi]

    def run_arm(skip):
        cash = CAPITAL
        open_pos = []
        taken = skip_gate = 0
        ret_sum = 0.0
        pop = exp = sl = 0
        by_reg_ret = defaultdict(float)
        by_reg_n = defaultdict(int)
        equity = []
        for d in sim_cal:
            if open_pos:
                still = []
                for p in open_pos:
                    if p["exit_day"] <= d:
                        cash += p["alloc"] * (1.0 + p["ret"] / 100.0)
                    else:
                        still.append(p)
                open_pos = still
            for sig in day_sigs.get(d, []):
                rg = sig["regime"]
                if rg in skip:
                    skip_gate += 1
                    continue
                if rg is None:
                    continue
                if any(p["code"] == sig["code"] for p in open_pos):
                    continue
                avail = min(cash, cash * HEADROOM)
                alloc = min(BASE_SINGLE, BASE_DAILY, avail)
                if alloc < MIN_ALLOC:
                    continue
                cash -= alloc
                ret_sum += sig["ret"]
                pop += (sig["why"] == "pop_sell")
                exp += (sig["why"] == "horizon_expired")
                sl += (sig["why"] == "sl5_deep")
                by_reg_ret[rg] += alloc * sig["ret"] / 100.0
                by_reg_n[rg] += 1
                open_pos.append({"code": sig["code"], "alloc": alloc,
                                 "ret": sig["ret"], "exit_day": sig["exit_day"]})
                taken += 1
            mv = sum(p["alloc"] * 1.0 for p in open_pos)  # 简化：持仓按成本计（日间波动忽略）
            equity.append(cash + mv)
        final_eq = equity[-1] if equity else CAPITAL
        peak, mdd = -1.0, 0.0
        for e in equity:
            peak = max(peak, e)
            if peak > 0:
                mdd = max(mdd, 1.0 - e / peak)
        return {"pnl万": round((final_eq - CAPITAL) / 10000, 2),
                "maxdd%": round(mdd * 100, 2), "taken": taken, "gate_skip": skip_gate,
                "ret均值%": round(ret_sum / max(1, taken), 2),
                "pop%": round(pop / max(1, taken) * 100, 1),
                "exp%": round(exp / max(1, taken) * 100, 1),
                "sl%": round(sl / max(1, taken) * 100, 1),
                "按regime盈亏": {rg: round(v / 10000, 2) for rg, v in by_reg_ret.items()},
                "按regime笔数": dict(by_reg_n)}

    print(f"\n=== E1 regime 闸门终审（窗口 {win_lo}~{win_hi}，本金 33 万，完整 portfolio 模拟）===")
    print(f"{'臂':<22}{'PnL万':>8}{'回撤%':>7}{'成交':>6}{'闸跳':>6}{'ret均值%':>9}{'pop%':>7}{'exp%':>7}{'sl%':>6}")
    out = {"window": [win_lo, win_hi], "results": {}}
    for label, skip in (("闸OFF(照买)", set()),
                        ("闸ON·D(uni_down空仓)", {"uni_down"}),
                        ("闸ON·D+U(只买range)", {"uni_down", "uni_up"})):
        r = run_arm(skip)
        out["results"][label] = r
        print(f"{label:<22}{r['pnl万']:>+8}{r['maxdd%']:>7}{r['taken']:>6}{r['gate_skip']:>6}"
              f"{r['ret均值%']:>+9}{r['pop%']:>7}{r['exp%']:>7}{r['sl%']:>6}")

    print("\n=== 各臂按 regime 盈亏（万）===")
    for label in ("闸OFF(照买)", "闸ON·D(uni_down空仓)", "闸ON·D+U(只买range)"):
        r = out["results"][label]
        print(f"{label}: {r['按regime盈亏']}  | 笔数 {r['按regime笔数']}")

    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\n产物 {OUT_DIR}/summary.json（总 {time.time() - t0:.0f}s）")


if __name__ == "__main__":
    main()
