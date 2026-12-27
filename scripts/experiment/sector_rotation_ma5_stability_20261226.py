# -*- coding: utf-8 -*-
"""探索：关键结论的时间稳定性 + 龙头/中军分层。"""
import numpy as np, pandas as pd
OUT='t_io/validation/sector_rotation_ma5_20261226'
ev=pd.read_parquet(f'{OUT}/events.parquet')
ev=ev[ev.y_entry_ok&~ev.y_trunc&~ev.code.str.startswith(('8','9'))].copy()
ev['trend']=((ev.y_ma5_rt>=20)&(ev.y_ma5_days>=5)).astype(int)
ev['launch']=((ev.below_streak_prev>=5)&(ev.dd60<=-15))
ev['rt_w']=ev.y_ma5_rt.clip(-30,60)
ev['year']=ev.date.str[:4]
bd=pd.read_parquet(f'{OUT}/board_daily_fwd.parquet')
bad_boards={'同花顺中特估100','同花顺漂亮100'}
elig=bd[(bd.n>=20)&(~bd.board.isin(bad_boards))].copy()
elig['score_cold']=-elig['b_ret20']
elig['score_cold_ret1']=0.7*elig.groupby('date')['b_ret20'].rank(pct=True,ascending=True)+0.3*elig.groupby('date')['b_ret1'].rank(pct=True)
elig['score_cold_pct5']=0.6*elig.groupby('date')['b_ret20'].rank(pct=True,ascending=True)+0.4*elig.groupby('date')['b_pct5_chg'].rank(pct=True)
elig['score_mom5']=elig['b_ret5']
elig['score_hot']=0.30*elig.groupby('date')['b_pct5'].rank(pct=True)+0.20*elig.groupby('date')['b_ret5'].rank(pct=True)+0.15*elig.groupby('date')['b_lu'].rank(pct=True)+0.15*elig.groupby('date')['b_amt_share_chg20'].rank(pct=True)+0.10*elig.groupby('date')['b_reclaim_frac'].rank(pct=True)+0.10*elig.groupby('date')['b_pct20'].rank(pct=True)
for s in ['score_cold','score_cold_ret1','score_cold_pct5','score_mom5','score_hot','b_ret1','b_ret20']:
    elig[f'rk_{s}']=elig.groupby('date')[s].rank(ascending=False,method='min')
m=ev.merge(elig[['date','board']+[f'rk_{s}' for s in ['score_cold','score_cold_ret1','score_cold_pct5','score_mom5','score_hot','b_ret1','b_ret20']]],on=['date','board'],how='left')

def dstat(d):
    """事件等权 + 按日聚类的均值与 t（每日事件等权后对日序列求 t）。"""
    if len(d)==0: return dict(n=0)
    rt=d.y_ma5_rt.clip(-30,60)
    daily=d.assign(rt=rt).groupby('date')['rt'].mean()
    t=daily.mean()/(daily.std(ddof=1)/np.sqrt(len(daily))) if len(daily)>2 else np.nan
    return dict(n=len(d),rt=round(rt.mean(),3),med=round(d.y_ma5_rt.median(),2),
                win=round(100*(d.y_ma5_rt>0).mean(),1),trend=round(100*d.trend.mean(),2),
                days=round(daily.mean(),2),t=round(t,2),nd=len(daily))

print('=== 事件全集 vs launch：按年 ===')
for name,d in [('all',m),('launch',m[m.launch])]:
    rows=[dstat(g) | {'year':y} for y,g in d.groupby('year')]
    print(name, pd.DataFrame(rows).to_string(index=False))

print('\n=== 板块打分 top3（事件口径）总体 + 按年 ===')
for s in ['score_cold','score_cold_ret1','score_cold_pct5','score_mom5','score_hot','b_ret1','b_ret20']:
    for subname,base in [('all',m),('launch',m[m.launch])]:
        top=base[base[f'rk_{s}']<=3]; non=base[base[f'rk_{s}']>3]
        a=dstat(top); b=dstat(non)
        print(f"{s:18s} {subname:6s} top3: n={a['n']:6d} rt={a['rt']:+.3f} win={a['win']:4.1f} trend={a['trend']:4.2f} t={a['t']:+.2f} | non: rt={b['rt']:+.3f} win={b['win']:4.1f} trend={b['trend']:4.2f}")
    rows=[dstat(g) | {'year':y} for y,g in m[m.launch & (m[f'rk_{s}']<=3)].groupby('year')]
    print('   launch top3 by year:', pd.DataFrame(rows)[['year','n','rt','win','trend','t']].to_dict('records') if len(rows) else None)

print('\n=== 龙头/中军（事件口径） ===')
# rank_ret1: 1 = 当日板块涨幅第1; pctile_amt: 越大成交额越大; rank_amt: 1=成交额第1
for subname,base in [('all',m),('launch',m[m.launch])]:
    rows=[dstat(base)|{'grp':'all'}]
    rows.append(dstat(base[base.rank_ret1<=1])|{'grp':'龙头_当日涨幅第1'})
    rows.append(dstat(base[base.rank_ret1<=3])|{'grp':'龙头_当日涨幅前3'})
    rows.append(dstat(base[base.pctile_ret1>=0.9])|{'grp':'龙头_当日涨幅前10%'})
    rows.append(dstat(base[base.rank_ret5<=1])|{'grp':'龙头_5日涨幅第1'})
    rows.append(dstat(base[base.pctile_amt>=0.9])|{'grp':'中军_成交额前10%'})
    rows.append(dstat(base[base.rank_amt<=3])|{'grp':'中军_成交额前3'})
    rows.append(dstat(base[(base.pctile_amt>=0.5)&(base.rank_ret1>1)])|{'grp':'非龙头且成交额前50%'})
    rows.append(dstat(base[(base.rank_ret1<=3)&(base.pctile_amt>=0.8)])|{'grp':'龙头∩中军'})
    print(subname); print(pd.DataFrame(rows).to_string(index=False))
