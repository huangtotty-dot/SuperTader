# -*- coding: utf-8 -*-
"""探索：首次站上MA5 事件里，走成趋势 vs 普通 的指标差异（只读 events.parquet）。"""
import numpy as np, pandas as pd
from scipy.stats import rankdata

EV = 't_io/validation/sector_rotation_ma5_20261226/events.parquet'
ev = pd.read_parquet(EV)
ev = ev[ev.y_entry_ok & ~ev.y_trunc].copy()
ev['is_bse'] = ev.code.str.startswith(('8', '9'))
d = ev[~ev.is_bse].copy()
d['trend'] = ((d.y_ma5_rt >= 20) & (d.y_ma5_days >= 5)).astype(int)

FEATS = ['ret1','ret3','ret5','ret10','ret20','ret60','below_streak_prev','dev5','dev10','dev20','dev60',
         'ma5_gt_ma10','ma10_gt_ma20','ma20_gt_ma60','ma20_slope20','ma60_slope20','spread_short','spread_all',
         'dd60','up60','vol20','vr5','vr20','amt_ratio','log_amt20','gap','close_pos','range','lu5',
         'mkt_ret1','mkt_pct5','mkt_pct20',
         'b_ret1','b_ret5','b_ret20','b_pct5','b_pct20','b_pct_bull','b_lu','b_amt_share','b_amt_share_chg20',
         'b_reclaim_frac','b_rel5','b_rel20',
         'rank_ret1','pctile_ret1','rank_ret5','pctile_ret5','rank_ret20','pctile_ret20','rank_amt','pctile_amt','rank_vr5','pctile_vr5']

def auc_of(x, y):
    r = rankdata(x)
    n1 = float(y.sum()); n0 = float(len(y) - n1)
    if n1 == 0 or n0 == 0: return np.nan
    return (r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)

def unis(d, half=None):
    rows = []
    for f in FEATS:
        x = d[f].astype(float).values
        y = d['trend'].values
        m = np.isfinite(x)
        if m.sum() < 200 or len(np.unique(x[m])) < 2: continue
        xx, yy = x[m], y[m]
        a = auc_of(xx, yy)
        q = pd.qcut(pd.Series(xx), 5, labels=False, duplicates='drop')
        g = pd.DataFrame({'x': xx, 'y': yy, 'rt': d['y_ma5_rt'].values[m], 'tr': yy})
        by = g.groupby(q).agg(trend=('y','mean'), rt=('rt','mean'), n=('x','size'), med=('x','median'))
        tr_med = np.nanmedian(xx[yy == 1]); nr_med = np.nanmedian(xx[yy == 0])
        rows.append(dict(feat=f, auc=a, tr_med=tr_med, nr_med=nr_med,
                         q1_trend=by.loc[by.index[0],'trend']*100, q5_trend=by.loc[by.index[-1],'trend']*100,
                         q1_rt=by.loc[by.index[0],'rt'], q5_rt=by.loc[by.index[-1],'rt'],
                         q1_med=by.loc[by.index[0],'med'], q5_med=by.loc[by.index[-1],'med'],
                         n=m.sum()))
        # split-half AUC (by date)
    return pd.DataFrame(rows)

def split_half(d, f):
    x = d[f].astype(float).values; y = d['trend'].values
    m = np.isfinite(x); xx, yy = x[m], y[m]
    dates = d['date'].values[m]
    order = np.argsort(dates)
    half = len(order)//2
    a1 = auc_of(xx[order[:half]], yy[order[:half]])
    a2 = auc_of(xx[order[half:]], yy[order[half:]])
    return a1, a2

sub = d[(d.below_streak_prev >= 5) & (d.dd60 <= -15)].copy()
print("SUB bs5_dd15 n=", len(sub), "trend rate=", round(sub.trend.mean()*100,2), "%")
t = unis(sub)
t['sep'] = (t.auc - 0.5).abs()
t = t.sort_values('sep', ascending=False)
# split-half
a1s, a2s = [], []
for f in t.feat:
    a1, a2 = split_half(sub, f)
    a1s.append(a1); a2s.append(a2)
t['auc_h1'] = a1s; t['auc_h2'] = a2s
t['consistent'] = np.sign(t.auc_h1 - 0.5) == np.sign(t.auc_h2 - 0.5)
print(t[['feat','auc','auc_h1','auc_h2','consistent','tr_med','nr_med','q1_trend','q5_trend','q1_rt','q5_rt','n']].head(45).to_string(index=False, float_format=lambda v: f"{v:.3f}"))
t.to_csv('t_io/validation/sector_rotation_ma5_20261226/uni_bs5_dd15.csv', index=False)

# 全部事件（不限定启动）对照
tall = unis(d); tall['sep']=(tall.auc-0.5).abs(); tall=tall.sort_values('sep',ascending=False)
tall.to_csv('t_io/validation/sector_rotation_ma5_20261226/uni_all.csv', index=False)
print("\nALL events n=", len(d), "trend rate=", round(d.trend.mean()*100,2))
print(tall[['feat','auc','tr_med','nr_med','q1_trend','q5_trend','q1_rt','q5_rt']].head(25).to_string(index=False, float_format=lambda v: f"{v:.3f}"))
