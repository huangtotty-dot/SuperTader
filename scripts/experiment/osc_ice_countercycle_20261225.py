# -*- coding: utf-8 -*-
"""OSC-ICE-COUNTERCYCLE-1：综合情绪冰点/极冰点时限定「逆情绪周期」板块/个股 —— 历史只读检验。

owner 2026-12-25 修正后的“红利股”定义（不是股息红利）：
  1) 选股猎手「板块 × 情绪周期（顺/逆）表」中逆周期上涨、逆相关指数较高的板块；
  2) 给全市场个股按历史情绪周期变化打「逆周期」标签；
  3) 综合情绪处于冰点(<=25)/极冰点(<=20)时，把自动盘 OSC 的买入范围限定到这些板块/个股。

口径（与 gui._compute_sector_cycle 逐位对齐，已用 sector_cycle.json 复核）：
  · 情绪周期温度 = 0.5×sent_ma + 0.5×breadth_MA3（composite_temp.json 的 sent_ma / t2_ma）
  · dT(d) = 温度(d) − 温度(前一交易日)
  · 个股/板块超额收益 = 当日等权收益 − 全池等权收益(GUI mkt)
  · ex_corr = corr(超额收益, dT)，滚动窗口 120 个交易日（不足 60 日不给标签）
  · 逆 = ex_corr <= −0.20；强逆 = ex_corr <= −0.30；逆+上涨 = 逆 且 dT<0 日均超额 > 0
  · PIT：入场日 D 的标签只用截至 D-1 收盘的数据（窗口以 D-1 为终点）

两臂（只读研究，不改生产）：
  A. FILTER（限定原信号）：冰点日原 OSC top-4 内只保留“逆”标签（板块级/个股级），不补位。
  B. SWITCH（冰点日改买逆周期池）：等权买入截至 D-1 带“逆”标签的板块成分股 / 个股，
     沿用与历史交易相同的入场/出场口径，对比原 OSC 冰点日表现。

数据：history_trades.csv(日线近似, 2023-10~2026-11) + e1_trades.csv(30min, 2026-07~12) +
  t_io/cache/daily_kline/*.json + t_io/cache/tushare_mins/*_30min.json +
  t_io/index_regime/composite_temp.json + stock_hunter/watchlist_concept.json。
输出：t_io/validation/osc_ice_countercycle_1/{summary.json,filter_arms.csv,switch_arms.csv,tags_current.json}
"""
from __future__ import annotations

import bisect
import collections
import csv
import importlib.util
import json
import math
import os
import random
import statistics
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io" / "validation" / "osc_ice_countercycle_1"
HIST = ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1"
KLINE = ROOT / "t_io" / "cache" / "daily_kline"
COMP_FP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
WATCH_FP = ROOT / "stock_hunter" / "watchlist_concept.json"
CYCLE_FP = ROOT / "t_io" / "cache" / "sector_cycle.json"

FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
POP_PCT, STOP_PCT, DEEP_DEV20, HOLD_DAYS = 0.03, -0.05, -0.07, 5
E1_POP = -0.005
ICE_GROUPS = {"EXTREME_20": 20.0, "FORMAL_25": 25.0, "NEAR_30": 30.0}
WINDOW = 120
MIN_N = 60
INV_THR = -0.20
STRONG_INV_THR = -0.30
SEED = 20261225


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def net_np(b, s):
    return (s * (1 - FEE_SELL) - b * (1 + FEE_BUY)) / b * 100.0


# ─────────────────────────── 情绪周期 & 板块映射 ───────────────────────────

def load_comp():
    raw = json.loads(COMP_FP.read_text(encoding="utf-8"))
    official, cycle = {}, {}
    for d, row in raw.items():
        if not isinstance(row, dict):
            continue
        official[d] = _f(row.get("comp"))
        sm, t2 = _f(row.get("sent_ma")), _f(row.get("t2_ma"))
        cycle[d] = (0.5 * sm + 0.5 * t2) if (sm is not None and t2 is not None) else None
    return official, cycle


def load_board_map():
    merges = {"创新药": "医药", "中药": "医药", "有机硅": "化工",
              "煤化工": "化工", "冰雪经济": "大消费"}
    non_board = {"北交所", "央企"}
    raw = json.loads(WATCH_FP.read_text(encoding="utf-8"))
    out = {}
    for code, info in raw.items():
        if not (isinstance(info, dict) and str(code).isdigit()):
            continue
        cats = []
        for i in range(1, 10):
            c = str(info.get(f"category{i}", "") or "").strip()
            if c:
                cats.append(merges.get(c, c))
        if not cats:
            c0 = str(info.get("category", "") or "")
            cats = [merges.get(x.strip(), x.strip()) for x in c0.split("|") if x.strip()]
        cats = [c for c in cats if c not in non_board]
        out[str(code).zfill(6)] = cats[0] if cats else ""
    return out


# ─────────────────────────── 行情面板 ───────────────────────────

class Panel:
    def __init__(self):
        self.codes = []
        self.cal = []
        self.pos = {}
        self.O = self.H = self.L = self.C = self.R = None
        self.col = {}

    def load(self):
        files = os.listdir(KLINE)
        # 全部 A 股（含北交所 920xxx；排除 1xx/5xx ETF 基金），与 watchlist 板块表同口径
        codes = sorted({f[:6] for f in files if f.endswith(".json") and len(f[:6]) == 6
                        and f[:6].isdigit() and f[:1] not in "15"})
        self.codes = codes
        self.col = {c: j for j, c in enumerate(codes)}
        rows_by_code = {}
        dates = set()
        for c in codes:
            try:
                payload = json.loads((KLINE / f"{c}.json").read_text(encoding="utf-8")) or {}
                rows = [r for r in (payload.get("rows") or []) if r.get("date")]
            except Exception:
                continue
            rows.sort(key=lambda r: r["date"])
            if len(rows) < 30:
                continue
            rows_by_code[c] = rows
            dates.update(r["date"] for r in rows)
        # 研究只需 2023-06 起（composite_temp 始于 2023-07-26，首笔冰点交易 2023-12-21）
        self.cal = sorted(d for d in dates if d >= "2023-06-01")
        self.pos = {d: i for i, d in enumerate(self.cal)}
        T, N = len(self.cal), len(codes)
        self.O = np.full((T, N), np.nan, np.float32)
        self.H = np.full((T, N), np.nan, np.float32)
        self.L = np.full((T, N), np.nan, np.float32)
        self.C = np.full((T, N), np.nan, np.float32)
        self.R = np.full((T, N), np.nan, np.float32)
        for c, rows in rows_by_code.items():
            j = self.col[c]
            prev_c = None
            for r in rows:
                i = self.pos.get(r["date"])
                if i is None:
                    continue
                try:
                    o, h, l, cl = (float(r["open"]), float(r["high"]),
                                   float(r["low"]), float(r["close"]))
                except (TypeError, ValueError):
                    prev_c = None
                    continue
                self.O[i, j], self.H[i, j], self.L[i, j], self.C[i, j] = o, h, l, cl
                if prev_c is not None and prev_c > 0 and cl > 0:
                    self.R[i, j] = cl / prev_c - 1.0
                prev_c = cl
        return self


def build_board_panel(panel, board_map):
    boards = sorted({b for b in board_map.values() if b})
    T = len(panel.cal)
    B = np.full((T, len(boards)), np.nan, np.float32)
    members = {}
    for k, b in enumerate(boards):
        cols = [panel.col[c] for c, bb in board_map.items() if bb == b and c in panel.col]
        members[b] = cols
        if not cols:
            continue
        sub = panel.R[:, cols]
        cnt = np.sum(np.isfinite(sub), axis=1)
        with np.errstate(invalid="ignore"):
            mean = np.nanmean(sub, axis=1)
        B[:, k] = np.where(cnt >= 3, mean, np.nan)
    # 市场基准：与 GUI 一致 = 全部有板块归属的票等权
    mapped_cols = sorted({panel.col[c] for c, b in board_map.items() if b and c in panel.col})
    sub = panel.R[:, mapped_cols]
    cnt = np.sum(np.isfinite(sub), axis=1)
    with np.errstate(invalid="ignore"):
        mkt = np.nanmean(sub, axis=1)
    mkt = np.where(cnt >= 100, mkt, np.nan)
    return boards, B, members, mkt.astype(np.float64)


def build_dT(cal, cycle_comp):
    T = len(cal)
    c = np.full(T, np.nan)
    for i, d in enumerate(cal):
        v = cycle_comp.get(d)
        if v is not None:
            c[i] = v
    dT = np.full(T, np.nan)
    with np.errstate(invalid="ignore"):
        dT[1:] = c[1:] - c[:-1]
    return c, dT


# ─────────────────────────── 滚动顺/逆标签（PIT） ───────────────────────────

def roll_stats(excess, dT, end_idx, window=WINDOW, min_n=MIN_N):
    """以 end_idx 为终点（含）的滚动窗口，返回 (corr, t, n, up_on_down_mean, ndown)。"""
    lo = max(0, end_idx - window + 1)
    Rwin = excess[lo:end_idx + 1]
    X = dT[lo:end_idx + 1]
    valid_x = np.isfinite(X)
    if int(valid_x.sum()) < min_n:
        ncol = Rwin.shape[1]
        return (np.full(ncol, np.nan), np.full(ncol, np.nan), np.zeros(ncol),
                np.full(ncol, np.nan), np.zeros(ncol))
    Rv = Rwin[valid_x]
    Xv = X[valid_x].astype(np.float64)
    mask = np.isfinite(Rv)
    n = mask.sum(axis=0).astype(np.float64)
    Xm = Xv[:, None]
    sum_x = np.where(mask, Xm, 0.0).sum(axis=0)
    sum_y = np.where(mask, Rv, 0.0).sum(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        mx = sum_x / n
        my = sum_y / n
    dx = np.where(mask, Xm - mx, 0.0)
    dy = np.where(mask, Rv - my, 0.0)
    cov = (dx * dy).sum(axis=0)
    vx = (dx * dx).sum(axis=0)
    vy = (dy * dy).sum(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        corr = np.where((vx > 0) & (vy > 0) & (n >= min_n), cov / np.sqrt(vx * vy), np.nan)
        t = corr * np.sqrt((n - 2) / np.maximum(1e-12, 1 - corr * corr))
    down = mask & (Xv[:, None] < 0)
    nd = down.sum(axis=0).astype(np.float64)
    sd = np.where(down, Rv, 0.0).sum(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        up_on_down = np.where(nd >= 15, sd / np.maximum(nd, 1), np.nan)
    return corr, t, n, up_on_down, nd


def classify(corr):
    if corr is None or not math.isfinite(float(corr)):
        return "UNKNOWN"
    if corr >= 0.20:
        return "顺"
    if corr <= INV_THR:
        return "逆"
    return "中"


# ─────────────────────────── 交易数据 ───────────────────────────

def load_trades(name):
    rows = []
    with (HIST / name).open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("exit") == "open_end":
                continue
            x = {
                "date": r["date"], "code": r["code"].zfill(6), "board": r.get("board") or "",
                "dev20": _f(r.get("dev20")), "gap": _f(r.get("gap") or r.get("gap10")),
                "prev_comp": _f(r.get("prev_comp")), "ret_net": _f(r.get("ret_net")),
                "exit": r.get("exit") or "",
            }
            if x["ret_net"] is not None and x["prev_comp"] is not None:
                rows.append(x)
    return rows


# ─────────────────────────── 收益仿真 ───────────────────────────

def legacy_ret_vec(panel, cols, date):
    """向量化旧卖侧日线近似（与 history_trades.csv 同口径）；返回 np.array ret, np.array why。"""
    i = panel.pos.get(date)
    ncol = len(cols)
    ret = np.full(ncol, np.nan)
    why = np.empty(ncol, dtype=object)
    why[:] = None
    if i is None or i < 1 or i + HOLD_DAYS >= len(panel.cal) or ncol == 0:
        return ret, why
    cols = np.asarray(cols)
    O, H, L, C = panel.O, panel.H, panel.L, panel.C
    entry = O[i, cols].astype(np.float64)
    c_prev = C[i - 1, cols].astype(np.float64)
    c_i = C[i, cols].astype(np.float64)
    need = [O[i, cols], C[i - 1, cols], C[i, cols]]
    for hold in range(1, HOLD_DAYS + 1):
        need += [H[i + hold, cols], O[i + hold, cols], C[i + hold, cols]]
    valid = np.ones(ncol, dtype=bool)
    for arr in need:
        valid &= np.isfinite(arr)
    valid &= (entry > 0) & (c_prev > 0)
    limit = np.array([0.195 if panel.codes[c][:3] in ("300", "688") else
                      (0.295 if panel.codes[c][:1] in "48" or panel.codes[c][:3] == "920"
                       else 0.095) for c in cols])
    with np.errstate(divide="ignore", invalid="ignore"):
        chg = c_i / c_prev - 1.0
    o_i = O[i, cols].astype(np.float64)
    h_i = H[i, cols].astype(np.float64)
    l_i = L[i, cols].astype(np.float64)
    oneword = (o_i == h_i) & (o_i == l_i) & (chg >= limit)
    valid &= ~oneword
    deep = np.zeros(ncol, dtype=bool)
    if i >= 21:
        win = C[i - 20:i, cols].astype(np.float64)
        okw = np.isfinite(win).all(axis=0)
        with np.errstate(divide="ignore", invalid="ignore"):
            ma20 = win.mean(axis=0)
            deep = okw & (ma20 > 0) & (c_prev / ma20 - 1.0 < DEEP_DEV20)
    alive = valid.copy()
    for hold in range(1, HOLD_DAYS + 1):
        j = i + hold
        hj = H[j, cols].astype(np.float64)
        oj = O[j, cols].astype(np.float64)
        cj = C[j, cols].astype(np.float64)
        if hold == 1:
            pop = alive & (hj >= entry * (1 + POP_PCT))
            ret[pop] = net_np(entry[pop], np.maximum(entry[pop] * (1 + POP_PCT), oj[pop]))
            why[pop] = "pop_sell"
            alive &= ~pop
        sl = alive & deep & (cj < entry * (1 + STOP_PCT))
        ret[sl] = net_np(entry[sl], cj[sl])
        why[sl] = "sl5_deep"
        alive &= ~sl
        if hold == HOLD_DAYS:
            ret[alive] = net_np(entry[alive], cj[alive])
            why[alive] = "horizon_expired"
            alive[:] = False
    return ret, why


_BASE30 = None


def _load30_mod():
    global _BASE30
    if _BASE30 is None:
        spec = importlib.util.spec_from_file_location(
            "osc_sent_down_base", ROOT / "scripts" / "experiment" / "composite_temp_gate_e1.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _BASE30 = mod
    return _BASE30


def e1_ret_one(code, date, cal, later_cache):
    bars = _load30_mod()._load30(code)
    b0 = bars.get(date)
    if not b0 or b0.get("c1000") is None:
        return None
    entry = b0["c1000"]
    if entry <= 0:
        return None
    later = later_cache.get(date)
    if later is None:
        k = bisect.bisect_right(cal, date)
        later = cal[k:k + HOLD_DAYS]
        later_cache[date] = later
    if len(later) < HOLD_DAYS:
        return None
    b1 = bars.get(later[0])
    if not b1 or b1.get("c1000") is None:
        return None
    h1 = b1.get("h1000", b1["c1000"])
    if h1 >= entry * (1 + E1_POP):
        return net_np(entry, b1["c1000"]), "pop_sell"
    for hold in range(1, HOLD_DAYS + 1):
        close = (bars.get(later[hold - 1]) or {}).get("c1500")
        if close is None:
            return None
        if hold == HOLD_DAYS:
            return net_np(entry, close), "horizon_expired"
    return None


# ─────────────────────────── 统计工具 ───────────────────────────

def agg(rows):
    vals = [r["ret_net"] for r in rows]
    if not vals:
        return {"n": 0, "days": 0, "mean": None, "win": None, "median": None}
    return {
        "n": len(vals), "days": len({r["date"] for r in rows}),
        "mean": statistics.mean(vals), "median": statistics.median(vals),
        "win": sum(v > 0 for v in vals) / len(vals) * 100.0,
        "pop": sum(r.get("exit") == "pop_sell" for r in rows) / len(rows) * 100.0,
        "worst": min(vals),
    }


def daily_equal_weight_delta(base, kept, iterations=3000, seed=SEED):
    dates = sorted({r["date"] for r in base})
    bmap, kmap = collections.defaultdict(list), collections.defaultdict(list)
    for r in base:
        bmap[r["date"]].append(r["ret_net"])
    for r in kept:
        kmap[r["date"]].append(r["ret_net"])
    deltas = []
    for d in dates:
        b = statistics.mean(bmap[d])
        k = statistics.mean(kmap[d]) if kmap.get(d) else 0.0
        deltas.append(k - b)
    if not deltas:
        return None
    rng = random.Random(seed)
    boot = [statistics.mean(rng.choices(deltas, k=len(deltas))) for _ in range(iterations)]
    boot.sort()
    return {
        "observed_pp": statistics.mean(deltas),
        "ci95_low": boot[int(len(boot) * 0.025)],
        "ci95_high": boot[min(len(boot) - 1, int(len(boot) * 0.975))],
        "entry_days": len(dates), "iterations": len(boot),
    }


def paired_daily_bootstrap(base_rows, arm_rows, iterations=3000, seed=SEED):
    bmap, amap = collections.defaultdict(list), collections.defaultdict(list)
    for r in base_rows:
        bmap[r["date"]].append(r["ret_net"])
    for r in arm_rows:
        amap[r["date"]].append(r["ret_net"])
    dates = sorted(set(bmap) & set(amap))
    deltas = [statistics.mean(amap[d]) - statistics.mean(bmap[d]) for d in dates]
    if not deltas:
        return None
    rng = random.Random(seed)
    boot = [statistics.mean(rng.choices(deltas, k=len(deltas))) for _ in range(iterations)]
    boot.sort()
    return {
        "observed_pp": statistics.mean(deltas),
        "ci95_low": boot[int(len(boot) * 0.025)],
        "ci95_high": boot[min(len(boot) - 1, int(len(boot) * 0.975))],
        "n_days": len(dates), "iterations": len(boot),
    }


# ─────────────────────────── 主流程 ───────────────────────────

def _pct(x, nd=3):
    return None if x is None else round(float(x), nd)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    official, cycle = load_comp()
    board_map = load_board_map()
    panel = Panel().load()
    boards, B, board_members, mkt = build_board_panel(panel, board_map)
    c_cycle, dT = build_dT(panel.cal, cycle)
    excess_stock = panel.R.astype(np.float64) - mkt[:, None]
    excess_board = B.astype(np.float64) - mkt[:, None]
    hist = load_trades("history_trades.csv")
    e1 = load_trades("e1_trades.csv")

    # 每个入场日 D 的 PIT 标签（窗口截止 D-1）；加当前日（无交易记录也要出标签）
    D_CUR = "2026-12-25"
    tag_dates = sorted({r["date"] for r in hist + e1} | {D_CUR})
    board_tags = {}  # date -> {board: dict}
    stock_stats = {}  # date -> (corr np, up np, n np)
    for D in tag_dates:
        iD = panel.pos.get(D)
        if iD is None or iD < 1:
            continue
        end_idx = iD - 1
        bc, bt, bn, bup, bnd = roll_stats(excess_board, dT, end_idx)
        board_tags[D] = {
            boards[k]: {
                "corr": float(bc[k]) if math.isfinite(bc[k]) else None,
                "t": float(bt[k]) if math.isfinite(bt[k]) else None,
                "n": int(bn[k]),
                "up_on_down": float(bup[k]) if math.isfinite(bup[k]) else None,
                "cls": classify(bc[k]),
            } for k in range(len(boards))
        }
        sc, st, sn, sup, snd = roll_stats(excess_stock, dT, end_idx)
        stock_stats[D] = {"corr": sc, "up": sup, "n": sn}

    def board_tag(D, board, mode="inv"):
        t = (board_tags.get(D) or {}).get(board)
        if not t or t["cls"] == "UNKNOWN":
            return False
        if mode == "inv":
            return t["corr"] <= INV_THR
        if mode == "inv_up":
            return t["corr"] <= INV_THR and (t["up_on_down"] is not None and t["up_on_down"] > 0)
        if mode == "inv_strong":
            return t["corr"] <= STRONG_INV_THR
        if mode == "顺":
            return t["cls"] == "顺"
        if mode == "not_shun":
            return t["cls"] != "顺"
        return False

    def stock_tag_vec(D, code, mode="inv"):
        st = stock_stats.get(D)
        if not st or code not in panel.col:
            return False, None, None
        j = panel.col[code]
        corr = float(st["corr"][j]) if math.isfinite(st["corr"][j]) else None
        up = float(st["up"][j]) if math.isfinite(st["up"][j]) else None
        n = int(st["n"][j])
        if corr is None or n < MIN_N:
            return False, corr, up
        if mode == "inv":
            return corr <= INV_THR, corr, up
        if mode == "inv_up":
            return corr <= INV_THR and (up is not None and up > 0), corr, up
        if mode == "inv_strong":
            return corr <= STRONG_INV_THR, corr, up
        if mode == "顺":
            return corr >= 0.20, corr, up
        return False, corr, up

    # ───────────── 过滤臂 ─────────────
    FILTER_DEFS = ("board_inv", "board_inv_up", "board_inv_strong",
                   "stock_inv", "stock_inv_up", "stock_inv_strong", "board_not_shun")

    def tag_flags(D, code):
        b = board_map.get(code, "")
        inv_b = board_tag(D, b, "inv")
        inv_bup = board_tag(D, b, "inv_up")
        inv_bs = board_tag(D, b, "inv_strong")
        not_shun = board_tag(D, b, "not_shun")
        s_inv, _, _ = stock_tag_vec(D, code, "inv")
        s_invup, _, _ = stock_tag_vec(D, code, "inv_up")
        s_invs, _, _ = stock_tag_vec(D, code, "inv_strong")
        return {
            "board_inv": inv_b, "board_inv_up": inv_bup, "board_inv_strong": inv_bs,
            "stock_inv": s_inv, "stock_inv_up": s_invup, "stock_inv_strong": s_invs,
            "board_not_shun": not_shun,
            "board_cls": (board_tags.get(D, {}).get(b, {}) or {}).get("cls", "UNKNOWN"),
        }

    def filter_arm(trades, cap):
        base = [r for r in trades if r["prev_comp"] <= cap]
        if not base:
            return None
        flags = {id(r): tag_flags(r["date"], r["code"]) for r in base}
        out = {"base_n": len(base), "base": agg(base), "defs": {},
               "by_board_cls": {}, "by_stock_cls": {}}
        for cls in ("逆", "中", "顺", "UNKNOWN"):
            sub = [r for r in base if flags[id(r)]["board_cls"] == cls]
            out["by_board_cls"][cls] = agg(sub)
        for cls in ("逆", "中", "顺", "UNKNOWN"):
            sub = []
            for r in base:
                corr = None
                st = stock_stats.get(r["date"])
                if st and r["code"] in panel.col:
                    j = panel.col[r["code"]]
                    if math.isfinite(st["corr"][j]) and st["n"][j] >= MIN_N:
                        corr = float(st["corr"][j])
                is_cls = "UNKNOWN" if corr is None else ("顺" if corr >= 0.20 else
                                                          ("逆" if corr <= INV_THR else "中"))
                if is_cls == cls:
                    sub.append(r)
            out["by_stock_cls"][cls] = agg(sub)
        for name in FILTER_DEFS:
            kept = [r for r in base if flags[id(r)][name]]
            removed = [r for r in base if not flags[id(r)][name]]
            delta = daily_equal_weight_delta(base, kept)
            ka = agg(kept)
            sufficient = ka["n"] >= 30 and ka["days"] >= 15
            if not kept:
                verdict = "INSUFFICIENT_SAMPLE"
            elif sufficient and delta and delta["observed_pp"] > 0 and delta["ci95_low"] > 0 \
                    and ka["mean"] > out["base"]["mean"]:
                verdict = "HISTORICAL_SUPPORT_SHADOW_ONLY"
            elif sufficient and delta and delta["observed_pp"] > 0:
                verdict = "DIRECTION_ONLY_NOT_CONFIRMED"
            elif sufficient:
                verdict = "NOT_IMPROVED"
            else:
                verdict = "INSUFFICIENT_SAMPLE"
            out["defs"][name] = {
                "kept": ka, "removed": agg(removed),
                "no_trade_days": len({r["date"] for r in base}) - ka["days"],
                "daily_delta_vs_baseline": delta, "verdict": verdict,
            }
        return out

    # ───────────── 切换臂 ─────────────
    BASKETS = ("board_inv_ew", "board_inv_up_ew", "board_inv_strong_ew",
               "stock_inv_ew", "stock_inv_up_ew", "stock_inv_strong_ew",
               "market_ew")

    def basket_cols(D, name):
        if name == "market_ew":
            return sorted(panel.col.values())
        if name.startswith("board_"):
            mode = {"board_inv_ew": "inv", "board_inv_up_ew": "inv_up",
                    "board_inv_strong_ew": "inv_strong"}[name]
            cols = []
            for b in boards:
                if board_tag(D, b, mode):
                    cols.extend(board_members.get(b, []))
            return sorted(set(cols))
        mode = {"stock_inv_ew": "inv", "stock_inv_up_ew": "inv_up",
                "stock_inv_strong_ew": "inv_strong"}[name]
        st = stock_stats.get(D)
        if not st:
            return []
        ok = (np.isfinite(st["corr"]) & (st["n"] >= MIN_N))
        if mode == "inv":
            ok &= st["corr"] <= INV_THR
        elif mode == "inv_up":
            ok &= (st["corr"] <= INV_THR) & np.isfinite(st["up"]) & (st["up"] > 0)
        elif mode == "inv_strong":
            ok &= st["corr"] <= STRONG_INV_THR
        return np.where(ok)[0].tolist()

    def switch_arm_legacy(trades, cap):
        base = [r for r in trades if r["prev_comp"] <= cap]
        if not base:
            return None
        dates = sorted({r["date"] for r in base})
        base_by_day = collections.defaultdict(list)
        for r in base:
            base_by_day[r["date"]].append(r)
        day_rows = collections.defaultdict(list)
        coverage = collections.defaultdict(dict)
        for d in dates:
            for name in BASKETS:
                cols = basket_cols(d, name)
                ret, why = legacy_ret_vec(panel, cols, d)
                ok = 0
                for k in range(len(cols)):
                    if not math.isfinite(ret[k]):
                        continue
                    ok += 1
                    day_rows[name].append({
                        "date": d, "code": panel.codes[cols[k]],
                        "ret_net": float(ret[k]), "exit": why[k] or ""})
                coverage[name][d] = ok
        out = {"n_days": len(dates), "base_daily_mean": statistics.mean(
            [statistics.mean([r["ret_net"] for r in base_by_day[d]]) for d in dates]),
            "base_trade": agg(base), "baskets": {}}
        for name in BASKETS:
            rows = day_rows[name]
            if not rows:
                continue
            dmap = collections.defaultdict(list)
            for r in rows:
                dmap[r["date"]].append(r["ret_net"])
            paired = paired_daily_bootstrap(base, rows)
            out["baskets"][name] = {
                "constituent_trade": agg(rows),
                "avg_constituents_per_day": statistics.mean(
                    [coverage[name].get(d, 0) for d in dates]),
                "days_covered": len(dmap),
                "daily_equal_weight_mean": statistics.mean(
                    [statistics.mean(v) for v in dmap.values()]),
                "daily_minus_osc_baseline": paired,
                "per_day": {d: {"osc_mean": statistics.mean([r["ret_net"] for r in base_by_day[d]]),
                                "basket_mean": statistics.mean(dmap[d]),
                                "n": len(dmap[d])} for d in dates if d in dmap},
            }
        return out

    def switch_arm_e1(trades, cap):
        base = [r for r in trades if r["prev_comp"] <= cap]
        if not base:
            return None
        dates = sorted({r["date"] for r in base})
        base_by_day = collections.defaultdict(list)
        for r in base:
            base_by_day[r["date"]].append(r)
        later_cache = {}
        day_rows = collections.defaultdict(list)
        coverage = collections.defaultdict(dict)
        names = ("board_inv_ew", "board_inv_up_ew", "board_inv_strong_ew",
                 "stock_inv_ew", "stock_inv_up_ew", "stock_inv_strong_ew")
        for d in dates:
            for name in names:
                cols = basket_cols(d, name)
                ok = 0
                for col in cols:
                    code = panel.codes[col]
                    res = e1_ret_one(code, d, panel.cal, later_cache)
                    if res is None:
                        continue
                    ok += 1
                    day_rows[name].append({"date": d, "code": code,
                                           "ret_net": res[0], "exit": res[1]})
                coverage[name][d] = ok
        out = {"n_days": len(dates), "base_daily_mean": statistics.mean(
            [statistics.mean([r["ret_net"] for r in base_by_day[d]]) for d in dates]),
            "base_trade": agg(base), "baskets": {}}
        for name in names:
            rows = day_rows[name]
            if not rows:
                continue
            dmap = collections.defaultdict(list)
            for r in rows:
                dmap[r["date"]].append(r["ret_net"])
            out["baskets"][name] = {
                "constituent_trade": agg(rows),
                "avg_constituents_per_day": statistics.mean(
                    [coverage[name].get(d, 0) for d in dates]),
                "days_covered": len(dmap),
                "daily_equal_weight_mean": statistics.mean(
                    [statistics.mean(v) for v in dmap.values()]),
                "daily_minus_osc_baseline": paired_daily_bootstrap(base, rows),
            }
        return out

    summary = {
        "research_id": "OSC-ICE-COUNTERCYCLE-1",
        "date": "2026-12-25",
        "status": "RESEARCH_ONLY / NO_PRODUCTION_CHANGE",
        "question": "综合情绪冰点/极冰点时，把自动盘 OSC 的买入限定在逆情绪周期板块/个股上，历史盈利是否改善？",
        "tagging": {
            "temperature": "情绪周期温度 = 0.5×sent_ma + 0.5×breadth_MA3（与 gui._compute_sector_cycle 对齐）",
            "dT": "温度(d) − 温度(前一交易日)",
            "excess": "个股/板块等权日收益 − 全池等权日收益(GUI mkt)",
            "ex_corr": f"corr(超额收益, dT)，滚动 {WINDOW} 交易日，最少 {MIN_N} 日",
            "inv": f"ex_corr <= {INV_THR}（强逆 <= {STRONG_INV_THR}；逆+上涨 = 逆 且 dT<0 日均超额>0）",
            "pit": "入场日 D 的标签窗口只到 D-1 收盘；不用 D 日及以后数据",
            "caveat": "板块归属用当前 watchlist_concept 主板块（含幸存者/当前口径偏差）；"
                      "日线缓存起点 2023-09-06，2023 年末的 120 日窗口不满(按 >=60 日可用)",
        },
        "filter_arm": {},
        "switch_arm": {},
        "current_state": {},
    }

    # 冰点入场日当天的情绪变化（用于解释：冰点读数出现在 D-1，D 日往往已开始反弹）
    diag = {}
    for ds_name, rows in (("daily_legacy", hist), ("e1_current", e1)):
        diag[ds_name] = {}
        for gname, cap in ICE_GROUPS.items():
            base = [r for r in rows if r["prev_comp"] <= cap]
            dates = sorted({r["date"] for r in base})
            dts, official_chg = [], []
            for d in dates:
                i = panel.pos.get(d)
                if i is not None and i >= 1:
                    if math.isfinite(dT[i]):
                        dts.append(float(dT[i]))
                    a, b = official.get(panel.cal[i]), official.get(panel.cal[i - 1])
                    if a is not None and b is not None:
                        official_chg.append(a - b)
            if not dates:
                continue
            diag[ds_name][gname] = {
                "n_days": len(dates),
                "mean_dT_entry_day": _pct(statistics.mean(dts)) if dts else None,
                "pct_dT_positive": _pct(sum(1 for x in dts if x > 0) / len(dts) * 100, 1) if dts else None,
                "mean_official_comp_change_entry_day": (
                    _pct(statistics.mean(official_chg)) if official_chg else None),
                "pct_official_comp_up_entry_day": (
                    _pct(sum(1 for x in official_chg if x > 0) / len(official_chg) * 100, 1)
                    if official_chg else None),
            }
    summary["ice_day_sentiment_diag"] = diag

    # 过滤臂
    filter_rows = []
    for ds_name, rows in (("daily_legacy", hist), ("e1_current", e1)):
        summary["filter_arm"][ds_name] = {}
        for gname, cap in ICE_GROUPS.items():
            res = filter_arm(rows, cap)
            if res is None:
                continue
            summary["filter_arm"][ds_name][gname] = res
            for name, v in res["defs"].items():
                dd = v["daily_delta_vs_baseline"] or {}
                filter_rows.append({
                    "dataset": ds_name, "ice_group": gname, "tag_def": name,
                    "base_n": res["base_n"], "base_days": res["base"]["days"],
                    "base_mean": _pct(res["base"]["mean"]), "base_win": _pct(res["base"]["win"]),
                    "kept_n": v["kept"]["n"], "kept_days": v["kept"]["days"],
                    "kept_mean": _pct(v["kept"]["mean"]), "kept_win": _pct(v["kept"]["win"]),
                    "removed_n": v["removed"]["n"], "removed_mean": _pct(v["removed"]["mean"]),
                    "no_trade_days": v["no_trade_days"],
                    "daily_delta_pp": _pct(dd.get("observed_pp")),
                    "daily_ci95_low": _pct(dd.get("ci95_low")),
                    "daily_ci95_high": _pct(dd.get("ci95_high")),
                    "verdict": v["verdict"],
                })

    # 切换臂
    for ds_name, fn in (
            ("daily_legacy", lambda cap: switch_arm_legacy(hist, cap)),
            ("e1_current", lambda cap: switch_arm_e1(e1, cap)),
    ):
        summary["switch_arm"][ds_name] = {}
        for gname, cap in ICE_GROUPS.items():
            res = fn(cap)
            if res is None:
                continue
            summary["switch_arm"][ds_name][gname] = res

    switch_rows = []
    for ds_name, grp in summary["switch_arm"].items():
        for gname, res in grp.items():
            for bname, v in res["baskets"].items():
                pd = v.pop("per_day", None)
                if pd:
                    for d, x in sorted(pd.items()):
                        switch_rows.append({
                            "dataset": ds_name, "ice_group": gname, "basket": bname, "date": d,
                            "osc_mean": _pct(x["osc_mean"]),
                            "basket_mean": _pct(x["basket_mean"]),
                            "n_constituents": x["n"],
                        })
                dd = v["daily_minus_osc_baseline"] or {}
                switch_rows.append({
                    "dataset": ds_name, "ice_group": gname, "basket": bname, "date": "SUMMARY",
                    "osc_mean": _pct(res["base_daily_mean"]),
                    "basket_mean": _pct(v["daily_equal_weight_mean"]),
                    "n_constituents": _pct(v["avg_constituents_per_day"], 1),
                    "daily_delta_pp": _pct(dd.get("observed_pp")),
                    "daily_ci95_low": _pct(dd.get("ci95_low")),
                    "daily_ci95_high": _pct(dd.get("ci95_high")),
                    "n_days": dd.get("n_days"),
                    "constituent_n": v["constituent_trade"]["n"],
                    "constituent_mean": _pct(v["constituent_trade"]["mean"]),
                    "constituent_win": _pct(v["constituent_trade"]["win"]),
                })

    # ───────────── 当前状态（2026-12-25，窗口截至 12-24，与 GUI cache 同一窗口） ─────────────
    D_cur = D_CUR
    cur_boards = []
    for b in sorted(board_tags.get(D_cur, {})):
        t = board_tags[D_cur][b]
        cur_boards.append({"board": b, **t})
    cur_boards.sort(key=lambda x: (x["corr"] is None, x["corr"] if x["corr"] is not None else 0))
    picks = []
    try:
        dec = json.loads((ROOT / "t_io" / "state" / "weak_strong_book" /
                          "decision_2026-12-25.json").read_text(encoding="utf-8"))
        for s in (dec.get("picks") or []):
            code = str(s.get("code") or "").zfill(6)
            b = board_map.get(code, "")
            bt = (board_tags.get(D_cur) or {}).get(b)
            is_inv, corr, up = stock_tag_vec(D_cur, code, "inv")
            picks.append({
                "code": code, "name": s.get("name"), "gap": _f(s.get("gap")),
                "board": b,
                "board_cls": (bt or {}).get("cls"),
                "board_ex_corr": (bt or {}).get("corr"),
                "board_t": (bt or {}).get("t"),
                "stock_ex_corr": _pct(corr), "stock_up_on_down": _pct(up),
                "stock_is_inv": bool(is_inv),
                "board_is_inv": bool(bt and bt.get("corr") is not None and bt["corr"] <= INV_THR),
            })
    except Exception as exc:
        picks = [{"error": str(exc)}]
    # 与 GUI 缓存对照（同一窗口应一致）
    gui_cache = {}
    try:
        gc = json.loads(CYCLE_FP.read_text(encoding="utf-8"))
        gui_cache = {r["board"]: {"ex_corr": r.get("ex_corr"), "cls": r.get("cls"),
                                  "t": r.get("t")} for r in (gc.get("rows") or [])}
    except Exception:
        pass
    # 全市场个股当前 PIT 标签（截至 2026-12-24 收盘，供后续限定选股/展示用）
    stock_tags_cur = []
    st_cur = stock_stats.get(D_cur)
    if st_cur:
        for j, c in enumerate(panel.codes):
            corr = float(st_cur["corr"][j]) if math.isfinite(st_cur["corr"][j]) else None
            up = float(st_cur["up"][j]) if math.isfinite(st_cur["up"][j]) else None
            n = int(st_cur["n"][j])
            cls = classify(corr) if n >= MIN_N else "UNKNOWN"
            stock_tags_cur.append({
                "code": c, "board": board_map.get(c, ""),
                "ex_corr": _pct(corr), "up_on_down": _pct(up), "n": n, "cls": cls,
                "is_inv": bool(n >= MIN_N and corr is not None and corr <= INV_THR),
                "is_inv_up": bool(n >= MIN_N and corr is not None and corr <= INV_THR
                                  and up is not None and up > 0),
            })
        stock_tags_cur.sort(key=lambda x: (x["ex_corr"] is None,
                                           x["ex_corr"] if x["ex_corr"] is not None else 0))
    (OUT / "stock_tags_current.json").write_text(json.dumps({
        "as_of": "2026-12-24", "entry_date_for": D_cur, "window": WINDOW,
        "min_n": MIN_N, "inv_threshold": INV_THR,
        "cls_counts": dict(collections.Counter(x["cls"] for x in stock_tags_cur)),
        "inv_boards": [x["board"] for x in cur_boards if x["cls"] == "逆"],
        "stocks": stock_tags_cur,
    }, ensure_ascii=False), encoding="utf-8")
    summary["current_state"] = {
        "entry_date": D_cur,
        "prev_comp_2026-12-24": official.get("2026-12-24"),
        "comp_2026-12-25": official.get("2026-12-25"),
        "ice_band_at_entry": ("FORMAL_25" if (official.get("2026-12-24") or 100) <= 25 else "NONE"),
        "boards": cur_boards,
        "gui_cache_match": {
            b: {"ours_ex_corr": next((x["corr"] for x in cur_boards if x["board"] == b), None),
                "gui_ex_corr": gui_cache.get(b, {}).get("ex_corr"),
                "gui_cls": gui_cache.get(b, {}).get("cls")}
            for b in sorted(gui_cache)},
        "osc_picks": picks,
        "stock_tags_counts": dict(collections.Counter(x["cls"] for x in stock_tags_cur)),
    }

    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    with (OUT / "filter_arms.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(filter_rows[0]))
        w.writeheader()
        w.writerows(filter_rows)
    with (OUT / "switch_arms.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["dataset", "ice_group", "basket", "date", "osc_mean", "basket_mean",
                  "n_constituents", "daily_delta_pp", "daily_ci95_low", "daily_ci95_high",
                  "n_days", "constituent_n", "constituent_mean", "constituent_win"]
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(switch_rows)
    (OUT / "tags_current.json").write_text(json.dumps(
        {"date": D_cur, "boards": cur_boards}, ensure_ascii=False, indent=2), encoding="utf-8")

    # 控制台摘要
    print("=== FILTER ===")
    for r in filter_rows:
        if r["ice_group"] in ("FORMAL_25", "EXTREME_20") and r["tag_def"] in (
                "board_inv", "stock_inv", "board_inv_strong", "board_not_shun"):
            print(f"{r['dataset']:12s} {r['ice_group']:10s} {r['tag_def']:15s} "
                  f"base n={r['base_n']:3d} mean={r['base_mean']:+.2f} | "
                  f"kept n={r['kept_n']:3d} d={r['kept_days']:2d} mean={r['kept_mean']} "
                  f"delta/day={r['daily_delta_pp']} [{r['daily_ci95_low']},{r['daily_ci95_high']}] "
                  f"{r['verdict']}")
    print("\n=== BY BOARD TAG (FORMAL_25) ===")
    for ds in ("daily_legacy", "e1_current"):
        res = summary["filter_arm"][ds].get("FORMAL_25")
        if res:
            print(ds, "board:", {k: (v["n"], _pct(v["mean"]), _pct(v["win"]))
                                 for k, v in res["by_board_cls"].items()})
            print(ds, "stock:", {k: (v["n"], _pct(v["mean"]), _pct(v["win"]))
                                 for k, v in res["by_stock_cls"].items()})
    print("\n=== SWITCH ===")
    for ds, grp in summary["switch_arm"].items():
        for gname in ("FORMAL_25", "EXTREME_20"):
            res = grp.get(gname)
            if not res:
                continue
            print(f"{ds} {gname} base_daily={res['base_daily_mean']:+.3f}% "
                  f"(n={res['base_trade']['n']}, 均价 {res['base_trade']['mean']:+.3f}%)")
            for b, v in res["baskets"].items():
                dd = v["daily_minus_osc_baseline"] or {}
                print(f"  {b:20s} day={v['daily_equal_weight_mean']:+.3f}% "
                      f"delta={dd.get('observed_pp', 0):+.3f}pp "
                      f"[{dd.get('ci95_low', 0):+.3f},{dd.get('ci95_high', 0):+.3f}] "
                      f"n={v['constituent_trade']['n']:6d} 每日常数={v['avg_constituents_per_day']:.0f}")
    print("\n=== ICE-DAY SENTIMENT DIAG ===")
    for ds, g in diag.items():
        for gn in ("FORMAL_25", "EXTREME_20"):
            if gn in g:
                print(ds, gn, g[gn])
    print("\n=== CURRENT 2026-12-25 ===")
    print("prev_comp 12-24:", official.get("2026-12-24"), "comp 12-25:", official.get("2026-12-25"))
    inv_now = [x["board"] for x in cur_boards if x["cls"] == "逆"]
    print("inv boards:", inv_now)
    print("stock tag counts:", summary["current_state"]["stock_tags_counts"])
    print("picks:", json.dumps(picks, ensure_ascii=False))
    mism = [(b, v) for b, v in summary["current_state"]["gui_cache_match"].items()
            if v["ours_ex_corr"] is not None and v["gui_ex_corr"] is not None
            and abs(v["ours_ex_corr"] - v["gui_ex_corr"]) > 0.005]
    print("gui cache mismatch boards:", mism[:5], "count", len(mism))


if __name__ == "__main__":
    main()
