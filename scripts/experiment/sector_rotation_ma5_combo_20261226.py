# -*- coding: utf-8 -*-
"""探索：板块top3 × 触发条件 × 龙头/中军。"""
import numpy as np, pandas as pd
OUT='t_io/validation/sector_rotation_ma5_20261226'
ev=pd.read_parquet(f'{OUT}/events.parquet')
ev=ev[ev.y_entry_ok&~ev.y_trunc&~ev.code.str.startswith(('8','9'))].copy()
ev=ev[ev.y_next_limit_up<0.5].copy()
ev['trend']=((ev.y_ma5_rt>=20)&(ev.y_ma5_days>=5)).astype(int)
ev['launch']=(ev.below_streak_prev>=5)&(ev.dd60<=-15)
ev['rt_w']=ev.y_ma5_rt.clip(-30,60)
ev['year']=ev.date.str[:4]
bd=pd.read_parquet(f'{OUT}/board_daily_fwd.parquet').sort_values(['board','date']).reset_index(drop=True)
# 需要 b_pct5_chg（重算）
bd['b_pct5_chg']=bd['b_pct5']-bd.groupby('board')['b_pct5'].shift(5)
bd['b_ret5_chg']=bd['b_ret5']-bd.groupby('board')['b_ret5'].shift(5)
elig=bd[(bd.n>=20)&(~bd.board.isin(['同花顺中特估100','同花顺漂亮100']))].copy()
def pct(col): return elig.groupby('date')[col].rank(pct=True)
elig['s_ret1']=pct('b_ret1')
elig['s_mom5']=pct('b_ret5')
elig['s_hot']=0.3*pct('b_pct5')+0.2*pct('b_ret5')+0.15*pct('b_lu')+0.15*pct('b_amt_share_chg20')+0.1*pct('b_reclaim_frac')+0.1*pct('b_pct20')
elig['s_thrust']=pct('b_pct5')-pct('b_pct20')
elig['s_pct5chg']=pct('b_pct5_chg')
elig['s_cold']=1-pct('b_ret20')
# 用户式“强势+启动+不追高”：今日强 + 广度从低位抬升 + 20日不过热
elig['s_breakout']=0.4*pct('b_ret1')+0.3*(pct('b_pct5')-pct('b_pct20'))+0.3*(1-pct('b_ret20'))
elig['s_breakout2']=0.35*pct('b_ret1')+0.25*(pct('b_pct5')-pct('b_pct20'))+0.2*(1-pct('b_ret20'))+0.2*pct('b_reclaim_frac')
scores=['s_ret1','s_mom5','s_hot','s_thrust','s_pct5chg','s_cold','s_breakout','s_breakout2']
for s in scores:
    elig[f'rk_{s}']=elig.groupby('date')[s].rank(ascending=False,method='min')
m=ev.merge(elig[['date','board']+[f'rk_{s}' for s in scores]],on=['date','board'],how='left')
m['trig']=m.launch&(m.ret1>=5)&(m.b_ret1>=0.02)
def cstat(x):
    if len(x)<20: return dict(n=len(x),rt=np.nan,win=np.nan,trend=np.nan,t=np.nan)
    y=x.rt_w.values; N=len(y); mean=y.mean()
    dsum=pd.Series(y-mean).groupby(x.date.values).sum().values
    var=(dsum**2).sum()/N**2; se=np.sqrt(var) if var>0 else np.nan
    return dict(n=N,rt=round(mean,2),win=round((x.y_ma5_rt>0).mean()*100,1),trend=round(x.trend.mean()*100,2),t=round(mean/se,2) if se>0 else np.nan)
def row(name,x):
    a=cstat(x); yr=[]
    for y in ['2024','2025','2026']:
        s=cstat(x[x.year==y]); yr.append(f"{s['rt']:+.2f}({s['t']:+.1f},n{s['n']})")
    print(f"{name:32s} n={a['n']:5d} rt={a['rt']:+.2f} win={a['win']:4.1f} tr={a['trend']:4.2f} t={a['t']:+.2f} | "+' '.join(yr))

print('--- 触发规则：launch & ret1>=5 & b_ret1>=2% ---')
row('trig_all', m[m.trig])
for s in scores:
    row('trig & top3_'+s, m[m.trig&(m[f'rk_{s}']<=3)])
    row('trig & non_top3_'+s, m[m.trig&(m[f'rk_{s}']>3)])
print('\n--- 简化触发：b_ret1>=3% ---')
base=m[m.b_ret1>=0.03]
row('b_ret1>=3% all', base)
for s in scores:
    row('b_ret1>=3% & top3_'+s, base[base[f'rk_{s}']<=3])
print('\n--- 龙头/中军 在 trig 内 ---')
t=m[m.trig]
row('trig all', t)
row('trig 龙头_涨幅第1', t[t.rank_ret1<=1])
row('trig 龙头_涨幅前3', t[t.rank_ret1<=3])
row('trig 龙头_前10%', t[t.pctile_ret1>=0.9])
row('trig 中军_成交额前10%', t[t.pctile_amt>=0.9])
row('trig 中军_成交额前3', t[t.rank_amt<=3])
row('trig 中军_成交额前20%', t[t.pctile_amt>=0.8])
row('trig 非龙头非中军', t[(t.rank_ret1>3)&(t.pctile_amt<0.9)])
row('trig 龙头前3∩中军前20%', t[(t.rank_ret1<=3)&(t.pctile_amt>=0.8)])
row('trig 中军前10%∩非龙头', t[(t.pctile_amt>=0.9)&(t.rank_ret1>1)])
