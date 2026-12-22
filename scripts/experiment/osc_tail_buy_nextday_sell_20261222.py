# -*- coding: utf-8 -*-
"""OSC 尾盘买入 + 次日高抛探索（2026-12-22，owner 追加问题）。

问题：如果不做 10:00/盘中买点，改成「尾盘买入（14:50/15:00 收盘附近）+ 第二天直接高抛」，
是否有收益提升？

三条研究线（全离线只读，不改生产/账本/下单）：
  A. 同一批归档 10:00 OSC qualified_pool 信号：
     把买点从 10:00 换到尾盘（14:50/15:00），并检查尾盘 VWAP 稳定过滤；
     同事件配对 vs 10:00 基准，看「买点换尾盘」本身好坏。
  B. 新增「尾盘 OSC 信号」：
     prescreen 弱候选（prev_close<MA20），尾盘时全天（09:35~尾盘）low>=prev_close、
     close>prev_close、close>累计 VWAP、非涨停，套稳定过滤；
     买尾盘，卖次日。对比同批 baseline_ok 10:00 信号。
  C. 次日卖出方式网格：
     D+1 open / D+1 10:00 / D+1 close / 早盘目标限价（+1/2/3/5%，未触及回退 D+1 10:00）/
     全日目标限价（未触及回退 D+1 close）/ 理论当日最高价（上界，不可执行）。
     所有收益扣双边成本 9.54bp + 59.54bp。

数据：同 2026-12-22 VWAP 窗口研究；5min overlay 优先、base 缓存回退；
主样本要求 D..D+5 全路径完整（与上一研究同口径），prescreen 中不做 10:00 过滤的
尾盘候选样本会更大，只用完整路径事件。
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
if str(ROOT / "scripts/experiment") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts/experiment"))
import osc_entry_vwap_windows_20261222 as R  # noqa: E402

PS_DIR = ROOT / "t_io/state/weak_strong_book"
OUT = ROOT / "t_io/validation/osc_tail_buy_nextday_sell_20261222"

TAIL_CLOCKS = ("14:50", "15:00")
FULL_AFTER_1000 = (
    tuple(f"10:{m:02d}" for m in range(5, 60, 5)) + ("11:00",) +
    tuple(f"11:{m:02d}" for m in range(5, 31, 5)) +
    tuple(f"13:{m:02d}" for m in range(5, 60, 5)) +
    tuple(f"14:{m:02d}" for m in range(0, 60, 5)) + ("15:00",)
)
TAIL_NEED = tuple(dict.fromkeys(list(R.ENTRY_CLOCKS) + list(FULL_AFTER_1000) + ["15:00"]))
STABILITY = ("none", "strict", "relaxed", "last30")
TARGETS = (0.01, 0.02, 0.03, 0.05)
EXIT_KEYS = ("d1_open", "d1_1000", "d1_1450", "d1_close", "d1_mhigh_theory",
             "d1_high_theory") + tuple(
    f"m_target_{int(t*100)}" for t in TARGETS) + tuple(
    f"f_target_{int(t*100)}" for t in TARGETS) + tuple(
    f"m_hit_{int(t*100)}" for t in TARGETS) + tuple(
    f"f_hit_{int(t*100)}" for t in TARGETS)


def limit_up_price(pc: float, code: str) -> float:
    pct = 0.20 if str(code).startswith(("30", "68")) else 0.10
    return round(pc * (1.0 + pct), 2)


def _bar(day, clock):
    b = day.get(clock)
    return b if R._bar_ok(b) else None


def tail_features(day, entry_clock):
    """尾盘特征：entry_clock 收盘买入；只用 <= entry_clock 的已完成棒。"""
    if not R._bar_ok(day.get(entry_clock)):
        return None
    seq_pre = [c for c in ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00") + FULL_AFTER_1000
               if c <= entry_clock and _bar(day, c)]
    if entry_clock not in seq_pre:
        return None
    cum_pv = 0.0
    cum_v = 0.0
    vwap_at = {}
    for c in seq_pre:
        b = day[c]
        v = float(b["volume"])
        cum_pv += R._tp(b) * v
        cum_v += v
        vwap_at[c] = (cum_pv / cum_v) if cum_v > 0 else None
    close_entry = float(day[entry_clock]["close"])
    vw = vwap_at.get(entry_clock)
    curr_above = bool(vw and close_entry > vw)
    post_clocks = [c for c in seq_pre if c > "10:00"]
    post_above = [bool(vwap_at.get(c) and float(day[c]["close"]) > vwap_at[c])
                  for c in post_clocks]
    strict = bool(curr_above and post_above and all(post_above))
    frac = sum(1 for x in post_above if x) / len(post_above) if post_above else 0.0
    relaxed = bool(curr_above and post_above and frac >= 0.8)
    last_clocks = post_clocks[-6:]
    last30 = bool(curr_above and len(last_clocks) == 6
                  and all(vwap_at.get(c) and float(day[c]["close"]) > vwap_at[c]
                          for c in last_clocks))
    low_session = min(float(day[c]["low"]) for c in seq_pre)
    return {
        "close": close_entry, "vwap": vw, "above_vwap": curr_above,
        "frac_above": frac,
        "filters": {"none": curr_above, "strict": strict,
                    "relaxed": relaxed, "last30": last30},
        "low_session": low_session,
    }


def next_day_exits(mdays, d1, entry_px, pc, code):
    """D+1 多种高抛口径（net_return 已扣双边费）。"""
    if not R.day_complete(d1, TAIL_NEED):
        return None
    b0930 = _bar(d1, "09:30")
    b0935 = d1["09:35"]
    open_px = float(b0930["open"]) if b0930 else float(b0935["open"])
    morning_bars = ([b0930] if b0930 else []) + [d1[c] for c in R.ENTRY_CLOCKS]
    morning_high = max(float(b["high"]) for b in morning_bars)
    day_bars = ([b0930] if b0930 else []) + [d1[c] for c in R.ENTRY_CLOCKS + FULL_AFTER_1000]
    day_high = max(float(b["high"]) for b in day_bars)
    c1000 = float(d1["10:00"]["close"])
    c1450 = float(d1["14:50"]["close"])
    c1500 = float(d1["15:00"]["close"])
    out = {
        "d1_open": R.net_return(entry_px, open_px),
        "d1_1000": R.net_return(entry_px, c1000),
        "d1_1450": R.net_return(entry_px, c1450),
        "d1_close": R.net_return(entry_px, c1500),
        "d1_mhigh_theory": R.net_return(entry_px, morning_high),
        "d1_high_theory": R.net_return(entry_px, day_high),
    }
    for t in TARGETS:
        k = int(t * 100)
        target = entry_px * (1.0 + t)
        # 早盘目标限价：开盘已高于目标按开盘价成交（价格改善），否则触及目标按目标价；
        # 未触及 -> D+1 10:00 收盘。
        if open_px >= target:
            px_m, hit_m = open_px, True
        elif morning_high >= target:
            px_m, hit_m = target, True
        else:
            px_m, hit_m = c1000, False
        out[f"m_target_{k}"] = R.net_return(entry_px, px_m)
        out[f"m_hit_{k}"] = hit_m
        # 全日目标限价：未触及 -> D+1 close
        if open_px >= target:
            px_f, hit_f = open_px, True
        elif day_high >= target:
            px_f, hit_f = target, True
        else:
            px_f, hit_f = c1500, False
        out[f"f_target_{k}"] = R.net_return(entry_px, px_f)
        out[f"f_hit_{k}"] = hit_f
    out["_d1_open_px"] = open_px
    out["_d1_morning_high"] = morning_high
    out["_d1_day_high"] = day_high
    return out


def summarize_returns(events, ret_key):
    vals, pairs, hits = [], [], []
    for e in events:
        r = e.get("ret", {}).get(ret_key)
        if r is None:
            continue
        vals.append(r)
        pairs.append((e["date"], r))
        if ret_key.startswith(("m_target_", "f_target_")):
            hk = ret_key.replace("m_target_", "m_hit_").replace("f_target_", "f_hit_")
            if hk in e.get("ret", {}):
                hits.append(1.0 if e["ret"][hk] else 0.0)
    cl = R.cluster_stats(pairs)
    return {
        "n": len(vals),
        "mean": R._mean(vals),
        "median": R._median(vals),
        "win": sum(1 for v in vals if v > 0) / len(vals) if vals else None,
        "cluster_t": cl["t"],
        "n_days": cl["n_days"],
        "hit_rate": (sum(hits) / len(hits)) if hits else None,
    }


def summarize_portfolio(events, ret_key, dates_all, rank_key="gap10"):
    by = defaultdict(list)
    for e in events:
        r = e.get("ret", {}).get(ret_key)
        if r is None:
            continue
        rank = e.get(rank_key)
        if rank is None:
            continue
        by[e["date"]].append((rank, e["code"], r))
    daily = {}
    detail = []
    for d in dates_all:
        picks = sorted(by.get(d, []), key=lambda x: (-x[0], x[1]))[:4]
        daily[d] = sum(x[2] for x in picks) / 4 if picks else 0.0
        for x in picks:
            detail.append({"date": d, "code": x[1], "gap": x[0], "ret": x[2]})
    vals = [daily[d] for d in dates_all]
    active = [v for v in vals if abs(v) > 1e-15]
    nav = 1.0
    peak = 1.0
    mdd = 0.0
    for v in vals:
        nav *= (1.0 + v)
        peak = max(peak, nav)
        mdd = min(mdd, nav / peak - 1.0)
    return {
        "n_trades": len(detail), "n_days": len(dates_all),
        "n_active_days": len(active),
        "mean_daily_all": R._mean(vals), "mean_daily_active": R._mean(active),
        "mean_trade": R._mean([x["ret"] for x in detail]),
        "compound_daily": nav - 1.0, "max_drawdown": mdd,
        "win_daily": sum(1 for v in vals if v > 0) / len(vals) if vals else None,
    }, daily


def load_prescreen_rows():
    rows = []
    for p in sorted(PS_DIR.glob("prescreen_2026-1*.json")):
        d = p.stem.split("_")[-1]
        if not (R.START <= d <= R.END) or d in R.EXCLUDED_DATES:
            continue
        try:
            x = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        ga = str(x.get("generated_at") or "")
        if x.get("ok") is False or (ga and ga >= f"{d} 10:00:00"):
            continue
        for code, info in (x.get("candidates") or {}).items():
            if not isinstance(info, dict):
                continue
            rows.append({"date": d, "code": str(code).zfill(6),
                         "name": info.get("name", ""), "board": info.get("board", ""),
                         "prev_close": R._num(info.get("prev_close")),
                         "ma20": R._num(info.get("ma20")), "source": "prescreen"})
    return rows


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    trading_days = R.load_trading_days()
    cal_idx = {"dates": trading_days, "pos": {d: i for i, d in enumerate(trading_days)}}
    temps = R.load_temps()
    need = TAIL_NEED

    def process_rows(rows, label, keep_all=False, require_vwap10=True):
        by = defaultdict(list)
        for r in rows:
            by[r["code"]].append(r)
        out = []
        problems = defaultdict(int)
        src_counts = defaultdict(int)
        for code, code_rows in sorted(by.items()):
            mdays, src = R.load_minute_rows(code)
            for r in code_rows:
                d = r["date"]
                if d not in cal_idx["pos"]:
                    problems["date_not_in_calendar"] += 1
                    continue
                i0 = cal_idx["pos"][d]
                if i0 + 5 >= len(trading_days):
                    problems["no_d5"] += 1
                    continue
                fwd_dates = trading_days[i0 + 1:i0 + 6]
                if fwd_dates[-1] > "2026-12-17":
                    problems["d5_after_cutoff"] += 1
                    continue
                day = mdays.get(d, {})
                if not R.day_complete(day, need):
                    problems["entry_incomplete"] += 1
                    continue
                if not all(R.day_complete(mdays.get(fd, {}), need) for fd in fwd_dates):
                    problems["forward_incomplete"] += 1
                    continue
                pc, ma = r["prev_close"], r["ma20"]
                if pc is None or ma is None or pc <= 0 or ma <= 0:
                    problems["bad_meta"] += 1
                    continue
                if not (pc < ma):
                    problems["not_weak"] += 1
                    continue
                src_counts[src] += 1
                close10 = float(day["10:00"]["close"])
                gap10 = close10 / pc - 1.0
                prev_day = trading_days[i0 - 1] if i0 > 0 else None
                temp = temps.get(prev_day) if prev_day else None
                dev20 = pc / ma - 1.0
                d1 = mdays[fwd_dates[0]]
                ev = {
                    "date": d, "code": code, "name": r.get("name", ""),
                    "board": r.get("board", ""), "source": src,
                    "prev_close": pc, "ma20": ma, "dev20": dev20,
                    "temp_prev": temp, "p1000": close10, "gap10": gap10,
                    "tail": {}, "ret": {}, "ret10": {},
                }
                for tc in TAIL_CLOCKS:
                    tf = tail_features(day, tc)
                    if tf is None:
                        continue
                    px = tf["close"]
                    limit_up = px >= limit_up_price(pc, code) - 0.001
                    gap_held = bool(tf["low_session"] >= pc and px > pc)
                    tail_ok = bool(px > pc and not limit_up)
                    rets = next_day_exits(mdays, d1, px, pc, code) or {}
                    ev["tail"][tc] = {
                        "px": px, "vwap": tf["vwap"], "above_vwap": tf["above_vwap"],
                        "filters": tf["filters"], "frac_above": tf["frac_above"],
                        "low_session": tf["low_session"], "gap_held": gap_held,
                        "above_pc": px > pc, "limit_up": limit_up,
                        "gap_tail": px / pc - 1.0, "ret": rets,
                    }
                # 10:00 baseline returns (only for events whose 10:00 signal is valid)
                low30 = min(float(day[c]["low"]) for c in R.ENTRY_CLOCKS)
                pv = sum(R._tp(day[c]) * float(day[c]["volume"]) for c in R.ENTRY_CLOCKS)
                vv = sum(float(day[c]["volume"]) for c in R.ENTRY_CLOCKS)
                vwap10 = pv / vv if vv else None
                base_signal = bool(pc < ma and low30 >= pc and close10 > pc
                                   and (not require_vwap10
                                        or (vwap10 and close10 > vwap10)))
                ev["base_signal"] = base_signal
                ev["vwap10"] = vwap10
                if base_signal:
                    ev["ret10"] = next_day_exits(mdays, d1, close10, pc, code) or {}
                out.append(ev)
        return out, dict(problems), dict(src_counts)

    # A. archive 10:00 pool (same 898 main events as VWAP-window study)
    pool = R.load_pool()
    archive_events, arch_probs, arch_src = process_rows(pool, "archive", require_vwap10=False)
    # primary archive: gap<=8% and base signal
    archive_main = [e for e in archive_events
                    if e["base_signal"] and e["gap10"] <= R.GAP_CAP]
    print("archive events", len(archive_events), "main", len(archive_main),
          "sources", arch_src, "problems", arch_probs)

    # B. prescreen weak candidates (complete path)
    ps_rows = load_prescreen_rows()
    print("prescreen rows", len(ps_rows), "codes", len({r["code"] for r in ps_rows}))
    ps_events, ps_probs, ps_src = process_rows(ps_rows, "prescreen")
    ps_base = [e for e in ps_events if e["base_signal"] and e["gap10"] <= R.GAP_CAP]
    print("prescreen complete events", len(ps_events), "baseline_ok gap<=8",
          len(ps_base), "sources", ps_src, "problems", ps_probs)

    # save events (flatten tail/ret for CSV)
    fields = ["date", "code", "name", "board", "source", "prev_close", "ma20", "dev20",
              "p1000", "gap10", "base_signal", "temp_prev"]
    for tc in TAIL_CLOCKS:
        fields += [f"tail_{tc}_px", f"tail_{tc}_gap", f"tail_{tc}_above_pc",
                   f"tail_{tc}_limit_up", f"tail_{tc}_gap_held", f"tail_{tc}_above_vwap",
                   f"tail_{tc}_strict", f"tail_{tc}_relaxed", f"tail_{tc}_last30",
                   f"tail_{tc}_frac"]
        fields += [f"tail_{tc}_ret_{k}" for k in EXIT_KEYS]
        fields += [f"base10_ret_{k}" for k in EXIT_KEYS]
    def write_events(path, evs):
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            wr.writeheader()
            for e in evs:
                row = {k: e.get(k) for k in ("date", "code", "name", "board", "source",
                                             "prev_close", "ma20", "dev20", "p1000",
                                             "gap10", "base_signal", "temp_prev")}
                for tc in TAIL_CLOCKS:
                    t = e["tail"].get(tc) or {}
                    ft = t.get("filters") or {}
                    row.update({
                        f"tail_{tc}_px": t.get("px"), f"tail_{tc}_gap": t.get("gap_tail"),
                        f"tail_{tc}_above_pc": t.get("above_pc"),
                        f"tail_{tc}_limit_up": t.get("limit_up"),
                        f"tail_{tc}_gap_held": t.get("gap_held"),
                        f"tail_{tc}_above_vwap": t.get("above_vwap"),
                        f"tail_{tc}_strict": ft.get("strict"),
                        f"tail_{tc}_relaxed": ft.get("relaxed"),
                        f"tail_{tc}_last30": ft.get("last30"),
                        f"tail_{tc}_frac": t.get("frac_above"),
                    })
                    tr = t.get("ret") or {}
                    br = e.get("ret10") or {}
                    for k in EXIT_KEYS:
                        row[f"tail_{tc}_ret_{k}"] = tr.get(k)
                        row[f"base10_ret_{k}"] = br.get(k)
                wr.writerow(row)
    write_events(OUT / "archive_events.csv", archive_events)
    write_events(OUT / "prescreen_events.csv", ps_events)

    def event_entry(e, tc, flt, family):
        t = e["tail"].get(tc)
        if not t:
            return None
        if not (t["filters"].get(flt) and t["above_pc"] and not t["limit_up"]):
            return None
        if family == "gap_held" and not t["gap_held"]:
            return None
        return t

    summary = {
        "meta": {
            "archive_events_complete": len(archive_events),
            "archive_main_gap08": len(archive_main),
            "archive_arch_dates": len({e["date"] for e in archive_main}),
            "prescreen_events_complete": len(ps_events),
            "prescreen_baseline_ok_gap08": len(ps_base),
            "prescreen_baseline_ok_dates": len({e["date"] for e in ps_base}),
            "archive_problems": arch_probs, "archive_sources": arch_src,
            "prescreen_problems": ps_probs, "prescreen_sources": ps_src,
            "tail_clocks": list(TAIL_CLOCKS), "targets": list(TARGETS),
            "fee_buy": R.FEE_BUY, "fee_sell": R.FEE_SELL,
            "archive_dates": sorted({e["date"] for e in archive_main}),
            "prescreen_dates": sorted({e["date"] for e in ps_events}),
        },
        "archive_baseline_10am": {
            k: summarize_returns([{"date": e["date"], "ret": e["ret10"]}
                                  for e in archive_main], k)
            for k in EXIT_KEYS if not k.endswith("hit_1") and not k.endswith("hit_2")
            and not k.endswith("hit_3") and not k.endswith("hit_5")
        },
        "archive_tail": {},
        "prescreen_baseline_10am": {
            k: summarize_returns([{"date": e["date"], "ret": e["ret10"]}
                                  for e in ps_base], k)
            for k in EXIT_KEYS if not k.endswith("hit_1") and not k.endswith("hit_2")
            and not k.endswith("hit_3") and not k.endswith("hit_5")
        },
        "prescreen_tail": {},
    }

    # archive tail: entry at tail, filters/stability; paired vs 10:00 same event
    for tc in TAIL_CLOCKS:
        summary["archive_tail"][tc] = {}
        for family in ("all_base_signal",):
            for flt in STABILITY:
                sel = []
                for e in archive_main:
                    t = event_entry(e, tc, flt, "all")
                    if t is None:
                        continue
                    sel.append(e)
                fout = {"n": len(sel), "n_days": len({e["date"] for e in sel}),
                        "exit": {}, "paired_vs_10am": {}}
                for k in EXIT_KEYS:
                    if k.endswith(("hit_1", "hit_2", "hit_3", "hit_5")):
                        continue
                    evs = [{"date": e["date"], "code": e["code"],
                            "ret": e["tail"][tc]["ret"]} for e in sel]
                    fout["exit"][k] = summarize_returns(evs, k)
                for k in ("d1_open", "d1_1000", "d1_close", "m_target_2", "m_target_3",
                          "m_target_5", "f_target_3", "d1_high_theory"):
                    pairs = [(e["date"], e["tail"][tc]["ret"].get(k) - e["ret10"].get(k))
                             for e in sel
                             if e["tail"][tc]["ret"].get(k) is not None
                             and e["ret10"].get(k) is not None]
                    fout["paired_vs_10am"][k] = R.cluster_stats(pairs)
                summary["archive_tail"][tc][flt] = fout

    # prescreen tail families
    for tc in TAIL_CLOCKS:
        summary["prescreen_tail"][tc] = {}
        for family in ("gap_held", "weak_vwap"):
            summary["prescreen_tail"][tc][family] = {}
            for flt in STABILITY:
                sel = []
                for e in ps_events:
                    t = event_entry(e, tc, flt, family)
                    if t is None:
                        continue
                    sel.append(e)
                fout = {"n": len(sel), "n_days": len({e["date"] for e in sel}),
                        "exit": {}, "paired_vs_baseline10": {}}
                for k in EXIT_KEYS:
                    if k.endswith(("hit_1", "hit_2", "hit_3", "hit_5")):
                        continue
                    evs = [{"date": e["date"], "code": e["code"],
                            "ret": e["tail"][tc]["ret"]} for e in sel]
                    fout["exit"][k] = summarize_returns(evs, k)
                for k in ("d1_open", "d1_1000", "d1_close", "m_target_2", "m_target_3",
                          "m_target_5", "f_target_3", "d1_high_theory"):
                    pairs = [(e["date"], e["tail"][tc]["ret"].get(k) - e["ret10"].get(k))
                             for e in sel
                             if e["tail"][tc]["ret"].get(k) is not None
                             and e["ret10"].get(k) is not None and e["base_signal"]]
                    fout["paired_vs_baseline10"][k] = R.cluster_stats(pairs)
                summary["prescreen_tail"][tc][family][flt] = fout

    # portfolio arms (top4 by gap10) for prescreen baseline and tail signals
    ps_dates = sorted({e["date"] for e in ps_events})
    base_port = {}
    base_daily = {}
    for k in ("d1_open", "d1_1000", "d1_close", "d1_1450", "d1_mhigh_theory",
              "d1_high_theory", "m_target_2", "m_target_3", "m_target_5",
              "f_target_2", "f_target_3", "f_target_5"):
        st, daily = summarize_portfolio(
            [{"date": e["date"], "code": e["code"], "gap10": e["gap10"],
              "ret": {"v": e["ret10"].get(k)}} for e in ps_base if e["ret10"].get(k) is not None],
            "v", ps_dates, rank_key="gap10")
        base_port[k] = st
        base_daily[k] = daily
    summary["prescreen_baseline_portfolio"] = base_port
    summary["prescreen_tail_portfolio"] = {}
    for tc in TAIL_CLOCKS:
        summary["prescreen_tail_portfolio"][tc] = {}
        for family in ("gap_held", "weak_vwap"):
            summary["prescreen_tail_portfolio"][tc][family] = {}
            for flt in ("strict", "relaxed", "none"):
                sel = []
                for e in ps_events:
                    t = event_entry(e, tc, flt, family)
                    if t is None:
                        continue
                    sel.append(e)
                fout = {}
                for k in ("d1_open", "d1_1000", "d1_close", "d1_1450", "d1_mhigh_theory",
                          "d1_high_theory", "m_target_2", "m_target_3", "m_target_5",
                          "f_target_2", "f_target_3", "f_target_5"):
                    evs = [{"date": e["date"], "code": e["code"], "gap10": e["gap10"],
                            "ret": {"v": e["tail"][tc]["ret"].get(k)}}
                           for e in sel if e["tail"][tc]["ret"].get(k) is not None]
                    st, daily = summarize_portfolio(evs, "v", ps_dates, rank_key="gap10")
                    # paired daily delta vs baseline portfolio (same date set)
                    bd = base_daily.get(k) or {}
                    diffs = [(d, daily[d] - bd.get(d, 0.0)) for d in ps_dates]
                    st["delta_vs_baseline10"] = R.cluster_stats(diffs)
                    fout[k] = st
                summary["prescreen_tail_portfolio"][tc][family][flt] = fout

    with (OUT / "summary.json").open("w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    # console summary
    def p(x):
        return "NA" if x is None else f"{100*x:+.3f}%"

    print("\n=== ARCHIVE 10:00 baseline (gap<=8%%, n=%d) ===" % len(archive_main))
    for k in ("d1_open", "d1_1000", "d1_close", "m_target_2", "m_target_3",
              "m_target_5", "d1_high_theory"):
        s = summary["archive_baseline_10am"][k]
        print("%-14s mean=%s med=%s win=%.1f%% t=%.2f" % (
            k, p(s["mean"]), p(s["median"]), 100 * (s["win"] or 0), s["cluster_t"] or 0))
    print("\n=== ARCHIVE: swap 10:00 entry -> tail entry (paired vs 10:00, strict) ===")
    for tc in TAIL_CLOCKS:
        f = summary["archive_tail"][tc]["strict"]
        print("--", tc, "n", f["n"])
        for k in ("d1_open", "d1_1000", "d1_close", "m_target_2", "m_target_3",
                  "m_target_5", "d1_high_theory"):
            s = f["exit"][k]
            pr = f["paired_vs_10am"][k]
            print("  %-14s abs=%s t=%.2f  paired=%s t=%.2f" % (
                k, p(s["mean"]), s["cluster_t"] or 0, p(pr["mean"]), pr["t"] or 0))

    print("\n=== PRESCREEN baseline_ok 10:00 (gap<=8%%, n=%d) ===" % len(ps_base))
    for k in ("d1_open", "d1_1000", "d1_close", "m_target_2", "m_target_3",
              "m_target_5", "d1_high_theory"):
        s = summary["prescreen_baseline_10am"][k]
        print("%-14s mean=%s med=%s win=%.1f%% t=%.2f" % (
            k, p(s["mean"]), p(s["median"]), 100 * (s["win"] or 0), s["cluster_t"] or 0))

    print("\n=== PRESCREEN tail gap_held: tail signal + next-day sell ===")
    for tc in TAIL_CLOCKS:
        for flt in ("strict", "relaxed", "none"):
            f = summary["prescreen_tail"][tc]["gap_held"][flt]
            if not f["n"]:
                continue
            print("-- %s %s n=%d days=%d" % (tc, flt, f["n"], f["n_days"]))
            for k in ("d1_open", "d1_1000", "d1_close", "m_target_2", "m_target_3",
                      "m_target_5", "d1_mhigh_theory", "d1_high_theory"):
                s = f["exit"][k]
                print("   %-15s mean=%s med=%s win=%.1f%% t=%.2f%s" % (
                    k, p(s["mean"]), p(s["median"]), 100 * (s["win"] or 0),
                    s["cluster_t"] or 0,
                    (" hit=%.1f%%" % (100 * (s["hit_rate"] or 0)))
                    if k.startswith(("m_target_", "f_target_")) else ""))
            pf = summary["prescreen_tail_portfolio"][tc]["gap_held"][flt]
            print("   portfolio d1_open mean_daily=%s trades=%d | d1_1000=%s | m3=%s | d1_close=%s" % (
                p(pf["d1_open"]["mean_daily_all"]), pf["d1_open"]["n_trades"],
                p(pf["d1_1000"]["mean_daily_all"]),
                p(pf["m_target_3"]["mean_daily_all"]),
                p(pf["d1_close"]["mean_daily_all"])))

    print("\n=== PRESCREEN tail weak_vwap (no gap-held filter) ===")
    for tc in TAIL_CLOCKS:
        f = summary["prescreen_tail"][tc]["weak_vwap"]["strict"]
        if f["n"]:
            print("-- %s strict n=%d days=%d d1_open=%s d1_1000=%s m3=%s close=%s" % (
                tc, f["n"], f["n_days"], p(f["exit"]["d1_open"]["mean"]),
                p(f["exit"]["d1_1000"]["mean"]), p(f["exit"]["m_target_3"]["mean"]),
                p(f["exit"]["d1_close"]["mean"])))

    print("\n=== PRESCREEN baseline_ok portfolio d1 OPEN / 10:00 / close ===")
    for k in ("d1_open", "d1_1000", "d1_close", "m_target_3", "d1_high_theory"):
        s = summary["prescreen_baseline_portfolio"][k]
        print("%-14s mean_daily=%s comp=%s mdd=%s trades=%d" % (
            k, p(s["mean_daily_all"]), p(s["compound_daily"]), p(s["max_drawdown"]),
            s["n_trades"]))
    print("saved", OUT)


if __name__ == "__main__":
    main()
