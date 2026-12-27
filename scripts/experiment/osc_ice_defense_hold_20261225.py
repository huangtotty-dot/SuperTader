# -*- coding: utf-8 -*-
"""OSC-ICE-DEFENSE-1：冰点段独立防御持股策略 + 脱离冰点切回 OSC —— 历史资金队列回测。

owner 2026-12-25 新思路（不是“在冰点里用 OSC 选逆周期票”）：
  · 综合情绪处于冰点(comp<=25)/极冰点(<=20)期间，暂停 OSC，改用一套独立防御策略
    「持股度过冰点」：选相对稳健股票（20日日均成交额达标 + 60日波动率最低），
    站上 5 日线买入持有，收盘破 5 日线次日开盘卖出；
  · 情绪打分一旦脱离冰点（D-1 comp > 25），次日开盘清掉防御仓并切回 OSC。

统一资金队列口径（与 h1h2_deep_timing 基线一致）：
  本金 330,218.75 元；单票上限 10 万；日预算 40 万；最小建仓 2 万；
  OSC：板块 top5 + 超跌跳空确认 + gap<=8% + gap 降序 top4，日线开盘入场（近似），
       卖侧主口径 legacy(pop+3%/SL5只深/D+5)，敏感性 Tcombo(h1h2_deep_timing 版本)；
  费用：买 9.54bp / 卖 59.54bp。
  交易日 D 的 ice 状态只用 D-1 收盘的 comp（PIT）；防御选股特征只用截至 D-1 数据。

只读研究，不改生产。输出：t_io/validation/osc_ice_defense_1/
  summary.json / arms.csv / defensive_trades.csv / episodes.csv / equity_primary.csv
"""
from __future__ import annotations

import bisect
import collections
import csv
import importlib.util as ilu
import json
import math
import os
import statistics
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io" / "validation" / "osc_ice_defense_1"
KLINE = ROOT / "t_io" / "cache" / "daily_kline"
COMP_FP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
IDX_FP = KLINE / "index_sh000300.json"

CAPITAL = 330218.75
SINGLE = 100000.0
DAILY = 400000.0
MIN_ALLOC = 20000.0
GAP_CAP = 0.08
BOARD_TOP_N = 5
TOPN = 4
LU_PCT = 0.095
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
FEES_MTM = FEE_BUY + FEE_SELL
DEEP_DEV20 = -0.07
SIM_START = "2023-10-12"

# ── 策略参数 ──────────────────────────────────────────────────────────
ICE_THR = 25.0
DEF_LIQ_MIN = 1e8        # 20 日日均成交额下限（元）
DEF_VOL_WIN = 60         # 60 日年化波动率
DEF_SLOTS = 4

# 防御池配置：(名称, liq_min, rank, need_cross_up)
DEF_CFGS = {
    "lowvol_liq1e8": {"liq_min": 1e8, "rank": "vol", "cross_up": False},
    "lowvol_liq5e7": {"liq_min": 5e7, "rank": "vol", "cross_up": False},
    "lowvol_liq2e8": {"liq_min": 2e8, "rank": "vol", "cross_up": False},
    "lowvol_cross": {"liq_min": 1e8, "rank": "vol", "cross_up": True},
    "liq_top": {"liq_min": 1e8, "rank": "liq", "cross_up": False},
}


def _prescreen_mod():
    spec = ilu.spec_from_file_location(
        "osc_prescreen_offline", ROOT / "execution" / "auto" / "oversold_gap_confirm" / "prescreen.py")
    mod = ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _limit_of(code):
    return 0.195 if code[:3] in ("300", "688") else 0.095


def net_ret(entry, px):
    return (px * (1 - FEE_SELL) - entry * (1 + FEE_BUY)) / entry * 100.0


# ─────────────────────────── 数据加载 ───────────────────────────

def load_kline(meta_codes):
    K = {}
    for code in meta_codes:
        fp = KLINE / f"{code}.json"
        if not fp.exists():
            continue
        try:
            payload = json.loads(fp.read_text(encoding="utf-8")) or {}
            rows = [r for r in (payload.get("rows") or []) if r.get("date")]
        except Exception:
            continue
        rows.sort(key=lambda r: r["date"])
        if len(rows) < 30:
            continue
        K[code] = {
            "d": [r["date"] for r in rows],
            "o": np.array([float(r["open"]) for r in rows], dtype=np.float64),
            "h": np.array([float(r["high"]) for r in rows], dtype=np.float64),
            "l": np.array([float(r["low"]) for r in rows], dtype=np.float64),
            "c": np.array([float(r["close"]) for r in rows], dtype=np.float64),
            "v": np.array([float(r.get("volume") or 0.0) for r in rows], dtype=np.float64),
        }
    return K


# ─────────────────────────── OSC 信号扫描（日线近似） ───────────────────────────

def scan_osc(K, meta_codes, board_map, sent_map, cal):
    cal_pos = {d: i for i, d in enumerate(cal)}
    lu_cnt = collections.defaultdict(collections.Counter)
    pre = []
    for code in meta_codes:
        kd = K.get(code)
        if not kd:
            continue
        dts, o, h, l, c = kd["d"], kd["o"], kd["h"], kd["l"], kd["c"]
        n = len(dts)
        if n < 25:
            continue
        cs = np.concatenate([[0.0], np.cumsum(c)])
        ma20_prev = np.full(n, np.nan)
        # ma20_prev[i] = mean(c[i-20:i])
        idxs = np.arange(21, n)
        ma20_prev[idxs] = (cs[idxs] - cs[idxs - 20]) / 20.0
        prev_c = c[:-1]
        cur_c = c[1:]
        with np.errstate(divide="ignore", invalid="ignore"):
            chg = cur_c / prev_c - 1.0
        board = board_map.get(code, "")
        if board:
            lu_idx = np.where((chg >= LU_PCT))[0] + 1
            for i in lu_idx:
                if dts[i] >= "2023-08-24":
                    lu_cnt[dts[i]][board] += 1
        cond = ((c[:-1] < ma20_prev[1:])
                & (o[1:] > c[:-1]) & (l[1:] >= c[:-1]) & (c[1:] > c[:-1]))
        cond &= (np.arange(1, n) >= 21)
        oneword = (o[1:] == h[1:]) & (o[1:] == l[1:]) & (chg >= _limit_of(code))
        cond &= ~oneword
        for j in np.where(cond)[0]:
            i = j + 1
            d = dts[i]
            if d < "2023-08-24":
                continue
            pre.append({
                "date": d, "code": code, "board": board,
                "dev20": float(c[i - 1] / ma20_prev[i] - 1.0),
                "gap": float(o[i] / c[i - 1] - 1.0),
                "entry": float(o[i]), "_i": int(i),
            })

    def board_ok(date, board):
        i = cal_pos.get(date)
        if i is None or i < 1 or not board:
            return False
        top = [b for b, _ in lu_cnt.get(cal[i - 1], collections.Counter()).most_common(BOARD_TOP_N)]
        return board in top

    day_map = collections.defaultdict(list)
    for r in pre:
        if board_ok(r["date"], r["board"]):
            day_map[r["date"]].append(r)
    out = {}
    for d, lst in day_map.items():
        lst.sort(key=lambda r: -r["gap"])
        lst = [r for r in lst if r["gap"] <= GAP_CAP][:TOPN]
        if not lst:
            continue
        prev_i = cal_pos.get(d, 1) - 1
        prev_d = cal[prev_i] if 0 <= prev_i < len(cal) else None
        temp = sent_map.get(prev_d)
        for r in lst:
            r["temp"] = temp
        out[d] = lst
    return out


# ─────────────────────────── 卖侧策略 ───────────────────────────

def pol_legacy(temp, dev20):
    return (0.03, 5, -0.05, True)          # pop, hold, stop, stop_deep_only


def pol_tcombo(temp, dev20):
    """h1h2_deep_timing 的温度分层卖侧（2026-11-26 版本）。"""
    if temp is not None and temp <= 40:
        return (0.02, 3, -0.03, False)
    if temp is not None and temp > 60:
        return (0.05, 5, -0.05, True)
    return (0.03, 5, -0.05, True)


OSC_POLICIES = {"legacy": pol_legacy, "tcombo": pol_tcombo}


def sim_exit_osc(kd, i, entry, dev20, temp, policy):
    pop, hold, stop, deep_only = policy(temp, dev20)
    dts, o, h, c = kd["d"], kd["o"], kd["h"], kd["c"]
    deep = dev20 < DEEP_DEV20
    for hold_i in range(1, hold + 1):
        j = i + hold_i
        if j >= len(dts):
            return dts[-1], float(c[-1]), "open_end", "close"
        if pop is not None and hold_i == 1 and h[j] >= entry * (1 + pop):
            px = max(entry * (1 + pop), float(o[j]))
            return dts[j], px, "pop_sell", "open"
        if (not deep_only or deep) and c[j] < entry * (1 + stop):
            return dts[j], float(c[j]), "sl5_deep", "close"
        if hold_i == hold:
            return dts[j], float(c[j]), "horizon_expired", "close"
    return dts[-1], float(c[-1]), "open_end", "close"


# ─────────────────────────── 防御池选股（PIT） ───────────────────────────

_DEF_CACHE = {}


def defensive_pool(D, cal, K, meta_codes, cfg_name, cal_pos):
    """返回该冰点日 D 可买的防御候选（按稳健排序），特征只用截至 D-1 收盘数据。"""
    key = (D, cfg_name)
    if key in _DEF_CACHE:
        return _DEF_CACHE[key]
    cfg = DEF_CFGS[cfg_name]
    iD = cal_pos.get(D)
    if iD is None or iD < 1:
        _DEF_CACHE[key] = []
        return []
    prev = cal[iD - 1]
    out = []
    for code in meta_codes:
        kd = K.get(code)
        if not kd:
            continue
        dts = kd["d"]
        idx = bisect.bisect_left(dts, prev)
        if idx >= len(dts) or dts[idx] != prev:
            continue  # 昨日停牌/无数据 → 不选
        need = DEF_VOL_WIN + 1
        if idx + 1 < max(need, 25):
            continue
        c = kd["c"]
        v = kd["v"]
        win = c[idx - (DEF_VOL_WIN - 1):idx + 1]      # 60 个收盘价
        if len(win) < DEF_VOL_WIN or len(win) < 25:
            continue
        rets = win[1:] / win[:-1] - 1.0
        std = float(np.std(rets, ddof=1))
        vol = std * math.sqrt(252.0) if std > 0 else None
        if vol is None:
            continue
        liq = float(np.mean(v[idx - 19:idx + 1] * 100.0 * c[idx - 19:idx + 1]))
        if liq < cfg["liq_min"]:
            continue
        ma5 = float(np.mean(c[idx - 4:idx + 1]))
        above = c[idx] > ma5
        if not above:
            continue
        if cfg["cross_up"]:
            if idx < 5:
                continue
            ma5_prev = float(np.mean(c[idx - 5:idx]))
            if not (c[idx - 1] <= ma5_prev):
                continue
        # D 日能否开盘买入：D 行必须存在且非涨停开盘
        if idx + 1 >= len(dts) or dts[idx + 1] != D:
            continue
        o_d = float(kd["o"][idx + 1])
        prev_close = float(c[idx])
        if o_d <= 0 or prev_close <= 0:
            continue
        if o_d / prev_close - 1.0 >= _limit_of(code) * 0.98:
            continue
        out.append({"code": code, "vol": vol, "liq": liq, "ma5_prev": ma5,
                    "close_prev": float(c[idx]), "entry": o_d,
                    "entry_i": idx + 1})
    if cfg["rank"] == "vol":
        out.sort(key=lambda x: (x["vol"], -x["liq"], x["code"]))
    else:
        out.sort(key=lambda x: (-x["liq"], x["vol"], x["code"]))
    _DEF_CACHE[key] = out
    return out


def _close_on(kd, D):
    i = bisect.bisect_left(kd["d"], D)
    if i < len(kd["d"]) and kd["d"][i] == D:
        return float(kd["c"][i])
    return None


def _open_on(kd, D):
    i = bisect.bisect_left(kd["d"], D)
    if i < len(kd["d"]) and kd["d"][i] == D:
        o = float(kd["o"][i])
        return o if o > 0 else None
    return None


def _ma5_on(kd, D):
    i = bisect.bisect_left(kd["d"], D)
    if i >= len(kd["d"]) or kd["d"][i] != D or i < 4:
        return None
    return float(np.mean(kd["c"][i - 4:i + 1]))


# ─────────────────────────── 资金队列回测 ───────────────────────────

def simulate(cal, K, comp, osc_day_map, mode, ice_thr, def_cfg, policy,
             def_slots=DEF_SLOTS, meta_codes=None, cal_pos=None):
    """mode: osc_only | combined | cash_ice。返回 metrics + trades + equity curve。"""
    sim_cal = [d for d in cal if d >= SIM_START]
    cash = CAPITAL
    positions = []            # {kind, code, alloc, entry, exit_d, exit_px, exit_kind, why, entry_date}
    trades = []
    equity = []
    skipped_budget = skipped_cash = 0
    prev_regime_ice = None

    def net_of(entry, px):
        return (px * (1 - FEE_SELL) - entry * (1 + FEE_BUY)) / entry * 100.0

    def close_position(p, exit_d, exit_px, why, exit_kind):
        ret = net_of(p["entry"], exit_px)
        trades.append({
            "kind": p["kind"], "code": p["code"], "entry_date": p["entry_date"],
            "exit_date": exit_d, "entry": p["entry"], "exit_px": exit_px,
            "alloc": p["alloc"], "ret_net": ret, "why": why,
            "hold_days": cal_pos[exit_d] - cal_pos[p["entry_date"]]
            if exit_d in cal_pos and p["entry_date"] in cal_pos else None,
        })
        return p["alloc"] * (1.0 + ret / 100.0)

    for dart in sim_cal:
        di = cal_pos.get(dart)
        prev_d = cal[di - 1] if di is not None and di >= 1 else None
        prev_comp = comp.get(prev_d) if prev_d else None
        is_ice = prev_comp is not None and prev_comp <= ice_thr

        # 1) 到期/已标记退出结算（close 退出 → 次日才可用；open 退出 → 当日可用）
        still = []
        for p in positions:
            if p["exit_d"] is not None and p["exit_d"] < dart:
                cash += close_position(p, p["exit_d"], p["exit_px"], p["why"], p["exit_kind"])
            elif p["exit_d"] == dart and p["exit_kind"] == "open":
                px = p["exit_px"]
                if px is None:
                    px = _open_on(K[p["code"]], dart) or p["entry"]
                cash += close_position(p, dart, px, p["why"], "open")
            else:
                still.append(p)
        positions = still

        # 2) 模式切换强平
        if mode in ("combined", "cash_ice") and is_ice:
            keep = []
            for p in positions:
                if p["kind"] == "osc":
                    px = _open_on(K[p["code"]], dart) or p["entry"]
                    cash += close_position(p, dart, px, "switch_to_ice_def" if mode == "combined"
                                           else "ice_cash", "open")
                else:
                    keep.append(p)
            positions = keep
        if mode == "combined" and not is_ice:
            keep = []
            for p in positions:
                if p["kind"] == "def":
                    px = _open_on(K[p["code"]], dart) or p["entry"]
                    cash += close_position(p, dart, px, "ice_exit_switch_osc", "open")
                else:
                    keep.append(p)
            positions = keep

        # 3) 开盘买入
        daily_remain = DAILY
        if mode == "osc_only" or (mode in ("combined", "cash_ice") and not is_ice):
            sigs = osc_day_map.get(dart, [])
            held_codes = {p["code"] for p in positions}
            for sig in sigs:
                code = sig["code"]
                if code in held_codes:
                    continue
                alloc = min(SINGLE, daily_remain, cash)
                if alloc < MIN_ALLOC:
                    if daily_remain < MIN_ALLOC:
                        skipped_budget += 1
                    else:
                        skipped_cash += 1
                    continue
                kd = K.get(code)
                if not kd:
                    continue
                exit_d, exit_px, why, ekind = sim_exit_osc(
                    kd, sig["_i"], sig["entry"], sig["dev20"], sig["temp"], policy)
                cash -= alloc
                daily_remain -= alloc
                positions.append({
                    "kind": "osc", "code": code, "alloc": alloc, "entry": sig["entry"],
                    "entry_date": dart, "exit_d": exit_d, "exit_px": exit_px,
                    "exit_kind": ekind, "why": why,
                })
                held_codes.add(code)
        elif mode == "combined" and is_ice:
            held_codes = {p["code"] for p in positions}
            def_positions = [p for p in positions if p["kind"] == "def"]
            free_slots = def_slots - len(def_positions)
            if free_slots > 0:
                pool = defensive_pool(dart, cal, K, meta_codes, def_cfg, cal_pos)
                for cand in pool:
                    if free_slots <= 0:
                        break
                    code = cand["code"]
                    if code in held_codes:
                        continue
                    alloc = min(SINGLE, daily_remain, cash)
                    if alloc < MIN_ALLOC:
                        if daily_remain < MIN_ALLOC:
                            skipped_budget += 1
                        else:
                            skipped_cash += 1
                        break
                    cash -= alloc
                    daily_remain -= alloc
                    positions.append({
                        "kind": "def", "code": code, "alloc": alloc, "entry": cand["entry"],
                        "entry_date": dart, "exit_d": None, "exit_px": None,
                        "exit_kind": None, "why": None,
                    })
                    held_codes.add(code)
                    free_slots -= 1

        # 4) 收盘：防御仓 5 日线破位 → 次日开盘卖
        if mode == "combined" and is_ice:
            for p in positions:
                if p["kind"] != "def":
                    continue
                kd = K.get(p["code"])
                if not kd:
                    continue
                cl = _close_on(kd, dart)
                ma5 = _ma5_on(kd, dart)
                if cl is not None and ma5 is not None and cl < ma5:
                    p["exit_d"] = cal[di + 1] if di + 1 < len(cal) else None
                    p["exit_px"] = None
                    p["exit_kind"] = "open"
                    p["why"] = "below_ma5"

        # 5) 日终权益（未平仓按收盘价 mark-to-market）
        mv = 0.0
        for p in positions:
            kd = K.get(p["code"])
            cl = _close_on(kd, dart) if kd else None
            if cl:
                mv += p["alloc"] * (cl / p["entry"]) * (1.0 - FEES_MTM)
            else:
                mv += p["alloc"]
        equity.append((dart, cash + mv, cash, mv))
        prev_regime_ice = is_ice

    # 结束时未平仓按最后收盘价估值并计入 trades（标记 open）
    last_d = sim_cal[-1]
    for p in positions:
        kd = K.get(p["code"])
        cl = _close_on(kd, last_d) if kd else None
        px = cl if cl else p["entry"]
        trades.append({
            "kind": p["kind"], "code": p["code"], "entry_date": p["entry_date"],
            "exit_date": None, "entry": p["entry"], "exit_px": px,
            "alloc": p["alloc"], "ret_net": net_of(p["entry"], px),
            "why": "open_end", "hold_days": None,
        })

    n = len(equity)
    final_eq = equity[-1][1] if n else CAPITAL
    years = n / 252.0
    ann = (final_eq / CAPITAL) ** (1.0 / years) - 1.0 if years > 0 and final_eq > 0 else -1.0
    peak, maxdd = -1.0, 0.0
    for _, eq, _, _ in equity:
        peak = max(peak, eq)
        if peak > 0:
            maxdd = max(maxdd, 1.0 - eq / peak)
    closed = [t for t in trades if t["why"] != "open_end"]
    osc_t = [t for t in closed if t["kind"] == "osc"]
    def_t = [t for t in closed if t["kind"] == "def"]
    def open_stats(ts):
        if not ts:
            return {}
        rets = [t["ret_net"] for t in ts]
        return {
            "n": len(ts), "mean_ret": statistics.mean(rets),
            "win_rate": sum(1 for r in rets if r > 0) / len(rets) * 100.0,
            "sum_pnl": sum(t["alloc"] * t["ret_net"] / 100.0 for t in ts),
            "avg_alloc": statistics.mean(t["alloc"] for t in ts),
        }
    return {
        "mode": mode, "ice_thr": ice_thr, "def_cfg": def_cfg, "policy": policy.__name__,
        "start": sim_cal[0] if sim_cal else None, "end": last_d if sim_cal else None,
        "final_equity": final_eq, "pnl_wan": (final_eq - CAPITAL) / 10000.0,
        "ann_pct": ann * 100.0, "maxdd_pct": maxdd * 100.0,
        "calmar": (ann * 100.0 / maxdd) if maxdd > 1e-9 else None,
        "n_trades": len(closed), "n_open_end": len(trades) - len(closed),
        "osc": open_stats(osc_t), "def": open_stats(def_t),
        "skipped_budget": skipped_budget, "skipped_cash": skipped_cash,
        "equity": equity, "trades": trades,
    }


# ─────────────────────────── 主流程 ───────────────────────────

def _r(x, nd=2):
    return None if x is None else round(float(x), nd)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    raw = json.loads(COMP_FP.read_text(encoding="utf-8"))
    comp = {d: v.get("comp") for d, v in raw.items() if isinstance(v, dict)}
    sent_map = {d: v.get("sent_ma") for d, v in raw.items() if isinstance(v, dict)}
    idx_rows = json.loads(IDX_FP.read_text(encoding="utf-8")).get("rows") or []
    cal = sorted(set(comp) | {r["date"] for r in idx_rows if r.get("date")})
    cal_pos = {d: i for i, d in enumerate(cal)}

    mod = _prescreen_mod()
    meta = mod.full_market_meta()
    board_map = mod.universe_board_map(full_market=True)
    meta_codes = sorted(c for c in meta if (KLINE / f"{c}.json").exists())
    print(f"universe meta {len(meta_codes)}")
    K = load_kline(meta_codes)
    print(f"kline loaded {len(K)}")

    osc_day_map = scan_osc(K, meta_codes, board_map, sent_map, cal)
    n_sig = sum(len(v) for v in osc_day_map.values())
    print(f"osc signals days={len(osc_day_map)} rows={n_sig} "
          f"range={min(osc_day_map)}..{max(osc_day_map)}")

    # 各臂
    arms = []
    # 参考：纯 OSC（两种卖侧）
    for pol_name in ("legacy", "tcombo"):
        r = simulate(cal, K, comp, osc_day_map, "osc_only", ICE_THR, None,
                     OSC_POLICIES[pol_name], meta_codes=meta_codes, cal_pos=cal_pos)
        arms.append((f"osc_only_{pol_name}", r))

    # 主口径 legacy：组合策略（多防御池）+ 冰点空仓对照
    for cfg_name in DEF_CFGS:
        r = simulate(cal, K, comp, osc_day_map, "combined", ICE_THR, cfg_name,
                     pol_legacy, meta_codes=meta_codes, cal_pos=cal_pos)
        arms.append((f"combined_{cfg_name}", r))
    r_cash = simulate(cal, K, comp, osc_day_map, "cash_ice", ICE_THR, None,
                      pol_legacy, meta_codes=meta_codes, cal_pos=cal_pos)
    arms.append(("cash_ice_legacy", r_cash))

    # 阈值敏感性（主防御池）
    for thr in (20.0, 30.0):
        r = simulate(cal, K, comp, osc_day_map, "combined", thr, "lowvol_liq1e8",
                     pol_legacy, meta_codes=meta_codes, cal_pos=cal_pos)
        arms.append((f"combined_lowvol_liq1e8@ice{int(thr)}", r))
    # 对照：极冰点只空仓不交易 / 极冰点高流动性稳健池
    r_cash20 = simulate(cal, K, comp, osc_day_map, "cash_ice", 20.0, None,
                        pol_legacy, meta_codes=meta_codes, cal_pos=cal_pos)
    arms.append(("cash_ice@ice20", r_cash20))
    r_cash30 = simulate(cal, K, comp, osc_day_map, "cash_ice", 30.0, None,
                        pol_legacy, meta_codes=meta_codes, cal_pos=cal_pos)
    arms.append(("cash_ice@ice30", r_cash30))
    r_comb20_liqtop = simulate(cal, K, comp, osc_day_map, "combined", 20.0, "liq_top",
                               pol_legacy, meta_codes=meta_codes, cal_pos=cal_pos)
    arms.append(("combined_liq_top@ice20", r_comb20_liqtop))
    r20 = simulate(cal, K, comp, osc_day_map, "osc_only", 20.0, None,
                   pol_legacy, meta_codes=meta_codes, cal_pos=cal_pos)
    arms.append(("osc_only_legacy@ice20ref", r20))
    # Tcombo 卖侧下的组合 vs 纯 OSC
    r_comb_tc = simulate(cal, K, comp, osc_day_map, "combined", ICE_THR, "lowvol_liq1e8",
                         pol_tcombo, meta_codes=meta_codes, cal_pos=cal_pos)
    arms.append(("combined_lowvol_liq1e8_tcombo", r_comb_tc))

    # 冰点 episode 明细
    episodes = []
    ice_days = []
    for i in range(1, len(cal)):
        d = cal[i]
        if d < SIM_START:
            continue
        p = comp.get(cal[i - 1])
        if p is not None and p <= ICE_THR:
            ice_days.append(d)
    cur = []
    for d in ice_days:
        if cur and cal_pos[d] != cal_pos[cur[-1]] + 1:
            episodes.append(cur)
            cur = []
        cur.append(d)
    if cur:
        episodes.append(cur)

    # 主臂 defensive trades & episode details
    primary = dict(arms)["combined_lowvol_liq1e8"]
    def_trades = [t for t in primary["trades"] if t["kind"] == "def"]
    ep_rows = []
    for k, ep in enumerate(episodes, 1):
        ep_def = [t for t in def_trades if t["entry_date"] in ep]
        ep_osc_base = [t for t in dict(arms)["osc_only_legacy"]["trades"]
                       if t["kind"] == "osc" and t["entry_date"] in ep]
        ep_rows.append({
            "episode": k, "start": ep[0], "end": ep[-1], "n_days": len(ep),
            "def_trades": len(ep_def),
            "def_pnl": sum(t["alloc"] * t["ret_net"] / 100.0 for t in ep_def),
            "def_mean_ret": (statistics.mean([t["ret_net"] for t in ep_def])
                             if ep_def else None),
            "osc_ice_trades": len(ep_osc_base),
            "osc_ice_pnl": sum(t["alloc"] * t["ret_net"] / 100.0 for t in ep_osc_base),
            "osc_ice_mean_ret": (statistics.mean([t["ret_net"] for t in ep_osc_base])
                                 if ep_osc_base else None),
        })

    # 归因：基线冰点日/极冰点日交易 vs 防御交易；极冰点空仓对照
    extreme_days = []
    for d in ice_days:
        i = cal_pos[d]
        p = comp.get(cal[i - 1]) if i >= 1 else None
        if p is not None and p <= 20.0:
            extreme_days.append(d)
    ice_set, ext_set = set(ice_days), set(extreme_days)
    base_trades_all = dict(arms)["osc_only_legacy"]["trades"]

    def _trade_stats(ts):
        if not ts:
            return {"n": 0, "mean_ret": None, "win_rate": None, "sum_pnl": 0.0}
        rets = [t["ret_net"] for t in ts]
        return {
            "n": len(ts), "mean_ret": statistics.mean(rets),
            "win_rate": sum(1 for r in rets if r > 0) / len(rets) * 100.0,
            "sum_pnl": sum(t["alloc"] * t["ret_net"] / 100.0 for t in ts),
        }

    base_t = dict(arms)
    attribution = {
        "baseline_ice25_osc_trades": _trade_stats(
            [t for t in base_trades_all if t["kind"] == "osc" and t["entry_date"] in ice_set]),
        "baseline_extreme20_osc_trades": _trade_stats(
            [t for t in base_trades_all if t["kind"] == "osc" and t["entry_date"] in ext_set]),
        "primary_def_trades": _trade_stats(def_trades),
        "delta_combined_primary_wan": primary["pnl_wan"] - base_t["osc_only_legacy"]["pnl_wan"],
        "delta_cash_ice25_wan": r_cash["pnl_wan"] - base_t["osc_only_legacy"]["pnl_wan"],
        "delta_combined_ice20_wan": base_t["combined_lowvol_liq1e8@ice20"]["pnl_wan"]
        - base_t["osc_only_legacy"]["pnl_wan"],
        "delta_cash_ice20_wan": r_cash20["pnl_wan"] - base_t["osc_only_legacy"]["pnl_wan"],
        "defensive_increment_over_cash_ice20_wan":
            base_t["combined_lowvol_liq1e8@ice20"]["pnl_wan"] - r_cash20["pnl_wan"],
        "skipped_cash": {k: base_t[k]["skipped_cash"] for k in (
            "osc_only_legacy", "combined_lowvol_liq1e8", "cash_ice@ice20")},
    }
    for k in ("baseline_ice25_osc_trades", "baseline_extreme20_osc_trades",
              "primary_def_trades"):
        attribution[k] = {kk: _r(vv) if isinstance(vv, float) else vv
                          for kk, vv in attribution[k].items()}
    attribution = {k: (_r(v) if isinstance(v, float) else v) for k, v in attribution.items()}

    summary = {
        "research_id": "OSC-ICE-DEFENSE-1",
        "date": "2026-12-25",
        "status": "RESEARCH_ONLY / NO_PRODUCTION_CHANGE",
        "question": "冰点期改独立防御持股策略（稳健票+站上5日线持有/破5日线卖），脱离冰点切回 OSC，是否显著提升盈利？",
        "design": {
            "capital": CAPITAL, "single_budget": SINGLE, "daily_budget": DAILY,
            "min_alloc": MIN_ALLOC, "gap_cap": GAP_CAP, "topn": TOPN,
            "board_top_n": BOARD_TOP_N, "fee_buy": FEE_BUY, "fee_sell": FEE_SELL,
            "sim_start": SIM_START,
            "ice_regime": "day D 的 ice 状态 = comp[D-1] <= ICE_THR（PIT）",
            "switch": "非冰点→冰点：开盘清 OSC 仓，改买防御池；冰点→非冰点：开盘清防御仓，切回 OSC",
            "defensive": {
                "pool": "20日日均成交额>=阈值（volume手*100*收盘价），60日年化波动率最低",
                "entry": "D-1 收盘站上 MA5（close>MA5），D 开盘买（排除涨停开盘/停牌）",
                "exit": "持有期内任一收盘 close<MA5 → 次日开盘卖；情绪脱离冰点 → 开盘卖",
                "slots": DEF_SLOTS,
            },
            "osc_sell_legacy": "pop+3%/SL5只深(dev20<-7%)/D+5（daily-open 近似，同 history_trades）",
            "osc_sell_tcombo": "h1h2_deep_timing 温度分层 pop/3日/-3% 等",
            "caveats": [
                "日线开盘入场近似，非 10:00 真实成交；legacy 卖侧非当前 Tcombo(-0.5%)。",
                "板块/元数据为当前口径（ST 剔除用当前名称），存在幸存者偏差。",
                "冰点 episode 共 %d 段 / %d 天，绝大多数持续 1~2 天，防御策略持仓窗口很短。"
                % (len(episodes), len(ice_days)),
            ],
        },
        "n_ice_days": len(ice_days), "n_ice_episodes": len(episodes),
        "n_extreme_days": len(extreme_days),
        "arms": {},
        "attribution": attribution,
        "episodes": ep_rows,
    }
    for name, r in arms:
        summary["arms"][name] = {
            k: (r[k] if k not in ("equity", "trades") else None)
            for k in r if k not in ("equity", "trades")
        }
        summary["arms"][name]["final_equity"] = _r(r["final_equity"])
        summary["arms"][name]["pnl_wan"] = _r(r["pnl_wan"])
        summary["arms"][name]["ann_pct"] = _r(r["ann_pct"])
        summary["arms"][name]["maxdd_pct"] = _r(r["maxdd_pct"])
        summary["arms"][name]["calmar"] = _r(r["calmar"])
        for sub in ("osc", "def"):
            if r[sub]:
                r[sub] = {k: _r(v) for k, v in r[sub].items()}
                summary["arms"][name][sub] = r[sub]

    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    # arms csv
    fields = ["arm", "final_equity", "pnl_wan", "ann_pct", "maxdd_pct", "calmar",
              "n_trades", "n_open_end", "skipped_budget", "skipped_cash",
              "osc_n", "osc_mean_ret", "osc_win_rate", "osc_sum_pnl", "osc_avg_alloc",
              "def_n", "def_mean_ret", "def_win_rate", "def_sum_pnl", "def_avg_alloc"]
    with (OUT / "arms.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for name, r in arms:
            row = {"arm": name, "final_equity": _r(r["final_equity"]),
                   "pnl_wan": _r(r["pnl_wan"]), "ann_pct": _r(r["ann_pct"]),
                   "maxdd_pct": _r(r["maxdd_pct"]), "calmar": _r(r["calmar"]),
                   "n_trades": r["n_trades"], "n_open_end": r["n_open_end"],
                   "skipped_budget": r["skipped_budget"], "skipped_cash": r["skipped_cash"]}
            for sub in ("osc", "def"):
                s = r[sub] or {}
                for k in ("n", "mean_ret", "win_rate", "sum_pnl", "avg_alloc"):
                    row[f"{sub}_{k}"] = _r(s.get(k))
            w.writerow(row)
    # defensive trades csv
    with (OUT / "defensive_trades.csv").open("w", encoding="utf-8-sig", newline="") as f:
        flds = ["episode", "entry_date", "exit_date", "code", "alloc", "entry", "exit_px",
                "ret_net", "why", "hold_days"]
        w = csv.DictWriter(f, fieldnames=flds)
        w.writeheader()
        ep_id = {}
        for k, ep in enumerate(episodes, 1):
            for d in ep:
                ep_id[d] = k
        for t in def_trades:
            w.writerow({**{k: t.get(k) for k in flds if k != "episode"},
                        "episode": ep_id.get(t["entry_date"])})
    with (OUT / "episodes.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(ep_rows[0]))
        w.writeheader()
        w.writerows(ep_rows)
    # equity primary csv
    with (OUT / "equity_primary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "osc_only_equity", "combined_equity", "cash_ice_equity"])
        e_osc = {d: eq for d, eq, _, _ in dict(arms)["osc_only_legacy"]["equity"]}
        e_comb = {d: eq for d, eq, _, _ in primary["equity"]}
        e_cash = {d: eq for d, eq, _, _ in r_cash["equity"]}
        for d in sorted(e_osc):
            w.writerow([d, _r(e_osc.get(d)), _r(e_comb.get(d)), _r(e_cash.get(d))])

    # 控制台摘要
    print(f"ice days={len(ice_days)} episodes={len(episodes)}")
    print(f"{'arm':<36}{'PnL万':>9}{'年化%':>8}{'回撤%':>7}{'Calmar':>8}"
          f"{'交易':>6}{'防御笔':>7}{'防御均%':>8}{'防御PnL':>9}")
    for name, r in arms:
        d = r["def"] or {}
        print(f"{name:<36}{r['pnl_wan']:>+9.1f}{r['ann_pct']:>+8.1f}{r['maxdd_pct']:>7.1f}"
              f"{(str(_r(r['calmar'], 1)) if r['calmar'] else '-'):>8}{r['n_trades']:>6}"
              f"{d.get('n', 0):>7}{(_r(d.get('mean_ret', 0), 2) if d else 0)!s:>8}"
              f"{(_r(d.get('sum_pnl', 0), 0) if d else 0)!s:>9}")
    print("\nepisodes:")
    for e in ep_rows:
        print(f"  #{e['episode']:2d} {e['start']}..{e['end']} ({e['n_days']}d) "
              f"def n={e['def_trades']:2d} mean={_r(e['def_mean_ret'])} pnl={_r(e['def_pnl'],0)} | "
              f"osc_ice n={e['osc_ice_trades']} mean={_r(e['osc_ice_mean_ret'])} "
              f"pnl={_r(e['osc_ice_pnl'],0)}")
    print("\nattribution:")
    print(json.dumps(attribution, ensure_ascii=False, indent=1))
    print("\ndefensive trades (primary):")
    for t in def_trades:
        print(f"  {t['entry_date']} {t['code']} alloc={t['alloc']:.0f} "
              f"ret={t['ret_net']:+.2f}% why={t['why']} exit={t['exit_date']}")


if __name__ == "__main__":
    main()
