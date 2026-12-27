# -*- coding: utf-8 -*-
"""探索：启动事件稳健特征组合分 + 逐年/分半检验。"""
import numpy as np, pandas as pd
OUT='t_io/validation/sector_rotation_ma5_20261226'
ev=pd.read_parquet(f'{OUT}/events.parquet')
ev=ev[ev.y_entry_ok&~ev.y_trunc&~ev.code.str.startswith(('8','9'))].copy()
ev['trend']=((ev.y_ma5_rt>=20)&(ev.y_ma5_days>=5)).astype(int)
ev['launch']=((ev.below_streak_prev>=5)&(ev.dd60<=-15))
ev['rt_w']=ev.y_ma5_rt.clip(-30,60)
ev['year']=ev.date.str[:4]
d=ev[ev.launch].copy().reset_index(drop=True)

def yearstats(d,label):
    rows=[]
    for y in ['2023','2024','2025','2026']:
        g=d[d.year==y]
        if len(g)<50: continue
        rows.append({'year':y,'n':len(g),'rt':round(g.rt_w.mean(),2),'med':round(g.y_ma5_rt.median(),2),
                     'win':round((g.y_ma5_rt>0).mean()*100,1),'trend':round(g.trend.mean()*100,2)})
    df=pd.DataFrame(rows)
    print(f"{label:28s}", ' | '.join(f"{r.year}:n{r.n} rt{r.rt:+.2f} win{r.win:.0f}% tr{r.trend:.1f}%" for r in df.itertuples()))

# 单特征绝对水平
for f in ['ret1','dev5','gap','close_pos','b_ret1','b_pct5','b_lu','mkt_pct20','log_amt20','ma20_slope20','b_pct_bull','range','vol20']:
    q=pd.qcut(d[f],5,labels=False,duplicates='drop')
    yearstats(d[q==q.max()],f'{f} Q5')
    yearstats(d[q==0],f'{f} Q1')

# 候选组合分（在 launch 样本内每日横截面 pct rank，再等权）
def pctrank(s):
    return s.groupby(d['date']).rank(pct=True)
pos_needed=['ret1','dev5','gap','close_pos','b_ret1','b_pct5','b_lu','mkt_pct20']
neg_needed=['log_amt20','ma20_slope20','b_pct_bull']
for name, cols in [
    ('comp_simple6', ['ret1','dev5','b_ret1','b_pct5','-log_amt20','-ma20_slope20']),
    ('comp_robust10', ['ret1','dev5','gap','close_pos','b_ret1','b_pct5','b_lu','mkt_pct20','-log_amt20','-b_pct_bull']),
    ('comp_strong5', ['ret1','dev5','gap','b_ret1','b_pct5']),
]:
    s=pd.Series(0.0,index=d.index)
    for c in cols:
        sign=1.0
        if c.startswith('-'): sign=-1.0; c=c[1:]
        s+=sign*pctrank(d[c])
    d[name]=s/len(cols)
    q=pd.qcut(d[name],5,labels=False,duplicates='drop')
    yearstats(d[q==q.max()],name+' Q5')
    yearstats(d[q>=4],name+' top20%')
    # 分半
    for hname,lo,hi in [('H1','2023-01-01','2025-06-30'),('H2','2025-07-01','2026-12-31')]:
        pass

# 分半 AUC 一致性：用H1特征排序选 top5 特征，H2 检验
H1=d[d.date<='2025-06-30']; H2=d[d.date>'2025-06-30']
print('\nH1 n',len(H1),'H2 n',len(H2))
for name in ['comp_simple6','comp_robust10','comp_strong5']:
    yearstats(d[d[name]>=d[name].quantile(0.8)], name+' FULL top20%')
    for hname,g in [('H1',H1),('H2',H2)]:
        thr=d[name].quantile(0.8)
        gg=g[g[name]>=thr]
        print(f"  {hname} top20: n={len(gg)} rt={gg.rt_w.mean():+.2f} win={(gg.y_ma5_rt>0).mean()*100:.1f}% trend={gg.trend.mean()*100:.2f}% | rest rt={g[g[name]<thr].rt_w.mean():+.2f}")
