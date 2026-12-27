# -*- coding: utf-8 -*-
"""OSC-ICE-DEFENSE-2：冰点/极冰点「硬核防御股持股」策略系统探索 —— 历史只读研究。

owner 2026-12-25：「继续探索冰点/极冰点对防御板块如何做策略；原则上选择比较硬核的防御股，采取持股方式」。

第一部分 事件研究（等权、费后、按入场日）：
  事件：冰点日（D-1 comp<=25）全部 36 天 / 22 段起点；极冰点（<=20）9 天 / 6 段起点；
       另加近冰点<=30 全部日（敏感性）。
  硬核防御池（PIT 选择，成员口径见下）：
    · 红利低波50(930740)/红利低波100(930955)/中证红利(000922)/上证红利(000015) 成分
      —— 取 60 日波动率最低 4 只（或全池等权）；
    · PIT 年度股息率 >=4% 中低波前 4（high_div4_lowvol4）；
    · PIT 年度股息率 >=3% 中股息率前 4（high_div3_dy4）；
    · 申万硬核防御行业（银行/煤炭/石油/电力公用/交运/运营商/食品饮料/家电）低波前4/全池；
    · 对照（非防御）：全市场 20 日成交额最大 4 只（all_liq/liq4）、低波高流动性4只。
  持股规则（D 开盘买，退出价开盘/末日收盘，扣双边费）：
    ice_exit(comp>25 次日开盘)、comp30/comp35/comp40、sent40/sent50、fixed3/5/10/20、
    ma5(收盘破 MA5 次日开盘卖)、ice_or_ma5；记录持有期、最大不利偏移(MAE)、市场等权基准。
第二部分 资金队列组合回测（本金 33 万 / 单票 10 万 / 日预算 40 万，与 OSC 同一账本）：
  纯 OSC vs 冰点段切硬核防御持股（多种退出/门槛）vs 冰点空仓对照。

只读研究，不改生产。输出 t_io/validation/osc_ice_defense_2/{summary.json,event_summary.csv,
event_detail.csv,arms.csv,defensive_trades.csv,equity.csv,run.log}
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
OUT = ROOT / "t_io" / "validation" / "osc_ice_defense_2"
KLINE = ROOT / "t_io" / "cache" / "daily_kline"
COMP_FP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
IDX_FP = KLINE / "index_sh000300.json"
IND_FP = ROOT / "t_io" / "rotation" / "industry_map.csv"

CAPITAL, SINGLE, DAILY, MIN_ALLOC = 330218.75, 100000.0, 400000.0, 20000.0
GAP_CAP, BOARD_TOP_N, TOPN, LU_PCT = 0.08, 5, 4, 0.095
FEE_BUY, FEE_SELL = 0.0000954, 0.0005954
FEES_MTM = FEE_BUY + FEE_SELL
DEEP_DEV20 = -0.07
SIM_START = "2023-10-12"
DEF_SLOTS = 4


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


# ─────────────────────────── 数据 ───────────────────────────

def load_kline(codes):
    K = {}
    for code in codes:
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
            "o": np.array([float(r["open"]) for r in rows]),
            "h": np.array([float(r["high"]) for r in rows]),
            "l": np.array([float(r["low"]) for r in rows]),
            "c": np.array([float(r["close"]) for r in rows]),
            "v": np.array([float(r.get("volume") or 0) for r in rows]),
        }
    return K


def load_industry():
    ind = {}
    try:
        with open(IND_FP, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                c = str(r.get("代码") or "").strip().zfill(6)
                ind[c] = (r.get("行业名称") or "").strip()
    except Exception:
        pass
    return ind


def is_sw_defense(name):
    if not name:
        return False
    if "银行" in name:
        return True
    if "煤" in name or name == "ú̿":
        return True
    if any(k in name for k in ("石油", "油气", "油服", "炼化")):
        return True
    if ("电力" in name or "发电" in name or "公用事业" in name or name.startswith("环保")) \
            and "电力设备" not in name and "环保设备" not in name:
        return True
    if any(k in name for k in ("交通运输", "航运", "航运港口", "公交", "铁路", "公路", "港口", "物流")):
        return True
    if name == "电信运营商":
        return True
    if any(k in name for k in ("食品饮料", "白酒", "啤酒", "非白酒", "零食", "预加工食品",
                               "烘焙食品", "粮油加工", "食用菌", "其他农产品加工")):
        return True
    if any(k in name for k in ("家用电器", "白色家电", "小家电", "厨房小家电",
                               "清洁小家电", "厨卫电器", "厨房电器", "其他家电")):
        return True
    return False


def load_dividend():
    fp = OUT / "raw_dividend.json"
    if not fp.exists():
        return {}
    raw = json.loads(fp.read_text(encoding="utf-8"))
    by = collections.defaultdict(list)
    for rows in raw.values():
        for r in rows:
            c = str(r.get("SECURITY_CODE") or "").zfill(6)
            nd = str(r.get("PLAN_NOTICE_DATE") or "")[:10]
            rd = str(r.get("REPORT_DATE") or "")[:10]
            y = r.get("DIVIDENT_RATIO")
            if not (c and nd and y is not None and rd.endswith("12-31")):
                continue
            if r.get("ASSIGN_PROGRESS") == "取消分配":
                continue
            by[c].append((nd, rd, float(y)))
    for v in by.values():
        v.sort()
    return by


def pit_dy(div_by, code, date):
    best = None
    for nd, rd, y in div_by.get(code, ()):
        if nd > date:
            break
        if best is None or rd > best[0]:
            best = (rd, y)
    return best[1] if best else None


# ─────────────────────────── 池 / 特征（PIT） ───────────────────────────

class Universe:
    def __init__(self, meta_codes, K, ind, idx_members, div_by):
        self.codes = meta_codes
        self.K = K
        self.ind = ind
        self.idx_members = idx_members
        self.div_by = div_by
        self.sw_core = {c for c in meta_codes if is_sw_defense(ind.get(c, ""))}
        self._feat_cache = {}

    def features(self, D, cal, cal_pos):
        if D in self._feat_cache:
            return self._feat_cache[D]
        k = cal_pos.get(D)
        if k is None or k < 1:
            self._feat_cache[D] = []
            return []
        prev = cal[k - 1]
        rows = []
        for code in self.codes:
            kd = self.K.get(code)
            if not kd:
                continue
            dts = kd["d"]
            idx = bisect.bisect_left(dts, prev)
            if idx >= len(dts) or dts[idx] != prev:
                continue
            if idx + 1 >= len(dts) or dts[idx + 1] != D:
                continue
            c, v = kd["c"], kd["v"]
            if idx + 1 < 61 or idx + 1 < 25:
                continue
            win = c[idx - 59:idx + 1]
            rets = win[1:] / win[:-1] - 1.0
            std = float(np.std(rets, ddof=1))
            if not (std > 0):
                continue
            vol = std * math.sqrt(252.0)
            liq = float(np.mean(v[idx - 19:idx + 1] * 100.0 * c[idx - 19:idx + 1]))
            ma5 = float(np.mean(c[idx - 4:idx + 1]))
            rows.append({
                "code": code, "vol": vol, "liq": liq,
                "dy": pit_dy(self.div_by, code, prev),
                "close": float(c[idx]), "ma5": ma5, "above_ma5": bool(c[idx] > ma5),
                "entry": float(kd["o"][idx + 1]), "kd": kd,
            })
        self._feat_cache[D] = rows
        return rows

    def select(self, pool, sel, feats):
        if pool == "hlv50":
            base = [f for f in feats if f["code"] in self.idx_members.get("930740", set())]
        elif pool == "hlv100":
            base = [f for f in feats if f["code"] in self.idx_members.get("930955", set())]
        elif pool == "csi_div":
            base = [f for f in feats if f["code"] in self.idx_members.get("000922", set())]
        elif pool == "sse_div":
            base = [f for f in feats if f["code"] in self.idx_members.get("000015", set())]
        elif pool == "high_div4":
            base = [f for f in feats if f["dy"] is not None and f["dy"] >= 0.04]
        elif pool == "high_div3":
            base = [f for f in feats if f["dy"] is not None and f["dy"] >= 0.03]
        elif pool == "sw_core":
            base = [f for f in feats if f["code"] in self.sw_core]
        elif pool == "all_liq":
            base = [f for f in feats if f["liq"] >= 1e8]
        else:
            raise ValueError(pool)
        if sel == "all":
            return base
        if sel == "lowvol4":
            return sorted(base, key=lambda f: (f["vol"], -f["liq"], f["code"]))[:4]
        if sel == "dy4":
            return sorted(base, key=lambda f: (-(f["dy"] or -1.0), f["vol"], f["code"]))[:4]
        if sel == "liq4":
            return sorted(base, key=lambda f: (-f["liq"], f["vol"], f["code"]))[:4]
        if sel == "lowvol4_above_ma5":
            return sorted([f for f in base if f["above_ma5"]],
                          key=lambda f: (f["vol"], -f["liq"], f["code"]))[:4]
        raise ValueError(sel)


VARIANTS = [
    ("hlv50", "lowvol4"), ("hlv100", "lowvol4"),
    ("csi_div", "lowvol4"), ("sse_div", "lowvol4"),
    ("high_div4", "lowvol4"), ("high_div3", "dy4"),
    ("sw_core", "lowvol4"), ("sw_core", "all"),
    ("hlv50", "all"), ("all_liq", "liq4"), ("all_liq", "lowvol4"),
]

RULES = [
    ("ice_exit",), ("comp", 30), ("comp", 35), ("comp", 40),
    ("sent", 40), ("sent", 50),
    ("fixed", 3), ("fixed", 5), ("fixed", 10), ("fixed", 20),
    ("ma5",), ("ice_or_ma5",),
]
NON_STOCK_RULES = ("ice_exit", "comp", "sent", "fixed")


def rule_label(rule):
    return rule[0] if len(rule) == 1 else f"{rule[0]}{rule[1]}"


# ─────────────────────────── 退出计算 ───────────────────────────

def exit_day_for_rule(cal, comp, sent, k_idx, rule, thr):
    last = len(cal) - 1
    name = rule[0]
    if name == "ice_exit":
        for e in range(k_idx + 1, len(cal)):
            p = comp.get(cal[e - 1])
            if p is not None and p > thr:
                return e, "open", "ice_exit"
        return last, "close", "open_end"
    if name in ("comp", "sent"):
        src = comp if name == "comp" else sent
        lim = rule[1]
        for e in range(k_idx + 1, len(cal)):
            p = src.get(cal[e - 1])
            if p is not None and p > lim:
                return e, "open", f"{name}{lim}_exit"
        return last, "close", "open_end"
    if name == "fixed":
        e = k_idx + rule[1]
        return (e, "open", f"fixed{rule[1]}") if e <= last else (last, "close", "open_end")
    return None, None, None


def stock_exit_price(kd, D, exit_e, kind, cal, thr_ice=None, comp=None):
    """返回 (exit_price, exit_date, why, mae_close_pct)。"""
    dts = kd["d"]
    i0 = bisect.bisect_left(dts, D)
    if i0 >= len(dts) or dts[i0] != D:
        return None
    entry = float(kd["o"][i0])
    if entry <= 0:
        return None
    if kind in ("open", "close"):
        edate = cal[exit_e]
        i = bisect.bisect_left(dts, edate)
        if i >= len(dts):  # 数据到不了退出日
            return None
        if kind == "open":
            if dts[i] != edate:
                return None
            px = float(kd["o"][i])
        else:
            if dts[i] == edate:
                px = float(kd["c"][i])
            elif i > 0:
                px = float(kd["c"][i - 1])
            else:
                return None
        # MAE: 入场后至退出前的最低收盘
        if kind == "open":
            j_end = max(i0, i - 1)
        else:
            j_end = i if dts[i] == edate else i - 1
        j_end = max(i0, min(j_end, len(dts) - 1))
        lows = kd["c"][i0:j_end + 1]
        mae = float(np.min(lows) / entry - 1.0) * 100.0 if len(lows) else 0.0
        return px, edate, None, mae
    if kind == "ma5":
        j = i0 + 1
        while j < len(dts):
            if j >= 4:
                ma5 = float(np.mean(kd["c"][j - 4:j + 1]))
                if kd["c"][j] < ma5:
                    if j + 1 < len(dts):
                        px = float(kd["o"][j + 1]); edate = dts[j + 1]
                        lows = kd["c"][i0:j + 1]
                    else:
                        px = float(kd["c"][j]); edate = dts[j]
                        lows = kd["c"][i0:j + 1]
                    mae = float(np.min(lows) / entry - 1.0) * 100.0 if len(lows) else 0.0
                    return px, edate, "below_ma5", mae
            j += 1
        lows = kd["c"][i0:]
        mae = float(np.min(lows) / entry - 1.0) * 100.0 if len(lows) else 0.0
        return float(kd["c"][-1]), dts[-1], "open_end", mae
    if kind == "ice_or_ma5":
        kD = bisect.bisect_left(cal, D)
        e_ice, kind_ice, why_ice = exit_day_for_rule(cal, comp, None, kD, ("ice_exit",), thr_ice)
        ice_date = cal[e_ice]
        j = i0 + 1
        ma_date = None
        ma_px = None
        ma_j = None
        while j < len(dts):
            if j >= 4:
                ma5 = float(np.mean(kd["c"][j - 4:j + 1]))
                if kd["c"][j] < ma5:
                    if j + 1 < len(dts):
                        ma_px, ma_date, ma_j = float(kd["o"][j + 1]), dts[j + 1], j + 1
                    else:
                        ma_px, ma_date, ma_j = float(kd["c"][j]), dts[j], j
                    break
            j += 1
        if ma_date is not None:
            ci_ma = bisect.bisect_left(cal, ma_date)
            if ci_ma <= e_ice:
                lows = kd["c"][i0:ma_j + 1]
                mae = float(np.min(lows) / entry - 1.0) * 100.0 if len(lows) else 0.0
                return ma_px, ma_date, "below_ma5", mae
        di = bisect.bisect_left(dts, ice_date)
        if di >= len(dts):
            return None
        if kind_ice == "open":
            if dts[di] != ice_date:
                return None
            px = float(kd["o"][di])
            j_end = max(i0, di - 1)
        else:
            if dts[di] == ice_date:
                px = float(kd["c"][di]); j_end = di
            elif di > 0:
                px = float(kd["c"][di - 1]); j_end = di - 1
            else:
                return None
        lows = kd["c"][i0:j_end + 1]
        mae = float(np.min(lows) / entry - 1.0) * 100.0 if len(lows) else 0.0
        return px, ice_date, why_ice, mae
    raise ValueError(kind)


# ─────────────────────────── 事件研究 ───────────────────────────

def build_events(cal, cal_pos, comp):
    out = {}
    for thr in (25.0, 20.0, 30.0):
        days = []
        for i in range(1, len(cal)):
            d = cal[i]
            if d < SIM_START:
                continue
            p = comp.get(cal[i - 1])
            if p is not None and p <= thr:
                days.append(d)
        dayset = set(days)
        starts = [d for d in days if cal[cal_pos[d] - 1] not in dayset]
        out[f"ice{int(thr)}_all"] = (thr, days)
        if thr != 30.0:
            out[f"ice{int(thr)}_start"] = (thr, starts)
    return out


def event_study(uni, cal, cal_pos, comp, sent, events):
    records = []
    detail = []
    market_cache = {}

    def market_return(D, exit_date, kind):
        key = (D, exit_date, kind)
        if key in market_cache:
            return market_cache[key]
        feats = uni.features(D, cal, cal_pos)
        rets = []
        for f in feats:
            kd = f["kd"]
            dts = kd["d"]
            i = bisect.bisect_left(dts, exit_date)
            if kind == "open":
                if i >= len(dts) or dts[i] != exit_date:
                    continue
                px = float(kd["o"][i])
            else:
                if i < len(dts) and dts[i] == exit_date:
                    px = float(kd["c"][i])
                elif i > 0:
                    px = float(kd["c"][i - 1])
                else:
                    continue
            rets.append(net_ret(f["entry"], px))
        val = statistics.mean(rets) if rets else None
        market_cache[key] = val
        return val

    for eset, (thr, days) in events.items():
        for D in days:
            k_idx = cal_pos[D]
            feats = uni.features(D, cal, cal_pos)
            exits = {}
            for rule in RULES:
                exits[rule] = exit_day_for_rule(cal, comp, sent, k_idx, rule, thr)
            for (pool, sel) in VARIANTS:
                codes_feats = uni.select(pool, sel, feats)
                if not codes_feats:
                    continue
                for rule in RULES:
                    rets, maes, holds, dates = [], [], [], []
                    exit_dates = set()
                    for f in codes_feats:
                        kd = f["kd"]
                        name = rule[0]
                        if name in NON_STOCK_RULES:
                            exit_e, kind, why = exits[rule]
                            res = stock_exit_price(kd, D, exit_e, kind, cal)
                            if res is None:
                                continue
                            px, edate, _, mae = res
                        elif name == "ma5":
                            res = stock_exit_price(kd, D, None, "ma5", cal)
                            if res is None:
                                continue
                            px, edate, why, mae = res
                        else:  # ice_or_ma5
                            res = stock_exit_price(kd, D, None, "ice_or_ma5", cal, thr_ice=thr, comp=comp)
                            if res is None:
                                continue
                            px, edate, why, mae = res
                        if px is None or px <= 0:
                            continue
                        r = net_ret(f["entry"], px)
                        rets.append(r)
                        maes.append(mae)
                        edi = cal_pos.get(edate)
                        holds.append((edi - k_idx) if edi is not None else None)
                        exit_dates.add(edate)
                    if not rets:
                        continue
                    mret = None
                    if rule[0] in NON_STOCK_RULES:
                        exit_e, kind, _ = exits[rule]
                        mret = market_return(D, cal[exit_e], kind)
                    rec = {
                        "event_set": eset, "date": D, "threshold": thr,
                        "pool": pool, "sel": sel, "rule": rule_label(rule),
                        "n_trades": len(rets),
                        "mean_ret": statistics.mean(rets),
                        "median_ret": statistics.median(rets),
                        "win_rate": sum(1 for x in rets if x > 0) / len(rets) * 100.0,
                        "min_ret": min(rets),
                        "mean_mae": statistics.mean(maes),
                        "hold_days": statistics.mean([h for h in holds if h is not None])
                        if holds else None,
                        "market_ret": mret,
                        "excess_ret": (statistics.mean(rets) - mret) if mret is not None else None,
                    }
                    records.append(rec)
                    detail.append({"event_set": eset, "date": D, "threshold": thr,
                                   "pool": pool, "sel": sel, "rule": rule_label(rule),
                                   "n_trades": len(rets),
                                   "codes": ",".join(f["code"] for f in codes_feats),
                                   "ret": statistics.mean(rets),
                                   "mae": statistics.mean(maes),
                                   "hold_days": rec["hold_days"],
                                   "market_ret": mret})
    # 汇总
    by_key = collections.defaultdict(list)
    for r in records:
        by_key[(r["event_set"], r["pool"], r["sel"], r["rule"])].append(r)
    summary = []
    for key, rows in by_key.items():
        eset, pool, sel, rule = key
        rets = [r["mean_ret"] for r in rows]
        mks = [r["market_ret"] for r in rows if r["market_ret"] is not None]
        # leave-one-out（去掉最好一天）
        loo = None
        if len(rets) >= 3:
            s = list(rets); s.remove(max(s)); loo = statistics.mean(s)
        summary.append({
            "event_set": eset, "pool": pool, "sel": sel, "rule": rule,
            "n_events": len(rows),
            "mean_ret": statistics.mean(rets),
            "median_ret": statistics.median(rets),
            "win_rate": sum(1 for x in rets if x > 0) / len(rets) * 100.0,
            "min_ret": min(rets),
            "p10_ret": sorted(rets)[int(len(rets) * 0.1)],
            "mean_mae": statistics.mean([r["mean_mae"] for r in rows]),
            "hold_days": statistics.mean([r["hold_days"] for r in rows if r["hold_days"] is not None]),
            "mean_market_ret": (statistics.mean(mks) if mks else None),
            "mean_excess_ret": ((statistics.mean(rets) - statistics.mean(mks))
                                if mks else None),
            "leave_one_out_mean": loo,
            "mean_trades_per_event": statistics.mean([r["n_trades"] for r in rows]),
        })
    summary.sort(key=lambda x: (x["event_set"], x["rule"], -x["mean_ret"]))
    return summary, detail


# ─────────────────────────── OSC 扫描 ───────────────────────────

def scan_osc(uni, meta_codes, board_map, sent_map, cal):
    cal_pos = {d: i for i, d in enumerate(cal)}
    lu_cnt = collections.defaultdict(collections.Counter)
    pre = []
    for code in meta_codes:
        kd = uni.K.get(code)
        if not kd:
            continue
        dts, o, h, l, c = kd["d"], kd["o"], kd["h"], kd["l"], kd["c"]
        n = len(dts)
        if n < 25:
            continue
        cs = np.concatenate([[0.0], np.cumsum(c)])
        ma20_prev = np.full(n, np.nan)
        idxs = np.arange(21, n)
        ma20_prev[idxs] = (cs[idxs] - cs[idxs - 20]) / 20.0
        with np.errstate(divide="ignore", invalid="ignore"):
            chg = c[1:] / c[:-1] - 1.0
        board = board_map.get(code, "")
        if board:
            for i in np.where(chg >= LU_PCT)[0] + 1:
                if dts[i] >= "2023-08-24":
                    lu_cnt[dts[i]][board] += 1
        cond = ((c[:-1] < ma20_prev[1:]) & (o[1:] > c[:-1])
                & (l[1:] >= c[:-1]) & (c[1:] > c[:-1]))
        cond &= (np.arange(1, n) >= 21)
        oneword = (o[1:] == h[1:]) & (o[1:] == l[1:]) & (chg >= _limit_of(code))
        cond &= ~oneword
        for j in np.where(cond)[0]:
            i = j + 1
            d = dts[i]
            if d < "2023-08-24":
                continue
            pre.append({"date": d, "code": code, "board": board,
                        "dev20": float(c[i - 1] / ma20_prev[i] - 1.0),
                        "gap": float(o[i] / c[i - 1] - 1.0),
                        "entry": float(o[i]), "_i": int(i)})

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


def sim_exit_osc(kd, i, entry, dev20, temp):
    pop, hold, stop, deep_only = (0.03, 5, -0.05, True)
    dts, o, h, c = kd["d"], kd["o"], kd["h"], kd["c"]
    deep = dev20 < DEEP_DEV20
    for hold_i in range(1, hold + 1):
        j = i + hold_i
        if j >= len(dts):
            return dts[-1], float(c[-1]), "open_end", "close"
        if hold_i == 1 and h[j] >= entry * (1 + pop):
            return dts[j], max(entry * (1 + pop), float(o[j])), "pop_sell", "open"
        if deep_only and deep and c[j] < entry * (1 + stop):
            return dts[j], float(c[j]), "sl5_deep", "close"
        if not deep_only and c[j] < entry * (1 + stop):
            return dts[j], float(c[j]), "sl5_deep", "close"
        if hold_i == hold:
            return dts[j], float(c[j]), "horizon_expired", "close"
    return dts[-1], float(c[-1]), "open_end", "close"


# ─────────────────────────── 组合回测 ───────────────────────────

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


def simulate_overlay(uni, cal, cal_pos, comp, sent, osc_map, mode, ice_thr,
                     pool_sel=None, def_exit=None, meta_codes=None):
    """mode: osc_only | combined | cash_ice。"""
    sim_cal = [d for d in cal if d >= SIM_START]

    def is_ice_day(d):
        i = cal_pos.get(d)
        if i is None or i < 1:
            return False
        p = comp.get(cal[i - 1])
        return p is not None and p <= ice_thr

    cash = CAPITAL
    positions = []
    trades = []
    equity = []
    skipped_cash = skipped_budget = 0

    def close_pos(p, exit_d, exit_px, why):
        ret = net_ret(p["entry"], exit_px)
        trades.append({
            "kind": p["kind"], "code": p["code"], "entry_date": p["entry_date"],
            "exit_date": exit_d, "entry": p["entry"], "exit_px": exit_px,
            "alloc": p["alloc"], "ret_net": ret, "why": why,
            "hold_days": (cal_pos[exit_d] - cal_pos[p["entry_date"]])
            if exit_d in cal_pos and p["entry_date"] in cal_pos else None,
        })
        return p["alloc"] * (1.0 + ret / 100.0)

    for dart in sim_cal:
        di = cal_pos[dart]
        prev_d = cal[di - 1] if di >= 1 else None
        prev_comp = comp.get(prev_d) if prev_d else None
        prev_sent = sent.get(prev_d) if prev_d else None
        is_ice = is_ice_day(dart)

        # 1) 结算已到期 OSC 仓（close 退出 → 次日可用；open 退出 → 当日可用）
        still = []
        for p in positions:
            if p["kind"] == "osc":
                if p["exit_d"] is not None and p["exit_d"] < dart:
                    cash += close_pos(p, p["exit_d"], p["exit_px"], p["why"])
                elif p["exit_d"] == dart and p["exit_kind"] == "open":
                    px = p["exit_px"]
                    if px is None:
                        px = _open_on(uni.K[p["code"]], dart) or p["entry"]
                    cash += close_pos(p, dart, px, p["why"])
                else:
                    still.append(p)
            else:
                still.append(p)
        positions = still

        # 2) 冰点触发：清 OSC 仓
        if mode in ("combined", "cash_ice") and is_ice:
            keep = []
            for p in positions:
                if p["kind"] == "osc":
                    kd = uni.K.get(p["code"])
                    px = _open_on(kd, dart) if kd else None
                    px = px or p["entry"]
                    cash += close_pos(p, dart, px, "switch_to_ice")
                else:
                    keep.append(p)
            positions = keep

        # 3) 防御仓退出检查（用 D-1 收盘信息，在 D 开盘卖）
        if mode == "combined":
            keep = []
            for p in positions:
                if p["kind"] != "def":
                    keep.append(p)
                    continue
                kd = uni.K.get(p["code"])
                do_exit = False
                why = None
                if def_exit == "ice":
                    if prev_comp is not None and prev_comp > ice_thr:
                        do_exit, why = True, "ice_exit"
                elif def_exit in ("comp30", "comp40"):
                    lim = 30.0 if def_exit == "comp30" else 40.0
                    if prev_comp is not None and prev_comp > lim:
                        do_exit, why = True, f"{def_exit}_exit"
                elif def_exit in ("sent40", "sent50"):
                    lim = 40.0 if def_exit == "sent40" else 50.0
                    if prev_sent is not None and prev_sent > lim:
                        do_exit, why = True, f"{def_exit}_exit"
                elif def_exit.startswith("fixed"):
                    n = int(def_exit[5:])
                    if cal_pos[dart] - cal_pos[p["entry_date"]] >= n:
                        do_exit, why = True, f"fixed{n}_exit"
                elif def_exit == "ma5_ice":
                    if prev_comp is not None and prev_comp > ice_thr:
                        do_exit, why = True, "ice_exit"
                    elif kd and prev_d:
                        cl = _close_on(kd, prev_d)
                        ma5 = _ma5_on(kd, prev_d)
                        if cl is not None and ma5 is not None and cl < ma5:
                            do_exit, why = True, "below_ma5"
                if do_exit:
                    px = _open_on(kd, dart) if kd else None
                    if px is None and kd:
                        px = _close_on(kd, prev_d) if prev_d else None
                    px = px or p["entry"]
                    cash += close_pos(p, dart, px, why)
                else:
                    keep.append(p)
            positions = keep

        # 4) 开盘买入
        daily_remain = DAILY
        def_positions = [p for p in positions if p["kind"] == "def"]
        osc_positions = [p for p in positions if p["kind"] == "osc"]
        allow_osc = (mode == "osc_only") or (mode == "cash_ice" and not is_ice) or \
                    (mode == "combined" and not is_ice and not def_positions)
        allow_def = (mode == "combined" and is_ice)
        if allow_osc:
            held_codes = {p["code"] for p in positions}
            for sig in osc_map.get(dart, []):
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
                kd = uni.K.get(code)
                if not kd:
                    continue
                exit_d, exit_px, why, ekind = sim_exit_osc(
                    kd, sig["_i"], sig["entry"], sig["dev20"], sig["temp"])
                cash -= alloc
                daily_remain -= alloc
                positions.append({"kind": "osc", "code": code, "alloc": alloc,
                                  "entry": sig["entry"], "entry_date": dart,
                                  "exit_d": exit_d, "exit_px": exit_px,
                                  "exit_kind": ekind, "why": why})
                held_codes.add(code)
        if allow_def:
            held_codes = {p["code"] for p in positions}
            free_slots = DEF_SLOTS - len(def_positions)
            if free_slots > 0 and pool_sel:
                feats = uni.features(dart, cal, cal_pos)
                pool, sel = pool_sel
                cands = uni.select(pool, sel, feats)
                for cand in cands:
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
                    positions.append({"kind": "def", "code": code, "alloc": alloc,
                                      "entry": cand["entry"], "entry_date": dart,
                                      "exit_d": None, "exit_px": None,
                                      "exit_kind": None, "why": None})
                    held_codes.add(code)
                    free_slots -= 1

        # 5) 日终权益
        mv = 0.0
        for p in positions:
            kd = uni.K.get(p["code"])
            cl = _close_on(kd, dart) if kd else None
            if cl:
                mv += p["alloc"] * (cl / p["entry"]) * (1.0 - FEES_MTM)
            else:
                mv += p["alloc"]
        equity.append((dart, cash + mv, cash, mv))

    last_d = sim_cal[-1]
    for p in positions:
        kd = uni.K.get(p["code"])
        cl = _close_on(kd, last_d) if kd else None
        px = cl if cl else p["entry"]
        trades.append({"kind": p["kind"], "code": p["code"], "entry_date": p["entry_date"],
                       "exit_date": None, "entry": p["entry"], "exit_px": px,
                       "alloc": p["alloc"], "ret_net": net_ret(p["entry"], px),
                       "why": "open_end", "hold_days": None})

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

    def stats(ts):
        if not ts:
            return {}
        rets = [t["ret_net"] for t in ts]
        return {"n": len(ts), "mean_ret": statistics.mean(rets),
                "win_rate": sum(1 for r in rets if r > 0) / len(rets) * 100.0,
                "sum_pnl": sum(t["alloc"] * t["ret_net"] / 100.0 for t in ts),
                "avg_hold": statistics.mean([t["hold_days"] for t in ts if t["hold_days"] is not None])
                if any(t["hold_days"] is not None for t in ts) else None}

    return {
        "mode": mode, "ice_thr": ice_thr, "pool": pool_sel[0] if pool_sel else None,
        "sel": pool_sel[1] if pool_sel else None, "def_exit": def_exit,
        "final_equity": final_eq, "pnl_wan": (final_eq - CAPITAL) / 10000.0,
        "ann_pct": ann * 100.0, "maxdd_pct": maxdd * 100.0,
        "calmar": (ann * 100.0 / maxdd) if maxdd > 1e-9 else None,
        "n_trades": len(closed), "n_open_end": len(trades) - len(closed),
        "osc": stats(osc_t), "def": stats(def_t),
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
    sent = {d: v.get("sent_ma") for d, v in raw.items() if isinstance(v, dict)}
    idx_rows = json.loads(IDX_FP.read_text(encoding="utf-8")).get("rows") or []
    cal = sorted(set(comp) | {r["date"] for r in idx_rows if r.get("date")})
    cal_pos = {d: i for i, d in enumerate(cal)}
    mod = _prescreen_mod()
    meta = mod.full_market_meta()
    board_map = mod.universe_board_map(full_market=True)
    meta_codes = sorted(c for c in meta if (KLINE / f"{c}.json").exists())
    K = load_kline(meta_codes)
    ind = load_industry()
    idx_raw = json.loads((OUT / "index_constituents.json").read_text(encoding="utf-8"))
    idx_members = {k: {c for c in v["members"] if c in set(meta_codes)} for k, v in idx_raw.items()}
    div_by = load_dividend()
    uni = Universe(meta_codes, K, ind, idx_members, div_by)
    print(f"universe={len(meta_codes)} sw_core={len(uni.sw_core)} div_codes={len(div_by)}")

    events = build_events(cal, cal_pos, comp)
    for k, (thr, ds) in events.items():
        print("event", k, len(ds), ds[:3], ds[-2:])

    event_summary, event_detail = event_study(uni, cal, cal_pos, comp, sent, events)
    print(f"event summary rows={len(event_summary)} detail={len(event_detail)}")

    osc_map = scan_osc(uni, meta_codes, board_map, sent, cal)
    print(f"osc signals days={len(osc_map)} rows={sum(len(v) for v in osc_map.values())}")

    # 组合回测臂
    arms = []
    base = simulate_overlay(uni, cal, cal_pos, comp, sent, osc_map, "osc_only", 25.0,
                            meta_codes=meta_codes)
    arms.append(("osc_only", base))
    cash25 = simulate_overlay(uni, cal, cal_pos, comp, sent, osc_map, "cash_ice", 25.0,
                              meta_codes=meta_codes)
    arms.append(("cash_ice", cash25))

    combos = [
        ("combined_hlv50_ice", 25.0, ("hlv50", "lowvol4"), "ice"),
        ("combined_hlv50_comp30", 25.0, ("hlv50", "lowvol4"), "comp30"),
        ("combined_hlv50_sent50", 25.0, ("hlv50", "lowvol4"), "sent50"),
        ("combined_hlv50_fixed20", 25.0, ("hlv50", "lowvol4"), "fixed20"),
        ("combined_hlv50_ma5_ice", 25.0, ("hlv50", "lowvol4"), "ma5_ice"),
        ("combined_highdiv4_comp30", 25.0, ("high_div4", "lowvol4"), "comp30"),
        ("combined_highdiv4_fixed20", 25.0, ("high_div4", "lowvol4"), "fixed20"),
        ("combined_highdiv4_ice", 25.0, ("high_div4", "lowvol4"), "ice"),
        ("combined_alliq_liq4_ice", 25.0, ("all_liq", "liq4"), "ice"),
        ("combined_hlv50_comp30_ice20", 20.0, ("hlv50", "lowvol4"), "comp30"),
        ("combined_highdiv4_comp30_ice20", 20.0, ("high_div4", "lowvol4"), "comp30"),
        ("combined_hlv50_ice_ice20", 20.0, ("hlv50", "lowvol4"), "ice"),
    ]
    for name, thr, pool_sel, def_exit in combos:
        r = simulate_overlay(uni, cal, cal_pos, comp, sent, osc_map, "combined", thr,
                             pool_sel=pool_sel, def_exit=def_exit, meta_codes=meta_codes)
        arms.append((name, r))

    # 写 summary
    summary = {
        "research_id": "OSC-ICE-DEFENSE-2",
        "date": "2026-12-25",
        "status": "RESEARCH_ONLY / NO_PRODUCTION_CHANGE",
        "question": "冰点/极冰点下，硬核防御股持股策略怎么配、能否提升盈利？",
        "design": {
            "capital": CAPITAL, "single_budget": SINGLE, "daily_budget": DAILY,
            "min_alloc": MIN_ALLOC, "slots": DEF_SLOTS, "sim_start": SIM_START,
            "fee_buy": FEE_BUY, "fee_sell": FEE_SELL,
            "event_sets": {k: {"threshold": v[0], "n_days": len(v[1])} for k, v in events.items()},
            "pools": {
                "hlv50": "红利低波50(930740)当前成分", "hlv100": "红利低波100(930955)当前成分",
                "csi_div": "中证红利(000922)当前成分", "sse_div": "上证红利(000015)当前成分",
                "high_div4": "PIT 年报股息率>=4%", "high_div3": "PIT 年报股息率>=3%",
                "sw_core": "申万硬核防御行业(银行/煤炭/石油/电力公用/交运/运营商/食品饮料/家电)",
                "all_liq": "全市场20日日均成交额>=1亿（对照）",
            },
            "selections": {
                "lowvol4": "60日年化波动率最低4只", "dy4": "股息率最高4只",
                "liq4": "20日成交额最大4只", "all": "全池等权",
            },
            "rules": {
                "ice_exit": "D-1 comp>冰点阈值 次日开盘卖",
                "comp30/35/40": "D-1 comp>阈值 次日开盘卖",
                "sent40/50": "D-1 sent_ma>阈值 次日开盘卖",
                "fixed3/5/10/20": "持有 N 个交易日后开盘卖",
                "ma5": "任一日收盘<MA5 → 次日开盘卖（站上5日线买入由事件本身入场）",
                "ice_or_ma5": "冰点退出或破MA5 先到先卖",
            },
            "caveats": [
                "指数成分/申万行业用当前快照（前视/幸存者偏差）；high_div4/3 为 PIT（公告日）。",
                "日线开盘入场近似，非 10:00 真实成交；legacy 卖侧 pop+3%/SL5/D+5。",
                "冰点日 36 天/极冰点 9 天，重叠持有时事件不独立，统计功效有限。",
                "组合回测中，若防御退出规则晚于冰点结束（comp30/sent50/fixed20），防御仓占用期间 OSC 暂停。",
            ],
        },
        "event_study_summary": event_summary,
        "arms": {},
    }

    for name, r in arms:
        rec = {k: (_r(v) if isinstance(v, float) else v) for k, v in r.items()
               if k not in ("equity", "trades")}
        for sub in ("osc", "def"):
            if r.get(sub):
                rec[sub] = {k: (_r(v) if isinstance(v, float) else v)
                            for k, v in r[sub].items()}
        summary["arms"][name] = rec

    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    fields = ["event_set", "pool", "sel", "rule", "n_events", "mean_ret", "median_ret",
              "win_rate", "min_ret", "p10_ret", "mean_mae", "hold_days", "mean_market_ret",
              "mean_excess_ret", "leave_one_out_mean", "mean_trades_per_event"]
    with (OUT / "event_summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in event_summary:
            w.writerow({k: (_r(v, 3) if isinstance(v, float) else v) for k, v in row.items()
                        if k in fields})
    with (OUT / "event_detail.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = list(event_detail[0])
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in event_detail:
            w.writerow({k: (_r(v, 3) if isinstance(v, float) else v) for k, v in row.items()})

    arm_fields = ["arm", "final_equity", "pnl_wan", "ann_pct", "maxdd_pct", "calmar",
                  "n_trades", "n_open_end", "skipped_cash", "skipped_budget",
                  "osc_n", "osc_mean_ret", "osc_win_rate", "osc_sum_pnl", "osc_avg_hold",
                  "def_n", "def_mean_ret", "def_win_rate", "def_sum_pnl", "def_avg_hold"]
    with (OUT / "arms.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=arm_fields)
        w.writeheader()
        for name, r in arms:
            row = {"arm": name, "final_equity": _r(r["final_equity"]),
                   "pnl_wan": _r(r["pnl_wan"]), "ann_pct": _r(r["ann_pct"]),
                   "maxdd_pct": _r(r["maxdd_pct"]), "calmar": _r(r["calmar"]),
                   "n_trades": r["n_trades"], "n_open_end": r["n_open_end"],
                   "skipped_cash": r["skipped_cash"], "skipped_budget": r["skipped_budget"]}
            for sub in ("osc", "def"):
                st = r.get(sub) or {}
                for k in ("n", "mean_ret", "win_rate", "sum_pnl", "avg_hold"):
                    row[f"{sub}_{k}"] = _r(st.get(k)) if st.get(k) is not None else None
            w.writerow(row)
    # 主要臂防御交易明细 + 权益曲线
    key_arm = dict(arms)["combined_hlv50_comp30"]
    def_trades = [t for t in key_arm["trades"] if t["kind"] == "def"]
    with (OUT / "defensive_trades.csv").open("w", encoding="utf-8-sig", newline="") as f:
        flds = ["entry_date", "exit_date", "code", "alloc", "entry", "exit_px",
                "ret_net", "why", "hold_days"]
        w = csv.DictWriter(f, fieldnames=flds, extrasaction="ignore")
        w.writeheader()
        for t in def_trades:
            w.writerow({k: (_r(t.get(k), 3) if isinstance(t.get(k), float) else t.get(k))
                        for k in flds})
    e_base = {d: eq for d, eq, _, _ in base["equity"]}
    e_key = {d: eq for d, eq, _, _ in key_arm["equity"]}
    e_cash = {d: eq for d, eq, _, _ in cash25["equity"]}
    with (OUT / "equity.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "osc_only", "combined_hlv50_comp30", "cash_ice"])
        for d in sorted(e_base):
            w.writerow([d, _r(e_base.get(d)), _r(e_key.get(d)), _r(e_cash.get(d))])

    # 控制台：打印各 event_set 主要规则 top
    print("\n=== EVENT STUDY (top by rule) ===")
    for eset in events:
        print(f"\n## {eset}")
        for rule in ("ice_exit", "comp30", "sent50", "fixed20", "ma5", "ice_or_ma5"):
            rows = [r for r in event_summary if r["event_set"] == eset and r["rule"] == rule]
            rows.sort(key=lambda x: -x["mean_ret"])
            if not rows:
                continue
            top = rows[:4]
            print(f" {rule}:")
            for r in top:
                print(f"   {r['pool']:10s}/{r['sel']:8s} n={r['n_events']:2d} "
                      f"mean={r['mean_ret']:+.2f}% med={r['median_ret']:+.2f}% win={r['win_rate']:.0f}% "
                      f"min={r['min_ret']:+.2f}% mae={r['mean_mae']:+.2f}% hold={r['hold_days']:.1f}d "
                      f"mkt={r['mean_market_ret'] if r['mean_market_ret'] is None else round(r['mean_market_ret'],2)} "
                      f"loo={r['leave_one_out_mean'] if r['leave_one_out_mean'] is None else round(r['leave_one_out_mean'],2)}")
    print("\n=== OVERLAY ARMS ===")
    print(f"{'arm':<34}{'PnL万':>9}{'年化%':>8}{'回撤%':>7}{'Calmar':>8}{'防御笔':>7}{'防御均%':>8}{'防御胜%':>8}{'持有d':>7}")
    for name, r in arms:
        d = r.get("def") or {}
        print(f"{name:<34}{r['pnl_wan']:>+9.1f}{r['ann_pct']:>+8.1f}{r['maxdd_pct']:>7.1f}"
              f"{(str(_r(r['calmar'], 0)) if r['calmar'] else '-'):>8}{d.get('n', 0):>7}"
              f"{(str(_r(d.get('mean_ret'))) if d else '-'):>8}"
              f"{(str(_r(d.get('win_rate'))) if d else '-'):>8}"
              f"{(str(_r(d.get('avg_hold'))) if d else '-'):>7}")


if __name__ == "__main__":
    main()
