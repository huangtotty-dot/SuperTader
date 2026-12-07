# -*- coding: utf-8 -*-
"""gap 排序 A/B 对照 —— 候选「gap 排序/上限重审」离线筛查（2026-12-07 起草 + 首跑）。

背景：深度归因（doc/research/2026-12-07_11月至今盈亏深度归因.md）发现两个次根因：
  ① 出场结构（pop vs 非 pop）——已在候选52 C 臂 + §10.6 影子处理；
  ② 买侧「gap 降序 top-4」在挑最过度延伸的票（47 笔里 gap 5~8% 桶 -6.1 万、胜率 25%）。
本脚本测第②条：gap 排序方向/上限对费后收益的影响。

────────────────────────────────────────────────────────────────────────────
⚠️ 口径边界（首跑已知，周六重跑必须换口径）
────────────────────────────────────────────────────────────────────────────
本次首跑是「快速方向性筛查」，用两个**近似口径**，结论只作方向参考、不直接上生产：

1. **gap = 开盘跳空**（o[i]/c[i-1]−1），而生产买侧用的是 **10:00 实时 gap**（10:00 棒
   close/昨收−1，见 fills 的 gap 字段与候选㊽）。两者在开盘到 10:00 之间会脱节。
2. **出场 = E0**（次日**全天 high** 触 pop），而生产是 **E1**（次日 10:00 棒 close 触 pop，
   见 §10.3 E1 守则）。E0 高估 pop 率 ~10pp、系统性高估收益。

⇒ 首跑结论「gap 降序是负优化」方向可信（相对比较抵消了部分 E0 偏差），但**绝对数字
不可引用**；周六用 10:00-gap + E1 重跑后才谈生产。

────────────────────────────────────────────────────────────────────────────
首跑结果（2026-12-07，E0 口径，全候选 38,513 条 / 有效信号日 ~714 天）
────────────────────────────────────────────────────────────────────────────
| 规则            | n     | 均%   | 胜率% | pop率% | 到期亏% |
|-----------------|-------|-------|-------|--------|---------|
| gap 降序 top4（现行）| 2856 | +1.98 | 66.9 | 53.0 | 65.4 |
| gap 升序 top4    | 2856 | +2.60 | 77.5 | 55.6 | 47.9 |
| 随机 top4        | 2856 | +2.25 | 73.5 | 54.7 | 54.7 |

结论：**现行 gap 降序是四种规则里最差的**；gap 升序 +0.62pp、胜率 +10.6pp、到期亏占比
−17.5pp；连随机都比 gap 降序好 ⇒ gap 排序本身无正 alpha、甚至负 alpha。

产物：t_io/validation/gap_ordering_ab/summary.json
"""
from __future__ import annotations

import importlib.util as _ilu
import json
import os
import random
import sys
import time
from collections import Counter, defaultdict

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

_spec = _ilu.spec_from_file_location(
    "osc_prescreen_offline",
    os.path.join(_ROOT, "execution", "auto", "oversold_gap_confirm", "prescreen.py"))
_mod = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
full_market_meta = _mod.full_market_meta
universe_board_map = _mod.universe_board_map

from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK  # noqa: E402

CACHE = os.path.join(_ROOT, "t_io", "cache", "daily_kline")
TEMP_FP = os.path.join(_ROOT, "t_io", "index_regime", "composite_temp.json")
OUT_DIR = os.path.join(_ROOT, "t_io", "validation", "gap_ordering_ab")

LU_PCT = 0.095
BOARD_TOP_N = 5
TOP_N = 4
BASE_GAPCAP = 0.08

BARS: dict = {}


def _limit_of(code: str) -> float:
    return 0.195 if code[:3] in ("300", "688") else 0.095


def _net_ret(b, s):
    return (s * (1 - FEE_SELL_STOCK) - b * (1 + FEE_BUY_STOCK)) / b * 100.0


def pol_tcombo(t):
    if t is not None and t <= 40:
        return (0.02, 3, -0.03, True)
    if t is not None and t > 60:
        return (0.05, 5, -0.05, False)
    return (0.03, 5, -0.05, False)


def _exit(code, i, entry, k):
    """E0 近似出场（次日全天 high 触 pop）。TODO(周六)：换成 E1（10:00 棒 close）重跑。"""
    dts, o, h, l, c = BARS[code]
    for hold in range(1, k[1] + 1):
        j = i + hold
        if j >= len(dts):
            return c[-1] / entry - 1.0, "open_end"
        if k[0] is not None and hold == 1 and h[j] >= entry * (1 + k[0]):
            return max(entry * (1 + k[0]), o[j]) / entry - 1.0, "pop_sell"
        if k[3] and c[j] < entry * (1 + k[2]):
            return c[j] / entry - 1.0, "sl_universal"
        if hold == k[1]:
            return c[j] / entry - 1.0, "horizon_expired"
    return c[-1] / entry - 1.0, "open_end"


def _scan():
    """信号扫描（与 regime_gate_ab.py / board_regime_ab.py 同口径）。"""
    t0 = time.time()
    sent = {d: json.load(open(TEMP_FP, encoding="utf-8"))[d].get("sent_ma")
            for d in json.load(open(TEMP_FP, encoding="utf-8"))}
    idx_rows = json.load(open(os.path.join(CACHE, "index_sh000300.json"), encoding="utf-8")).get("rows") or []
    cal = sorted(set(sent.keys()) | {r["date"] for r in idx_rows if r.get("date")})
    cal_pos = {d: i for i, d in enumerate(cal)}
    meta = full_market_meta()
    bmap = universe_board_map(full_market=True)
    lu_cnt = defaultdict(Counter)
    pre = []
    for code in sorted(meta.keys()):
        fp = os.path.join(CACHE, f"{code}.json")
        if not os.path.exists(fp):
            continue
        try:
            rows = [r for r in (json.load(open(fp, encoding="utf-8")) or {}).get("rows") or [] if r.get("date")]
        except Exception:
            continue
        rows.sort(key=lambda r: r["date"])
        if len(rows) < 30:
            continue
        dts = [r["date"] for r in rows]
        o = [float(r["open"]) for r in rows]
        h = [float(r["high"]) for r in rows]
        l = [float(r["low"]) for r in rows]
        c = [float(r["close"]) for r in rows]
        board = bmap.get(code, "")
        kept = False
        for i in range(21, len(rows)):
            d = dts[i]
            if d < "2023-08-24":
                continue
            chg = c[i] / c[i - 1] - 1.0
            if board and chg >= LU_PCT:
                lu_cnt[d][board] += 1
            ma20 = sum(c[i - 20:i]) / 20.0
            if not (c[i - 1] < ma20):
                continue
            if not (o[i] > c[i - 1] and l[i] >= c[i - 1] and c[i] > c[i - 1]):
                continue
            if o[i] == h[i] == l[i] and chg >= _limit_of(code):
                continue
            pre.append({"date": d, "code": code, "board": board,
                        "gap": o[i] / c[i - 1] - 1.0, "_i": i, "entry": o[i]})
            kept = True
        if kept:
            BARS[code] = (dts, o, h, l, c)

    def board_ok(date, board):
        i = cal_pos.get(date)
        if i is None or i < 1 or not board:
            return False
        return board in [b for b, _ in lu_cnt.get(cal[i - 1], Counter()).most_common(BOARD_TOP_N)]

    cands = []
    for r in pre:
        if not board_ok(r["date"], r["board"]):
            continue
        if r["gap"] > BASE_GAPCAP:
            continue
        i = r["_i"]
        prev_d = cal[cal_pos.get(r["date"], 1) - 1]
        k = pol_tcombo(sent.get(prev_d))
        gross, why = _exit(r["code"], i, r["entry"], k)
        cands.append({"date": r["date"], "code": r["code"], "gap": r["gap"],
                      "ret": _net_ret(r["entry"], r["entry"] * (1 + gross)), "why": why})
    print(f"扫描 {time.time() - t0:.0f}s，有效候选 {len(cands)} 条")
    return cands


def _summarize(by_day, sel):
    rets, pop, exp, exploss = [], 0, 0, 0
    for _d, lst in by_day.items():
        for x in sel(lst)[:TOP_N]:
            rets.append(x["ret"])
            pop += (x["why"] == "pop_sell")
            exp += (x["why"] == "horizon_expired")
            exploss += (x["why"] == "horizon_expired" and x["ret"] < 0)
    n = len(rets)
    if not n:
        return None
    return {"n": n, "均%": round(sum(rets) / n, 2),
            "胜率%": round(sum(1 for x in rets if x > 0) / n * 100, 1),
            "pop率%": round(pop / n * 100, 1),
            "到期亏占比%": round(exploss / exp * 100, 1) if exp else None}


def main():
    random.seed(42)
    os.makedirs(OUT_DIR, exist_ok=True)
    cands = _scan()
    by_day = defaultdict(list)
    for x in cands:
        by_day[x["date"]].append(x)

    rules = {
        "gap降序top4(现行)": lambda lst: sorted(lst, key=lambda x: -x["gap"]),
        "gap升序top4": lambda lst: sorted(lst, key=lambda x: x["gap"]),
        "随机top4": lambda lst: random.sample(lst, min(TOP_N, len(lst))),
        "全候选(不选)": lambda lst: lst,
    }
    out = {"results": {}}
    print(f"\n{'规则':<20}{'n':>7}{'均%':>8}{'胜率%':>8}{'pop率%':>8}{'到期亏%':>8}")
    for name, fn in rules.items():
        r = _summarize(by_day, fn)
        if not r:
            continue
        out["results"][name] = r
        print(f"{name:<20}{r['n']:>7}{r['均%']:>+8}{r['胜率%']:>8}{r['pop率%']:>8}"
              f"{(str(r['到期亏占比%']) if r['到期亏占比%'] is not None else '-'):>8}")

    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\n产物 {OUT_DIR}/summary.json")


if __name__ == "__main__":
    main()
