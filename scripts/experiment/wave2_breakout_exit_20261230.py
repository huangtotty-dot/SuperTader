# -*- coding: utf-8 -*-
"""V15b：二浪低吸 + 「三浪启动后才按5日线/天量长上影退出」复验。"""
from __future__ import annotations
import json, math, time
from pathlib import Path
import numpy as np, pandas as pd

ROOT=Path(__file__).resolve().parents[2]
PANEL=ROOT/'t_io/validation/main_wave_timing_v06_20261228/ext_panel_ext_20261225.npz'
EV=ROOT/'t_io/validation/main_wave_wave2_pullback_v15_20261230/wave2_events_v15.parquet'
OUT=ROOT/'t_io/validation/main_wave_wave2_breakout_exit_v15b_20261230'
COST=0.0000954+0.0005954+2*0.001
SEED=20261230; BOOT_N=400; MAX_HOLD=120

def mci(v,months):
    v=np.asarray(v,float);m=np.asarray(months,object);ok=np.isfinite(v);v,m=v[ok],m[ok]
    if len(v)==0: return None,None,0
    codes,uniq=pd.factorize(pd.Series(m));M=len(uniq)
    if M<3: return None,None,M
    sums=np.bincount(codes,weights=v,minlength=M);cnts=np.bincount(codes,minlength=M).astype(float)
    rng=np.random.default_rng(SEED);idx=rng.integers(0,M,size=(BOOT_N,M))
    boot=sums[idx].sum(axis=1)/np.maximum(cnts[idx].sum(axis=1),1e-9);boot=boot[np.isfinite(boot)]
    if len(boot)<20: return None,None,M
    return round(float(np.quantile(boot,.025)),2),round(float(np.quantile(boot,.975)),2),int(M)
def stat(v,months):
    v=np.asarray(v,float);ok=np.isfinite(v);vv=v[ok];mm=np.asarray(months,object)[ok]
    if len(vv)==0: return {'n':0}
    lo,hi,M=mci(vv,mm)
    return {'n':int(len(vv)),'mean':round(float(vv.mean()),2),'median':round(float(np.median(vv)),2),
            'win_pct':round(float((vv>0).mean()*100),1),'ci_lo':lo,'ci_hi':hi}

def main():
    t0=time.time();OUT.mkdir(parents=True,exist_ok=True)
    z=np.load(PANEL,allow_pickle=True);dates=np.array([str(x) for x in z['dates']]);T=len(dates)
    codes=[str(x) for x in z['codes']];N=len(codes);d2i={d:i for i,d in enumerate(dates)};c2j={c:j for j,c in enumerate(codes)}
    close=z['close'].astype(np.float32);open_=z['open'].astype(np.float32);high=z['high'].astype(np.float32);low=z['low'].astype(np.float32)
    vol=np.where(np.isfinite(z['volume'].astype(np.float32)),z['volume'].astype(np.float32),0).astype(np.float64)
    amt_raw=z['amount'].astype(np.float32);bar_ok=np.isfinite(close)&(close>0);hist=np.cumsum(bar_ok,axis=1)
    amt=np.where(np.isfinite(amt_raw)&(amt_raw>0),amt_raw,close*vol);amt=np.where(np.isfinite(amt)&(amt>0),amt,0).astype(np.float64)
    cff=pd.DataFrame(close.T,copy=False).ffill().to_numpy(dtype=np.float32).T
    highf=pd.DataFrame(high.T,copy=False).ffill().to_numpy(dtype=np.float32).T
    lowf=pd.DataFrame(low.T,copy=False).ffill().to_numpy(dtype=np.float32).T
    cs=np.concatenate([np.zeros((N,1)),np.cumsum(amt,axis=1)],axis=1)
    a20=np.full((N,T),np.nan,np.float32);a20[:,19:]=((cs[:,20:]-cs[:,:-20])/20).astype(np.float32)
    elig=bar_ok&(hist>=120)&(a20>=20_000_000.0)
    lim_rate=np.array([0.20 if c.startswith(('30','68')) else 0.10 for c in codes])
    ma5=pd.DataFrame(cff.T,copy=False).rolling(5,min_periods=5).mean().to_numpy(dtype=np.float32).T
    vma20=pd.DataFrame(vol.astype(np.float32).T,copy=False).rolling(20,min_periods=20).mean().to_numpy(dtype=np.float32).T
    # blowoff loose arrays
    blow=np.zeros((N,T),bool)
    for j in range(N):
        with np.errstate(invalid='ignore',divide='ignore'):
            vr=vol[j]/np.where(vma20[j]>0,vma20[j],np.nan)
            upper=highf[j]-np.maximum(open_[j],cff[j]);body=np.abs(cff[j]-open_[j])
            up_pct=upper/np.where(cff[j]>0,cff[j],np.nan)*100.0
            blow[j]=(vr>=1.5)&(up_pct>=2.0)&(upper>=body)&bar_ok[j]
    entry_ok=np.zeros((N,T),bool);e_idx=np.arange(1,T)
    with np.errstate(invalid='ignore',divide='ignore'): gap=open_[:,e_idx]/cff[:,e_idx-1]-1
    entry_ok[:,e_idx]=(elig[:,e_idx-1]&bar_ok[:,e_idx-1]&np.isfinite(open_[:,e_idx])&(open_[:,e_idx]>0)
                       &np.isfinite(gap)&(gap<(lim_rate[:,None]-0.005)))
    ev=pd.read_parquet(EV)
    ev=ev[ev.is_first_in_ep==True].reset_index(drop=True)  # 每池首个二浪信号；全部二浪日已在 V15 主表用 MA5/MA10 检验
    ev['j']=ev['code'].map(c2j).astype(int)
    ev['e']=ev['entry_date'].astype(str).str[:10].map(d2i)
    ev=ev[ev.e.notna()].copy();ev['e']=ev['e'].astype(int)
    # wave1 peak price approx from trigger close and first_wave_gain
    trig_close=np.array([close[int(r.j), d2i.get(str(r.trigger_date)[:10],0)] for r in ev.itertuples()],dtype=float)
    wave1_peak=trig_close*(1.0+ev['first_wave_gain_pct'].to_numpy(dtype=float)/100.0)
    print('[load]',len(ev),round(time.time()-t0,1),flush=True)
    bench_cache={}
    def bench_ret(e,x,ptype):
        key=(int(e),int(x),ptype)
        if key in bench_cache: return bench_cache[key]
        m=entry_ok[:,e]&np.isfinite(open_[:,e])&(open_[:,e]>0)
        px=open_[:,x] if ptype=='open' else cff[:,x]
        ok=m&np.isfinite(px)&(px>0)
        out=float(np.mean(px[ok]/open_[ok,e]-1.0)*100.0) if ok.any() else np.nan
        bench_cache[key]=out;return out
    rows=[]
    for ii,r in enumerate(ev.itertuples()):
        j=int(r.j);e=int(r.e);op=float(open_[j,e])
        if not (np.isfinite(op) and op>0): continue
        peak=float(wave1_peak[ii])
        end=min(e+MAX_HOLD-1,T-1)
        # rule 1/2/3: scan t=e..end; exit signal at close t -> sell next open if possible else close
        for rule in ('HOLD_BREAKOUT_then_MA5','HOLD_BREAKOUT_then_MA5_or_blowoff','HOLD_PROFIT20_then_MA5','HOLD_PROFIT20_then_MA5_or_blowoff'):
            t_sig=None; broke=False; peak_px=op; profit_ok=False
            for t in range(e,end+1):
                hi=float(highf[j,t]); 
                if hi>peak_px: peak_px=hi
                if peak_px>=op*1.20: profit_ok=True
                if rule.startswith('HOLD_BREAKOUT'):
                    if cff[j,t]>peak: broke=True
                    base_ok=broke
                else:
                    base_ok=profit_ok
                exit_sig=base_ok and (cff[j,t]<ma5[j,t])
                if rule.endswith('_or_blowoff') and blow[j,t]:
                    exit_sig=True
                if exit_sig:
                    t_sig=t;break
            if t_sig is not None and t_sig+1<T:
                x=t_sig+1;sell=float(open_[j,x]);ptype='open'
            else:
                x=end;sell=float(cff[j,x]);ptype='close'
            if not (np.isfinite(sell) and sell>0): continue
            ret=(sell/op-1.0)*100.0-COST*100.0
            b=bench_ret(e,x,ptype)
            rows.append({'is_first':bool(r.is_first_in_ep),'rule':rule,'code':r.code,'signal_date':r.signal_date,'entry_date':r.entry_date,
                         'exit_date':str(dates[x]),'hold_days':int(x-e+1),'net_ret':round(ret,2),
                         'excess':round(ret-b,2) if np.isfinite(b) else np.nan})
        if (ii+1)%10000==0: print('[scan]',ii+1,round(time.time()-t0,1),flush=True)
    res=pd.DataFrame(rows);res.to_parquet(OUT/'wave2_exit_events.parquet',index=False)
    summary={}
    for first_only in (True,):
        label='first'
        s=res
        summary[label]={}
        for rule,g in s.groupby('rule'):
            months=g.entry_date.astype(str).str[:7]
            summary[label][rule]={'n':len(g),'net':stat(g.net_ret,months),'excess':stat(g.excess,months),
                                  'hold_median':round(float(g.hold_days.median()),1)}
    (OUT/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print('[done]',len(res),round(time.time()-t0,1))
    for label in summary:
        print('===',label)
        for rule,d in summary[label].items():
            print(' ',rule,'n',d['n'],'net',d['net']['mean'],'ex',d['excess']['mean'],
                  'ci',d['excess']['ci_lo'],d['excess']['ci_hi'],'hold',d['hold_median'])
    case=res[res.code=='688489']
    if len(case): print('case',case[['is_first','rule','signal_date','entry_date','exit_date','hold_days','net_ret','excess']].head(16).to_string(index=False))
    return 0

if __name__=='__main__':
    raise SystemExit(main())
