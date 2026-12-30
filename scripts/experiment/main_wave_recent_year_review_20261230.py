# -*- coding: utf-8 -*-
"""主升浪 v0.2 近一年信号复盘（只读离线研究，2026-12-30）。

目的：
  按当前生产策略（strategies/main_wave.py，v0.2，COMP_GATE_ENABLED=False）
  复算近一年（2025-12-30 ~ 2026-12-30）每个交易日的买点信号，
  并检验信号之后标的是否真的走出了主升浪。

主升浪口径沿用 V0.3 历史样本库：
  前复权收盘价 ZigZag(20% 反转) 上升波段，波段涨幅 >=30% 且持续 >=5 交易日。
另外给出更宽松的前向指标（T+1 开盘起 60 日内最大收盘涨幅 >=30%）。

只读 t_io/cache/daily_kline、stock_hunter/watchlist_concept.json；
不写任何生产状态、不下单、不联网。
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE))

from strategies import main_wave as mw  # noqa: E402

DAILY = BASE / "t_io" / "cache" / "daily_kline"
WL = BASE / "stock_hunter" / "watchlist_concept.json"
OUT = BASE / "t_io" / "validation" / "main_wave_recent_year_review_20261230"
SIGNAL_START = "2025-12-30"
SIGNAL_END = "2026-12-30"
ZIGZAG_THR = 0.20
WAVE_MIN_GAIN = 0.30
WAVE_MIN_DAYS = 5
MAX_HOLD = 120


def pivots(xs: np.ndarray, valid_idx: np.ndarray, thr: float = ZIGZAG_THR):
    """ZigZag 摆动点（与 V0.3 历史样本库同口径）：返回 [(idxA, idxB, valA, valB)]。"""
    vals = [(int(i), float(xs[i])) for i in valid_idx if np.isfinite(xs[i]) and xs[i] > 0]
    if len(vals) < 2:
        return []
    idx, last = vals[0]
    direction = 0
    hi_i, hi = idx, last
    lo_i, lo = idx, last
    out = []
    for i, x in vals[1:]:
        if direction == 0:
            if x >= lo * (1 + thr):
                direction = 1
                hi_i, hi = i, x
            elif x <= hi * (1 - thr):
                direction = -1
                lo_i, lo = i, x
            else:
                if x > hi:
                    hi_i, hi = i, x
                if x < lo:
                    lo_i, lo = i, x
        elif direction == 1:
            if x > hi:
                hi_i, hi = i, x
            elif x <= hi * (1 - thr):
                out.append((lo_i, hi_i, lo, hi))
                direction = -1
                lo_i, lo = i, x
        else:
            if x < lo:
                lo_i, lo = i, x
            elif x >= lo * (1 + thr):
                out.append((hi_i, lo_i, hi, lo))
                direction = 1
                hi_i, hi = i, x
    return out


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    boards, names = mw.load_watchlist(WL)
    files = sorted(DAILY.glob("*.json"))
    raw_by_code = {}
    calendar = set()

    # 先读取全部合法股票，建立全局交易日历与每只股票的序列
    for fp in files:
        code = fp.stem
        if not (len(code) == 6 and code.isdigit() and code.startswith(mw.ALLOWED_PREFIXES)):
            continue
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        forming = {str(x)[:10] for x in (raw.get("forming") or []) if x}
        rows = raw.get("rows") or []
        dates, opens, highs, lows, closes, vols, amounts = [], [], [], [], [], [], []
        for r in rows:
            dt = str(r.get("date", ""))[:10]
            if not dt or dt > "2026-12-30":
                continue
            if dt in forming:
                continue
            c = mw._num(r.get("close"))
            if c is None or c <= 0:
                continue
            o = mw._num(r.get("open"))
            h = mw._num(r.get("high"))
            l = mw._num(r.get("low"))
            v = mw._num(r.get("volume")) or 0.0
            v_shares = v * 100.0
            a = mw._amount_of_row(r, code, c) or 0.0
            dates.append(dt)
            opens.append(o if o is not None else c)
            highs.append(h if h is not None else c)
            lows.append(l if l is not None else c)
            closes.append(c)
            vols.append(v_shares)
            amounts.append(a)
            if dt >= "2024-06-01":
                calendar.add(dt)
        if len(dates) < mw.MIN_HISTORY:
            continue
        raw_by_code[code] = (
            dates, np.array(opens, float), np.array(highs, float), np.array(lows, float),
            np.array(closes, float), np.array(vols, float), np.array(amounts, float),
        )
    cal = sorted(d for d in calendar if d >= "2024-06-01")
    next_cal = {cal[i]: cal[i + 1] for i in range(len(cal) - 1)}
    print(f"[load] files={len(files)} usable={len(raw_by_code)} calendar={len(cal)} "
          f"({time.time()-t0:.1f}s)", flush=True)

    signals = []
    episode_done = set()  # (code, trigger_date) 首个信号
    for kcode, (dates, opens, highs, lows, closes, vols, amounts) in raw_by_code.items():
        n = len(dates)
        idx_map = {d: i for i, d in enumerate(dates)}
        kept, arr = mw._triggers_for_stock(closes, vols, amounts, dates)
        if arr is None:
            continue
        # ZigZag 主升浪波段（全序列，事后判词）
        valid_idx = np.where(np.isfinite(closes) & (closes > 0))[0]
        legs = []
        for lo_i, hi_i, lo_p, hi_p in pivots(closes, valid_idx):
            if hi_p / lo_p - 1.0 >= WAVE_MIN_GAIN and hi_i - lo_i >= WAVE_MIN_DAYS:
                legs.append((lo_i, hi_i, lo_p, hi_p, hi_i - lo_i, hi_p / lo_p - 1.0))
        # 目标日：仅近一年
        for T in range(n):
            td = dates[T]
            if td < SIGNAL_START or td > SIGNAL_END:
                continue
            active = [t0x for t0x in kept if mw.POOL_START_LAG <= T - t0x <= mw.POOL_LEN]
            if not active:
                continue
            T0 = active[-1]
            ma5, ma10, ma20, ma60 = arr["ma5"], arr["ma10"], arr["ma20"], arr["ma60"]
            vma5, vma20 = arr["vma5"], arr["vma20"]
            c = float(closes[T])
            if not (np.isfinite(ma5[T]) and np.isfinite(ma10[T]) and np.isfinite(ma20[T]) and np.isfinite(ma60[T])):
                continue
            # 与生产完全一致：peak 只看到 as_of=T 为止（load_stock_rows 截断到 T）
            peak = float(np.max(closes[T0:min(T0 + 3, T + 1)]))
            dd = (c / peak - 1.0) * 100.0 if peak > 0 else None
            sp = []
            for ii in range(max(0, T0 - 5), T0):
                s = mw._spread_at(closes, ma5, ma10, ma20, ma60, ii)
                if s is not None:
                    sp.append(s)
            pre_spread = min(sp) if sp else None
            v520 = float(vma5[T] / vma20[T]) if (np.isfinite(vma5[T]) and vma20[T] > 0) else None
            ma5_prev = float(ma5[T - 1]) if T >= 1 and np.isfinite(ma5[T - 1]) else None
            ma5_rising = bool(ma5_prev is not None and ma5[T] >= ma5_prev)
            root = bool(c > ma5[T] and c > ma10[T] and c > ma60[T]
                        and ma5_rising and v520 is not None and v520 <= 1.0)
            qual = bool(pre_spread is not None and pre_spread <= mw.PRE_SPREAD_MAX_PCT
                        and dd is not None and mw.DD_MIN_PCT <= dd <= mw.DD_MAX_PCT)
            act_ratio = None
            if T0 >= 20 and T0 < n:
                base_amt = float(np.mean(amounts[T0 - 20:T0]))
                act_end = min(T, T0 + 9)
                act_amt = float(np.mean(amounts[T0:act_end + 1]))
                if base_amt > 0 and np.isfinite(act_amt):
                    act_ratio = act_amt / base_amt
            vol_min = None
            with np.errstate(invalid="ignore", divide="ignore"):
                seg = np.zeros(T - T0 + 1, dtype=float)
                ok = (vma20[T0:T + 1] > 0) & np.isfinite(vma5[T0:T + 1]) & np.isfinite(vma20[T0:T + 1])
                seg[ok] = vma5[T0:T + 1][ok] / vma20[T0:T + 1][ok]
                if ok.any():
                    vol_min = float(np.min(seg[ok]))
            vol_ok = bool(act_ratio is not None and act_ratio >= mw.VOL_ACT_MIN_RATIO
                          and vol_min is not None and vol_min <= mw.VOL_MIN_V520_MAX)
            if not (root and qual and vol_ok):
                continue

            # ---- 前向表现 ----
            next_d = next_cal.get(td)
            e = idx_map.get(next_d) if next_d else None
            entry_ok = bool(e is not None and e > T and opens[e] > 0)
            op = float(opens[e]) if entry_ok else np.nan
            ret = {
                "entry_date": next_d if entry_ok else None,
                "entry_open": round(op, 4) if entry_ok else None,
                "entry_ok": entry_ok,
            }
            cost = mw.COST
            # 固定 20/40/60 日净收益（T+1 开盘 -> 第 H 日收盘）
            for H in (5, 10, 20, 40, 60):
                ex = e + H - 1 if entry_ok else None
                if ex is not None and ex < len(dates):
                    ret[f"net_f{H}"] = round((float(closes[ex]) / op - 1.0) * 100.0 - cost * 100.0, 2)
                    ret[f"raw_f{H}"] = round((float(closes[ex]) / op - 1.0) * 100.0, 2)
                else:
                    ret[f"net_f{H}"] = None
                    ret[f"raw_f{H}"] = None
            # 生产 MA10 退出（收盘跌破 MA10 -> 次日开盘卖；最长 MAX_HOLD 日）
            if entry_ok:
                breach = None
                for x in range(e, min(e + MAX_HOLD, len(dates) - 1)):
                    if np.isfinite(ma10[x]) and closes[x] < ma10[x]:
                        breach = x
                        break
                if breach is not None and breach + 1 < len(dates):
                    xp = float(opens[breach + 1])
                    xd = dates[breach + 1]
                    hold = breach + 1 - e
                    exited = True
                else:
                    # 至末日仍持有：按末日收盘估值（或达到 MAX_HOLD 后末日）
                    end_i = min(e + MAX_HOLD - 1, len(dates) - 1)
                    xp = float(closes[end_i])
                    xd = dates[end_i]
                    hold = end_i - e
                    exited = False
                ret["ma10_exit_date"] = xd
                ret["ma10_exit_px"] = round(xp, 4)
                ret["ma10_exited"] = exited
                ret["ma10_hold_days"] = int(hold)
                ret["net_ma10"] = round((xp / op - 1.0) * 100.0 - cost * 100.0, 2)
            else:
                ret.update({"ma10_exit_date": None, "ma10_exit_px": None, "ma10_exited": None,
                            "ma10_hold_days": None, "net_ma10": None})
            # 最大有利变动（收盘口径，60 / 120 交易日）
            for H in (60, 120):
                if entry_ok:
                    end_i = min(e + H, len(dates))  # e..e+H-1
                    mx = float(np.max(closes[e:end_i]))
                    ret[f"max_close_{H}pct"] = round((mx / op - 1.0) * 100.0, 2)
                else:
                    ret[f"max_close_{H}pct"] = None
            # 主升浪判词：
            #  A) 严格：信号后出现 V0.3 口径主升浪（低点 >= 信号日）
            strict_legs = [L for L in legs if L[0] >= T and L[1] > T]
            #  B) 信号后仍有一段主升浪，且从信号日收盘到该波段高点 >=30%（中途上车也算）
            fwd_legs = [L for L in legs if L[1] > T and L[3] / float(closes[T]) - 1.0 >= WAVE_MIN_GAIN]
            ret["zz_mainwave_start"] = bool(strict_legs)
            ret["zz_mainwave_start_date"] = dates[strict_legs[0][0]] if strict_legs else None
            ret["zz_mainwave_peak_date"] = dates[strict_legs[0][1]] if strict_legs else None
            ret["zz_mainwave_gain_pct"] = round((strict_legs[0][5]) * 100.0, 2) if strict_legs else None
            ret["zz_forward_leg"] = bool(fwd_legs)
            if fwd_legs:
                # 取信号后涨幅最大的那一段（通常第一段即可）
                best = max(fwd_legs, key=lambda L: L[3] / float(closes[T]))
                ret["zz_fwd_peak_date"] = dates[best[1]]
                ret["zz_fwd_gain_from_signal_pct"] = round((best[3] / float(closes[T]) - 1.0) * 100.0, 2)
            else:
                ret["zz_fwd_peak_date"] = None
                ret["zz_fwd_gain_from_signal_pct"] = None
            ret["forward_30_60"] = bool(ret.get("max_close_60pct") is not None and ret["max_close_60pct"] >= 30.0)
            ret["forward_30_120"] = bool(ret.get("max_close_120pct") is not None and ret["max_close_120pct"] >= 30.0)

            row = {
                "signal_date": td, "code": kcode, "name": names.get(kcode, ""), "board": boards.get(kcode, ""),
                "trigger_date": dates[T0], "days_since_trig": int(T - T0), "close": round(c, 3),
                "dd_from_peak_pct": round(dd, 2) if dd is not None else None,
                "pre_spread_min5_pct": round(pre_spread, 2) if pre_spread is not None else None,
                "buy_v520": round(v520, 3) if v520 is not None else None,
                "act_ratio": round(act_ratio, 3) if act_ratio is not None else None,
                "vol_min_v520": round(vol_min, 3) if vol_min is not None else None,
                "ret1_pct": round(float(arr["ret1"][T]) * 100.0, 2) if np.isfinite(arr["ret1"][T]) else None,
                **ret,
            }
            row["pool_first"] = (kcode, dates[T0]) not in episode_done
            if row["pool_first"]:
                episode_done.add((kcode, dates[T0]))
            signals.append(row)

    df = pd.DataFrame(signals)
    if len(df):
        df = df.sort_values(["signal_date", "code"]).reset_index(drop=True)
        df.to_csv(OUT / "signals_recent_year.csv", index=False, encoding="utf-8-sig")
        # 每池首个信号
        ep = df[df["pool_first"]].copy().reset_index(drop=True)
        ep.to_csv(OUT / "episodes_pool_first.csv", index=False, encoding="utf-8-sig")
    else:
        ep = df
    summary = {
        "signal_window": [SIGNAL_START, SIGNAL_END],
        "data_end": "2026-12-30",
        "n_signal_rows": int(len(df)),
        "n_signal_days": int(df.signal_date.nunique()) if len(df) else 0,
        "n_stocks": int(df.code.nunique()) if len(df) else 0,
        "n_pool_first": int(ep.shape[0]),
        "n_pool_first_stocks": int(ep.code.nunique()) if len(ep) else 0,
    }
    for label, d in [("all", df), ("pool_first", ep)]:
        if not len(d):
            continue
        m = {}
        for col in ["net_f5", "net_f10", "net_f20", "net_f40", "net_f60", "net_ma10",
                    "max_close_60pct", "max_close_120pct"]:
            x = pd.to_numeric(d[col], errors="coerce").dropna()
            m[col] = {"n": int(len(x)), "mean": round(float(x.mean()), 2) if len(x) else None,
                      "median": round(float(x.median()), 2) if len(x) else None,
                      "win_pct": round(float((x > 0).mean() * 100.0), 1) if len(x) else None}
        for col in ["zz_mainwave_start", "zz_forward_leg", "forward_30_60", "forward_30_120"]:
            m[col] = {"n": int(len(d)), "yes": int(d[col].sum()),
                      "pct": round(float(d[col].mean() * 100.0), 1)}
        summary[label] = m
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print(f"[done] {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
