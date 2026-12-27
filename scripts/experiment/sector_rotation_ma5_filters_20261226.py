# -*- coding: utf-8 -*-
"""探索：MA5回站触发条件逐年检验（可执行口径；按日期聚类的稳健 t）。"""
import numpy as np, pandas as pd
OUT='t_io/validation/sector_rotation_ma5_20261226'
ev=pd.read_parquet(f'{OUT}/events.parquet')
ev=ev[ev.y_entry_ok&~ev.y_trunc&~ev.code.str.startswith(('8','9'))].copy()
ev=ev[ev.y_next_limit_up<0.5].copy()
ev['trend']=((ev.y_ma5_rt>=20)&(ev.y_ma5_days>=5)).astype(int)
ev['launch']=(ev.below_streak_prev>=5)&(ev.dd60<=-15)
ev['rt_w']=ev.y_ma5_rt.clip(-30,60)
ev['year']=ev.date.str[:4]
ev['liq_rank']=ev.groupby('date')['log_amt20'].rank(pct=True)

def cstat(x):
    """按 date 聚类的均值与稳健 t（Liang-Zeger：Var=Σ_d(Σ_{i∈d}(y_i-ȳ))^2 / N^2）。"""
    if len(x)<20: return dict(n=len(x),rt=np.nan,win=np.nan,trend=np.nan,t=np.nan,nd=0)
    y=x.rt_w.values; g=x.date.values; N=len(y); mean=y.mean()
    dsum=pd.Series(y-mean).groupby(g).sum().values
    var=(dsum**2).sum()/N**2
    se=np.sqrt(var) if var>0 else np.nan
    return dict(n=N,rt=round(mean,2),med=round(x.y_ma5_rt.median(),2),
                win=round((x.y_ma5_rt>0).mean()*100,1),trend=round(x.trend.mean()*100,2),
                t=round(mean/se,2) if se and se>0 else np.nan,nd=x.date.nunique())

def rules(d):
    return {
      'all': pd.Series(True,index=d.index),
      'launch': d.launch,
      'ret1>=5': d.ret1>=5,
      'ret1>=7': d.ret1>=7,
      'close_pos>=0.8&ret1>=5': (d.close_pos>=0.8)&(d.ret1>=5),
      'gap>=1&ret1>=5': (d.gap>=1)&(d.ret1>=5),
      'vr20>=1.2&ret1>=5': (d.vr20>=1.2)&(d.ret1>=5),
      'b_ret1>=2%': d.b_ret1>=0.02,
      'b_ret1>=3%': d.b_ret1>=0.03,
      'b_ret1>=2%&ret1>=5': (d.b_ret1>=0.02)&(d.ret1>=5),
      'b_ret1>=2%&ret1>=5&liq<50%': (d.b_ret1>=0.02)&(d.ret1>=5)&(d.liq_rank<=0.5),
      'b_ret1>=2%&ret1>=5&ma20<0': (d.b_ret1>=0.02)&(d.ret1>=5)&(d.ma20_slope20<0),
      'b_ret1>=2%&b_pct5>=80&ret1>=5': (d.b_ret1>=0.02)&(d.b_pct5>=80)&(d.ret1>=5),
      'launch&ret1>=5': d.launch&(d.ret1>=5),
      'launch&b_ret1>=2%': d.launch&(d.b_ret1>=0.02),
      'launch&ret1>=5&b_ret1>=2%': d.launch&(d.ret1>=5)&(d.b_ret1>=0.02),
      'launch&ret1>=5&b_ret1>=2%&liq<50%': d.launch&(d.ret1>=5)&(d.b_ret1>=0.02)&(d.liq_rank<=0.5),
      'launch&ret1>=5&b_ret1>=2%&ma20<0': d.launch&(d.ret1>=5)&(d.b_ret1>=0.02)&(d.ma20_slope20<0),
      'mkt_pct20>=40&b_ret1>=2%&ret1>=5': (d.mkt_pct20>=40)&(d.b_ret1>=0.02)&(d.ret1>=5),
    }
R=rules(ev)
print('rule                              ALL n    rt   win  trend    t   nd | 2024 rt(t) | 2025 rt(t) | 2026 rt(t)')
for name,m in R.items():
    a=cstat(ev[m])
    yrs=[]
    for y in ['2024','2025','2026']:
        s=cstat(ev[m&(ev.year==y)])
        yrs.append(f"{s['rt']:+.2f}({s['t']:+.1f},n{s['n']})")
    print(f"{name:36s} {a['n']:6d} {a['rt']:+.2f} {a['win']:4.1f} {a['trend']:5.2f} {a['t']:+5.2f} {a['nd']:3d} | "+' | '.join(yrs))
