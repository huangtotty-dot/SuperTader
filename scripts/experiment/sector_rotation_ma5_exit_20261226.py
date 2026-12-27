# -*- coding: utf-8 -*-
"""第4步：破5日线离场规则 vs 替代口径（可执行口径、含成本）。输出到 OUT/exit_eval.txt。"""
import json, sys, numpy as np, pandas as pd
from pathlib import Path
OUT=Path('t_io/validation/sector_rotation_ma5_20261226')
sys.path.insert(0,'.')
from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK
z=np.load(OUT/'panel.npz',allow_pickle=True)
meta=json.loads((OUT/'meta.json').read_text(encoding='utf-8'))
codes=meta['codes']; dates=meta['dates']; cidx={c:i for i,c in enumerate(codes)}
open_=z['open'].astype(np.float64); close=z['close'].astype(np.float64)
high=z['high'].astype(np.float64); low=z['low'].astype(np.float64); vol=z['volume'].astype(np.float64)
close_ff=pd.DataFrame(close.T).ffill().to_numpy().T
T=close.shape[1]
def roll(a,w): return pd.DataFrame(a.T).rolling(w,min_periods=w).mean().to_numpy().T
ma5=roll(close_ff,5); ma10=roll(close_ff,10)
prev4_mean=np.full_like(close_ff,np.nan); prev4_mean[:,4:]=close_ff[:,:T-4]
# prev4_mean[i,j] = mean close[j-4..j-1]（=破线阈值，因 close<MA5 iff close<mean(prev4)）
prev4_mean=np.full_like(close_ff,np.nan)
for j in range(4,T):
    prev4_mean[:,j]=close_ff[:,j-4:j].mean(axis=1)

ev=pd.read_parquet(OUT/'events.parquet')
ev=ev[ev.y_entry_ok&~ev.y_trunc&~ev.code.str.startswith(('8','9'))].copy()
ev=ev[ev.y_next_limit_up<0.5].copy()
ev['launch']=(ev.below_streak_prev>=5)&(ev.dd60<=-15)
ev['trig']=ev.launch&(ev.ret1>=5)&(ev.b_ret1>=0.02)
ev['year']=ev.date.str[:4]
bd=pd.read_parquet(OUT/'board_daily_fwd.parquet').sort_values(['board','date']).reset_index(drop=True)
bd['b_pct5_chg']=bd['b_pct5']-bd.groupby('board')['b_pct5'].shift(5)
elig=bd[(bd.n>=20)&(~bd.board.isin(['同花顺中特估100','同花顺漂亮100']))].copy()
def pct(col): return elig.groupby('date')[col].rank(pct=True)
elig['s_breakout']=0.4*pct('b_ret1')+0.3*(pct('b_pct5')-pct('b_pct20'))+0.3*(1-pct('b_ret20'))
elig['s_breakout2']=0.35*pct('b_ret1')+0.25*(pct('b_pct5')-pct('b_pct20'))+0.2*(1-pct('b_ret20'))+0.2*pct('b_reclaim_frac')
elig['s_pct5chg']=pct('b_pct5_chg')
for s in ['s_breakout','s_breakout2','s_pct5chg']:
    elig[f'rk_{s}']=elig.groupby('date')[s].rank(ascending=False,method='min')
ev=ev.merge(elig[['date','board','rk_s_breakout','rk_s_breakout2','rk_s_pct5chg']],on=['date','board'],how='left')
ev['trig_bo']=ev.trig&(ev.rk_s_breakout<=3)
ev['trig_bo2']=ev.trig&(ev.rk_s_breakout2<=3)
ev['trig_p5']=ev.trig&(ev.rk_s_pct5chg<=3)

def _opx(i,j):
    v=open_[i,j]
    return v if np.isfinite(v) else close_ff[i,j]

def sim(i,t,rule):
    entry_i=t+1; ep=open_[i,entry_i]
    if not np.isfinite(ep): return None
    peak=close_ff[i,entry_i]
    j=entry_i
    while j<T:
        h={'fixed3':3,'fixed5':5,'fixed10':10}.get(rule)
        if rule in ('ma5_cap5','ma5_cap10','ma5intra_cap10'):
            cap={'ma5_cap5':5,'ma5_cap10':10,'ma5intra_cap10':10}[rule]
            if j-entry_i>=cap:
                return _fin(ep,_opx(i,j),j-entry_i)
        if h is not None:
            ex=entry_i+h
            if ex>=T: return _fin(ep,close_ff[i,T-1],T-1-entry_i,trunc=True)
            return _fin(ep,_opx(i,ex),h)
        c=close_ff[i,j]
        if np.isfinite(close[i,j]):
            peak=max(peak,c)
            # 收盘确认口径：买入当日收盘也可确认破线，次日开盘卖（T+1 合法）
            if rule in ('ma5','ma5_cap5','ma5_cap10'):
                if c<ma5[i,j]: return _fin(ep,_next_open(i,j),j-entry_i)
            elif rule=='ma5_2':
                if c<ma5[i,j] and j-1>=entry_i and close_ff[i,j-1]<ma5[i,j-1]:
                    return _fin(ep,_next_open(i,j),j-entry_i)
            elif rule=='ma5_buf2':
                if c<ma5[i,j]*0.98: return _fin(ep,_next_open(i,j),j-entry_i)
            elif rule=='ma10':
                if c<ma10[i,j]: return _fin(ep,_next_open(i,j),j-entry_i)
            elif rule=='trail5':
                if j>entry_i and c<peak*0.95: return _fin(ep,_next_open(i,j),j-entry_i)
            elif rule=='trail8':
                if j>entry_i and c<peak*0.92: return _fin(ep,_next_open(i,j),j-entry_i)
            elif rule in ('ma5_intraday','ma5intra_cap10'):
                # 盘中触发：阈值=前4收均（close<MA5 iff close<前4收均）；买入当日不可卖
                if j>entry_i:
                    th=prev4_mean[i,j]
                    if np.isfinite(th) and np.isfinite(low[i,j]) and low[i,j]<th:
                        op=open_[i,j]
                        px=op if (np.isfinite(op) and op<=th) else th
                        return _fin(ep,px,j-entry_i)
        j+=1
    ex=T-1
    return _fin(ep,close_ff[i,ex],ex-entry_i,trunc=True)

def _next_open(i,j):
    for k in range(j+1,T):
        if np.isfinite(open_[i,k]): return open_[i,k]
    return close_ff[i,T-1]

def _fin(ep,xp,days,trunc=False):
    rt=(xp*(1-FEE_SELL_STOCK)/(ep*(1+FEE_BUY_STOCK))-1)*100
    return rt,days,trunc

def run(d,label,out):
    out.write(f"\n=== {label} n={len(d)} ===\n")
    rows=[]
    for rule in ['ma5','ma5_intraday','ma5_cap5','ma5_cap10','ma5intra_cap10','ma5_2','ma5_buf2','ma10','trail5','trail8','fixed3','fixed5','fixed10']:
        rts=[];ds=[];tr=0
        for r in d.itertuples(index=False):
            i=cidx[r.code]; t=int(r.t_idx)
            res=sim(i,t,rule)
            if res is None: continue
            if res[2]: tr+=1; continue   # 截尾（数据末尾未离场）剔除
            rts.append(res[0]); ds.append(res[1])
        rts=np.array(rts)
        rows.append(dict(rule=rule,n=len(rts),mean=round(rts.mean(),2),median=round(np.median(rts),2),
                         win=round((rts>0).mean()*100,1),days=round(np.mean(ds),1),trunc=tr))
    out.write(pd.DataFrame(rows).to_string(index=False)+"\n")
    # 按年（ma5 / ma5_intraday）
    for rule in ['ma5','ma5_intraday','ma5_2','fixed5']:
        yr=[]
        for y in ['2024','2025','2026']:
            sub=d[d.year==y]; rts=[]
            for r in sub.itertuples(index=False):
                res=sim(cidx[r.code],int(r.t_idx),rule)
                if res and not res[2]: rts.append(res[0])
            yr.append(f"{y}: n={len(rts)} mean={np.mean(rts):+.2f} med={np.median(rts):+.2f} win={np.mean(np.array(rts)>0)*100:.0f}%")
        out.write(f"  {rule}: "+' | '.join(yr)+"\n")

with open(OUT/'exit_eval.txt','w',encoding='utf-8') as out:
    run(ev[ev.launch].sample(4000,random_state=0),'launch (4k sample)',out)
    run(ev[ev.trig],'trig = launch & ret1>=5 & b_ret1>=2%',out)
    run(ev[ev.trig_bo],'trig & top3_s_breakout',out)
    run(ev[ev.trig_bo2],'trig & top3_s_breakout2',out)
    run(ev[ev.trig_p5],'trig & top3_s_pct5chg',out)
print(open(OUT/'exit_eval.txt',encoding='utf-8').read())
