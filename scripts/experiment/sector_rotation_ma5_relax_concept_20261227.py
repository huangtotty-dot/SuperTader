# -*- coding: utf-8 -*-
"""放宽条件研究 · 概念主板块交叉验证（生产板块口径，8.5 年，当前成员回溯前视，仅作方向校验）。"""
import glob, json
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "t_io/validation/sector_rotation_ma5_ext_20261226"
EXCLUDE = {"同花顺中特估100", "同花顺漂亮100"}
_META = json.loads((EXT / "ext_meta.json").read_text(encoding="utf-8"))
ALL_DATES = pd.DatetimeIndex(_META["dates"])
N_DAYS = len(ALL_DATES)
_DI = {d: i for i, d in enumerate(_META["dates"])}

bd = pd.read_parquet(EXT / "board_daily_concept.parquet")
el = bd[(bd["n"] >= 20) & (~bd["board"].isin(EXCLUDE))].copy()
for src, dst in [("b_ret1", "r_ret1"), ("b_pct5", "r_pct5"), ("b_pct20", "r_pct20"),
                 ("b_ret20", "r_ret20"), ("b_reclaim_frac", "r_rec")]:
    el[dst] = el.groupby("date")[src].rank(pct=True)
el["s_breakout2"] = (0.35 * el["r_ret1"] + 0.25 * (el["r_pct5"] - el["r_pct20"])
                     + 0.20 * (1 - el["r_ret20"]) + 0.20 * el["r_rec"])
el["rk"] = el.groupby("date")["s_breakout2"].rank(ascending=False, method="min")
files = sorted(glob.glob(str(EXT / "events_concept/*.parquet")))
cols = ["code", "date", "board", "ret1", "b_ret1", "below_streak_prev", "dd60", "rank_ret1",
        "pct_ret60", "pct_ret20", "pct_amt", "y_ma5_rt", "y_ma5_days", "y_entry_ok",
        "y_next_limit_up", "y_trunc", "t_idx"]
ev = pd.concat([pd.read_parquet(f, columns=cols) for f in files], ignore_index=True)
ev = ev.merge(el[["date", "board", "rk", "s_breakout2"]], on=["date", "board"], how="inner")
ev = ev[ev.y_ma5_rt.notna()].copy()
ev["di_idx"] = ev.date.map(_DI)
# 可成交口径：剔除次日开盘涨停与截尾（与实盘回测一致）
ev = ev[(ev.y_next_limit_up == 0) & (~ev.y_trunc)]
# 时代
def _era(d):
    d = str(d)
    if d <= "2020-12-31": return "E1"
    if d <= "2023-08-31": return "E2"
    return "E3"
ev["era"] = ev.date.map(_era)


def occupancy(x, max_slots=5):
    days = {}
    for r in x.sort_values(["date", "rk", "ret1"], ascending=[True, True, False]).itertuples(index=False):
        start = int(r.di_idx) + 1
        hold = max(1, int(round(r.y_ma5_days)) if np.isfinite(r.y_ma5_days) else 1)
        days.setdefault(start, []).append((start + hold, str(r.code)))
    active = []; n_active = 0; flat = 0; taken = 0
    for d in range(N_DAYS):
        active = [a for a in active if a[0] > d]
        for end, code in days.get(d, []):
            if len(active) >= max_slots: break
            if any(c == code for _, c in active): continue
            active.append((end, code)); taken += 1
        if active: n_active += len(active)
        else: flat += 1
    return round(flat / N_DAYS * 100, 1), round(n_active / N_DAYS, 2), taken


def stat(mask, label):
    x = ev[mask]
    n = len(x)
    if n == 0:
        return f"{label:40s} n=0"
    y = x.y_ma5_rt.clip(-30, 30).values
    mean = y.mean()
    ds = pd.Series(y - mean).groupby(x.date.values).sum().values
    se = np.sqrt((ds ** 2).sum()) / n
    era = []
    for e in ("E1", "E2", "E3"):
        g = x[x.era == e]
        era.append("%s(n%d)" % (round(g.y_ma5_rt.clip(-30, 30).mean(), 2) if len(g) >= 20 else "na", len(g)))
    yr = x.assign(y=x.date.str[:4], _yr=x.y_ma5_rt.clip(-30, 30)).groupby("y")["_yr"].mean()
    oc = occupancy(x)
    return (f"{label:40s} n={n:5d} days={x.date.nunique():4d} rt={mean:+5.2f} med={x.y_ma5_rt.median():+5.2f} "
            f"win={(x.y_ma5_rt>0).mean()*100:4.1f} t={mean/se:+5.2f} E1={era[0]} E2={era[1]} E3={era[2]} "
            f"posY={int((yr>0).sum())}/{len(yr)} | 5槽: 空仓{oc[0]}% 均用槽{oc[1]} 开仓{oc[2]}")


def build(topn=3, streak=5, dd=-15.0, tr_ret=5.0, bret=2.0, ret=8.0, rank_gt=1,
          p60=0.6, p20=0.5, pamt=0.2):
    return ((ev.rk <= topn) & (ev.below_streak_prev >= streak) & (ev.dd60 <= dd)
            & (ev.ret1 >= tr_ret) & (ev.b_ret1 >= bret) & (ev.ret1 >= ret)
            & (ev.rank_ret1 > rank_gt) & (ev.pct_ret60 >= p60) & (ev.pct_ret20 >= p20)
            & (ev.pct_amt > pamt))


def main():
    tests = [
        ("BASELINE", {}),
        ("top4", {"topn": 4}), ("top5", {"topn": 5}), ("top6", {"topn": 6}),
        ("streak>=4", {"streak": 4}), ("streak>=3", {"streak": 3}),
        ("dd<=-10", {"dd": -10.0}), ("drop launch", {"streak": 0, "dd": 999.0}),
        ("b_ret1>=1.0", {"bret": 1.0}), ("b_ret1>=0.0", {"bret": 0.0}),
        ("ret1>=7", {"ret": 7.0}), ("ret1>=6", {"ret": 6.0}), ("ret1>=5", {"ret": 5.0}),
        ("pct60>=0.5", {"p60": 0.5}), ("pct60>=0.4", {"p60": 0.4}), ("pct60 drop", {"p60": 0.0}),
        ("pct20>=0.4", {"p20": 0.4}), ("pct20 drop", {"p20": 0.0}),
        ("pct_amt>0.1", {"pamt": 0.1}), ("pct_amt drop", {"pamt": 0.0}),
    ]
    print("== 概念主板块 单条件放宽 ==")
    for name, kw in tests:
        print(stat(build(**kw), name))
    combos = [
        ("C1 top5+streak3+dd-10", dict(topn=5, streak=3, dd=-10.0)),
        ("C2 top5+bret1+ret7+p60.5+p20.4", dict(topn=5, bret=1.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C3 top5+streak3+dd-10+bret1+ret7", dict(topn=5, streak=3, dd=-10.0, bret=1.0, ret=7.0)),
        ("C4 C3+p60.5+p20.4", dict(topn=5, streak=3, dd=-10.0, bret=1.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C5 top3+streak3+dd-10+bret1+ret7+p60.5+p20.4", dict(topn=3, streak=3, dd=-10.0, bret=1.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C8 top3+bret1+ret7+p60.5+p20.4", dict(topn=3, bret=1.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C9 C3+ret6+p60.5+p20.4", dict(topn=5, streak=3, dd=-10.0, bret=1.0, ret=6.0, p60=0.5, p20=0.4)),
        ("C11 top5+bret1+ret7+p60.5(drop p20)+streak3+dd-10", dict(topn=5, streak=3, dd=-10.0, bret=1.0, ret=7.0, p60=0.5, p20=0.0)),
    ]
    print("\n== 概念主板块 组合方案 ==")
    for name, kw in combos:
        print(stat(build(**kw), name))


if __name__ == "__main__":
    main()
