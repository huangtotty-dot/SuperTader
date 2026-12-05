# -*- coding: utf-8 -*-
"""避风港湾 · 大盘调整期护盘股合集（2026-12-05，离线研究）

定义（预注册，看到结果前写死）
------------------------------
1. **大盘调整期**：以沪深300（sh000300）做 6%/3% zigzag——从阶段高点回撤 ≥6% 记为一段调整，
   从低点反弹 ≥3% 视为结束。每段 = 调节期 [peak_date, trough_date]。
2. **护盘股**：在该段内相对沪深300 **正超额**，且这种正超额主要靠**持续跑赢**而非单日脉冲。
3. **消息因素排除（代理口径，无新闻数据）**：
   - 单日大涨（|日收益| ≥ 9.5%）不算护盘，逐段计数；
   - 每段正超额里「最大单日贡献占比」> 50% 的段不计为有效护盘段；
   - ST / 退市 / 次新（bar < 650）不参与。
4. **样本外**：选股只用 2026-07-31 之前结束的调整段（13 段）；
   2026-08-01～2026-12-04 的调整仅做样本外检验，不参与选股。

入选门槛（预注册）
------------------
核心（core）：有效护盘段 ≥ 11/13、平均段超额 ≥ +1.0pp、指数下跌日命中率 ≥ 55%、
             深跌日（指数 ≤ −1%）平均超额 ≥ 0、逐段脉冲占比 < 50% 的段 ≥ 11、
             全期大涨日 ≤ 3、日均成交额 ≥ 2 亿元。
备选（watch）：有效护盘段 ≥ 9/13、平均段超额 ≥ 0、下跌日命中率 ≥ 52%，
             其余同核心。

产出：t_io/validation/safe_harbor/safe_harbor_20261205.json
"""
import json
import os
import statistics as st
import sys
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
OUT = os.path.join(ROOT, "t_io", "validation", "safe_harbor")
IND_MAP = os.path.join(ROOT, "t_io", "rotation", "industry_map.csv")
IDX = "sh000300"

DOWN_DAY = -0.005      # 指数日跌幅 ≤ 0.5% 记为下跌日
DEEP_DAY = -0.01       # 指数日跌幅 ≤ 1% 记为深跌日
BIG_MOVE = 0.095       # 个股单日 |涨跌| ≥ 9.5% 视作消息/情绪脉冲
MIN_BARS = 650
MIN_AMOUNT = 2e8       # 日均成交额 ≥ 2 亿元（volume 单位=手）
SELECT_CUTOFF = "2026-07-31"
HOLDOUT_START = "2026-08-01"


def load_index():
    rows = json.load(open(os.path.join(DAILY, f"index_{IDX}.json"), encoding="utf-8"))["rows"]
    start = "2023-08-09"   # 个股缓存 800 根的共同起点
    rows = [r for r in rows if r["date"] >= start]
    return rows


def zigzag_legs(rows, dn=0.06, up=0.03):
    out, peak, pi, state, trough, ti = [], rows[0]["close"], 0, "down", None, None
    for i, r in enumerate(rows):
        c = r["close"]
        if state == "down":
            if c > peak:
                peak, pi = c, i
            elif c / peak - 1 <= -dn:
                state, trough, ti = "leg", c, i
        else:
            if c < trough:
                trough, ti = c, i
            elif c >= trough * (1 + up):
                out.append((pi, ti))
                state, peak, pi = "down", c, i
    if state == "leg":
        out.append((pi, ti))
    return out


def load_names():
    names, inds = {}, {}
    with open(IND_MAP, encoding="utf-8-sig") as f:
        next(f, None)
        for line in f:
            parts = line.rstrip("\n").split(",")
            if len(parts) >= 3 and parts[0]:
                names[parts[0]] = parts[1]
                inds[parts[0]] = parts[2]
    return names, inds


def load_stocks():
    names, inds = load_names()
    stocks = {}
    for fn in os.listdir(DAILY):
        if not fn.endswith(".json") or fn.startswith("index_"):
            continue
        code = fn[:-5]
        if code[0] not in "036" or code not in names:
            continue
        nm = names.get(code, "")
        if "ST" in nm or "退" in nm:
            continue
        try:
            rows = json.load(open(os.path.join(DAILY, fn), encoding="utf-8")).get("rows") or []
        except Exception:
            continue
        if len(rows) < MIN_BARS or rows[-1]["date"] < "2026-11-28":
            continue
        close = {r["date"]: float(r["close"]) for r in rows}
        ret = {}
        prev = None
        for r in rows:
            c = float(r["close"])
            if prev:
                ret[r["date"]] = c / prev - 1
            prev = c
        vols = [r["volume"] * float(r["close"]) * 100 for r in rows[-250:]
                if r.get("volume")]
        if not vols:
            continue
        amount_med = st.median(vols)
        if amount_med < MIN_AMOUNT:
            continue
        stocks[code] = {"name": nm, "industry": inds.get(code, ""),
                        "close": close, "ret": ret, "amount_med": amount_med}
    return stocks


def leg_stats(s, leg_dates, idx_close, idx_ret_daily):
    a, b = leg_dates[0], leg_dates[-1]
    idx_ret = idx_close[b] / idx_close[a] - 1
    sd = [d for d in leg_dates if d in s["close"]]
    if len(sd) < 0.8 * len(leg_dates) or sd[0] != a:
        return None
    s_ret = s["close"][sd[-1]] / s["close"][sd[0]] - 1
    excess = s_ret - idx_ret
    daily_ex = []
    for d in leg_dates[1:]:
        if d in s["ret"] and d in idx_ret_daily:
            daily_ex.append(s["ret"][d] - idx_ret_daily[d])
    deep = [s["ret"][d] - idx_ret_daily[d] for d in leg_dates[1:]
            if d in idx_ret_daily and idx_ret_daily[d] <= DEEP_DAY and d in s["ret"]]
    pos = [e for e in daily_ex if e > 0]
    top_share = (max(pos) / sum(pos)) if pos else 1.0
    big = sum(1 for d in leg_dates[1:]
              if d in s["ret"] and abs(s["ret"][d]) >= BIG_MOVE)
    down_ex = [s["ret"][d] - idx_ret_daily[d] for d in leg_dates[1:]
               if d in idx_ret_daily and idx_ret_daily[d] <= DOWN_DAY and d in s["ret"]]
    return {
        "leg": f"{a}~{b}",
        "idx_ret": round(idx_ret * 100, 2),
        "stock_ret": round(s_ret * 100, 2),
        "excess_pp": round(excess * 100, 2),
        "down_days": len(down_ex),
        "down_hit": round(sum(1 for e in down_ex if e > 0) / len(down_ex), 3) if down_ex else None,
        "down_ex_pp": round(st.mean(down_ex) * 100, 2) if down_ex else None,
        "deep_days": len(deep),
        "deep_ex_pp": round(st.mean(deep) * 100, 2) if deep else None,
        "top_day_share": round(top_share, 2),
        "big_move_days": big,
        "coverage": round(len(sd) / len(leg_dates), 2),
    }


def summarize(stats_by_leg):
    valid = [s for s in stats_by_leg if s]
    if not valid:
        return None
    return {
        "legs": len(valid),
        "pos_legs": sum(1 for s in valid if s["excess_pp"] > 0),
        "mean_excess_pp": round(st.mean(s["excess_pp"] for s in valid), 2),
        "median_excess_pp": round(st.median(s["excess_pp"] for s in valid), 2),
        "down_hit": round(st.mean(s["down_hit"] for s in valid if s["down_hit"] is not None), 3)
        if any(s["down_hit"] is not None for s in valid) else None,
        "deep_ex_pp": round(st.mean(s["deep_ex_pp"] for s in valid if s["deep_ex_pp"] is not None), 2)
        if any(s["deep_ex_pp"] is not None for s in valid) else None,
        "steady_legs": sum(1 for s in valid if s["top_day_share"] <= 0.5),
        "big_move_days": sum(s["big_move_days"] for s in valid),
        "min_coverage": min(s["coverage"] for s in valid),
    }


def main():
    idx = load_index()
    idx_close = {r["date"]: r["close"] for r in idx}
    idx_dates = [r["date"] for r in idx]
    idx_ret_daily = {}
    for i in range(1, len(idx)):
        idx_ret_daily[idx[i]["date"]] = idx[i]["close"] / idx[i - 1]["close"] - 1
    legs = zigzag_legs(idx)
    leg_list = [(idx_dates[a], idx_dates[b]) for a, b in legs]
    for (a, b), (i, j) in zip(leg_list, legs):
        print(f"leg {a}~{b}  ({j - i + 1} bars, {round((idx_close[b] / idx_close[a] - 1) * 100, 2)}%)")
    leg_dates_all = [[d for d in idx_dates if a <= d <= b] for a, b in leg_list]
    sel_legs = [lg for lg in leg_list if lg[1] <= SELECT_CUTOFF]
    print(f"selection legs: {len(sel_legs)}; holdout ends: {leg_list[-1][1]}")

    stocks = load_stocks()
    print(f"universe after filters: {len(stocks)}")

    results = []
    for code, s in stocks.items():
        per_leg = [leg_stats(s, ld, idx_close, idx_ret_daily)
                   for ld in leg_dates_all]
        sel = summarize([x for x, lg in zip(per_leg, leg_list) if lg[1] <= SELECT_CUTOFF])
        if not sel:
            continue
        # 样本外：2026-08-01 ~ 最后交易日
        hold_dates = [d for d in idx_dates if d >= HOLDOUT_START]
        hold = leg_stats(s, hold_dates, idx_close, idx_ret_daily)
        results.append({"code": code, "name": s["name"], "industry": s["industry"],
                        "amount_med": round(s["amount_med"] / 1e8, 1),
                        "sel": sel, "holdout": hold,
                        "legs": [x for x in per_leg]})
    print(f"scored: {len(results)}")

    def gates(r, core):
        s = r["sel"]
        n = len(sel_legs)
        need_pos = n - 2 if core else n - 4
        ok = (s["pos_legs"] >= need_pos
              and (s["mean_excess_pp"] >= 1.0 if core else s["mean_excess_pp"] >= 0)
              and (s["down_hit"] or 0) >= (0.55 if core else 0.52)
              and (s["deep_ex_pp"] or -1) >= 0
              and s["steady_legs"] >= n - 2
              and s["big_move_days"] <= 3
              and r["amount_med"] >= 2.0)
        return ok

    core = [r for r in results if gates(r, True)]
    watch = [r for r in results if not gates(r, True) and gates(r, False)]
    core.sort(key=lambda r: (r["sel"]["pos_legs"], r["sel"]["mean_excess_pp"]), reverse=True)
    watch.sort(key=lambda r: (r["sel"]["pos_legs"], r["sel"]["mean_excess_pp"]), reverse=True)
    print(f"core: {len(core)}; watch: {len(watch)}")

    def brief(r):
        s = r["sel"]
        h = r["holdout"] or {}
        return (f"{r['code']} {r['name']} [{r['industry']}] 正段 {s['pos_legs']}/{s['legs']} "
                f"均值 {s['mean_excess_pp']:+.2f}pp 下跌日命中 {s['down_hit']:.2f} "
                f"深跌 {s['deep_ex_pp']:+.2f}pp 成交 {r['amount_med']:.1f}亿 | "
                f"样本外超额 {h.get('excess_pp')}pp")

    print("\n== CORE ==")
    for r in core:
        print(brief(r))
    print("\n== WATCH top40 ==")
    for r in watch[:40]:
        print(brief(r))

    # 2026-12-04 当日护盘
    d = "2026-12-04"
    if d in idx_ret_daily:
        day = []
        for r in results:
            s = stocks[r["code"]]
            if d in s["ret"] and s["close"].get(d):
                ex = s["ret"][d] - idx_ret_daily[d]
                day.append((round(ex * 100, 2), round(s["ret"][d] * 100, 2), r["code"],
                            r["name"], r["industry"], r["amount_med"]))
        day.sort(reverse=True)
        print(f"\n== {d} top defenders (index {idx_ret_daily[d]*100:+.2f}%) ==")
        for x in day[:25]:
            print(x)

    os.makedirs(OUT, exist_ok=True)
    payload = {
        "meta": {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "benchmark": IDX, "zigzag": "6/3", "select_cutoff": SELECT_CUTOFF,
                 "holdout_start": HOLDOUT_START, "universe": len(stocks),
                 "selection_legs": [f"{a}~{b}" for a, b in sel_legs],
                 "all_legs": [f"{a}~{b}" for a, b in leg_list],
                 "rules": {"min_bars": MIN_BARS, "min_amount_yi": 2.0,
                           "down_day": DOWN_DAY, "deep_day": DEEP_DAY, "big_move": BIG_MOVE}},
        "core": [{"code": r["code"], "name": r["name"], "industry": r["industry"],
                  "amount_yi": r["amount_med"], "sel": r["sel"], "holdout": r["holdout"]}
                 for r in core],
        "watch": [{"code": r["code"], "name": r["name"], "industry": r["industry"],
                   "amount_yi": r["amount_med"], "sel": r["sel"], "holdout": r["holdout"]}
                  for r in watch],
        "scored": [{"code": r["code"], "name": r["name"], "industry": r["industry"],
                    "amount_yi": r["amount_med"], "sel": r["sel"], "holdout": r["holdout"]}
                   for r in results],
    }
    fp = os.path.join(OUT, "safe_harbor_20261205.json")
    with open(fp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print("wrote", fp)


if __name__ == "__main__":
    main()
