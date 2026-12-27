# -*- coding: utf-8 -*-
"""第1步：走成趋势 vs 普通「首次站上5日线」的指标差异表（输出 CSV）。"""
import numpy as np, pandas as pd
from scipy.stats import rankdata
OUT='t_io/validation/sector_rotation_ma5_20261226'
ev=pd.read_parquet(f'{OUT}/events.parquet')
ev=ev[ev.y_entry_ok&~ev.y_trunc&~ev.code.str.startswith(('8','9'))].copy()
ev=ev[ev.y_next_limit_up<0.5].copy()
ev['trend']=((ev.y_ma5_rt>=20)&(ev.y_ma5_days>=5)).astype(int)
ev['launch']=(ev.below_streak_prev>=5)&(ev.dd60<=-15)
ev['rt_w']=ev.y_ma5_rt.clip(-30,60)
ev['year']=ev.date.str[:4]
FEATS=['ret1','ret3','ret5','ret10','ret20','ret60','below_streak_prev','dev5','dev10','dev20','dev60',
       'ma5_gt_ma10','ma10_gt_ma20','ma20_gt_ma60','ma20_slope20','ma60_slope20','spread_short','spread_all',
       'dd60','up60','vol20','vr5','vr20','amt_ratio','log_amt20','gap','close_pos','range','lu5',
       'mkt_ret1','mkt_pct5','mkt_pct20',
       'b_ret1','b_ret5','b_ret20','b_pct5','b_pct20','b_pct_bull','b_lu','b_amt_share','b_amt_share_chg20',
       'b_reclaim_frac','b_rel5','b_rel20',
       'rank_ret1','pctile_ret1','rank_ret5','pctile_ret5','rank_ret20','pctile_ret20','rank_amt','pctile_amt','rank_vr5','pctile_vr5']
def auc_of(x,y):
    r=rankdata(x); n1=float(y.sum()); n0=float(len(y)-n1)
    return (r[y==1].sum()-n1*(n1+1)/2)/(n1*n0) if n1 and n0 else np.nan

def table(d):
    rows=[]
    for f in FEATS:
        x=d[f].astype(float).values; y=d.trend.values; rt=d.rt_w.values; yrs=d.year.values
        m=np.isfinite(x)
        if m.sum()<200 or len(np.unique(x[m]))<2: continue
        xx,yy=x[m],y[m]
        qi=pd.qcut(pd.Series(xx),5,labels=False,duplicates='drop').values
        g=pd.DataFrame({'q':qi,'y':yy,'rt':rt[m]}).groupby('q').agg(trend=('y','mean'),rt=('rt','mean'))
        dates=d.date.values[m]; order=np.argsort(dates); h=len(order)//2
        a1=auc_of(xx[order[:h]],yy[order[:h]]); a2=auc_of(xx[order[h:]],yy[order[h:]])
        yd={}
        ym=yrs[m]
        for yr in ['2024','2025','2026']:
            mk=ym==yr
            if mk.sum()<200: yd[yr]=np.nan; continue
            gg=pd.DataFrame({'q':qi[mk],'rt':rt[m][mk]}).groupby('q').rt.mean()
            yd[yr]=gg.iloc[-1]-gg.iloc[0] if len(gg)>=2 else np.nan
        rows.append(dict(feat=f,n=m.sum(),trend_med=np.nanmedian(xx[yy==1]),normal_med=np.nanmedian(xx[yy==0]),
                         auc=auc_of(xx,yy),auc_h1=a1,auc_h2=a2,consistent=(np.sign(a1-0.5)==np.sign(a2-0.5)),
                         q1_trend=g.trend.iloc[0]*100,q5_trend=g.trend.iloc[-1]*100,
                         q1_rt=g.rt.iloc[0],q5_rt=g.rt.iloc[-1],
                         d24=yd['2024'],d25=yd['2025'],d26=yd['2026'],
                         stable=(np.sign(yd['2024'])==np.sign(yd['2025'])==np.sign(yd['2026']))))
    return pd.DataFrame(rows)

launch=ev[ev.launch].copy(); allv=ev.copy()
t1=table(launch); t1['sep']=(t1.auc-0.5).abs()
t1.sort_values('sep',ascending=False).to_csv(f'{OUT}/part1_launch_table.csv',index=False)
ta=table(allv); ta['sep']=(ta.auc-0.5).abs()
ta.sort_values('sep',ascending=False).to_csv(f'{OUT}/part1_all_table.csv',index=False)
print('launch n',len(launch),'trend rate %',round(launch.trend.mean()*100,2),'all n',len(allv),'trend rate %',round(allv.trend.mean()*100,2))
cols=['feat','auc','trend_med','normal_med','q1_trend','q5_trend','q1_rt','q5_rt','d24','d25','d26','stable','consistent']
print(t1.sort_values('sep',ascending=False)[cols].head(30).to_string(index=False,float_format=lambda v:f"{v:.3f}"))

# 电科网安 case
r=ev[(ev.code=='002268')&(ev.date=='2026-11-27')].iloc[0]
rows=[]
for f in FEATS:
    x=launch[f].dropna()
    rows.append(dict(feat=f,value=r[f],pctile_launch=round((x<=r[f]).mean()*100,1),launch_median=round(x.median(),3)))
pd.DataFrame(rows).to_csv(f'{OUT}/case_002268.csv',index=False)
print('\ncase 002268 y_ma5_rt',round(r.y_ma5_rt,2),'days',r.y_ma5_days,'max_fwd40',round(r.y_max_fwd40,2))
