# -*- coding: utf-8 -*-
"""广度共振 → 主升浪：第二轮（非重叠 + 变化量 + 更长目标）。

第一轮（levels + 未来20日≥12%）只在**重叠样本**上看到 lift≈1.2-1.4，按每 20 日非重叠复核
后 lift 掉到 0.5~1.0 —— 说明"广度高位"更像**同步指标**而非先行信号。
本轮换三种更贴"主升浪"的目标，并加入**变化量/交叉**特征，全部按**非重叠**评估：

  目标 A：未来 60 日收益 ≥ 25%
  目标 B：未来 60 日**最大涨幅**（区间最高/当下）≥ 30%
  目标 C：未来 20 日收益 ≥ 15%（更短更快的一波）

特征（都在当日可得）：
  pct5 / pct20 / bull / conv / wm（水平）
  d5_5  = pct5 − 5 日前 pct5（广度抬升速度）
  cross = pct5 上穿 pct20（今日 pct5>pct20 且 5 日前 pct5≤pct20）
  low_start = 5 日前 pct5 < 35 且今日 pct5 ≥ 50（低位启动）

运行：python scripts/experiment/breadth_resonance_lead_20261129.py
"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np

CACHE = os.path.join(ROOT, "t_io", "cache", "sector_ma_breadth.json")


def main():
    import gui
    from core import chart_cache as cc
    d = json.load(open(CACHE, encoding="utf-8"))
    secs = {s["name"]: s["points"] for s in (d.get("sectors") or [])}

    bmap = gui._concept_board()
    boards = {}
    for c, b in bmap.items():
        b = str(b or "").strip()
        if b:
            boards.setdefault(b, []).append(c)
    base_dir = os.path.join(ROOT, "t_io", "cache", "daily_kline")
    lvl_all = {}
    for b, codes in boards.items():
        per = {}
        for c in codes:
            ds, cl = cc.daily_close_series(os.path.join(base_dir, c + ".json"))
            if len(cl) < 30:
                continue
            for i in range(1, len(cl)):
                if cl[i - 1] > 0:
                    per.setdefault(ds[i], []).append(cl[i] / cl[i - 1] - 1)
        lvl, cur = {}, 100.0
        for dt in sorted(per):
            if len(per[dt]) < 3:
                continue
            cur *= (1 + sum(per[dt]) / len(per[dt]))
            lvl[dt] = cur
        lvl_all[b] = lvl

    recs = []
    for name, pts in secs.items():
        lvl = lvl_all.get(name)
        if not lvl:
            continue
        days = sorted(lvl)
        pos = {x: i for i, x in enumerate(days)}
        for i, p in enumerate(pts):
            di = pos.get(str(p["date"]))
            if di is None or di + 60 >= len(days):
                continue
            l0 = lvl[days[di]]
            f60 = lvl[days[di + 60]] / l0 - 1
            m60 = max(lvl[days[di + k]] for k in range(1, 61)) / l0 - 1
            f20 = lvl[days[di + 20]] / l0 - 1
            prev = pts[i - 5] if i >= 5 else None
            d5 = (p["pct5"] - prev["pct5"]) if (prev and p.get("pct5") is not None
                                                 and prev.get("pct5") is not None) else None
            cross = None
            if prev and p.get("pct5") is not None and p.get("pct20") is not None \
                    and prev.get("pct5") is not None and prev.get("pct20") is not None:
                cross = bool(p["pct5"] > p["pct20"] and prev["pct5"] <= prev["pct20"])
            low_start = None
            if prev and p.get("pct5") is not None and prev.get("pct5") is not None:
                low_start = bool(prev["pct5"] < 35 and p["pct5"] >= 50)
            recs.append(dict(board=name, date=p["date"], pct5=p.get("pct5"), pct20=p.get("pct20"),
                             bull=p.get("pct_bull"), conv=p.get("pct_conv"), wm=p.get("pct_wm"),
                             d5=d5, cross=cross, low=low_start, f60=f60, m60=m60, f20=f20))

    # 非重叠：每个板块按序列每 20 个样本取 1（≈每 20 个交易日）
    by = {}
    for r in recs:
        by.setdefault(r["board"], []).append(r)
    nr = []
    for arr in by.values():
        nr.extend(arr[::20])
    print("样本（非重叠）：", len(nr), "· 板块", len(by))

    def rate(target):
        return np.mean([target(r) for r in nr])

    def show(rule_name, fn):
        sig = [r for r in nr if fn(r)]
        if len(sig) < 15:
            return
        out = [rule_name, len(sig)]
        for tname, tfn in (("f60≥25%", lambda r: r["f60"] >= 0.25),
                          ("m60≥30%", lambda r: r["m60"] >= 0.30),
                          ("f20≥15%", lambda r: r["f20"] >= 0.15)):
            base = rate(tfn)
            p = np.mean([tfn(r) for r in sig])
            out += [f"{p*100:5.1f}%/{base*100:4.1f}%/{p/base if base else 0:.2f}"]
        print(f"{out[0]:<40}{out[1]:>5}  " + "  ".join(out[2:]))

    print(f"\n基准率：f60≥25% {rate(lambda r: r['f60']>=0.25)*100:.1f}% · "
          f"m60≥30% {rate(lambda r: r['m60']>=0.30)*100:.1f}% · "
          f"f20≥15% {rate(lambda r: r['f20']>=0.15)*100:.1f}%")
    print(f"\n{'规则':<40}{'n':>5}  f60≥25% 提升(m60≥30% 提升 / f20≥15% 提升)")

    rules = [
        ("pct5≥70", lambda r: (r["pct5"] or 0) >= 70),
        ("pct5≥80", lambda r: (r["pct5"] or 0) >= 80),
        ("pct20≥60", lambda r: (r["pct20"] or 0) >= 60),
        ("bull≥40", lambda r: (r["bull"] or 0) >= 40),
        ("conv≥20", lambda r: (r["conv"] or 0) >= 20),
        ("wm≥60", lambda r: (r["wm"] or 0) >= 60),
        ("d5_5 ≥ +20pp（广度急升）", lambda r: r["d5"] is not None and r["d5"] >= 20),
        ("5日线上穿20日线", lambda r: bool(r["cross"])),
        ("低位启动（35→50）", lambda r: bool(r["low"])),
        ("低位启动 + 粘合≥20", lambda r: bool(r["low"]) and (r["conv"] or 0) >= 20),
        ("启动且 5日≥60 & 20日≥50", lambda r: bool(r["low"]) and (r["pct5"] or 0) >= 60
                                                 and (r["pct20"] or 0) >= 50),
        ("上穿 + 多头≥30", lambda r: bool(r["cross"]) and (r["bull"] or 0) >= 30),
        ("5日≥70 & 20日≥60 & 多头≥40", lambda r: (r["pct5"] or 0) >= 70 and (r["pct20"] or 0) >= 60
                                                 and (r["bull"] or 0) >= 40),
        ("5日≥80 & 20日≥70 & 粘合≥10", lambda r: (r["pct5"] or 0) >= 80 and (r["pct20"] or 0) >= 70
                                                 and (r["conv"] or 0) >= 10),
        ("粘合≥25 & 5日≥50 & 20日≥50", lambda r: (r["conv"] or 0) >= 25 and (r["pct5"] or 0) >= 50
                                                 and (r["pct20"] or 0) >= 50),
    ]
    for nm, fn in rules:
        show(nm, fn)


if __name__ == "__main__":
    main()
