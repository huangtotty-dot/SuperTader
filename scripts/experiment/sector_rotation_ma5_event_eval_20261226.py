# -*- coding: utf-8 -*-
"""探索：板块打分/板块状态 对 MA5回站事件收益的分层。"""
import numpy as np, pandas as pd
OUT='t_io/validation/sector_rotation_ma5_20261226'
ev=pd.read_parquet(f'{OUT}/events.parquet')
ev=ev[ev.y_entry_ok&~ev.y_trunc&~ev.code.str.startswith(('8','9'))].copy()
ev['trend']=((ev.y_ma5_rt>=20)&(ev.y_ma5_days>=5)).astype(int)
ev['launch']=((ev.below_streak_prev>=5)&(ev.dd60<=-15))
ev['rt_w']=ev.y_ma5_rt.clip(-30,60)

bd=pd.read_parquet(f'{OUT}/board_daily_fwd.parquet')
# ranks among eligible boards
bad_boards={'同花顺中特估100','同花顺漂亮100'}
elig=bd[(bd.n>=20)&(~bd.board.isin(bad_boards))].copy()
scores=['score_turn_cold','score_cold','score_turn_low','b_ret1','b_ret5','b_ret20','b_pct5','b_pct20',
        'b_pct_bull','b_lu','b_reclaim_frac','b_amt_share_chg20','score_mom5','score_engine_like','score_hot','score_broad']
for s in scores:
    elig[f'rk_{s}']=elig.groupby('date')[s].rank(ascending=False,method='min')
    elig[f'top3_{s}']=(elig[f'rk_{s}']<=3).astype(int)
cols=['date','board']+[f'rk_{s}' for s in scores]+[f'top3_{s}' for s in scores]
m=ev.merge(elig[cols],on=['date','board'],how='left')
print('events',len(m),'unmatched board',m[f'rk_{scores[0]}'].isna().sum())

def stat(d,label):
    if len(d)==0: return dict(label=label,n=0)
    return dict(label=label,n=len(d),rt=round(d.rt_w.mean(),3),med=round(d.y_ma5_rt.median(),2),
                win=round(100*(d.y_ma5_rt>0).mean(),1),trend=round(100*d.trend.mean(),2),
                days=round(d.y_ma5_days.mean(),1))
rows=[stat(m,'ALL')]
for s in scores:
    col=f'top3_{s}'
    rows.append(stat(m[m[col]==1],f'top3_{s}'))
    rows.append(stat(m[m[col]==0],f'non_{s}'))
print(pd.DataFrame(rows).to_string(index=False))
print('\n--- launch subset ---')
ml=m[m.launch]
rows=[stat(ml,'ALL_launch')]
for s in scores:
    col=f'top3_{s}'
    rows.append(stat(ml[ml[col]==1],f'launch_top3_{s}'))
print(pd.DataFrame(rows).to_string(index=False))

# 板块状态五分位 × 事件收益
print('\n--- board feature quintiles (all events) ---')
for f in ['b_ret1','b_ret5','b_ret20','b_pct5','b_pct20','b_pct_bull','b_lu','b_reclaim_frac','b_amt_share_chg20','b_rel20']:
    x=m[f]; q=pd.qcut(x,5,labels=False,duplicates='drop')
    g=m.groupby(q).agg(n=('y_ma5_rt','size'),rt=('rt_w','mean'),win=('y_ma5_rt',lambda s:(s>0).mean()*100),trend=('trend','mean'),medx=(f,'median'))
    print(f'\n{f}')
    print(g.round(3).to_string())
# launch subset quintiles
print('\n--- board feature quintiles (launch subset) ---')
for f in ['b_ret1','b_pct5','b_pct20','b_pct_bull','b_lu','b_reclaim_frac','b_ret20']:
    x=ml[f]; q=pd.qcut(x,5,labels=False,duplicates='drop')
    g=ml.groupby(q).agg(n=('y_ma5_rt','size'),rt=('rt_w','mean'),win=('y_ma5_rt',lambda s:(s>0).mean()*100),trend=('trend','mean'))
    print(f, g.round(3).to_dict('index'))
