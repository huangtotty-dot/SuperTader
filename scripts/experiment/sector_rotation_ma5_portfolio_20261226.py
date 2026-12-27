# -*- coding: utf-8 -*-
"""组合级回测：板块启动分Top3 + 首次站上MA5强触发 + 破5日线离场。

可执行口径：t 收盘出信号 → t+1 开盘买；收盘破MA5 → 次日开盘卖；等权 K 槽；
含佣金/印花税/过户费（core.cost_model），可选滑点敏感性。
"""
import json, sys, numpy as np, pandas as pd
from pathlib import Path
OUT=Path('t_io/validation/sector_rotation_ma5_20261226')
sys.path.insert(0,'.')
from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK
z=np.load(OUT/'panel.npz',allow_pickle=True)
meta=json.loads((OUT/'meta.json').read_text(encoding='utf-8'))
codes=meta['codes']; dates=meta['dates']; cidx={c:i for i,c in enumerate(codes)}
open_=z['open'].astype(np.float64); close=z['close'].astype(np.float64)
high=z['high'].astype(np.float64); low=z['low'].astype(np.float64)
close_ff=pd.DataFrame(close.T).ffill().to_numpy().T
T=close.shape[1]
def roll(a,w): return pd.DataFrame(a.T).rolling(w,min_periods=w).mean().to_numpy().T
ma5=roll(close_ff,5)
prev4=np.full_like(close_ff,np.nan)
for j in range(4,T): prev4[:,j]=close_ff[:,j-4:j].mean(axis=1)

ev=pd.read_parquet(OUT/'events.parquet')
ev=ev[ev.y_entry_ok&~ev.y_trunc&~ev.code.str.startswith(('8','9'))].copy()
ev=ev[ev.y_next_limit_up<0.5].copy()
ev['launch']=(ev.below_streak_prev>=5)&(ev.dd60<=-15)
ev['trig']=ev.launch&(ev.ret1>=5)&(ev.b_ret1>=0.02)
bd=pd.read_parquet(OUT/'board_daily_fwd.parquet').sort_values(['board','date']).reset_index(drop=True)
bd['b_pct5_chg']=bd['b_pct5']-bd.groupby('board')['b_pct5'].shift(5)
elig=bd[(bd.n>=20)&(~bd.board.isin(['同花顺中特估100','同花顺漂亮100']))].copy()
def pct(col): return elig.groupby('date')[col].rank(pct=True)
elig['s_breakout2']=0.35*pct('b_ret1')+0.25*(pct('b_pct5')-pct('b_pct20'))+0.2*(1-pct('b_ret20'))+0.2*pct('b_reclaim_frac')
elig['s_breakout']=0.4*pct('b_ret1')+0.3*(pct('b_pct5')-pct('b_pct20'))+0.3*(1-pct('b_ret20'))
elig['s_hot']=0.3*pct('b_pct5')+0.2*pct('b_ret5')+0.15*pct('b_lu')+0.15*pct('b_amt_share_chg20')+0.1*pct('b_reclaim_frac')+0.1*pct('b_pct20')
for s in ['s_breakout2','s_breakout','s_hot']:
    elig[f'rk_{s}']=elig.groupby('date')[s].rank(ascending=False,method='min')
ev=ev.merge(elig[['date','board','s_breakout2','s_breakout','s_hot','rk_s_breakout2','rk_s_breakout','rk_s_hot']],on=['date','board'],how='left')
ev['top3_bo2']=ev.trig&(ev.rk_s_breakout2<=3)
ev['top3_bo']=ev.trig&(ev.rk_s_breakout<=3)
ev['top3_hot']=ev.trig&(ev.rk_s_hot<=3)
ev['top3_bo2_mid20']=ev.top3_bo2&(ev.pctile_amt>=0.8)
ev['top3_bo2_mid10']=ev.top3_bo2&(ev.pctile_amt>=0.9)
ev['top3_bo2_noleader']=ev.top3_bo2&(ev.rank_ret1>1)

# 按日期索引信号
sig_by_t={}
for r in ev.itertuples(index=False):
    sig_by_t.setdefault(int(r.t_idx),[]).append(r)

# 基准：全市场等权日收益
mkt=pd.read_parquet(OUT/'market_daily.parquet').set_index('date')
start_date='2024-01-02'
start_t=next(j for j,d in enumerate(dates) if d>=start_date)

def run(flag_col='top3_bo2', K=10, rank_key='sector', exit_mode='ma5', slippage=0.0, label=''):
    cash=1_000_000.0; positions={}  # code -> dict(i, shares, entry_idx, entry_px)
    equity=[]; dates_eq=[]; trades=[]
    for d in range(start_t,T):
        # ---- 开盘：卖出（上一收盘触发） ----
        for code in list(positions.keys()):
            p=positions[code]; i=p['i']; sell_px=None
            if exit_mode in ('ma5','ma5_cap5'):
                if p.get('sell_flag'):
                    px=open_[i,d]
                    if np.isfinite(px): sell_px=px*(1-slippage)
            elif exit_mode=='fixed5':
                if d-p['entry_idx']>=5:
                    px=open_[i,d]
                    if np.isfinite(px): sell_px=px*(1-slippage)
            elif exit_mode=='ma5_intraday':
                if d>p['entry_idx']:
                    th=prev4[i,d]
                    if np.isfinite(th) and np.isfinite(low[i,d]) and low[i,d]<th:
                        op=open_[i,d]
                        if np.isfinite(op) and op<=th: sell_px=op*(1-slippage)
                        else: sell_px=th*(1-slippage)
            if sell_px is not None:
                cash += p['shares']*sell_px*(1-FEE_SELL_STOCK)
                net = (sell_px*(1-FEE_SELL_STOCK)/(p['entry_px']*(1+FEE_BUY_STOCK))-1)*100
                trades.append(dict(code=code, entry=dates[p['entry_idx']], exit=dates[d],
                                   entry_px=p['entry_px'], exit_px=sell_px, days=d-p['entry_idx'], rt=net))
                del positions[code]
        # ---- 开盘：买入（t-1 收盘信号） ----
        equity_open = cash + sum(p['shares']*open_[p['i'],d] for p in positions.values() if np.isfinite(open_[p['i'],d]))
        cands=[]
        if d-1>=0:
            for r in sig_by_t.get(d-1,[]):
                if not bool(getattr(r,flag_col)): continue
                if r.code in positions: continue
                i=cidx[r.code]
                if not np.isfinite(open_[i,d]): continue
                cands.append(r)
        if rank_key=='sector':
            cands.sort(key=lambda r: (r.rk_s_breakout2, -r.ret1))
        elif rank_key=='ret1':
            cands.sort(key=lambda r: -r.ret1)
        elif rank_key=='amount':
            cands.sort(key=lambda r: -r.log_amt20)
        elif rank_key=='ret1_asc':
            cands.sort(key=lambda r: r.ret1)
        elif rank_key=='code':
            cands.sort(key=lambda r: r.code)
        elif rank_key=='sector_amt':
            cands.sort(key=lambda r: (r.rk_s_breakout2, -r.log_amt20))
        elif rank_key=='sector_amount':
            cands.sort(key=lambda r: (r.rk_s_breakout2, -r.log_amt20))
        slots=K-len(positions)
        if slots>0 and cands:
            picks=cands[:slots]
            per=min(equity_open/K, cash/len(picks))
            for r in picks:
                i=cidx[r.code]; px=open_[i,d]*(1+slippage)
                shares=int(per//(px*100))*100
                if shares<=0: continue
                cost=shares*px*(1+FEE_BUY_STOCK)
                if cost>cash: continue
                cash-=cost
                positions[r.code]=dict(i=i, shares=shares, entry_idx=d, entry_px=px, sell_flag=False)
        # ---- 收盘：更新卖出标记 / 估值 ----
        for code,p in positions.items():
            i=p['i']; c=close[i,d]
            if exit_mode in ('ma5','ma5_cap5'):
                if np.isfinite(c) and np.isfinite(ma5[i,d]) and c<ma5[i,d]:
                    p['sell_flag']=True
            if exit_mode=='ma5_cap5' and d-p['entry_idx']>=5:
                p['sell_flag']=True
        eq=cash
        for code,p in positions.items():
            i=p['i']; c=close[i,d]
            if np.isfinite(c): eq+=p['shares']*c
            else: eq+=p['shares']*close_ff[i,d]
        equity.append(eq); dates_eq.append(dates[d])
    eq=pd.Series(equity,index=pd.to_datetime(dates_eq))
    rets=eq.pct_change().dropna()
    yrs=(eq.index[-1]-eq.index[0]).days/365.25
    cagr=(eq.iloc[-1]/eq.iloc[0])**(1/yrs)-1
    dd=(eq/eq.cummax()-1).min()
    sharpe=rets.mean()/rets.std()*np.sqrt(242) if rets.std()>0 else np.nan
    tr=pd.DataFrame(trades)
    bench=mkt.loc[mkt.index>=start_date,'mkt_ret1'].astype(float)
    b_eq=(1+bench).cumprod()
    out=dict(label=label,flag=flag_col,K=K,rank=rank_key,exit=exit_mode,slip=slippage,
             trades=len(tr), win=round((tr.rt>0).mean()*100,1) if len(tr) else np.nan,
             avg_trade=round(tr.rt.mean(),2) if len(tr) else np.nan,
             total_ret=round((eq.iloc[-1]/eq.iloc[0]-1)*100,1), cagr=round(cagr*100,1),
             maxdd=round(dd*100,1), sharpe=round(sharpe,2),
             avg_pos=round(len(tr)*tr.days.mean()/len(eq),1) if len(tr) else 0,
             bench_ret=round((b_eq.iloc[-1]-1)*100,1),
             final=round(eq.iloc[-1],0))
    return out, eq, tr

if __name__=='__main__':
    rows=[]
    for flag,lab in [('top3_bo2','top3_breakout2'),('top3_bo','top3_breakout'),('top3_hot','top3_hot'),('trig','no_sector_top3'),('top3_bo2_mid20','top3_bo2_mid20'),('top3_bo2_mid10','top3_bo2_mid10'),('top3_bo2_noleader','top3_bo2_noleader')]:
        for K in (5,10,20):
            o,_,_=run(flag,K,'sector','ma5',0.0,f'{lab}_K{K}')
            rows.append(o)
    print(pd.DataFrame(rows).to_string(index=False))
    print('\n--- exit/rank/slippage sensitivity (top3_bo2, K=10) ---')
    rows=[]
    for em in ['ma5','ma5_intraday','fixed5']:
        o,_,_=run('top3_bo2',10,'sector',em,0.0,f'exit_{em}')
        rows.append(o)
    for rk in ['ret1','ret1_asc','amount','sector_amount','sector_amt','code']:
        o,_,_=run('top3_bo2',10,rk,'ma5',0.0,f'rank_{rk}')
        rows.append(o)
    o,_,_=run('top3_bo2',10,'sector','ma5',0.001,'slip10bp')
    rows.append(o)
    print(pd.DataFrame(rows).to_string(index=False))
    # 保存主力结果
    o,eq,tr=run('top3_bo2',10,'sector','ma5',0.0,'main')
    eq.to_csv(OUT/'equity_top3_bo2_K10.csv')
    tr.to_csv(OUT/'trades_top3_bo2_K10.csv',index=False)
    print('\nmain last equity',eq.iloc[-1],'trades',len(tr),'win',(tr.rt>0).mean()*100)
