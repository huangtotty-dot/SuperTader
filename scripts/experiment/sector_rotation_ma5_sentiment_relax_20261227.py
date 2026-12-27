# -*- coding: utf-8 -*-
"""板块轮动 × 综合情绪温度分区放宽研究（2026-12-27）。

数据:
  · 综合温度 t_io/index_regime/composite_temp.json 的 comp（0.37*sent_ma+0.33*breadth+0.30*vol），
    仅在 2023-07-26 起有值（~3.4年）。
  · 概念主板块事件（生产口径，当前成员回溯前视）+ 申万一级交叉。
分区（与 sent_ma 同阈值；平稳 40~60 / 强势 >=60 / 弱势 <40）：
  · 弱势(comp<40)：维持 R2 严格条件；
  · 平稳/强势(comp>=40)：放宽（按方案 A/B/C...）。
"""
import glob, json
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
COMP_FP = ROOT / "t_io" / "index_regime" / "composite_temp.json"


def load_comp():
    d = json.loads(COMP_FP.read_text(encoding="utf-8"))
    return {str(k)[:10]: (v or {}).get("comp") for k, v in d.items() if isinstance(v, dict)}


def load_concept():
    wl = json.loads((ROOT / "stock_hunter" / "watchlist_concept.json").read_text(encoding="utf-8"))
    names = {c: v.get("name", "") for c, v in wl.items() if isinstance(v, dict)}
    bd = pd.read_parquet(EXT / "board_daily_concept.parquet")
    EX = {"同花顺中特估100", "同花顺漂亮100"}
    el = bd[(bd["n"] >= 20) & (~bd["board"].isin(EX))].copy()
    for src, dst in [("b_ret1", "r_ret1"), ("b_pct5", "r_pct5"), ("b_pct20", "r_pct20"),
                     ("b_ret20", "r_ret20"), ("b_reclaim_frac", "r_rec")]:
        el[dst] = el.groupby("date")[src].rank(pct=True)
    el["s"] = (0.35 * el["r_ret1"] + 0.25 * (el["r_pct5"] - el["r_pct20"])
               + 0.20 * (1 - el["r_ret20"]) + 0.20 * el["r_rec"])
    el["rk"] = el.groupby("date")["s"].rank(ascending=False, method="min")
    rkmap = el.set_index(["date", "board"])["rk"].to_dict()
    cols = ["code", "date", "board", "ret1", "b_ret1", "below_streak_prev", "dd60",
            "rank_ret1", "pct_ret60", "pct_ret20", "y_ma5_rt", "y_ma5_days"]
    ev = pd.concat([pd.read_parquet(f, columns=cols) for f in sorted(glob.glob(str(EXT / "events_concept/*.parquet")))],
                   ignore_index=True)
    ev["rk"] = [rkmap.get((d, b), 99) for d, b in zip(ev.date, ev.board)]
    ev["name"] = ev.code.map(names)
    return ev


def load_sw():
    T = pd.read_parquet(EXT / "events_sw_tradable_with_scores.parquet")
    T["rk"] = T["rk_s_breakout2"]
    return T


def apply_rule(T, comp_map, zone_relax, topn=5):
    """zone_relax: {key: {mask/thr, params}}；命中放宽区的用放宽参数，其余用严格 R2。"""
    r = T[T.rk <= topn].copy()
    r["comp"] = r.date.map(comp_map)
    r = r[r.comp.notna() & np.isfinite(r.y_ma5_rt.astype(float))].copy()
    strict = ((r.below_streak_prev >= 5) & (r.dd60 <= -15) & (r.b_ret1 >= 2)
              & (r.ret1 >= 8) & (r.rank_ret1 > 1) & (r.pct_ret60 >= 0.4) & (r.pct_ret20 >= 0.4))
    relaxed = pd.Series(False, index=r.index)
    relaxed_zone = pd.Series(False, index=r.index)
    for zkey, cond in zone_relax.items():
        p = cond["params"]
        if callable(cond.get("mask")):
            zm = cond["mask"](r.comp)
        elif "thr" in cond:
            zm = r.comp >= cond["thr"]
        else:
            zm = pd.Series(False, index=r.index)
        m = ((r.below_streak_prev >= p.get("streak", 5)) & (r.dd60 <= p.get("dd", -15))
             & (r.b_ret1 >= p.get("bret", 2)) & (r.ret1 >= p.get("ret", 8))
             & (r.rank_ret1 > 1))
        if p.get("p60", 0.4) is not None:
            m &= (r.pct_ret60 >= p.get("p60", 0.4))
        if p.get("p20", 0.4) is not None:
            m &= (r.pct_ret20 >= p.get("p20", 0.4))
        relaxed |= (zm & m)
        relaxed_zone |= zm
    sel = relaxed | (strict & (~relaxed_zone))
    return r[sel].copy()


def stat_rows(x, label, all_dates=None, topn=5):
    if len(x) == 0:
        return f"{label:44s} n=0"
    y = x.y_ma5_rt.clip(-30, 30).values
    mean = y.mean(); n = len(y)
    ds = pd.Series(y - mean).groupby(x.date.values).sum().values
    se = np.sqrt((ds ** 2).sum()) / n if n else np.nan
    yr = x.assign(y=x.date.str[:4], _y=x.y_ma5_rt.clip(-30, 30)).groupby("y")["_y"].mean()
    # 5槽模拟
    di = {d: i for i, d in enumerate(all_dates)} if all_dates is not None else {d: i for i, d in enumerate(sorted(set(x.date)))}
    days = {}
    for r in x.sort_values(["date", "rk", "ret1"], ascending=[True, True, False]).itertuples(index=False):
        if r.date not in di: continue
        st = di[r.date] + 1
        hold = max(1, int(round(r.y_ma5_days))) if np.isfinite(r.y_ma5_days) else 1
        days.setdefault(st, []).append((st + hold, str(r.code)))
    active = []; flat = 0; used = 0; taken = 0
    nd = len(all_dates) if all_dates is not None else len(di)
    for d in range(nd):
        active = [a for a in active if a[0] > d]
        for end, code in days.get(d, []):
            if len(active) >= 5: break
            if any(c == code for _, c in active): continue
            active.append((end, code)); taken += 1
        used += len(active)
        if not active: flat += 1
    return (f"{label:44s} n={n:5d} days={x.date.nunique():4d} rt={mean:+5.2f} med={x.y_ma5_rt.median():+5.2f} "
            f"win={(x.y_ma5_rt>0).mean()*100:4.1f} t={mean/se:+5.2f} posY={int((yr>0).sum())}/{len(yr)} | "
            f"5槽空仓{flat/max(nd,1)*100:4.1f}% 均槽{used/max(nd,1):.2f} 开仓{taken}")


def main():
    comp = load_comp()
    meta = json.loads((EXT / "ext_meta.json").read_text(encoding="utf-8"))
    dates = [d for d in meta["dates"] if comp.get(d) is not None]
    print("comp sample dates", dates[0], dates[-1], len(dates))
    # zone stats on sample period
    zc = {"weak<40": 0, "stable40-60": 0, "strong>=60": 0}
    for d in dates:
        v = comp[d]
        zc["weak<40" if v < 40 else ("stable40-60" if v < 60 else "strong>=60")] += 1
    print("zone days", zc)

    for sysname, T in [("CONCEPT", load_concept()), ("SW", load_sw())]:
        print("\n==============", sysname, "==============")
        T = T[(T.date >= dates[0]) & (T.date <= dates[-1])].copy()
        # baseline R2
        base = apply_rule(T, comp, {})
        print(stat_rows(base, "R2 baseline (strict)", dates))
        # precompute event-level masks
        L2 = dict(streak=2, dd=-10.0)
        L3 = dict(streak=3, dd=-10.0)
        DROP = dict(p60=None, p20=None)
        RET7 = dict(ret=7.0)
        RET6 = dict(ret=6.0)
        BRET1 = dict(bret=1.0)
        combos = [
            ("comp>=40: launch2", dict(thr=40, params=L2)),
            ("comp>=40: launch2+dropPct", dict(thr=40, params={**L2, **DROP})),
            ("comp>=40: launch2+ret7+bret1", dict(thr=40, params={**L2, **RET7, **BRET1})),
            ("comp>=40: launch2+dropPct+ret7+bret1", dict(thr=40, params={**L2, **DROP, **RET7, **BRET1})),
            ("comp>=40: dropPct+ret7+bret1", dict(thr=40, params={**DROP, **RET7, **BRET1})),
            ("comp>=40: launch3-10", dict(thr=40, params=L3)),
            ("comp>=40: launch2; comp>=60: +dropPct", None),
        ]
        for nm, cond in combos:
            if nm.endswith("comp>=40: launch2; comp>=60: +dropPct"):
                zr = {"stable": {"thr": 40, "params": L2}, "strong": {"thr": 60, "params": {**L2, **DROP}}}
                # need proper mask for stable 40<=comp<60; implement via explicit lambda
                zr = {"stable": {"mask": lambda c: (c >= 40) & (c < 60), "params": L2},
                      "strong": {"mask": lambda c: c >= 60, "params": {**L2, **DROP}}}
            else:
                zr = {"relax": cond}
            x = apply_rule(T, comp, zr)
            print(stat_rows(x, nm, dates))


if __name__ == "__main__":
    main()
