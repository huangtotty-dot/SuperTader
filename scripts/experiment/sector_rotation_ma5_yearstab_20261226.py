# -*- coding: utf-8 -*-
"""探索：启动事件特征五分位的逐年稳定性。"""
import numpy as np, pandas as pd
OUT='t_io/validation/sector_rotation_ma5_20261226'
ev=pd.read_parquet(f'{OUT}/events.parquet')
ev=ev[ev.y_entry_ok&~ev.y_trunc&~ev.code.str.startswith(('8','9'))].copy()
ev['trend']=((ev.y_ma5_rt>=20)&(ev.y_ma5_days>=5)).astype(int)
ev['launch']=((ev.below_streak_prev>=5)&(ev.dd60<=-15))
ev['rt_w']=ev.y_ma5_rt.clip(-30,60)
ev['year']=ev.date.str[:4]
d=ev[ev.launch].copy()
feats=['ret1','range','vol20','dev5','spread_all','dd60','ma20_slope20','rank_ret1','vr20','gap','b_ret1','b_ret20','b_pct5','b_pct_bull','b_lu','b_reclaim_frac','log_amt20','mkt_pct20','ret20','close_pos']
rows=[]
for f in feats:
    # global quintile thresholds (within launch sample) to keep groups consistent across years
    q=pd.qcut(d[f],5,labels=False,duplicates='drop')
    d['_q']=q
    for y in ['2024','2025','2026']:
        g=d[d.year==y]
        if len(g)<100: continue
        lo=g[g._q==0]; hi=g[g._q==q.max()]
        rows.append({'feat':f,'year':y,'q1_rt':round(lo.rt_w.mean(),2),'q5_rt':round(hi.rt_w.mean(),2),
                     'diff':round(hi.rt_w.mean()-lo.rt_w.mean(),2),
                     'q1_win':round((lo.y_ma5_rt>0).mean()*100,1),'q5_win':round((hi.y_ma5_rt>0).mean()*100,1),
                     'q1_tr':round(lo.trend.mean()*100,2),'q5_tr':round(hi.trend.mean()*100,2),'n':len(g)})
r=pd.DataFrame(rows)
piv=r.pivot(index='feat',columns='year',values='diff')
print('q5 - q1 (y_ma5_rt, pp) by year')
print(piv.round(2).to_string())
print('\nq5-q1 trend rate (pp)')
print(r.pivot(index='feat',columns='year',values='q5_tr').round(2).to_string())
# 按年方向一致的特征
sign=(np.sign(piv)>0)
print('\nconsistent positive across 3 years:', sign.all(axis=1)[sign.all(axis=1)].index.tolist())
print('consistent negative across 3 years:', (~sign).all(axis=1)[(~sign).all(axis=1)].index.tolist())
