# -*- coding: utf-8 -*-
"""「板块主升浪」的**资金/结构类**先行指标研究（2026-11-29 owner 续）。

前两轮已否证广度类指标（5日/20日/多头/粘合/周红）的预测力。本轮换先行量：
  · 涨停家数（板块内当日涨停只数）及其 5 日均值
  · 连板高度（板块内最长的连续涨停天数）
  · 成交额占比变化（板块成交额 / 全市场，5 日 vs 20 日均值的变化率）
  · 龙头效应（涨停家数≥3 且 连板高度≥2 的共振）

数据（全离线，本地日线缓存）
  · 涨停判定：主板/中小板 ≥9.7%，创业板/科创板（30/68/301 等）≥19.7%（不含 ST 的 5% 档，
    会少量漏计，方向性不受影响）
  · 成交额：`volume × close`（缓存无 amount 字段）；科创板 688 的 volume 是**股**、
    其余是**手**，统一 ×0.01 归一到「手」，避免板块间占比失真
  · 板块映射：`gui._concept_board()`（与面板同源）

目标（非重叠：每 20 个交易日取一个样本）：
  f20 ≥15% / f60 ≥25% / m60（60 日最大涨幅）≥30%

运行：python scripts/experiment/breadth_resonance_fund_20261129.py
"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np

DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")


def _lim(code: str) -> float:
    c = str(code)
    return 0.197 if c.startswith(("30", "68", "301", "688")) else 0.097


def main():
    import gui
    from core import chart_cache as cc
    bmap = gui._concept_board()
    boards = {}
    for c, b in bmap.items():
        b = str(b or "").strip()
        if b:
            boards.setdefault(b, []).append(c)

    # 每个板块：日期 → 累加器
    agg = {b: {} for b in boards}
    mkt = {}                     # 日期 → 全市场成交额（手·价）
    for b, codes in boards.items():
        per = agg[b]
        for c in codes:
            ds, cl = cc.daily_close_series(os.path.join(DAILY, c + ".json"))
            if len(cl) < 40:
                continue
            lim = _lim(c)
            # 成交额：volume×close（科创板/科创 688 的 volume 是股 ⇒ /100）
            try:
                import json as _j
                rows = _j.load(open(os.path.join(DAILY, c + ".json"), encoding="utf-8")).get("rows") or []
                vols = {str(r.get("date"))[:10]: float(r.get("volume") or 0) for r in rows}
            except Exception:
                vols = {}
            unit = 0.01 if str(c).startswith(("68", "688")) else 1.0
            streak = 0
            for i in range(1, len(cl)):
                d = ds[i]
                if cl[i - 1] <= 0:
                    streak = 0
                    continue
                pct = cl[i] / cl[i - 1] - 1
                if pct >= lim:
                    streak += 1
                else:
                    streak = 0
                a = agg[b].setdefault(d, {"lu": 0, "h": 0, "amt": 0.0})
                if streak > 0:
                    a["lu"] += 1
                    a["h"] = max(a["h"], streak)
                amt = (vols.get(d) or 0.0) * cl[i] * unit
                a["amt"] += amt
                mkt[d] = mkt.get(d, 0.0) + amt

    # 板块指数（等权）—— 与前面研究一致
    lvl_all = {}
    for b, codes in boards.items():
        per = {}
        for c in codes:
            ds, cl = cc.daily_close_series(os.path.join(DAILY, c + ".json"))
            if len(cl) < 30:
                continue
            for i in range(1, len(cl)):
                if cl[i - 1] > 0:
                    per.setdefault(ds[i], []).append(cl[i] / cl[i - 1] - 1)
        lvl, cur = {}, 100.0
        for d in sorted(per):
            if len(per[d]) >= 3:
                cur *= (1 + sum(per[d]) / len(per[d]))
                lvl[d] = cur
        lvl_all[b] = lvl

    recs = []
    for b in boards:
        per = agg.get(b) or {}
        lvl = lvl_all.get(b) or {}
        days = sorted(d for d in per if d in lvl and mkt.get(d))
        if len(days) < 120:
            continue
        pos = {d: i for i, d in enumerate(days)}
        lu5, share20 = {}, {}
        for i, d in enumerate(days):
            win = [per[days[k]]["lu"] for k in range(max(0, i - 4), i + 1)]
            lu5[d] = sum(win) / len(win)
            sw = [per[days[k]]["amt"] / mkt[days[k]] for k in range(max(0, i - 19), i + 1)]
            share20[d] = sum(sw) / len(sw)
        for i, d in enumerate(days):
            if i + 60 >= len(days):
                continue
            l0 = lvl[d]
            f20 = lvl[days[i + 20]] / l0 - 1
            f60 = lvl[days[i + 60]] / l0 - 1
            m60 = max(lvl[days[i + k]] for k in range(1, 61)) / l0 - 1
            share_now = per[d]["amt"] / mkt[d]
            share_ratio = share_now / share20[d] - 1 if share20[d] else 0.0
            recs.append(dict(board=b, date=d, lu=per[d]["lu"], lu5=lu5[d],
                             h=per[d]["h"], share=share_now, share_ratio=share_ratio,
                             f20=f20, f60=f60, m60=m60))

    # 合并广度指标（第二轮已算好的 520 日序列），检验"资金 + 广度"联合共振
    try:
        _bd = json.load(open(os.path.join(ROOT, "t_io", "cache", "sector_ma_breadth.json"),
                             encoding="utf-8"))
        _bmap = {(x["name"], str(p2["date"])): p2
                 for x in (_bd.get("sectors") or []) for p2 in (x.get("points") or [])}
        for r in recs:
            p2 = _bmap.get((r["board"], r["date"])) or {}
            r["pct20"] = p2.get("pct20")
            r["bull"] = p2.get("pct_bull")
    except Exception:
        pass

    by = {}
    for r in recs:
        by.setdefault(r["board"], []).append(r)
    nr = []
    for arr in by.values():
        nr.extend(arr[::20])
    print("样本（非重叠）：", len(nr), "· 板块", len(by))

    def show(name, fn):
        sig = [r for r in nr if fn(r)]
        if len(sig) < 15:
            print(f"{name:<38}{len(sig):>5}  （样本不足）")
            return
        out = []
        for tfn in (lambda r: r["f20"] >= 0.15, lambda r: r["f60"] >= 0.25,
                    lambda r: r["m60"] >= 0.30):
            base = np.mean([tfn(r) for r in nr])
            p = np.mean([tfn(r) for r in sig])
            out.append(f"{p*100:5.1f}%/{base*100:4.1f}%/{p/base if base else 0:.2f}")
        avg = np.mean([r["f20"] for r in sig]) * 100
        print(f"{name:<38}{len(sig):>5}  " + "  ".join(out) + f"  平均f20 {avg:+.2f}%")

    print("基准率：f20≥15% {:.1f}% · f60≥25% {:.1f}% · m60≥30% {:.1f}%".format(
        np.mean([r["f20"] >= 0.15 for r in nr]) * 100,
        np.mean([r["f60"] >= 0.25 for r in nr]) * 100,
        np.mean([r["m60"] >= 0.30 for r in nr]) * 100))
    print(f"\n{'规则':<38}{'n':>5}  f20/f60/m60（命中率/基准/提升）")

    rules = [
        ("涨停家数 ≥1", lambda r: r["lu"] >= 1),
        ("涨停家数 ≥3", lambda r: r["lu"] >= 3),
        ("涨停家数 ≥5", lambda r: r["lu"] >= 5),
        ("涨停家数5日均 ≥2", lambda r: r["lu5"] >= 2),
        ("涨停家数5日均 ≥3", lambda r: r["lu5"] >= 3),
        ("连板高度 ≥2", lambda r: r["h"] >= 2),
        ("连板高度 ≥3", lambda r: r["h"] >= 3),
        ("成交额占比高于20日均值 +20%", lambda r: r["share_ratio"] >= 0.20),
        ("成交额占比高于均值 +50%", lambda r: r["share_ratio"] >= 0.50),
        ("涨停≥3 且 高度≥2", lambda r: r["lu"] >= 3 and r["h"] >= 2),
        ("涨停5均≥2 且 占比 +20%", lambda r: r["lu5"] >= 2 and r["share_ratio"] >= 0.20),
        ("高度≥2 且 占比 +30%", lambda r: r["h"] >= 2 and r["share_ratio"] >= 0.30),
        ("涨停≥2 且 高度≥2 且 占比 +20%",
         lambda r: r["lu"] >= 2 and r["h"] >= 2 and r["share_ratio"] >= 0.20),
        ("高度≥2 且 20日广度≥60",
         lambda r: r["h"] >= 2 and (r.get("pct20") or 0) >= 60),
        ("涨停≥3 且 20日广度≥60",
         lambda r: r["lu"] >= 3 and (r.get("pct20") or 0) >= 60),
        ("涨停≥3 且 多头≥40",
         lambda r: r["lu"] >= 3 and (r.get("bull") or 0) >= 40),
        ("占比+20% 且 多头≥40",
         lambda r: r["share_ratio"] >= 0.20 and (r.get("bull") or 0) >= 40),
        ("高度≥2 且 占比+20% 且 20日≥60",
         lambda r: r["h"] >= 2 and r["share_ratio"] >= 0.20 and (r.get("pct20") or 0) >= 60),
    ]
    for nm, fn in rules:
        show(nm, fn)


if __name__ == "__main__":
    main()
