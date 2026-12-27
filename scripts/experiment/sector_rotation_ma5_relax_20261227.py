# -*- coding: utf-8 -*-
"""放宽条件研究（2026-12-27）：在扩展样本（申万一级 31 板块，2018-06~2026-12，
117万事件）上逐项测试现行选股条件可放宽哪一条，目标是提高信号频率/降低空仓率，
同时保持跨时代正期望。只读研究数据，不改生产。

现行基线（Top3 + 触发 + 弱转强精选）：
  rk_s_breakout2<=3
  launch: below_streak_prev>=5 & dd60<=-15
  trigger: ret1>=5 & b_ret1>=2
  select: ret1>=8 & rank_ret1>1 & pct_ret60>=0.6 & pct_ret20>=0.5 & pct_amt>0.2
"""
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
T = pd.read_parquet(OUT / "events_sw_tradable_with_scores.parquet")
import json as _json
_META = _json.loads((OUT / "ext_meta.json").read_text(encoding="utf-8"))
ALL_DATES = pd.DatetimeIndex(_META["dates"])
N_DAYS = len(ALL_DATES)
_DI = {d: i for i, d in enumerate(_META["dates"])}
T["di_idx"] = T.date.map(_DI)
ERAS = ["E1_18-20", "E2_21-23H1", "E3_23H2-26"]


def stat(mask, label):
    x = T[mask]
    n = len(x)
    if n == 0:
        return {"rule": label, "n": 0}
    y = x.y_ma5_rt.clip(-30, 30).values
    mean = y.mean()
    ds = pd.Series(y - mean).groupby(x.date.values).sum().values
    se = np.sqrt((ds ** 2).sum()) / n if n else np.nan
    dts = pd.DatetimeIndex(sorted(x.date.unique()))
    era = []
    for e in ERAS:
        g = x[x.era == e]
        era.append("%s(n%d)" % (round(g.y_ma5_rt.clip(-30, 30).mean(), 2) if len(g) >= 20 else "na", len(g)))
    _tmp = x.assign(y=x.date.astype(str).str[:4], _yr=x.y_ma5_rt.clip(-30, 30))
    yr = _tmp.groupby("y")["_yr"].mean()
    occ = occupancy(x)
    return {
        "rule": label, "n": n, "days": len(dts), "per_year": round(len(dts) / 8.5, 1),
        "day_cov": round(len(dts) / N_DAYS * 100, 1),
        "rt": round(mean, 2), "med": round(x.y_ma5_rt.median(), 2),
        "win": round((x.y_ma5_rt > 0).mean() * 100, 1),
        "t": round(mean / se, 2) if se and se > 0 else None,
        "E1": era[0], "E2": era[1], "E3": era[2],
        "pos_years": f"{int((yr > 0).sum())}/{len(yr)}",
        "occ": occ,
    }


def occupancy(x, max_slots=5):
    """5 槽贪心模拟（只用于估计空仓率/占用）：按执行日、板块排名、ret1 排序依次占槽；
    持仓期 = 执行日起 y_ma5_days 个交易日（近似）。返回(空仓率%, 平均占用槽, 实际开仓数)。"""
    dts = ALL_DATES
    active = []  # list of (exit_idx, code)
    days = {}
    for r in x.sort_values(["date", "rk_s_breakout2", "ret1"], ascending=[True, True, False]).itertuples(index=False):
        start = int(r.di_idx) + 1
        hold = int(round(r.y_ma5_days)) if np.isfinite(r.y_ma5_days) else 1
        hold = max(1, hold)
        days.setdefault(start, []).append((start + hold, str(r.code)))
    n_active = 0; flat = 0; taken = 0
    for d in range(N_DAYS):
        active = [a for a in active if a[0] > d]
        for end, code in days.get(d, []):
            if len(active) >= max_slots:
                break
            if any(c == code for _, c in active):
                continue
            active.append((end, code)); taken += 1
        if active:
            n_active += len(active)
        else:
            flat += 1
    return (round(flat / N_DAYS * 100, 1), round(n_active / N_DAYS, 2), taken)


def fmt(s):
    if s["n"] == 0:
        return f"{s['rule']:40s} n=0"
    oc = s["occ"]
    return (f"{s['rule']:40s} n={s['n']:5d} days={s['days']:4d}({s['per_year']:4.1f}/yr) "
            f"rt={s['rt']:+5.2f} med={s['med']:+5.2f} win={s['win']:4.1f} t={s['t']:+5.2f} "
            f"E1={s['E1']} E2={s['E2']} E3={s['E3']} posY={s['pos_years']} | 5槽: 空仓{oc[0]}% 均用槽{oc[1]} 开仓{oc[2]}")


def build(topn=3, streak=5, dd=-15.0, tr_ret=5.0, bret=2.0, ret=8.0, rank_gt=1,
          p60=0.6, p20=0.5, pamt=0.2):
    m = (
        (T.rk_s_breakout2 <= topn)
        & (T.below_streak_prev >= streak) & (T.dd60 <= dd)
        & (T.ret1 >= tr_ret) & (T.b_ret1 >= bret)
        & (T.ret1 >= ret) & (T.rank_ret1 > rank_gt)
        & (T.pct_ret60 >= p60) & (T.pct_ret20 >= p20) & (T.pct_amt > pamt)
    )
    return m


def main():
    rows = []
    tests = [
        ("BASELINE", {}),
        ("top4", {"topn": 4}),
        ("top5", {"topn": 5}),
        ("top6", {"topn": 6}),
        ("streak>=4", {"streak": 4}),
        ("streak>=3", {"streak": 3}),
        ("dd<=-12", {"dd": -12.0}),
        ("dd<=-10", {"dd": -10.0}),
        ("dd<=-8", {"dd": -8.0}),
        ("drop launch (streak=0,dd=+999)", {"streak": 0, "dd": 999.0}),
        ("b_ret1>=1.5", {"bret": 1.5}),
        ("b_ret1>=1.0", {"bret": 1.0}),
        ("b_ret1>=0.0", {"bret": 0.0}),
        ("ret1>=7", {"ret": 7.0}),
        ("ret1>=6", {"ret": 6.0}),
        ("ret1>=5", {"ret": 5.0}),
        ("pct60>=0.5", {"p60": 0.5}),
        ("pct60>=0.4", {"p60": 0.4}),
        ("pct60 drop (>=0)", {"p60": 0.0}),
        ("pct20>=0.4", {"p20": 0.4}),
        ("pct20>=0.3", {"p20": 0.3}),
        ("pct20 drop (>=0)", {"p20": 0.0}),
        ("pct_amt>0.1", {"pamt": 0.1}),
        ("pct_amt drop (>0)", {"pamt": 0.0}),
    ]
    for name, kw in tests:
        rows.append(stat(build(**kw), name))
    print("== 单条件放宽（申万 8.5 年）==")
    for r in rows:
        print(fmt(r))
    # 组合方案
    combos = [
        ("C1 top5 + streak3 + dd-10", dict(topn=5, streak=3, dd=-10.0)),
        ("C2 top5 + bret1 + ret7 + p60.5 + p20.4", dict(topn=5, bret=1.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C3 top5 + streak3 + dd-10 + bret1 + ret7", dict(topn=5, streak=3, dd=-10.0, bret=1.0, ret=7.0)),
        ("C4 top5 + streak3 + dd-10 + bret1 + ret7 + p60.5 + p20.4", dict(topn=5, streak=3, dd=-10.0, bret=1.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C5 top3 + streak3 + dd-10 + bret1 + ret7 + p60.5 + p20.4", dict(topn=3, streak=3, dd=-10.0, bret=1.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C6 top5 + streak3 + dd-10 + bret0 + ret7 + p60.5 + p20.4", dict(topn=5, streak=3, dd=-10.0, bret=0.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C7 top5 + drop launch + bret1 + ret7 + p60.5 + p20.4", dict(topn=5, streak=0, dd=999.0, bret=1.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C8 top3 + bret1 + ret7 + p60.5 + p20.4", dict(topn=3, bret=1.0, ret=7.0, p60=0.5, p20=0.4)),
        ("C9 top5 + streak3 + dd-10 + bret1 + ret6 + p60.5 + p20.4", dict(topn=5, streak=3, dd=-10.0, bret=1.0, ret=6.0, p60=0.5, p20=0.4)),
        ("C10 top5 + streak3 + dd-10 + bret1 + ret7 + p60.5(drop p20)", dict(topn=5, streak=3, dd=-10.0, bret=1.0, ret=7.0, p60=0.5, p20=0.0)),
    ]
    print("\n== 组合方案 ==")
    for name, kw in combos:
        print(fmt(stat(build(**kw), name)))
    # 基线按年信号日/信号数
    b = T[build()]
    print("\n== 基线 (当前条件) 分年 ==")
    g = b.assign(y=b.date.astype(str).str[:4]).groupby("y").agg(n=("date", "size"), days=("date", "nunique"), rt=("y_ma5_rt", lambda s: round(s.clip(-30, 30).mean(), 2)))
    print(g.to_string())


if __name__ == "__main__":
    main()
