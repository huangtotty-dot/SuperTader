# -*- coding: utf-8 -*-
"""探索：板块打分 → 前向收益（只读 board_daily）。"""
import numpy as np, pandas as pd

OUT='t_io/validation/sector_rotation_ma5_20261226'
bd=pd.read_parquet(f'{OUT}/board_daily.parquet').sort_values(['board','date']).reset_index(drop=True)
for h in (1,3,5,10,20):
    prod=pd.Series(1.0,index=bd.index)
    for k in range(1,h+1):
        prod=prod*(1+bd.groupby('board')['b_ret1'].shift(-k).fillna(0))
    bd[f'fwd{h}']=prod-1
bd['b_ret5_chg']=bd['b_ret5']-bd.groupby('board')['b_ret5'].shift(5)
bd['b_pct5_chg']=bd['b_pct5']-bd.groupby('board')['b_pct5'].shift(5)
bd['b_ret1_chg']=bd['b_ret1']-bd.groupby('board')['b_ret1'].shift(5)

def xrank(col):
    s = bd[col] if isinstance(col,str) else col
    return s.groupby(bd['date']).rank(pct=True)
bd['r_ret1']=xrank('b_ret1'); bd['r_ret5']=xrank('b_ret5'); bd['r_ret20']=xrank('b_ret20')
bd['r_pct5']=xrank('b_pct5'); bd['r_pct20']=xrank('b_pct20'); bd['r_bull']=xrank('b_pct_bull')
bd['r_lu']=xrank('b_lu'); bd['r_amt']=xrank('b_amt_share_chg20'); bd['r_rec']=xrank('b_reclaim_frac')
bd['r_rel5']=xrank('b_rel5'); bd['r_rel20']=xrank('b_rel20'); bd['r_pct5chg']=xrank('b_pct5_chg')
bd['r_ret5chg']=xrank('b_ret5_chg'); bd['r_nret20']=xrank(-bd['b_ret20']); bd['r_nret60']=xrank(-bd['b_ret20'])

bd['score_mom5']=bd['b_ret5']
bd['score_mom20']=bd['b_ret20']
bd['score_strong_trend']=0.4*bd['r_ret5']+0.3*bd['r_pct20']+0.3*bd['r_ret20']
bd['score_hot']=0.30*bd['r_pct5']+0.20*bd['r_ret5']+0.15*bd['r_lu']+0.15*bd['r_amt']+0.10*bd['r_rec']+0.10*bd['r_pct20']
bd['score_engine_like']=0.26*bd['r_ret5']+0.24*bd['r_ret5chg']+0.18*bd['r_rel20']+0.14*bd['r_rec']+0.10*bd['r_lu']+0.08*bd['r_amt']
bd['score_turn_low']=0.5*bd['r_pct5chg']+0.3*bd['r_nret20']+0.2*bd['r_ret1']
bd['score_turn_cold']=0.40*bd['r_nret20']+0.30*bd['r_ret1']+0.30*bd['r_pct5chg']
bd['score_cold']=-bd['b_ret20']
bd['score_broad']=0.5*bd['r_pct20']+0.3*bd['r_bull']+0.2*bd['r_pct5']
bd['score_fund']=bd['b_amt_share_chg20']

scores=['score_mom5','score_mom20','score_strong_trend','score_hot','score_engine_like',
        'score_turn_low','score_turn_cold','score_cold','score_broad','score_fund',
        'b_pct5','b_pct20','b_pct_bull','b_ret1','b_reclaim_frac','b_lu','b_rel5','b_rel20']
bad_boards={'同花顺中特估100','同花顺漂亮100'}
elig=bd[(bd.n>=20)&(~bd.board.isin(bad_boards))].copy()
print('eligible boards', elig.board.nunique(), 'dates', elig.date.nunique())
piv={}
for s in scores+[f'fwd{h}' for h in (1,3,5,10,20)]:
    piv[s]=elig.pivot(index='date',columns='board',values=s).sort_index()
for h in (1,3,5,10,20):
    # 只有当下一天存在（最后 h 天为 NaN）
    pass
res=[]
for s in scores:
    X=piv[s]
    row={'score':s}
    for h in (1,3,5,10,20):
        Y=piv[f'fwd{h}']
        # 行内 Spearman（只用两者都非空的板块）
        rx=X.rank(axis=1); ry=Y.rank(axis=1)
        ics=[]
        te=[]; ta=[]; be=[]
        for dt in X.index:
            x=X.loc[dt].values; y=Y.loc[dt].values
            m=np.isfinite(x)&np.isfinite(y)
            if m.sum()<10: continue
            xx=x[m]; yy=y[m]
            rx_=pd.Series(xx).rank().values; ry_=pd.Series(yy).rank().values
            ics.append(np.corrcoef(rx_,ry_)[0,1])
            order=np.argsort(-xx)
            te.append(yy[order[:3]].mean()-yy.mean()); ta.append(yy[order[:3]].mean())
            be.append(yy[order[-3:]].mean()-yy.mean())
        row[f'ic{h}']=np.nanmean(ics); row[f'ic_t{h}']=np.nanmean(ics)/(np.nanstd(ics)/np.sqrt(len(ics)))
        row[f'top3_exc{h}']=np.nanmean(te)*100; row[f'top3_abs{h}']=np.nanmean(ta)*100
        row[f'bot3_exc{h}']=np.nanmean(be)*100
        row[f'top3_w{h}']=np.nanmean(np.array(te)>0)*100
    res.append(row)
r=pd.DataFrame(res)
pd.set_option('display.width',300)
cols=['score','ic1','ic3','ic5','ic10','ic20','top3_exc1','top3_exc3','top3_exc5','top3_exc10','top3_exc20','top3_abs5','bot3_exc5','top3_w5']
print(r[cols].to_string(index=False,float_format=lambda v:f"{v:.3f}"))
r.to_csv(f'{OUT}/sector_scores.csv',index=False)
bd.to_parquet(f'{OUT}/board_daily_fwd.parquet',index=False)
