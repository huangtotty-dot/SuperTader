# -*- coding: utf-8 -*-
"""OSC 10:00 PIT 代理重放：去除日终前视、恢复可离线验证的生产门槛；只读。"""
from __future__ import annotations

import csv
import importlib.util
import json
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(r"E:\superTrader")
sys.path.insert(0, str(ROOT))
_prescreen_spec = importlib.util.spec_from_file_location(
    "osc_prescreen_readonly", ROOT / "execution/auto/oversold_gap_confirm/prescreen.py")
prescreen = importlib.util.module_from_spec(_prescreen_spec)
_prescreen_spec.loader.exec_module(prescreen)

spec = importlib.util.spec_from_file_location("osc_review_base", ROOT / ".agent_tmp/osc_expectancy_independent_review.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

DAILY = ROOT / "t_io/cache/daily_kline"
OUT = ROOT / ".agent_tmp/osc_pit_proxy_replay.json"
E1 = ROOT / "t_io/validation/osc_sent_down_shallow_1/e1_trades.csv"
START, END = "2026-07-01", "2026-12-22"
MATURE_END = "2026-12-18"
TOP_N, BOARD_TOP_N, GAP_CAP = 4, 5, 0.08


def read_csv(fp):
    with Path(fp).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def stats(rows, key="ret"):
    return M.compact(M.desc([r[key] for r in rows if r.get(key) is not None]))


def top4(rows):
    bydate = defaultdict(list)
    for r in rows:
        bydate[r["date"]].append(r)
    selected = []
    for d in sorted(bydate):
        selected.extend(sorted(bydate[d], key=lambda r: (-r["gap10"], r["code"]))[:TOP_N])
    return selected


def main():
    raw_comp = json.loads(M.COMP.read_text(encoding="utf-8"))
    comp = {d: v.get("comp") for d, v in raw_comp.items() if isinstance(v, dict)}
    sent = {d: v.get("sent_ma") for d, v in raw_comp.items() if isinstance(v, dict)}
    idx = json.loads((DAILY / "index_sh000300.json").read_text(encoding="utf-8"))
    cal = sorted(set(comp) | {r["date"] for r in idx.get("rows") or [] if r.get("date")})
    pos = {d: i for i, d in enumerate(cal)}
    meta = prescreen.full_market_meta()
    bmap = prescreen.universe_board_map(full_market=True)
    lu = defaultdict(Counter)
    candidates = []
    scan = Counter()
    for code in sorted(meta):
        fp = DAILY / f"{code}.json"
        if not fp.exists():
            continue
        try:
            rows = [r for r in (json.loads(fp.read_text(encoding="utf-8")) or {}).get("rows") or [] if r.get("date")]
            rows.sort(key=lambda r: r["date"])
        except Exception:
            scan["bad_daily_file"] += 1
            continue
        if len(rows) < 30:
            continue
        scan["codes_with_daily"] += 1
        dates = [r["date"] for r in rows]
        try:
            opens = [float(r["open"]) for r in rows]
            closes = [float(r["close"]) for r in rows]
        except (KeyError, TypeError, ValueError):
            scan["bad_daily_rows"] += 1
            continue
        board = bmap.get(code, "")
        for i in range(21, len(rows)):
            d = dates[i]
            if d < "2026-01-01" or d > END:
                continue
            if board and closes[i - 1] > 0 and closes[i] / closes[i - 1] - 1 >= 0.095:
                lu[d][board] += 1
            if not (START <= d <= END):
                continue
            ma20 = sum(closes[i - 20:i]) / 20.0
            pc = closes[i - 1]
            if not (pc > 0 and pc < ma20):
                continue
            candidates.append({"date": d, "code": code, "board": board, "prev_close": pc,
                               "dev20": pc / ma20 - 1, "daily_open": opens[i], "daily_close": closes[i],
                               "daily_date_prev": dates[i - 1]})
    scan["oversold_candidate_rows"] = len(candidates)

    hot_original, hot_deterministic = {}, {}
    for d, counts in lu.items():
        hot_original[d] = {b for b, n in counts.most_common(BOARD_TOP_N) if n > 0}
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        hot_deterministic[d] = {b for b, n in ranked[:BOARD_TOP_N] if n > 0}

    def prev_dates(d, n=1):
        i = pos.get(d)
        if i is None or i < n:
            return []
        return [cal[i - k] for k in range(1, n + 1)]

    eligible = []
    for r in candidates:
        ps = prev_dates(r["date"])
        if not ps:
            continue
        r = dict(r)
        r["prev_date"] = ps[0]
        r["hot_original"] = r["board"] in hot_original.get(ps[0], set())
        r["hot_pit"] = r["board"] in hot_deterministic.get(ps[0], set())
        if r["hot_original"] or r["hot_pit"]:
            eligible.append(r)
    for code in {r["code"] for r in eligible}:
        M.load30(code)

    def original_e1_exit(r, pop_pct, deep_enabled):
        days, _ = M.load30(r["code"])
        entry = r["entry"]
        later = [d for d in cal if d > r["date"]]
        if not later:
            return None, "open_end"
        b1 = days.get(later[0])
        if not b1 or not b1.get("b10"):
            return None, "open_end"
        b10 = b1["b10"]
        if b10["high"] >= entry * (1 + pop_pct):
            return M.net(entry, b10["close"]), "pop_sell"
        for hold in range(1, 6):
            if hold >= len(later):
                break
            d = days.get(later[hold])
            b15 = d.get("b15") if d else None
            if b15 is None:
                break
            close = b15["close"]
            if deep_enabled and r["dev20"] < -0.07 and close < entry * 0.95:
                return M.net(entry, close), "sl5_deep"
            if hold == 5:
                return M.net(entry, close), "horizon_expired"
        return None, "open_end"

    def production_d_exit(r):
        days, _ = M.load30(r["code"])
        entry = r["entry"]
        temp = sent.get(r["prev_date"])
        if temp is not None and float(temp) <= 40:
            hold, stop, universal = 3, 0.03, True
        else:
            hold, stop, universal = 5, 0.05, False
        deep = r["dev20"] < -0.07
        later = [d for d in cal if d > r["date"]]
        for h, day in enumerate(later, start=1):
            d = days.get(day)
            if h == 1 and d and d.get("b10"):
                b = d["b10"]
                if b["high"] >= entry * 0.995:
                    return M.net(entry, b["close"]), "pop_sell", h
            close = d.get("c") if d else None
            if close is None:
                continue
            if h >= hold:
                return M.net(entry, close), "horizon_expired" if h == hold else "horizon_expired_delayed", h
            if (universal or deep) and close < entry * (1 - stop):
                return M.net(entry, close), "sl5_deep", h
        return None, "right_censored", None

    lookahead, pit_loose, pit_gapheld, pit_gapheld_fresh = [], [], [], []
    funnel = Counter()
    for base in eligible:
        days, _ = M.load30(base["code"])
        d0 = days.get(base["date"])
        b0 = d0.get("b10") if d0 else None
        if not b0:
            funnel["missing_exact_1000"] += 1
            continue
        entry = b0["close"]
        if not (entry > base["prev_close"]):
            continue
        gap10 = entry / base["prev_close"] - 1
        open_gap = b0["open"] / base["prev_close"] - 1
        r = dict(base)
        r.update({"entry": entry, "gap10": gap10, "open_gap": open_gap,
                  "low1000": b0["low"], "temp": sent.get(base["prev_date"])})
        # 原E1：含当天日终close筛选、gap10替代G8，并在top4前剔除未闭合交易。
        if (r["hot_original"] and base["daily_open"] > base["prev_close"]
                and base["daily_close"] > base["prev_close"] and gap10 <= GAP_CAP
                and d0.get("b15") is not None):
            ps3 = prev_dates(base["date"], 3)
            if len(ps3) == 3 and all(comp.get(x) is not None for x in ps3):
                cur, _ = original_e1_exit(r, -0.005, False)
                legacy, _ = original_e1_exit(r, M.pol_tcombo(sent.get(ps3[0]))[0] if hasattr(M, "pol_tcombo") else
                                             (0.02 if (sent.get(ps3[0]) is not None and sent.get(ps3[0]) <= 40) else
                                              0.05 if (sent.get(ps3[0]) is not None and sent.get(ps3[0]) > 60) else 0.03),
                                             True)
                if cur is not None and legacy is not None:
                    rr = dict(r)
                    rr["e1_current_repl"] = cur
                    rr["e1_legacy_repl"] = legacy
                    lookahead.append(rr)
        # PIT代理：只使用10:00及之前信息；不在top4前删除未来未闭合样本；无VWAP字段，明确降级。
        if r["hot_pit"] and open_gap <= GAP_CAP:
            pit_loose.append(dict(r))
            if b0["low"] >= base["prev_close"]:
                pit_gapheld.append(dict(r))
                if base["daily_date_prev"] == base["prev_date"]:
                    pit_gapheld_fresh.append(dict(r))

    arms = {"lookahead_e1_replay": top4(lookahead),
            "pit_loose_without_vwap": top4(pit_loose),
            "pit_gapheld_without_vwap": top4(pit_gapheld),
            "pit_gapheld_fresh_without_vwap": top4(pit_gapheld_fresh)}
    e1_rows = read_csv(E1)
    e1_keys = {(r["date"], r["code"].zfill(6)) for r in e1_rows}
    result = {
        "review_id": "OSC-PIT-PROXY-REPLAY-1",
        "generated_at": datetime.now().isoformat(),
        "range": [START, END], "mature_end": MATURE_END,
        "scan": dict(scan), "funnel": dict(funnel),
        "method": {
            "lookahead_e1_replay": "复刻E1：使用D日收盘、top4前要求两套卖侧均闭合、未强制缺口守住和VWAP。",
            "pit_loose_without_vwap": "去D日收盘；D−1超跌与热门板块；10:00 close>昨收、开盘gap≤8%；top4后才看未来。",
            "pit_gapheld_without_vwap": "在PIT loose基础上加10:00 low≥昨收；仍缺VWAP与真实可成交价格，不是完整生产回测。",
            "pit_gapheld_fresh_without_vwap": "在gapheld基础上要求个股昨收日期等于市场上一交易日，排除陈旧日线造成的伪缺口。",
            "exit": "现行Tcombo反事实，按全局交易日历推进；停牌缺价不顺延持有计数，下一可卖日退出。",
        },
        "arms": {},
    }
    for name, rows in arms.items():
        completed = []
        for r in rows:
            ret, why, held = production_d_exit(r)
            rr = dict(r)
            rr.update({"ret": ret, "exit": why, "held_calendar_days": held})
            completed.append(rr)
        resolved = [r for r in completed if r["ret"] is not None]
        mature = [r for r in completed if r["date"] <= MATURE_END]
        mature_resolved = [r for r in mature if r["ret"] is not None]
        keys = {(r["date"], r["code"]) for r in completed}
        arm = {
            "selected_signals": len(completed),
            "resolved": len(resolved), "right_censored_or_missing": len(completed) - len(resolved),
            "resolved_closed_only": stats(resolved),
            "mature_selected": len(mature), "mature_resolved": len(mature_resolved),
            "mature_censored_or_missing": len(mature) - len(mature_resolved),
            "mature_resolved_closed_only": stats(mature_resolved),
            "exit_counts": dict(Counter(r["exit"] for r in completed)),
            "date_range": [min((r["date"] for r in completed), default=None), max((r["date"] for r in completed), default=None)],
            "overlap_with_e1_444": len(keys & e1_keys),
        }
        if resolved:
            ci = M.bootstrap(resolved, "ret", mode="trade_cluster")
            arm["trade_cluster_ci95"] = ci["ci95"]
        result["arms"][name] = arm
        # 完整逐笔只写临时CSV，便于后续审计，不作为生产研究产物。
        out_csv = ROOT / f".agent_tmp/osc_pit_proxy_{name}.csv"
        fields = ["date", "code", "board", "prev_date", "entry", "prev_close", "dev20", "gap10", "open_gap",
                  "low1000", "temp", "ret", "exit", "held_calendar_days"]
        with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(completed)
    result["limitations"] = [
        "当前股票元数据与本地缓存造成宇宙幸存者/覆盖偏差；分钟缓存为后取数据，不是逐日冻结的PIT Manifest。",
        "所有已加载E1相关30分钟入场棒均缺amount，不能执行生产VWAP门槛；gapheld臂仍只是代理。",
        "10:00收盘视为成交价，未建模10:00后的可成交延迟、滑点、涨跌停和整手现金约束。",
        "现行−0.5%规则反事实回套历史，存在后见之明；PIT修复不代表样本外验证。",
        "闭合均值仍可能受删失影响，必须同时看selected/resolved/censored，不允许只报正收益闭合样本。",
    ]
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
