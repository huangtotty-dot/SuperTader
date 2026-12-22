# -*- coding: utf-8 -*-
"""OSC 多买入窗口补充研究：10:00 未站上 VWAP 的弱候选，晚些时候稳定站上 VWAP 再买。

只读 prescreen_*.json + 5min（overlay 优先/base 回退）+ 日线日历 + 温度；
只写 t_io/validation/osc_entry_vwap_windows_20261222/late_*。

分组（同一批 prescreen 弱候选、同一份 5min 完整路径审计）：
  · baseline_ok : 10:00 满足 g1 gap held + g2 above prev_close + g3 above VWAP（对照基准）
  · missed_vwap : 10:00 满足 g1+g2 但 close10 <= VWAP10（未站上 VWAP，10:00 生产不买）
                  后续窗口 w 若价格稳定站上 VWAP 且 close_w > prev_close、非涨停，
                  则 w 收盘买入；检验这批「新增窗口票」是否有正收益。
  · early_late  :（敏感性）10:00 因其它原因未过（不纳入主研究，只记录计数）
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
OUT = R.OUT


def limit_up_price(pc: float, code: str) -> float:
    pct = 0.20 if str(code).startswith(("30", "68")) else 0.10
    return round(pc * (1.0 + pct), 2)


def load_prescreen():
    rows = []
    skipped_pit = 0
    for p in sorted(PS_DIR.glob("prescreen_2026-1*.json")):
        d = p.stem.split("_")[-1]
        if not (R.START <= d <= R.END) or d in R.EXCLUDED_DATES:
            continue
        try:
            x = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if x.get("ok") is False:
            continue
        ga = str(x.get("generated_at") or "")
        if ga and ga >= f"{d} 10:00:00":
            skipped_pit += 1
            continue
        for code, info in (x.get("candidates") or {}).items():
            if not isinstance(info, dict):
                continue
            rows.append({"date": d, "code": str(code).zfill(6),
                         "name": info.get("name", ""), "board": info.get("board", ""),
                         "prev_close": R._num(info.get("prev_close")),
                         "ma20": R._num(info.get("ma20"))})
    return rows, skipped_pit


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    trading_days = R.load_trading_days()
    cal_idx = {"dates": trading_days, "pos": {d: i for i, d in enumerate(trading_days)}}
    temps = R.load_temps()
    ps_rows, skipped_pit_days = load_prescreen()
    by_code = defaultdict(list)
    for r in ps_rows:
        by_code[r["code"]].append(r)
    need = tuple(dict.fromkeys(list(R.ENTRY_CLOCKS) + list(R.AFTER_1000) + ["15:00"]))
    problems = defaultdict(int)
    source_counts = defaultdict(int)
    groups = defaultdict(int)
    baseline_ok = []   # benchmark events (10:00)
    late_events = []   # missed_vwap events
    for code, rows in sorted(by_code.items()):
        mdays, src = R.load_minute_rows(code)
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
            if not R.day_complete(day, need):
                problems["entry_day_incomplete"] += 1
                continue
            if not all(R.day_complete(mdays.get(fd, {}), need) for fd in fwd_dates):
                problems["forward_day_incomplete"] += 1
                continue
            pc, ma = r["prev_close"], r["ma20"]
            if pc is None or ma is None or pc <= 0 or ma <= 0:
                problems["bad_meta"] += 1
                continue
            if not (pc < ma):
                groups["not_weak"] += 1
                continue
            low30 = min(float(day[c]["low"]) for c in R.ENTRY_CLOCKS)
            close10 = float(day["10:00"]["close"])
            pv = sum(R._tp(day[c]) * float(day[c]["volume"]) for c in R.ENTRY_CLOCKS)
            vv = sum(float(day[c]["volume"]) for c in R.ENTRY_CLOCKS)
            vwap10 = pv / vv if vv > 0 else None
            g1 = low30 >= pc
            g2 = close10 > pc
            g3 = bool(vwap10 and close10 > vwap10)
            if not (g1 and g2):
                if g1:
                    groups["missed_g2_only"] += 1
                elif g2:
                    groups["missed_g1_only"] += 1
                else:
                    groups["missed_g1_g2"] += 1
                continue
            prev_day = trading_days[i0 - 1] if i0 > 0 else None
            temp = temps.get(prev_day) if prev_day else None
            dev20 = pc / ma - 1.0

            def returns_for(entry_px):
                d1, d5 = fwd_dates[0], fwd_dates[4]
                d1_1000 = float(mdays[d1]["10:00"]["close"])
                d5_close = float(mdays[d5]["15:00"]["close"])
                ex_d, ex_r, ex_px = R.exit_prod(mdays, cal_idx, d, entry_px, temp, dev20)
                return {
                    "prod": R.net_return(entry_px, ex_px) if ex_px else None,
                    "fixed_d1_1000": R.net_return(entry_px, d1_1000),
                    "fixed_d5_close": R.net_return(entry_px, d5_close),
                    "_prod_exit_date": ex_d, "_prod_exit_reason": ex_r,
                }

            if g3:
                groups["baseline_ok"] += 1
                source_counts[src] += 1
                gap10 = close10 / pc - 1.0
                if gap10 > R.GAP_CAP:
                    groups["baseline_ok_gap_capped"] += 1
                    continue
                ret10 = returns_for(close10)
                baseline_ok.append({"date": d, "code": code, "srcd": src,
                                    "gap10": gap10, "p1000": close10,
                                    "ret10": ret10})
                continue

            # missed_vwap
            groups["missed_vwap"] += 1
            source_counts[src] += 1
            cum_pv = 0.0
            cum_v = 0.0
            vwap_at = {}
            for c in ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00") + R.AFTER_1000:
                if c not in day:
                    continue
                b = day[c]
                v = float(b["volume"])
                cum_pv += R._tp(b) * v
                cum_v += v
                vwap_at[c] = (cum_pv / cum_v) if cum_v > 0 else None
            after_seq = [c for c in R.AFTER_1000 if c in vwap_at]
            post_map = {c: bool(vwap_at.get(c) and float(day[c]["close"]) > vwap_at[c])
                        for c in after_seq}
            ret10_hyp = returns_for(close10)
            gap10 = close10 / pc - 1.0
            win = {}
            for w in R.WINDOWS:
                if w not in vwap_at:
                    continue
                px = float(day[w]["close"])
                vw = vwap_at[w]
                curr_above = bool(vw and px > vw)
                post_to_w = [post_map[c] for c in after_seq if c <= w]
                strict = bool(curr_above and post_to_w and all(post_to_w))
                frac = (sum(1 for x in post_to_w if x) / len(post_to_w)) if post_to_w else 0.0
                relaxed = bool(curr_above and len(post_to_w) > 0 and frac >= 0.8)
                last_clocks = [c for c in after_seq if c <= w][-6:]
                last30 = bool(curr_above and len(last_clocks) == 6
                              and all(post_map.get(c) for c in last_clocks))
                limit_up = px >= limit_up_price(pc, code) - 0.001
                above_pc = px > pc
                filters = {"none": curr_above, "strict": strict,
                           "relaxed": relaxed, "last30": last30}
                retw = returns_for(px)
                win[w] = {
                    "px": px, "vwap": vw, "chg_vs_1000": px / close10 - 1.0,
                    "gap_w": px / pc - 1.0, "above_pc": above_pc,
                    "limit_up": limit_up, "filters": filters, "ret": retw,
                }
            late_events.append({
                "date": d, "code": code, "name": r["name"], "board": r["board"],
                "src": src, "prev_close": pc, "ma20": ma, "dev20": dev20,
                "p1000": close10, "vwap10": vwap10, "gap10": gap10,
                "temp_prev": temp, "ret10_hyp": ret10_hyp, "windows": win,
            })

    print("prescreen rows", len(ps_rows), "codes", len(by_code), "skipped_pit_days", skipped_pit_days)
    print("groups", dict(groups))
    print("problems", dict(problems), "sources", dict(source_counts))
    print("baseline_ok", len(baseline_ok), "late_events", len(late_events))

    # ── baseline benchmark event stats ──
    def st_measure(evs, key):
        vals = [e["ret10"][key] for e in evs]
        pairs = [(e["date"], e["ret10"][key]) for e in evs]
        cl = R.cluster_stats(pairs)
        return {"n": len(vals), "mean": R._mean(vals), "median": R._median(vals),
                "win": sum(1 for v in vals if v > 0) / len(vals) if vals else None,
                "cluster": cl}

    late_summary = {
        "meta": {
            "prescreen_rows": len(ps_rows), "codes": len(by_code),
            "skipped_pit_days": skipped_pit_days,
            "groups": dict(groups), "problems": dict(problems),
            "sources": dict(source_counts),
            "baseline_ok_events": len(baseline_ok),
            "late_events": len(late_events),
            "baseline_ok_dates": len({e["date"] for e in baseline_ok}),
            "late_dates_all": len({e["date"] for e in late_events}),
        },
        "baseline_ok": {k: st_measure(baseline_ok, k) for k in
                        ("prod", "fixed_d1_1000", "fixed_d5_close")},
        "late_windows": {},
    }

    # write late events CSV
    fields = ["date", "code", "name", "board", "source", "prev_close", "ma20", "dev20",
              "p1000", "vwap10", "gap10", "temp_prev",
              "hyp_prod", "hyp_d1_1000", "hyp_d5_close", "hyp_exit_reason"]
    for w in R.WINDOWS:
        fields += [f"p_{w}", f"chg_{w}", f"gap_w_{w}", f"above_pc_{w}", f"limit_up_{w}",
                   f"above_{w}", f"strict_{w}", f"relaxed_{w}", f"last30_{w}",
                   f"ret_prod_{w}", f"ret_d1_1000_{w}", f"ret_d5_close_{w}",
                   f"exit_reason_{w}"]
    with (OUT / "late_events.csv").open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        wr.writeheader()
        for e in late_events:
            row = {
                "date": e["date"], "code": e["code"], "name": e["name"],
                "board": e["board"], "source": e["src"],
                "prev_close": e["prev_close"], "ma20": e["ma20"], "dev20": e["dev20"],
                "p1000": e["p1000"], "vwap10": e["vwap10"], "gap10": e["gap10"],
                "temp_prev": e["temp_prev"],
                "hyp_prod": e["ret10_hyp"]["prod"],
                "hyp_d1_1000": e["ret10_hyp"]["fixed_d1_1000"],
                "hyp_d5_close": e["ret10_hyp"]["fixed_d5_close"],
                "hyp_exit_reason": e["ret10_hyp"]["_prod_exit_reason"],
            }
            for w in R.WINDOWS:
                wd = e["windows"].get(w) or {}
                wr_ = wd.get("ret") or {}
                filters = wd.get("filters") or {}
                row.update({
                    f"p_{w}": wd.get("px"), f"chg_{w}": wd.get("chg_vs_1000"),
                    f"gap_w_{w}": wd.get("gap_w"), f"above_pc_{w}": wd.get("above_pc"),
                    f"limit_up_{w}": wd.get("limit_up"),
                    f"above_{w}": filters.get("none"), f"strict_{w}": filters.get("strict"),
                    f"relaxed_{w}": filters.get("relaxed"), f"last30_{w}": filters.get("last30"),
                    f"ret_prod_{w}": wr_.get("prod"),
                    f"ret_d1_1000_{w}": wr_.get("fixed_d1_1000"),
                    f"ret_d5_close_{w}": wr_.get("fixed_d5_close"),
                    f"exit_reason_{w}": wr_.get("_prod_exit_reason"),
                })
            wr.writerow(row)

    for w in R.WINDOWS:
        wout = {"n_present": sum(1 for e in late_events if w in e["windows"]), "filters": {}}
        for flt in R.FILTERS:
            sel = [e for e in late_events
                   if w in e["windows"]
                   and (e["windows"][w]["filters"].get(flt))
                   and e["windows"][w]["above_pc"]
                   and not e["windows"][w]["limit_up"]]
            skip = [e for e in late_events
                    if w in e["windows"]
                    and not ((e["windows"][w]["filters"].get(flt))
                             and e["windows"][w]["above_pc"]
                             and not e["windows"][w]["limit_up"])]
            fout = {
                "n": len(sel), "n_days": len({e["date"] for e in sel}),
                "n_skipped": len(skip),
                "chg_vs_1000_mean": R._mean([e["windows"][w]["chg_vs_1000"] for e in sel]),
                "gap_w_mean": R._mean([e["windows"][w]["gap_w"] for e in sel]),
                "skip_hyp_prod_mean": R._mean([e["ret10_hyp"]["prod"] for e in skip]),
                "measures": {},
            }
            for k in ("prod", "fixed_d1_1000", "fixed_d5_close"):
                arm_vals = [e["windows"][w]["ret"][k] for e in sel]
                hyp_vals = [e["ret10_hyp"][k] for e in sel]
                paired = [(e["date"], e["windows"][w]["ret"][k] - e["ret10_hyp"][k])
                          for e in sel
                          if e["windows"][w]["ret"].get(k) is not None
                          and e["ret10_hyp"].get(k) is not None]
                fout["measures"][k] = {
                    "arm": {"n": len(arm_vals), "mean": R._mean(arm_vals),
                            "median": R._median(arm_vals),
                            "win": (sum(1 for v in arm_vals if v > 0) / len(arm_vals)
                                    if arm_vals else None),
                            "cluster": R.cluster_stats(
                                [(e["date"], e["windows"][w]["ret"][k]) for e in sel])},
                    "hyp_1000_same": {"n": len(hyp_vals), "mean": R._mean(hyp_vals)},
                    "paired_vs_hyp1000": R.cluster_stats(paired),
                }
            wout["filters"][flt] = fout
        late_summary["late_windows"][w] = wout

    # portfolio: late-only top4 by gap_w, fixed slots /4; compare baseline_ok top4 on same dates
    def daily_top4(by_date_items, dates):
        by = defaultdict(list)
        for d, gap, code, ret in by_date_items:
            if ret is not None:
                by[d].append((gap, code, ret))
        daily = {}
        for d in dates:
            picks = sorted(by.get(d, []), key=lambda x: (-x[0], x[1]))[:4]
            daily[d] = sum(x[2] for x in picks) / 4 if picks else 0.0
        return daily

    dates_late = sorted({e["date"] for e in late_events} | {e["date"] for e in baseline_ok})
    base_daily_prod = daily_top4(
        [(e["date"], e["gap10"], e["code"], e["ret10"]["prod"]) for e in baseline_ok],
        dates_late)
    base_daily_d1 = daily_top4(
        [(e["date"], e["gap10"], e["code"], e["ret10"]["fixed_d1_1000"]) for e in baseline_ok],
        dates_late)
    late_port = {}
    for w in R.WINDOWS:
        late_port[w] = {}
        for flt in ("strict", "relaxed", "last30"):
            sel = [e for e in late_events
                   if w in e["windows"]
                   and (e["windows"][w]["filters"].get(flt))
                   and e["windows"][w]["above_pc"]
                   and not e["windows"][w]["limit_up"]]
            entry = {}
            for k, base_daily in (("prod", base_daily_prod), ("fixed_d1_1000", base_daily_d1)):
                daily = daily_top4(
                    [(e["date"], e["windows"][w]["gap_w"], e["code"],
                      e["windows"][w]["ret"][k]) for e in sel], dates_late)
                vals = [daily[d] for d in dates_late]
                delta = [(d, daily[d] - base_daily[d]) for d in dates_late]
                entry[k] = {
                    "mean_daily_all": R._mean(vals),
                    "n_active_days": sum(1 for v in vals if abs(v) > 1e-15),
                    "n_days": len(dates_late),
                    "delta_vs_baseline_ok": R.cluster_stats(delta),
                    "n_trades": sum(1 for e in sel if e["windows"][w]["ret"].get(k) is not None),
                    "mean_trade": R._mean([e["windows"][w]["ret"][k] for e in sel]),
                }
            late_port[w][flt] = entry
    late_summary["portfolio_late_vs_baseline_ok"] = late_port

    with (OUT / "late_summary.json").open("w", encoding="utf-8") as f:
        json.dump(late_summary, f, ensure_ascii=False, indent=2)

    print("\n=== baseline_ok (prescreen sample, gap<=8%) ===")
    for k, lab in (("prod", "prod"), ("fixed_d1_1000", "D+1 10:00"), ("fixed_d5_close", "D+5 close")):
        b = late_summary["baseline_ok"][k]
        print("%-12s n=%d mean=%+.3f%% med=%+.3f%% win=%.1f%% daily_t=%.2f" % (
            lab, b["n"], 100 * (b["mean"] or 0), 100 * (b["median"] or 0),
            100 * (b["win"] or 0), b["cluster"]["t"] or 0))
    print("\n=== late-only missed_vwap: absolute & paired vs hypothetical 10:00 (prod) ===")
    for w in R.WINDOWS:
        for flt in ("none", "strict", "relaxed", "last30"):
            f = late_summary["late_windows"][w]["filters"][flt]
            if not f["n"]:
                continue
            m = f["measures"]["prod"]
            p = m["paired_vs_hyp1000"]
            print("%-6s %-7s n=%3d days=%2d gap_w=%+.2f%% chg=%+.2f%% arm=%+.3f%% t=%.2f  hyp10=%+.3f%% paired=%+.3f%% t=%.2f skip_hyp=%+.2f%%" % (
                w, flt, f["n"], f["n_days"], 100 * (f["gap_w_mean"] or 0),
                100 * (f["chg_vs_1000_mean"] or 0), 100 * (m["arm"]["mean"] or 0),
                m["arm"]["cluster"]["t"] or 0, 100 * (m["hyp_1000_same"]["mean"] or 0),
                100 * (p["mean"] or 0), p["t"] or 0,
                100 * (f["skip_hyp_prod_mean"] or 0)))
    print("\n=== late-only portfolio top4 vs baseline_ok (prod) ===")
    for w in R.WINDOWS:
        for flt in ("strict", "relaxed"):
            p = late_port[w][flt]["prod"]
            dl = p["delta_vs_baseline_ok"]
            print("%-6s %-7s active=%2d/%-2d mean_daily=%+.3f%% delta=%+.3f%% t=%.2f trades=%d" % (
                w, flt, p["n_active_days"], p["n_days"],
                100 * (p["mean_daily_all"] or 0), 100 * (dl["mean"] or 0),
                dl["t"] or 0, p["n_trades"]))
    print("saved", OUT)


if __name__ == "__main__":
    main()
