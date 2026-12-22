# -*- coding: utf-8 -*-
"""OSC 买点窗口探索：10:00 之后「价格稳定在 VWAP 之上」再买，是否提升收益？

研究问题（owner 2026-12-22）：
  OSC 目前唯一买点是 10:00（09:30~10:00 棒确认 gap held / above prev close / above VWAP）。
  如果 10:00 后价格稳定在日内 VWAP 之上，改在其它时点买（或增加多个买入窗口），
  是否比 10:00 基准买点更优？

数据（全离线，只读，不写生产账本、不下单）：
  · 生产 PIT 归档候选池：t_io/validation/osc_hist_replay1/hist1_20261218_005/qualified_pool/
    （reason=ok；sample 2026-10-19..2026-12-10，保证 D+5 在数据覆盖内）
  · 5min：优先 hist1 同源 Tushare 修复 overlay
    t_io/validation/osc_entry_quality_repair_20261218/minutes/（9/1~12/17，922 只）
    缺失时回退生产缓存 t_io/cache/tushare_mins/（只读，不修改）
  · 情绪温度：t_io/index_regime/composite_temp.json（D-1 sent_ma 决定 Tcombo 分层）
  · 交易日历：t_io/cache/daily_kline/index_sh000001.json

口径：
  · 基准事件：归档 qualified_pool 的 reason=ok 行（当前生产 G8 gap_cap=0.08 作为主样本，
    额外保留 gap>8% 敏感性）；entry 价统一用 5min 10:00 close，和后续窗口同口径。
  · VWAP：09:35 起累计 typical_price*volume / volume（Tushare 5min 无 amount；
    与既有研究 _vwap_of_bars 同口径）。基准 10:00 的站上 VWAP 由归档生产信号保证，
    后续窗口稳定性从 10:05 起算，避免 5min 代理 VWAP 与 GM amount/volume 的毫厘差污染。
  · 窗口：primary = 10:30 / 11:00 / 13:30 / 14:00 / 14:30；
           sensitivity = 10:15 / 11:30 / 14:50。
  · 稳定定义（截至 w 的已完成 5min 棒）：
      none     : 仅要求 w 时 close > VWAP(w)（只看当前站上）
      strict   : 10:05..w 每根 close 都 > 对应累计 VWAP
      relaxed  : 10:05..w 中 >=80% 根 close > 累计 VWAP 且 w 时 close > VWAP
      last30   : w 之前最近 6 根（30 分钟）close 均 > 对应累计 VWAP
  · 退出（同一退出规则对基准与各窗口逐事件/组合一致）：
      fixed_d1_1000 / fixed_d1_close / fixed_d5_close：固定持有到期，纯买入时点隔离
      prod       ：当前生产 Tcombo 规则代理（pop 目标 -0.5%；temp<=40 3 日/-3% 普适止损；
                   temp>60 5 日/SL5 只深；其余 5 日/SL5 只深），
                   D+1 早盘 09:35~10:00 high 触发 pop 按 D+1 10:00 close 成交，
                   之后每日 14:50 检查到期/止损。退出价均取 5min 同口径。
  · 成本：买费 9.54bp + 卖费 59.54bp（W50 研究统一口径），净收益扣除双边成本。
  · 组合：每日按原 gap 降序取 top4，每票 100k/每日 400k（空槽现金收益 0）。
      * 单窗口替换臂：在满足 filter 的事件里选 top4，w 时买入。
      * 多窗口择时臂（wait_stable）：沿用全 baseline 事件按 gap 选 top4；每票等待到
        第一个满足 filter 的窗口才买（10:30/11:00/13:30/14:00/14:30），从未满足则跳过。
"""
from __future__ import annotations

import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]

HIST = ROOT / "t_io/validation/osc_hist_replay1/hist1_20261218_005"
OVERLAY = ROOT / "t_io/validation/osc_entry_quality_repair_20261218/minutes"
BASE_MIN = ROOT / "t_io/cache/tushare_mins"
DAILY = ROOT / "t_io/cache/daily_kline"
TEMP_FP = ROOT / "t_io/index_regime/composite_temp.json"
OUT = ROOT / "t_io/validation/osc_entry_vwap_windows_20261222"

START, END = "2026-10-19", "2026-12-10"
EXCLUDED_DATES = {"2026-10-22"}  # prescreen generated_at 10:02:02 (非盘前 PIT)
ENTRY_CLOCKS = ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")
AFTER_1000 = tuple(f"10:{m:02d}" for m in range(5, 60, 5)) + ("11:00",) + tuple(
    f"11:{m:02d}" for m in range(5, 31, 5)) + tuple(
    f"13:{m:02d}" for m in range(5, 60, 5)) + tuple(
    f"14:{m:02d}" for m in range(0, 55, 5)) + ("15:00",)
PRIMARY_WINDOWS = ("10:30", "11:00", "13:30", "14:00", "14:30")
SENS_WINDOWS = ("10:15", "11:30", "14:50")
WINDOWS = PRIMARY_WINDOWS + SENS_WINDOWS
FILTERS = ("none", "strict", "relaxed", "last30")
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
COST = FEE_BUY + FEE_SELL
GAP_CAP = 0.08
TOP_N = 4
SLOTS = 4  # 每日 400k / 单票 100k


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _suffix(code: str) -> str:
    return "SH" if str(code).startswith(("5", "6", "9")) else "SZ"


def _read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def load_minute_rows(code: str):
    """返回 ({date: {clock: bar}}, source)。overlay 优先，base 回退。"""
    suf = _suffix(code)
    op = OVERLAY / f"{code}.{suf}_5min.json"
    bp = BASE_MIN / f"{code}.{suf}_5min.json"
    if op.exists():
        path, src = op, "repair_overlay"
    elif bp.exists():
        path, src = bp, "prod_cache"
    else:
        return {}, "missing"
    payload = _read_json(path)
    out = defaultdict(dict)
    for r in payload.get("rows") or []:
        if not isinstance(r, dict):
            continue
        t = str(r.get("time") or "")
        if len(t) < 16:
            continue
        out[t[:10]][t[11:16]] = r
    return out, src


def _bar_ok(bar) -> bool:
    if not isinstance(bar, dict):
        return False
    try:
        o, h, l, c, v = (float(bar[k]) for k in ("open", "high", "low", "close", "volume"))
    except Exception:
        return False
    if not all(math.isfinite(x) for x in (o, h, l, c, v)):
        return False
    if min(o, h, l, c) <= 0 or v <= 0:
        return False
    return h >= l and l <= o <= h and l <= c <= h


def day_complete(day: dict, clocks) -> bool:
    return all(_bar_ok(day.get(c)) for c in clocks)


def _tp(bar) -> float:
    return (float(bar["high"]) + float(bar["low"]) + float(bar["close"])) / 3.0


def load_trading_days():
    d = _read_json(DAILY / "index_sh000001.json")
    return sorted({str(r.get("date"))[:10] for r in d.get("rows") or []})


def load_temps():
    d = _read_json(TEMP_FP)
    out = {}
    for k, v in d.items():
        if isinstance(v, dict) and _num(v.get("sent_ma")) is not None:
            out[str(k)[:10]] = _num(v.get("sent_ma"))
    return out


def load_pool():
    rows = []
    pdir = HIST / "qualified_pool"
    for p in sorted(pdir.glob("*.csv")):
        d = p.stem
        if not (START <= d <= END):
            continue
        if d in EXCLUDED_DATES:
            continue
        with p.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                rows.append({
                    "date": d, "code": str(r["code"]).zfill(6), "name": r.get("name", ""),
                    "board": r.get("board", ""), "gap": _num(r.get("gap")),
                    "entry_price_archive": _num(r.get("entry_price")),
                    "prev_close": _num(r.get("prev_close")), "ma20": _num(r.get("ma20")),
                    "dev20": _num(r.get("dev20")),
                })
    return rows


def layered(temp):
    """当前生产 DEFAULTS (pop -0.5%) 的 Tcombo 分层；temp 为 D-1 sent_ma。"""
    if temp is not None and temp <= 40.0:
        return -0.005, 3, 0.03, True
    if temp is not None and temp > 60.0:
        return -0.005, 5, 0.05, False
    return -0.005, 5, 0.05, False


def net_return(entry, exit_px):
    if not entry or not exit_px or entry <= 0 or exit_px <= 0:
        return None
    return exit_px / entry * (1.0 - FEE_SELL) / (1.0 + FEE_BUY) - 1.0


def exit_prod(code_days, cal_idx, entry_date, entry_px, temp, dev20):
    """当前生产退出规则代理。要求调用方已验证所需 forward 数据。返回 (exit_date, reason, px)。"""
    pop, hold_days, stop_pct, universal = layered(temp)
    dates = cal_idx["dates"]
    if entry_date not in cal_idx["pos"]:
        return None, "no_calendar", None
    i0 = cal_idx["pos"][entry_date]
    deep = dev20 is not None and dev20 < -0.07
    for k in range(1, hold_days + 1):
        if i0 + k >= len(dates):
            return None, "censored", None
        d = dates[i0 + k]
        day = code_days.get(d, {})
        if k == 1:
            e1 = [day.get(c) for c in ENTRY_CLOCKS]
            if any(b is None for b in e1):
                return None, "missing_e1", None
            hi = max(float(b["high"]) for b in e1)
            if hi >= entry_px * (1.0 + pop):
                px = float(day["10:00"]["close"])
                return d, "pop_sell", px
        b1450 = day.get("14:50")
        if not _bar_ok(b1450):
            return None, "missing_1450", None
        px1450 = float(b1450["close"])
        if k >= hold_days:
            return d, "horizon_expired", px1450
        if (universal or deep) and px1450 < entry_px * (1.0 - stop_pct):
            return d, "sl5_deep", px1450
    return None, "no_exit", None


def _mean(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def _median(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    n = len(vals)
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0


def _st(vals):
    vals = [float(v) for v in vals if v is not None]
    if not vals:
        return {"n": 0, "mean": None, "median": None, "win": None}
    return {
        "n": len(vals),
        "mean": _mean(vals),
        "median": _median(vals),
        "win": sum(1 for v in vals if v > 0) / len(vals),
    }


def cluster_stats(event_diffs):
    """event_diffs: list of (date, diff)。按日聚均值后做 cluster t。"""
    by = defaultdict(list)
    for d, v in event_diffs:
        if v is not None:
            by[d].append(v)
    if not by:
        return {"n": 0, "n_days": 0, "mean": None, "mean_daily": None, "t": None}
    daily = [sum(vs) / len(vs) for vs in by.values()]
    allv = [v for vs in by.values() for v in vs]
    m = _mean(daily)
    t = None
    if len(daily) >= 2:
        var = sum((x - m) ** 2 for x in daily) / (len(daily) - 1)
        if var > 0:
            t = m / math.sqrt(var / len(daily))
    return {"n": len(allv), "n_days": len(by), "mean": _mean(allv),
            "mean_daily": m, "median": _median(allv), "t": t,
            "win": sum(1 for v in allv if v > 0) / len(allv) if allv else None}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    trading_days = load_trading_days()
    cal_idx = {"dates": trading_days, "pos": {d: i for i, d in enumerate(trading_days)}}
    temps = load_temps()
    pool = load_pool()

    by_code = defaultdict(list)
    for r in pool:
        by_code[r["code"]].append(r)

    events = []
    problems = defaultdict(int)
    source_counts = defaultdict(int)
    need_clocks = tuple(dict.fromkeys(list(ENTRY_CLOCKS) + list(AFTER_1000) + ["15:00"]))
    for code, rows in sorted(by_code.items()):
        mdays, src = load_minute_rows(code)
        source_counts[src] += 1
        for r in rows:
            d = r["date"]
            if d not in cal_idx["pos"]:
                problems["date_not_in_calendar"] += 1
                continue
            i0 = cal_idx["pos"][d]
            if i0 + 5 >= len(trading_days):
                problems["no_d5_calendar"] += 1
                continue
            fwd_dates = trading_days[i0 + 1:i0 + 6]
            if fwd_dates[-1] > "2026-12-17":
                problems["d5_after_overlay_cutoff"] += 1
                continue
            day = mdays.get(d, {})
            if not day_complete(day, need_clocks):
                problems["entry_day_incomplete"] += 1
                continue
            fwd_ok = True
            for fd in fwd_dates:
                fday = mdays.get(fd, {})
                if not day_complete(fday, need_clocks):
                    fwd_ok = False
                    problems["forward_day_incomplete"] += 1
                    break
            if not fwd_ok:
                continue
            prev_day = trading_days[i0 - 1] if i0 > 0 else None
            temp = temps.get(prev_day) if prev_day else None
            pc, ma = r["prev_close"], r["ma20"]
            if pc is None or pc <= 0 or ma is None or ma <= 0:
                problems["invalid_prev_or_ma"] += 1
                continue
            p1000 = float(day["10:00"]["close"])
            low30 = min(float(day[c]["low"]) for c in ENTRY_CLOCKS)
            base_signal = (pc < ma and low30 >= pc and p1000 > pc)
            if not base_signal:
                problems["base_signal_fail_5min"] += 1
                continue
            gap_calc = p1000 / pc - 1.0
            # 累计 VWAP（09:35 起）
            cum_pv = 0.0
            cum_v = 0.0
            vwap_at = {}
            for c in ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00") + AFTER_1000:
                if c not in day:
                    continue
                b = day[c]
                v = float(b["volume"])
                cum_pv += _tp(b) * v
                cum_v += v
                vwap_at[c] = (cum_pv / cum_v) if cum_v > 0 else None
            after_seq = [c for c in AFTER_1000 if c in vwap_at]
            post_above = []
            for c in after_seq:
                vw = vwap_at.get(c)
                post_above.append((c, bool(vw and float(day[c]["close"]) > vw)))
            post_map = dict(post_above)
            win_data = {}
            for w in WINDOWS:
                if w not in vwap_at:
                    continue
                px = float(day[w]["close"])
                vw = vwap_at[w]
                curr_above = bool(vw and px > vw)
                post_to_w = [b for (c, b) in post_above if c <= w]
                strict = bool(curr_above and post_to_w and all(post_to_w))
                frac = (sum(1 for x in post_to_w if x) / len(post_to_w)) if post_to_w else 0.0
                relaxed = bool(curr_above and len(post_to_w) > 0 and frac >= 0.8)
                last_clocks = [c for c in after_seq if c <= w][-6:]
                last_above = [post_map.get(c) for c in last_clocks]
                last30 = bool(curr_above and len(last_above) == 6 and all(last_above))
                filters = {"none": curr_above, "strict": strict,
                           "relaxed": relaxed, "last30": last30}
                win_data[w] = {
                    "px": px, "vwap": vw, "curr_above": curr_above,
                    "frac_above": frac, "filters": filters,
                    "price_chg_vs_1000": px / p1000 - 1.0,
                }

            def returns_for(entry_px):
                d1, d5 = fwd_dates[0], fwd_dates[4]
                d1_1000 = float(mdays[d1]["10:00"]["close"])
                d1_close = float(mdays[d1]["15:00"]["close"])
                d5_close = float(mdays[d5]["15:00"]["close"])
                ex_d, ex_r, ex_px = exit_prod(mdays, cal_idx, d, entry_px, temp, r["dev20"])
                return {
                    "fixed_d1_1000": net_return(entry_px, d1_1000),
                    "fixed_d1_close": net_return(entry_px, d1_close),
                    "fixed_d5_close": net_return(entry_px, d5_close),
                    "prod": net_return(entry_px, ex_px) if ex_px else None,
                    "_prod_exit_date": ex_d, "_prod_exit_reason": ex_r, "_prod_exit_px": ex_px,
                }

            base_ret = returns_for(p1000)
            ev = {
                "date": d, "code": code, "name": r["name"], "board": r["board"],
                "gap_archive": r["gap"], "gap_calc": gap_calc,
                "gap_cap_pass": bool(gap_calc <= GAP_CAP),
                "prev_close": pc, "ma20": ma, "dev20": r["dev20"],
                "p1000": p1000, "archive_entry_price": r["entry_price_archive"],
                "temp_prev": temp, "source": src,
                "base_ret": base_ret, "windows": win_data, "win_ret": {},
            }
            for w in WINDOWS:
                if w in win_data:
                    ev["win_ret"][w] = returns_for(win_data[w]["px"])
            events.append(ev)

    print("events", len(events), "dates", len({e["date"] for e in events}),
          "codes", len({e["code"] for e in events}), "sources", dict(source_counts))
    print("problems", dict(problems))

    fields = ["date", "code", "name", "board", "gap_archive", "gap_calc", "gap_cap_pass",
              "prev_close", "ma20", "dev20", "p1000", "archive_entry_price", "temp_prev",
              "source", "base_prod_ret", "base_exit_date", "base_exit_reason",
              "base_d1_1000", "base_d1_close", "base_d5_close"]
    for w in WINDOWS:
        fields += [f"p_{w}", f"vwap_{w}", f"chg_{w}", f"above_{w}",
                   f"strict_{w}", f"relaxed_{w}", f"last30_{w}", f"frac_{w}",
                   f"ret_prod_{w}", f"ret_d1_1000_{w}", f"ret_d1_close_{w}", f"ret_d5_close_{w}",
                   f"exit_reason_{w}"]
    out_events = []
    for e in events:
        row = {
            "date": e["date"], "code": e["code"], "name": e["name"], "board": e["board"],
            "gap_archive": e["gap_archive"], "gap_calc": e["gap_calc"],
            "gap_cap_pass": e["gap_cap_pass"], "prev_close": e["prev_close"],
            "ma20": e["ma20"], "dev20": e["dev20"], "p1000": e["p1000"],
            "archive_entry_price": e["archive_entry_price"], "temp_prev": e["temp_prev"],
            "source": e["source"],
            "base_prod_ret": e["base_ret"]["prod"],
            "base_exit_date": e["base_ret"]["_prod_exit_date"],
            "base_exit_reason": e["base_ret"]["_prod_exit_reason"],
            "base_d1_1000": e["base_ret"]["fixed_d1_1000"],
            "base_d1_close": e["base_ret"]["fixed_d1_close"],
            "base_d5_close": e["base_ret"]["fixed_d5_close"],
        }
        for w in WINDOWS:
            wd = e["windows"].get(w) or {}
            wr = e["win_ret"].get(w) or {}
            row.update({
                f"p_{w}": wd.get("px"), f"vwap_{w}": wd.get("vwap"),
                f"chg_{w}": wd.get("price_chg_vs_1000"),
                f"above_{w}": wd.get("curr_above"),
                f"strict_{w}": (wd.get("filters") or {}).get("strict"),
                f"relaxed_{w}": (wd.get("filters") or {}).get("relaxed"),
                f"last30_{w}": (wd.get("filters") or {}).get("last30"),
                f"frac_{w}": wd.get("frac_above"),
                f"ret_prod_{w}": wr.get("prod"),
                f"ret_d1_1000_{w}": wr.get("fixed_d1_1000"),
                f"ret_d1_close_{w}": wr.get("fixed_d1_close"),
                f"ret_d5_close_{w}": wr.get("fixed_d5_close"),
                f"exit_reason_{w}": wr.get("_prod_exit_reason"),
            })
        out_events.append(row)
    with (OUT / "events.csv").open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        wr.writeheader()
        for row in out_events:
            wr.writerow(row)

    main_events = [e for e in events if e["gap_cap_pass"]]
    print("main gap<=8%% events", len(main_events), "dates", len({e["date"] for e in main_events}))

    def summarize_events(evs):
        out = {"n": len(evs), "n_days": len({e["date"] for e in evs}), "base": {}, "windows": {}}
        for k in ("prod", "fixed_d1_1000", "fixed_d1_close", "fixed_d5_close"):
            vals = [e["base_ret"][k] for e in evs]
            out["base"][k] = _st(vals)
            out["base"][k + "_cluster"] = cluster_stats([(e["date"], e["base_ret"][k]) for e in evs])
        for w in WINDOWS:
            wout = {"n_present": sum(1 for e in evs if w in e["win_ret"]), "filters": {}}
            for flt in FILTERS:
                sel = [e for e in evs if w in e["win_ret"] and (e["windows"].get(w) or {}).get("filters", {}).get(flt)]
                skip = [e for e in evs if w in e["win_ret"] and not (e["windows"].get(w) or {}).get("filters", {}).get(flt)]
                fout = {
                    "n": len(sel), "n_days": len({e["date"] for e in sel}),
                    "n_skipped": len(skip),
                    "n_skipped_days": len({e["date"] for e in skip}),
                    "price_chg_mean": _mean([e["windows"][w]["price_chg_vs_1000"] for e in sel]),
                    "price_chg_median": _median([e["windows"][w]["price_chg_vs_1000"] for e in sel]),
                    "skip_base_prod_mean": _mean([e["base_ret"]["prod"] for e in skip]),
                    "measures": {},
                }
                for k in ("prod", "fixed_d1_1000", "fixed_d1_close", "fixed_d5_close"):
                    arm_vals = [e["win_ret"][w][k] for e in sel]
                    base_vals = [e["base_ret"][k] for e in sel]
                    paired = [(e["date"], e["win_ret"][w][k] - e["base_ret"][k])
                              for e in sel if e["win_ret"][w].get(k) is not None and e["base_ret"].get(k) is not None]
                    fout["measures"][k] = {
                        "arm": _st(arm_vals),
                        "base_same_subset": _st(base_vals),
                        "paired": cluster_stats(paired),
                    }
                # 价格变化分组：后移买入是否只是「更便宜」带来的机械收益
                fout["by_price_change"] = {}
                for label, lo, hi in (("le_0", None, 0.0), ("0_to_1pct", 0.0, 0.01),
                                      ("gt_1pct", 0.01, None)):
                    sub = [e for e in sel
                           if (lo is None or e["windows"][w]["price_chg_vs_1000"] > lo)
                           and (hi is None or e["windows"][w]["price_chg_vs_1000"] <= hi)]
                    fout["by_price_change"][label] = {
                        "n": len(sub),
                        "n_days": len({e["date"] for e in sub}),
                        "price_chg_mean": _mean([e["windows"][w]["price_chg_vs_1000"] for e in sub]),
                        "measures": {
                            k: cluster_stats([(e["date"], e["win_ret"][w][k] - e["base_ret"][k])
                                              for e in sub
                                              if e["win_ret"][w].get(k) is not None
                                              and e["base_ret"].get(k) is not None])
                            for k in ("prod", "fixed_d1_1000", "fixed_d5_close")
                        },
                    }
                wout["filters"][flt] = fout
            out["windows"][w] = wout
        # 时间块稳定性（只对主窗口 strict 产出，避免输出膨胀）
        blocks = (("S1", "2026-10-19", "2026-11-13"),
                  ("S2", "2026-11-16", "2026-11-27"),
                  ("S3", "2026-11-30", "2026-12-10"))
        out["blocks_strict"] = {}
        for w in PRIMARY_WINDOWS:
            out["blocks_strict"][w] = {}
            for name, a, b in blocks:
                sel = [e for e in evs
                       if a <= e["date"] <= b and w in e["win_ret"]
                       and (e["windows"].get(w) or {}).get("filters", {}).get("strict")]
                out["blocks_strict"][w][name] = {
                    "n": len(sel), "n_days": len({e["date"] for e in sel}),
                    "base_prod_mean": _mean([e["base_ret"]["prod"] for e in sel]),
                    "paired_prod": cluster_stats(
                        [(e["date"], e["win_ret"][w]["prod"] - e["base_ret"]["prod"])
                         for e in sel
                         if e["win_ret"][w].get("prod") is not None
                         and e["base_ret"].get("prod") is not None]),
                    "paired_d1_1000": cluster_stats(
                        [(e["date"], e["win_ret"][w]["fixed_d1_1000"] - e["base_ret"]["fixed_d1_1000"])
                         for e in sel
                         if e["win_ret"][w].get("fixed_d1_1000") is not None
                         and e["base_ret"].get("fixed_d1_1000") is not None]),
                }
        return out

    summary = {
        "meta": {
            "script": str(Path(__file__).resolve().relative_to(ROOT)),
            "start": START, "end": END,
            "excluded_dates": sorted(EXCLUDED_DATES),
            "n_pool_rows": len(pool),
            "n_events_all_gap": len(events),
            "n_events_main_gap08": len(main_events),
            "n_dates_main": len({e["date"] for e in main_events}),
            "n_codes_main": len({e["code"] for e in main_events}),
            "n_dates_all": len({e["date"] for e in events}),
            "windows": list(WINDOWS), "primary_windows": list(PRIMARY_WINDOWS),
            "filters": list(FILTERS),
            "fee_buy": FEE_BUY, "fee_sell": FEE_SELL,
            "gap_cap": GAP_CAP, "top_n": TOP_N, "slots": SLOTS,
            "problems": dict(problems),
            "sources": dict(source_counts),
            "temp_coverage_main": sum(1 for e in main_events if e["temp_prev"] is not None),
        },
        "all_gap": summarize_events(events),
        "main_gap08": summarize_events(main_events),
    }

    dates_all = sorted({e["date"] for e in main_events})

    def top4_daily(evs, entry_ret_fn):
        by = defaultdict(list)
        for e in evs:
            r = entry_ret_fn(e)
            if r is not None:
                by[e["date"]].append((e["gap_archive"] if e["gap_archive"] is not None else e["gap_calc"], e["code"], r, e))
        daily = {}
        detail = []
        for d in dates_all:
            picks = sorted(by.get(d, []), key=lambda x: (-x[0], x[1]))[:TOP_N]
            daily[d] = sum(x[2] for x in picks) / SLOTS if picks else 0.0
            for x in picks:
                detail.append({"date": d, "code": x[1], "gap": x[0], "ret": x[2]})
        return daily, detail

    def daily_stats(daily, base_daily=None):
        vals = [daily[d] for d in dates_all]
        active = [daily[d] for d in dates_all if abs(daily[d]) > 1e-15]
        out = {
            "mean_daily_all": _mean(vals),
            "mean_daily_active": _mean(active),
            "n_active_days": len(active),
            "n_days": len(dates_all),
            "sum_daily": sum(vals),
            "compound_daily": None,
            "win_daily": sum(1 for v in vals if v > 0) / len(vals) if vals else None,
        }
        nav = 1.0
        peak = 1.0
        mdd = 0.0
        for v in vals:
            nav *= (1.0 + v)
            peak = max(peak, nav)
            if peak > 0:
                mdd = min(mdd, nav / peak - 1.0)
        out["compound_daily"] = nav - 1.0
        out["max_drawdown"] = mdd
        if base_daily is not None:
            diffs = [(d, daily[d] - base_daily[d]) for d in dates_all]
            out["delta_vs_baseline"] = cluster_stats(diffs)
        return out

    base_daily, base_detail = top4_daily(main_events, lambda e: e["base_ret"]["prod"])
    port = {"baseline": daily_stats(base_daily), "windows": {}, "wait_stable": {}}
    port["baseline"]["n_trades"] = len(base_detail)
    port["baseline"]["mean_trade"] = _mean([x["ret"] for x in base_detail])
    worst2_base_days = sorted(dates_all, key=lambda d: base_daily[d])[:2]
    port["robustness"] = {
        "worst2_base_days": worst2_base_days,
        "worst2_base_returns": {d: base_daily[d] for d in worst2_base_days},
    }
    base_daily_by_measure = {}
    for k in ("prod", "fixed_d1_1000", "fixed_d1_close", "fixed_d5_close"):
        base_daily_by_measure[k], _ = top4_daily(main_events, lambda e, k=k: e["base_ret"][k])

    def daily_stats_robust(daily, base_daily):
        out = daily_stats(daily, base_daily)
        diffs = [(d, daily[d] - base_daily[d]) for d in dates_all]
        stop = set(worst2_base_days)
        out["delta_ex_worst2_base_days"] = cluster_stats([(d, v) for d, v in diffs if d not in stop])
        out["delta_ex_1110_1112"] = cluster_stats(
            [(d, v) for d, v in diffs if d not in ("2026-11-10", "2026-11-12")])
        return out

    for w in WINDOWS:
        port["windows"][w] = {}
        for flt in FILTERS:
            entry = {}
            arm_evs = [e for e in main_events
                       if w in e["win_ret"] and (e["windows"].get(w) or {}).get("filters", {}).get(flt)]
            for k in ("prod", "fixed_d1_1000", "fixed_d1_close", "fixed_d5_close"):
                daily, detail = top4_daily(arm_evs, lambda e, k=k, w=w: e["win_ret"][w][k])
                entry[k] = daily_stats_robust(daily, base_daily_by_measure[k])
                entry[k]["n_trades"] = len(detail)
                entry[k]["mean_trade"] = _mean([x["ret"] for x in detail])
            port["windows"][w][flt] = entry

    # 回踩/不追高：仅当 w 时价格 <= 10:00 基准价且稳定站上 VWAP 才买（否则跳过）
    port["pullback"] = {}
    for w in PRIMARY_WINDOWS + ("10:15", "11:30", "14:50"):
        port["pullback"][w] = {}
        for flt in ("strict", "relaxed", "none"):
            arm_evs = [e for e in main_events
                       if w in e["win_ret"]
                       and (e["windows"].get(w) or {}).get("filters", {}).get(flt)
                       and e["windows"][w]["price_chg_vs_1000"] <= 0.0]
            entry = {"n_events": len(arm_evs), "n_event_days": len({e["date"] for e in arm_evs})}
            for k in ("prod", "fixed_d1_1000", "fixed_d5_close"):
                daily, detail = top4_daily(arm_evs, lambda e, k=k, w=w: e["win_ret"][w][k])
                entry[k] = daily_stats_robust(daily, base_daily_by_measure[k])
                entry[k]["n_trades"] = len(detail)
                entry[k]["mean_trade"] = _mean([x["ret"] for x in detail])
            port["pullback"][w][flt] = entry

    wait_windows = ("10:30", "11:00", "13:30", "14:00", "14:30")
    for flt in ("none", "strict", "relaxed", "last30"):
        port["wait_stable"][flt] = {}
        for k in ("prod", "fixed_d1_1000", "fixed_d1_close", "fixed_d5_close"):
            chosen = []
            for e in main_events:
                w_sel = None
                for w in wait_windows:
                    if w in e["win_ret"] and (e["windows"].get(w) or {}).get("filters", {}).get(flt):
                        w_sel = w
                        break
                if w_sel is None:
                    continue
                e2 = dict(e)
                e2["_wait_ret"] = e["win_ret"][w_sel][k]
                e2["_wait_win"] = w_sel
                chosen.append(e2)
            daily, detail = top4_daily(chosen, lambda e: e.get("_wait_ret"))
            port["wait_stable"][flt][k] = daily_stats_robust(daily, base_daily_by_measure[k])
            port["wait_stable"][flt][k]["n_trades"] = len(detail)
            port["wait_stable"][flt][k]["mean_trade"] = _mean([x["ret"] for x in detail])
    summary["portfolio"] = port

    with (OUT / "summary.json").open("w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    pd_fields = ["arm", "window", "filter", "measure", "date", "code", "gap", "ret"]
    with (OUT / "portfolio_trades.csv").open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=pd_fields)
        wr.writeheader()
        for d in base_detail:
            wr.writerow({"arm": "baseline", "window": "10:00", "filter": "none",
                         "measure": "prod", "date": d["date"], "code": d["code"],
                         "gap": d["gap"], "ret": d["ret"]})
        for w in WINDOWS:
            for flt in FILTERS:
                arm_evs = [e for e in main_events
                           if w in e["win_ret"] and (e["windows"].get(w) or {}).get("filters", {}).get(flt)]
                _, detail = top4_daily(arm_evs, lambda e, w=w: e["win_ret"][w]["prod"])
                for d in detail:
                    wr.writerow({"arm": "single_window", "window": w, "filter": flt,
                                 "measure": "prod", "date": d["date"], "code": d["code"],
                                 "gap": d["gap"], "ret": d["ret"]})

    print("\n=== CANONICAL EVENT STATS (main gap<=8%) ===")
    for k, lab in (("prod", "prod_exit"), ("fixed_d1_1000", "D+1 10:00"),
                   ("fixed_d1_close", "D+1 close"), ("fixed_d5_close", "D+5 close")):
        s = summary["main_gap08"]["base"][k]
        cs = summary["main_gap08"]["base"][k + "_cluster"]
        print("%-12s n=%d mean=%+.3f%% med=%+.3f%% win=%.1f%% daily_t=%.2f" % (
            lab, s["n"], 100 * (s["mean"] or 0), 100 * (s["median"] or 0),
            100 * (s["win"] or 0), cs["t"] or 0))
    print("\n=== WINDOW EVENT PAIRED VS 10:00 (strict / prod_exit) ===")
    for w in WINDOWS:
        f = summary["main_gap08"]["windows"][w]["filters"]["strict"]
        if f["n"]:
            pm = f["measures"]["prod"]["paired"]
            print("%-6s n=%3d days=%2d chg=%+.2f%% arm=%+.2f%% base=%+.2f%% diff=%+.2f%% t=%.2f win=%.1f%% skip_base=%+.2f%%" % (
                w, f["n"], f["n_days"], 100 * (f["price_chg_mean"] or 0),
                100 * (f["measures"]["prod"]["arm"]["mean"] or 0),
                100 * (f["measures"]["prod"]["base_same_subset"]["mean"] or 0),
                100 * (pm["mean"] or 0), pm["t"] or 0, 100 * (pm["win"] or 0),
                100 * (f["skip_base_prod_mean"] or 0)))
        else:
            print(w, "n=0")
    print("\n=== PORTFOLIO (prod_exit, fixed 4 slots/day) ===")
    b = port["baseline"]
    print("baseline: mean_daily=%+.3f%% compound=%+.2f%% mdd=%.2f%%" % (
        100 * (b["mean_daily_all"] or 0), 100 * (b["compound_daily"] or 0),
        100 * (b["max_drawdown"] or 0)))
    for w in WINDOWS:
        for flt in ("strict", "relaxed"):
            p = port["windows"][w][flt]["prod"]
            dl = p["delta_vs_baseline"]
            print("%-6s %-7s active=%2d/%-2d mean_daily=%+.3f%% delta=%+.3f%% t=%.2f comp=%+.2f%% mdd=%.2f%%" % (
                w, flt, p["n_active_days"], p["n_days"], 100 * (p["mean_daily_all"] or 0),
                100 * (dl["mean"] or 0), dl["t"] or 0, 100 * (p["compound_daily"] or 0),
                100 * (p["max_drawdown"] or 0)))
    print("-- wait_stable (prod)")
    for flt in ("none", "strict", "relaxed", "last30"):
        p = port["wait_stable"][flt]["prod"]
        dl = p["delta_vs_baseline"]
        print("%-8s mean_daily=%+.3f%% delta=%+.3f%% t=%.2f comp=%+.2f%% trades=%d" % (
            flt, 100 * (p["mean_daily_all"] or 0), 100 * (dl["mean"] or 0),
            dl["t"] or 0, 100 * (p["compound_daily"] or 0), p.get("n_trades", 0)))
    print("saved", OUT)


if __name__ == "__main__":
    main()
