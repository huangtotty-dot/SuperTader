# -*- coding: utf-8 -*-
"""H4 离线回测 · D4/D5：稳健性与终版裁决（2026-12-05）。

在 D2 引擎（scripts/experiment/h4_d2_dual_engine.py）基础上补三件事：

1. **修两个口径缺陷**（可开关，便于对照 D2 原结果）：
   - `Bars` 原实现未设置 `self.code`，`_one_way` 对所有票都用 9.5% 板限；
     300/688 的 20% 板限被误判。修正后按代码前缀取 9.5% / 19.5%。
   - 盘中压力位原实现用「含当日收盘」的 MA21/34/55，存在前视；
     修正为「截至昨收」的均线（pressure_lag=1），与「高于昨收」同口径。
2. **D4 变体**：压力位 MA 变体（最近一根 / 仅 MA21 / MA34 / MA55）、
   回接次数上限（∞ / 1 / 2）、分年度切片、H6 路径（A/B）分层。
3. **C 臂 pop 成交敏感性**：现行触发价 / 触发价扣 0.5% / 当日收盘价。

配对口径不变：同一 (window_id, code) 入场，H4 复合腿收益 − C 臂单腿收益。
所有变体只读本地日线缓存，不联网、不交易、不修改生产状态。

运行：
  python scripts/experiment/h4_d4_d5_robustness.py --all
  python scripts/experiment/h4_d4_d5_robustness.py --windows comp_2023-09-22
产物：t_io/validation/h4_backtest/d4_d5_robustness.json
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import statistics
import sys
import time
from collections import defaultdict, Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

from scripts.experiment.h4_d2_dual_engine import (  # noqa: E402
    Bars, _net_ret, HOLD_DAYS, POP_PCT, STOP_PCT, DEEP_DEV20,
)

OUT_DIR = os.path.join(_ROOT, "t_io", "validation", "h4_backtest")
TEMP_FP = os.path.join(_ROOT, "t_io", "index_regime", "composite_temp.json")
MA_PRESSURE = (21, 34, 55)
PRESSURE_MODES = ("nearest", "21", "34", "55")
BUYBACK_CAPS = (None, 1, 2)
C_POP_MODES = ("trigger", "haircut", "close")


def _limit_of(code: str) -> float:
    return 0.195 if code[:3] in ("300", "688") else 0.095


def _one_way_fixed(b: Bars, i: int, direction: str) -> bool:
    """一字板判定；b.code 必须已设置。与 D2 的 _one_way 同逻辑，只是板限按代码取。"""
    if i < 1 or i >= len(b.dates):
        return False
    if not (b.o[i] == b.h[i] == b.l[i]):
        return False
    chg = b.c[i] / b.c[i - 1] - 1.0
    lim = _limit_of(getattr(b, "code", ""))
    return chg >= lim if direction == "up" else chg <= -lim


def _ma_known_at_open(b: Bars, n: int, j: int):
    """截至 j-1 收盘的 MA n（j 日开盘时已知）；历史不足返回 None。"""
    if j < n:
        return None
    return sum(b.c[j - n:j]) / n


def _pressure(b: Bars, j: int, prev_close: float, mode: str, pressure_lag: int):
    """压力位。pressure_lag=0 复刻 D2（含当日收盘）；=1 为 PIT（截至昨收）。"""
    if pressure_lag == 0:
        ma = lambda n: b.ma(n, j)  # noqa: E731
    else:
        ma = lambda n: _ma_known_at_open(b, n, j)  # noqa: E731
    if mode == "nearest":
        above = [m for m in (ma(k) for k in MA_PRESSURE) if m is not None and m > prev_close]
        return min(above) if above else None
    n = int(mode)
    m = ma(n)
    return m if m is not None and m > prev_close else None


def simulate_h4_v2(b: Bars, entry_i: int, *, pressure_mode="nearest",
                   buyback_cap=None, pressure_lag=1, fix_limit=True):
    """H4 波段链（带变体）。返回 legs + 结束原因。"""
    legs = []
    i = entry_i
    n = len(b.dates)
    one_way = _one_way_fixed if fix_limit else (lambda bb, ii, dd: _one_way_orig(bb, ii, dd))
    while True:
        sell_i, why = None, None
        j = i
        while j < n:
            prev_close = b.c[j - 1] if j >= 1 else None
            ma5 = b.ma(5, j)          # 收盘决策，含当日收盘是正确的
            pressure = _pressure(b, j, prev_close, pressure_mode, pressure_lag)
            if pressure is not None and b.h[j] >= pressure:
                why = "pressure_touch"
            elif ma5 is not None and b.c[j] < ma5:
                why = "ma5_break"
            if why:
                k = j + 1
                while k < n and one_way(b, k, "down"):
                    k += 1
                sell_i = k if k < n else None
                break
            j += 1
        if why is None:
            legs.append({"buy_i": i, "sell_i": n - 1, "exit": "open_end"})
            return legs, "open_end"
        if sell_i is None:
            legs.append({"buy_i": i, "sell_i": n - 1, "exit": "open_end_limitdown"})
            return legs, "open_end"
        legs.append({"buy_i": i, "sell_i": sell_i, "exit": why})
        if why == "ma5_break":
            return legs, "ma5_break"
        if buyback_cap is not None and len(legs) >= buyback_cap:
            return legs, "cap_reached"
        ma5_s = b.ma(5, sell_i)
        if ma5_s is not None and b.c[sell_i] >= ma5_s:
            k = sell_i + 1
            if k >= n:
                return legs, "open_end"
            while k < n and one_way(b, k, "up"):
                k += 1
            if k >= n:
                return legs, "open_end"
            i = k
            continue
        return legs, "no_buyback"


def _one_way_orig(b: Bars, i: int, direction: str) -> bool:
    """D2 原逻辑：不依赖 b.code（即所有票按 9.5% 板限）。"""
    if i < 1 or i >= len(b.dates):
        return False
    if not (b.o[i] == b.h[i] == b.l[i]):
        return False
    chg = b.c[i] / b.c[i - 1] - 1.0
    lim = 0.095
    return chg >= lim if direction == "up" else chg <= -lim


def simulate_c(b: Bars, entry_i: int, dev20_prev: float, fix_limit=True, pop_exec="trigger"):
    """C 臂：同一入场集 + OSC 现行出场（日线近似）。返回 dict 或 None。

    与 D2 的 C 臂一致：**不做** OSC 入场过滤（超跌/跳空/站上昨收都不查），
    否则配对样本会从「同一入场集」缩成「OSC 入选集」，失去隔离出场效应的意义。
    """
    prev_close = b.c[entry_i - 1] if entry_i >= 1 else None
    if prev_close is None:
        return None
    one_way = _one_way_fixed if fix_limit else _one_way_orig
    entry_px = b.o[entry_i]
    n = len(b.dates)
    deep = dev20_prev is not None and dev20_prev < DEEP_DEV20
    for hold in range(1, HOLD_DAYS + 1):
        j = entry_i + hold
        if j >= n:
            return {"buy_i": entry_i, "sell_i": n - 1, "exit": "open_end",
                    "entry_px": entry_px, "sell_px": b.c[n - 1]}
        if hold == 1 and b.h[j] >= entry_px * (1 + POP_PCT):
            trigger = entry_px * (1 + POP_PCT)
            if pop_exec == "trigger":
                sell_px = max(trigger, b.o[j])
            elif pop_exec == "haircut":
                sell_px = max(trigger, b.o[j]) * (1 - 0.005)
            else:  # close
                sell_px = b.c[j]
            return {"buy_i": entry_i, "sell_i": j, "exit": "pop_sell",
                    "entry_px": entry_px, "sell_px": sell_px}
        if deep and b.c[j] < entry_px * (1 + STOP_PCT):
            return {"buy_i": entry_i, "sell_i": j, "exit": "sl5_deep",
                    "entry_px": entry_px, "sell_px": b.c[j]}
        if hold == HOLD_DAYS:
            return {"buy_i": entry_i, "sell_i": j, "exit": "horizon_expired",
                    "entry_px": entry_px, "sell_px": b.c[j]}
    return None


def _load_c(path):
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            out[(r["window_id"], r["code"])] = float(r["ret_net"])
    return out


def _load_windows():
    return json.load(open(os.path.join(OUT_DIR, "windows.json"), encoding="utf-8"))


def _classify_windows(wins):
    """H6 路径：A=拐点后 20 日内未回 ≤25；B=回 ≤25；unknown=尾部不足。

    **每个窗口用自己的序列**：sent_ma 窗口用 MA5 原序列（与 windows.json 生成时一致，
    `temp_path` 已核过），comp 窗口用当前 `comp`。旧 `h4_d4_h6_layering.py` 对所有窗口
    都用 sent_ma，导致 comp 窗口被错分；本脚本修正。
    """
    from scripts.experiment.h_hypothesis_daily import sent_series
    temp = json.load(open(TEMP_FP, encoding="utf-8"))
    raw = {r["date"]: r for r in sent_series("2026-12-04")}
    dates = sorted(temp.keys())
    pos = {d: i for i, d in enumerate(dates)}
    out = {}
    for w in wins:
        cd = w.get("cross_date")
        i = pos.get(cd)
        if i is None:
            out[w["window_id"]] = "unknown"
            continue
        if w.get("series") == "sent_ma":
            fwd = [(raw.get(d) or {}).get("sent_ma") for d in dates[i + 1:i + 21]]
        else:
            fwd = [(temp.get(d) or {}).get("comp") for d in dates[i + 1:i + 21]]
        fwd = [v for v in fwd if v is not None]
        out[w["window_id"]] = ("unknown" if len(fwd) < 10
                               else "B" if any(v <= 25 for v in fwd) else "A")
    return out


def _stats(vals):
    if not vals:
        return {"n": 0}
    s = sorted(vals)
    return {"n": len(s), "mean": sum(s) / len(s),
            "median": statistics.median(s),
            "win": sum(1 for x in s if x > 0) / len(s) * 100}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--windows", default="", help="逗号分隔 window_id；缺省=全部")
    ap.add_argument("--max-codes", type=int, default=0, help="调试：只跑前 N 个代码")
    args = ap.parse_args()

    t0 = time.time()
    cands = list(csv.DictReader(open(os.path.join(OUT_DIR, "candidates.csv"),
                                     encoding="utf-8-sig")))
    wins = _load_windows()
    if args.windows:
        sel = set(args.windows.split(","))
        cands = [r for r in cands if r["window_id"] in sel]
    h6 = _classify_windows(wins)
    c_ref = _load_c(os.path.join(OUT_DIR, "trades_oscexit.csv"))

    # 代码分组，避免同时持有 4000+ 只票的日线
    by_code = defaultdict(list)
    for r in cands:
        by_code[r["code"]].append(r)
    codes = sorted(by_code)
    if args.max_codes:
        codes = codes[:args.max_codes]

    # 配置：d2_repro 用于验证引擎复刻；其余为 D4/PIT 变体
    configs = [{"name": "d2_repro", "pressure_mode": "nearest", "cap": None,
                "pressure_lag": 0, "fix_limit": False}]
    for mode in PRESSURE_MODES:
        for cap in BUYBACK_CAPS:
            configs.append({"name": f"pit_{mode}_cap{cap or 'inf'}",
                            "pressure_mode": mode, "cap": cap,
                            "pressure_lag": 1, "fix_limit": True})

    # 累积器
    leg_years = {c["name"]: defaultdict(list) for c in configs}
    leg_exits = {c["name"]: Counter() for c in configs}
    leg_all = {c["name"]: [] for c in configs}
    comp_all = {c["name"]: [] for c in configs}
    pair_year = {c["name"]: {m: defaultdict(list) for m in C_POP_MODES} for c in configs}
    pair_cls = {c["name"]: {m: defaultdict(list) for m in C_POP_MODES} for c in configs}
    pair_all = {c["name"]: {m: [] for m in C_POP_MODES} for c in configs}
    skipped = {"no_entry_bar": 0, "short_history": 0, "one_way_up_fixed": 0,
               "one_way_up_orig": 0, "c_none_fixed": 0, "c_none_orig": 0}

    for ci, code in enumerate(codes):
        try:
            b = Bars(code)
        except Exception:
            skipped["no_entry_bar"] += len(by_code[code])
            continue
        b.code = code
        for r in by_code[code]:
            edate = r.get("entry_date") or ""
            ei = b.idx(edate) if edate else None
            if ei is None:
                skipped["no_entry_bar"] += 1
                continue
            if ei < 55:
                skipped["short_history"] += 1
                continue
            # 两种板限口径的入场剔除分别计数
            if _one_way_fixed(b, ei, "up"):
                skipped["one_way_up_fixed"] += 1
            if _one_way_orig(b, ei, "up"):
                skipped["one_way_up_orig"] += 1
            dev20 = float(r["dev20_prev"]) if r.get("dev20_prev") not in ("", None) else 0.0
            key = (r["window_id"], code)
            cls = h6.get(r["window_id"], "unknown")
            year = (r.get("signal_date") or edate)[:4]

            # C 臂三种 pop 成交口径（同一次入场，出场日相同）
            c_ret = {}
            for mode in C_POP_MODES:
                t = simulate_c(b, ei, dev20, fix_limit=True, pop_exec=mode)
                if t is None:
                    continue
                sell_px = t.get("sell_px")
                if sell_px is None:
                    sell_px = b.c[t["sell_i"]]
                c_ret[mode] = _net_ret(t["entry_px"], sell_px) * 100
            if not c_ret:
                skipped["c_none_fixed"] += 1

            # 无限回接链是各 cap 变体的前缀：每个压力位模式只跑一次。
            runs = {}
            if not _one_way_orig(b, ei, "up"):
                runs["d2_repro"] = simulate_h4_v2(
                    b, ei, pressure_mode="nearest", buyback_cap=None,
                    pressure_lag=0, fix_limit=False)[0]
            if not _one_way_fixed(b, ei, "up"):
                for mode in PRESSURE_MODES:
                    runs[f"pit_{mode}"] = simulate_h4_v2(
                        b, ei, pressure_mode=mode, buyback_cap=None,
                        pressure_lag=1, fix_limit=True)[0]

            for cfg in configs:
                base = "d2_repro" if not cfg["fix_limit"] else f"pit_{cfg['pressure_mode']}"
                chain = runs.get(base)
                if chain is None:
                    continue
                legs = chain if cfg["cap"] is None else chain[:cfg["cap"]]
                comp = 1.0
                for leg in legs:
                    bi, si = leg["buy_i"], leg["sell_i"]
                    buy_px = b.o[bi]
                    sell_px = (b.o[si] if leg["exit"] not in ("open_end", "open_end_limitdown")
                               else b.c[si])
                    ret = _net_ret(buy_px, sell_px) * 100
                    comp *= 1 + ret / 100.0
                    leg_all[cfg["name"]].append(ret)
                    leg_years[cfg["name"]][b.dates[bi][:4]].append(ret)
                    leg_exits[cfg["name"]][leg["exit"]] += 1
                comp_ret = (comp - 1) * 100
                comp_all[cfg["name"]].append(comp_ret)
                for mode, cv in c_ret.items():
                    d = comp_ret - cv
                    pair_all[cfg["name"]][mode].append(d)
                    pair_year[cfg["name"]][mode][year].append(d)
                    pair_cls[cfg["name"]][mode][cls].append(d)

        if (ci + 1) % 500 == 0:
            print(f"  codes {ci+1}/{len(codes)}  {time.time()-t0:.0f}s", flush=True)

    print(f"扫描完成：codes={len(codes)} cands={sum(len(v) for k,v in by_code.items() if k in set(codes))} "
          f"{time.time()-t0:.0f}s  skips={skipped}")

    # 汇总
    result = {
        "schema": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "as_of": "2026-12-05",
        "scope": "H4 D4/D5 稳健性；只读本地日线，不联网/不交易/不改生产",
        "fixes": {"limit_by_code": True, "pressure_pit_lag": 1,
                  "note": "d2_repro 保留原口径，用于验证引擎复刻；其余配置用修正口径"},
        "h6_method": "sent_ma 窗口用 h_hypothesis MA5（与 windows.json 同源），comp 窗口用当前 comp；"
                     "旧 h4_d4_h6_layering.py 对所有窗口都用 sent_ma，本次修正",
        "windows": len({r["window_id"] for r in cands}),
        "candidates": sum(len(v) for k, v in by_code.items() if k in set(codes)),
        "skips": skipped,
        "configs": {},
    }
    for cfg in configs:
        name = cfg["name"]
        pe = pair_all[name]["trigger"]
        result["configs"][name] = {
            "pressure_mode": cfg["pressure_mode"],
            "buyback_cap": cfg["cap"],
            "pressure_lag": cfg["pressure_lag"],
            "fix_limit": cfg["fix_limit"],
            "legs": {**_stats(leg_all[name]), "exits": dict(leg_exits[name])},
            "composite": _stats(comp_all[name]),
            "paired": {m: _stats(pair_all[name][m]) for m in C_POP_MODES},
            "by_year": {
                y: {"legs": _stats(leg_years[name][y]),
                    "paired_trigger": _stats(pair_year[name]["trigger"][y])}
                for y in sorted(leg_years[name])
            },
            "by_h6": {k: _stats(pair_cls[name]["trigger"][k])
                      for k in ("A", "B", "unknown")},
        }
    result["pair_all_note"] = "paired = H4 复合腿收益 − 同入场 C 臂单腿收益（pp）；trigger/haircut/close 为 C pop 成交口径"

    with open(os.path.join(OUT_DIR, "d4_d5_robustness.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1, allow_nan=False)

    # 控制台简表
    print("\n== 变体总表（C pop=trigger） ==")
    print(f"{'config':<22}{'legs':>8}{'leg_mean':>10}{'leg_win':>8}{'pair_n':>8}{'diff_mean':>11}{'diff_med':>10}{'h4win':>8}")
    for cfg in configs:
        c = result["configs"][cfg["name"]]
        L, P = c["legs"], c["paired"]["trigger"]
        print(f"{cfg['name']:<22}{L.get('n',0):>8}{L.get('mean',0):>+10.3f}{L.get('win',0):>7.1f}%"
              f"{P.get('n',0):>8}{P.get('mean',0):>+11.3f}{P.get('median',0):>+10.3f}{P.get('win',0):>7.1f}%")
    print(f"\n产物：{OUT_DIR}/d4_d5_robustness.json  总耗时 {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
