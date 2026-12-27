# -*- coding: utf-8 -*-
"""扩展样本：Top3板块内「相对强势/弱势」选股口径的逐年检验（修正 pct 方向）。

注意：events 表中的 pct_ret*/pct_dev*/pct_amt/pct_vr5 为 reaverse 口径：
  pct_ret1/5/20/60 / pct_dev20/60 / pct_amt / pct_vr5: 值越小 = 越强/越大；
  pct_dd60: 值越大 = 越接近60日高点（越强）。
本脚本统一换算为 s_*（越大=越强/越大额）后分析。
"""
import numpy as np, pandas as pd
OUT='t_io/validation/sector_rotation_ma5_ext_20261226'
T = pd.read_parquet(f'{OUT}/events_sw_tradable_with_scores.parquet')
T['s_ret1']=1-T.pct_ret1; T['s_ret5']=1-T.pct_ret5; T['s_ret20']=1-T.pct_ret20; T['s_ret60']=1-T.pct_ret60
T['s_dev20']=1-T.pct_dev20; T['s_dev60']=1-T.pct_dev60; T['s_dd60']=T.pct_dd60
T['s_amt']=1-T.pct_amt; T['s_vr5']=1-T.pct_vr5
T['comp_strong']=(T.s_ret20+T.s_ret60+T.s_dd60+T.s_dev20)/4
T['comp_strong60']=(T.s_ret60+T.s_dd60+T.s_dev20)/3
T['comp_strong_amt']=(T.s_ret20+T.s_ret60+T.s_dd60+T.s_amt)/4
T['comp_mid']=(T.s_ret20+T.s_ret60+T.s_amt+T.s_dd60)/4

def cstat(x):
    if len(x)<20: return dict(n=len(x),rt=np.nan,med=np.nan,win=np.nan,trend=np.nan,t=np.nan,era=[])
    y=x.y_ma5_rt.clip(-30,30).values; N=len(y); mean=y.mean()
    ds=pd.Series(y-mean).groupby(x.date.values).sum().values
    se=np.sqrt((ds**2).sum()/N**2)
    era=[]
    for e in ['E1_18-20','E2_21-23H1','E3_23H2-26']:
        g=x[x.era==e]
        era.append((round(g.y_ma5_rt.clip(-30,30).mean(),2),len(g)) if len(g)>=20 else (np.nan,len(g)))
    return dict(n=N,rt=round(mean,2),med=round(x.y_ma5_rt.median(),2),win=round((x.y_ma5_rt>0).mean()*100,1),
                trend=round(x.trend.mean()*100,2),t=round(mean/se,2) if se>0 else np.nan,era=era)

def show(name, x):
    s=cstat(x)
    es=' | '.join(f"E{i+1}:{s['era'][i][0]:+.2f}(n{s['era'][i][1]})" for i in range(3))
    return f"{name:28s} n={s['n']:6d} rt={s['rt']:+.2f} med={s['med']:+.2f} win={s['win']:4.1f} trend={s['trend']:4.2f} t={s['t']:+.2f} | {es}"

SETS = {
  'S1_top3_all': T[T.rk_s_breakout2<=3],
  'S2_top3_launch': T[(T.rk_s_breakout2<=3)&T.launch],
  'S3_top3_trig': T[(T.rk_s_breakout2<=3)&T.trig],
}
for nm, ss in SETS.items():
    print(f"\n===== {nm} n={len(ss)} mean={ss.y_ma5_rt.clip(-30,30).mean():+.2f} median={ss.y_ma5_rt.median():+.2f} win={(ss.y_ma5_rt>0).mean()*100:.1f}% =====", flush=True)
    print(show('全部', ss))
    # 传统强势 vs 弱势 分组（五分位，q1=最弱, q5=最强 in s_*）
    for f in ['s_ret1','s_ret5','s_ret20','s_ret60','s_dd60','s_dev20','s_dev60','s_amt','s_vr5','comp_strong','comp_strong60','comp_strong_amt','comp_mid']:
        q=pd.qcut(ss[f],5,labels=False,duplicates='drop')
        q1=ss[q==0]; q5=ss[q==q.max()]
        print(f"  {f:14s} Q1(最弱) {show('',q1).split('n=')[1][:70]} || Q5(最强) {show('',q5).split('n=')[1][:70]}", flush=True)
    flags={
      '龙头_涨幅第1': ss.rank_ret1<=1,
      '龙头_涨幅前3': ss.rank_ret1<=3,
      '今日涨幅前10%(s_ret1>=0.9)': ss.pct_ret1<=0.1,
      '今日涨幅后50%': ss.pct_ret1>=0.5,
      '大成交额前20%(中军)': ss.pct_amt<=0.2,
      '大成交额前10%': ss.pct_amt<=0.1,
      '小成交额后20%': ss.pct_amt>=0.8,
      '强趋势_20/60前30%': (ss.pct_ret20<=0.3)&(ss.pct_ret60<=0.3),
      '弱势_20/60后30%': (ss.pct_ret20>=0.7)&(ss.pct_ret60>=0.7),
      '近60日高前20%': ss.pct_dd60>=0.8,
      '远60日高后20%': ss.pct_dd60<=0.2,
      '远离MA20后20%': ss.pct_dev20>=0.8,
      '贴MA20前20%': ss.pct_dev20<=0.2,
      '放量前20%': ss.pct_vr5<=0.2,
      '缩量后20%': ss.pct_vr5>=0.8,
      '弱转强(60弱+20弱)': (ss.pct_ret60>=0.6)&(ss.pct_ret20>=0.5),
      '弱转强+非龙头': (ss.pct_ret60>=0.6)&(ss.pct_ret20>=0.5)&(ss.rank_ret1>1),
      '弱转强+小成交额': (ss.pct_ret60>=0.6)&(ss.pct_ret20>=0.5)&(ss.pct_amt>=0.6),
      '弱转强+大成交额50%': (ss.pct_ret60>=0.6)&(ss.pct_ret20>=0.5)&(ss.pct_amt<=0.5),
      '低位启动(远高+弱60)': (ss.pct_dd60<=0.4)&(ss.pct_ret60>=0.6),
      '强势回调首上MA5': (ss.pct_ret60<=0.4)&(ss.pct_dd60<=0.5)&(ss.pct_dev20>=0.5),
      'comp_strong top20%': ss.comp_strong>=ss.comp_strong.quantile(0.8),
      'comp_strong bottom20%': ss.comp_strong<=ss.comp_strong.quantile(0.2),
      'comp_strong_amt top20%': ss.comp_strong_amt>=ss.comp_strong_amt.quantile(0.8),
      'comp_strong_amt bottom20%': ss.comp_strong_amt<=ss.comp_strong_amt.quantile(0.2),
    }
    for k,m in flags.items():
        print(show('  '+k, ss[m]), flush=True)
    # rs 五分位清晰版
    for f in ['rs5','rs20','rs60']:
        q=pd.qcut(ss[f],5,labels=False,duplicates='drop')
        print(f"  {f} quintiles (Q1=最落后→Q5=最领先):", ' '.join(f"Q{i+1}:{ss[q==i].y_ma5_rt.clip(-30,30).mean():+.2f}(n{(q==i).sum()})" for i in range(int(q.max())+1)), flush=True)
    # 分 era 的强弱对比（s_ret60 Q1 vs Q5; s_amt Q1 vs Q5）
    for f in ['s_ret60','s_ret20','s_amt','s_dd60','s_vr5','comp_strong']:
        q=pd.qcut(ss[f],5,labels=False,duplicates='drop')
        print(f"  era {f}: " + ' | '.join(f"E{i+1} Q1(弱){ss[(q==0)&(ss.era==e)].y_ma5_rt.clip(-30,30).mean():+.2f} Q5(强){ss[(q==q.max())&(ss.era==e)].y_ma5_rt.clip(-30,30).mean():+.2f}" for i,e in enumerate(['E1_18-20','E2_21-23H1','E3_23H2-26'])), flush=True)
