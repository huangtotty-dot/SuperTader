# -*- coding: utf-8 -*-
"""主升浪 V17：回踩缩量后的「再次放量 + 价格确认」买点研究（2026-12-30 owner）。

对比：
  - CURRENT_v02：当前生产买点（缩量站上MA5/10，v5/20<=1.0 + act_ratio>=3 + vol_min<=0.6 + 质量）；
  - RE*：把买点改为「回踩缩量后，再次放量 + 价格走强」的确认日，买 T+1 开盘：
      RE1: 阳线 & 量 >= 前一日1.2倍
      RE2: 阳线 & 量 >= 前一日1.5倍
      RE3: 收盘突破前5日高 & 量 >= 前一日1.2倍
      RE4: 阳线 & 量 >= 20日均量1.2倍
      RE5: 当日涨幅>=5% & 量 >= 前一日1.5倍
  共同前提：触发池90日内 + 质量(回撤-8~-25%, 粘合<=6%) + act_ratio>=3 + vol_min_v520<=0.6
  （不再要求买点日 v5/20<=1.0；因为确认日要放量）
每个触发池每规则取首个信号；T+1 开盘买；20/40/60日净收益/同日期等权超额、MA10规则退出、训练/检验、月聚类CI。
输出：t_io/validation/main_wave_revolume_confirmation_v17_20261230/
"""
from __future__ import annotations
import json, math, time
from pathlib import Path
import numpy as np, pandas as pd

ROOT=Path(__file__).resolve().parents[2]
PANEL=ROOT/'t_io/validation/main_wave_timing_v06_20261228/ext_panel_ext_20261225.npz'
OUT=ROOT/'t_io/validation/main_wave_revolume_confirmation_v17_20261230'
COST=0.0000954+0.0005954+2*0.001
SEED=20261230; BOOT_N=400; MAX_HOLD=120

def mci(v,months):
    v=np.asarray(v,float);m=np.asarray(months,object);ok=np.isfinite(v);v,m=v[ok],m[ok]
    if len(v)==0:return None,None,0
    codes,uniq=pd.factorize(pd.Series(m));M=len(uniq)
    if M<3:return None,None,M
    sums=np.bincount(codes,weights=v,minlength=M);cnts=np.bincount(codes,minlength=M).astype(float)
    rng=np.random.default_rng(SEED);idx=rng.integers(0,M,size=(BOOT_N,M))
    boot=sums[idx].sum(axis=1)/np.maximum(cnts[idx].sum(axis=1),1e-9);boot=boot[np.isfinite(boot)]
    if len(boot)<20:return None,None,M
    return round(float(np.quantile(boot,.025)),2),round(float(np.quantile(boot,.975)),2),int(M)
def stat(v,months):
    v=np.asarray(v,float);ok=np.isfinite(v);vv=v[ok];mm=np.asarray(months,object)[ok]
    if len(vv)==0:return {'n':0}
    lo,hi,M=mci(vv,mm)
    return {'n':int(len(vv)),'mean':round(float(vv.mean()),2),'median':round(float(np.median(vv)),2),
            'win_pct':round(float((vv>0).mean()*100),1),'ci_lo':lo,'ci_hi':hi}

def main():
    t0=time.time();OUT.mkdir(parents=True,exist_ok=True)
    z=np.load(PANEL,allow_pickle=True);dates=np.array([str(x) for x in z['dates']]);T=len(dates)
    codes=[str(x) for x in z['codes']];N=len(codes)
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
    rm=lambda w: pd.DataFrame(cff.T,copy=False).rolling(w,min_periods=w).mean().to_numpy(dtype=np.float32).T
    ma5=rm(5);ma10=rm(10);ma20=rm(20);ma60=rm(60)
    vma3=pd.DataFrame(vol.T,copy=False).rolling(3,min_periods=3).mean().to_numpy(dtype=np.float32).T
    vma5=pd.DataFrame(vol.T,copy=False).rolling(5,min_periods=5).mean().to_numpy(dtype=np.float32).T
    vma20=pd.DataFrame(vol.T,copy=False).rolling(20,min_periods=20).mean().to_numpy(dtype=np.float32).T
    vprior=np.full((N,T),np.nan,np.float32);vprior[:,3:]=vma20[:,:-3]
    with np.errstate(invalid='ignore',divide='ignore'):
        ret1=cff/np.roll(cff,1,axis=1)-1; ret3=cff/np.roll(cff,3,axis=1)-1
        v520=vma5/vma20; vr3=vma3/vprior
    ret1[:,0]=np.nan;ret3[:,:3]=np.nan
    maxret3=np.maximum.reduce([ret1,np.roll(ret1,1),np.roll(ret1,2)]);maxret3[:,:2]=np.nan
    spread=(np.maximum.reduce([ma5,ma10,ma20,ma60])-np.minimum.reduce([ma5,ma10,ma20,ma60]))/np.where(cff>0,cff,np.nan)
    # 5-day prior high
    hmax5=pd.DataFrame(highf.T,copy=False).rolling(5,min_periods=5).max().shift(1).to_numpy(dtype=np.float32).T
    trig_mask=elig&(ret3>=0.20)&(vr3>=2.0)&(maxret3>=0.095)&(cff>ma60)
    # entry/bench
    entry_ok=np.zeros((N,T),bool);e_idx=np.arange(1,T)
    with np.errstate(invalid='ignore',divide='ignore'):gap=open_[:,e_idx]/close[:,e_idx-1]-1
    entry_ok[:,e_idx]=(elig[:,e_idx-1]&bar_ok[:,e_idx-1]&np.isfinite(open_[:,e_idx])&(open_[:,e_idx]>0)
                       &np.isfinite(gap)&(gap<(lim_rate[:,None]-0.005)))
    bench={}
    for H in (20,40,60):
        le=T-H+1
        with np.errstate(invalid='ignore',divide='ignore'):rH=cff[:,H-1:]/open_[:,:le]-1
        m=entry_ok[:,:le]&np.isfinite(rH)&(np.abs(rH)<=3.0)
        b=np.full(T,np.nan);b[:le]=np.where(m,rH,0).sum(axis=0)/np.maximum(m.sum(axis=0),1)
        bench[H]=b.astype(np.float32);del rH,m
    # MA10 exit next-index
    nb10=np.zeros((N,T),int)
    for j in range(N):
        cond=np.isfinite(cff[j])&np.isfinite(ma10[j])&(cff[j]<ma10[j])
        idx=np.where(cond,np.arange(T),T);nb10[j]=np.minimum.accumulate(idx[::-1])[::-1]
    print(f'[load] {time.time()-t0:.1f}s',flush=True)
    rules=['CURRENT_v02','RE1_vol12_prev','RE2_vol15_prev','RE3_break5_vol12','RE4_vol12_vma20','RE5_yang5_vol15',
           'RE6_vol12_prev_noact','RE7_vol12_prev_novmin']
    rows=[]
    for j,code in enumerate(codes):
        if hist[j,-1]<120 or not trig_mask[j].any():continue
        c=cff[j];o=open_[j];hf=highf[j];lf=lowf[j];ts=np.nonzero(trig_mask[j])[0]
        kept=[];last=-10**9
        for tt in ts:
            if tt-last>=20:kept.append(int(tt));last=int(tt)
        for T0 in kept:
            p0=T0+1;p1=min(T0+90,T-2)
            if p1<p0 or T0<20:continue
            idxs=np.arange(p0,p1+1)
            base=float(c[T0]);peak=float(np.max(c[T0:min(T0+3,T)]))
            # pre-trigger spread min5
            spv=[spread[j,ii] for ii in range(max(0,T0-5),T0) if np.isfinite(spread[j,ii])]
            if not spv:continue
            spmin=min(spv)*100
            if spmin>6:continue
            dd=(c[idxs]/peak-1)*100
            qual=(dd>=-25)&(dd<=-8)
            if not qual.any():continue
            # act ratio T0..min(T,T0+9)
            base_amt=float(np.mean(amt[j,T0-20:T0])) if T0>=20 else np.nan
            if not (base_amt>0):continue
            act=np.array([float(np.mean(amt[j,T0:min(T0+9,int(t))+1]))/base_amt for t in idxs])
            # vol_min running from T0..T
            r5=vma5[j,T0:p1+1]/vma20[j,T0:p1+1]
            vmin=np.minimum.accumulate(np.where(np.isfinite(r5)&(vma20[j,T0:p1+1]>0),r5,np.nan))
            # align vmin: r5 index 0 = T0; for t in idxs, need min over T0..t => vmin[t-T0]
            volmin_at=np.array([vmin[t-T0] for t in idxs])
            prev_vol=np.array([vol[j,t-1] for t in idxs]); cur_vol=vol[j,idxs]
            vol_prev=np.where(prev_vol>0,cur_vol/prev_vol,np.nan)
            vol20=np.where(vma20[j,idxs]>0,cur_vol/vma20[j,idxs],np.nan)
            price_root=(c[idxs]>ma5[j,idxs])&(c[idxs]>ma10[j,idxs])&(c[idxs]>ma60[j,idxs])
            ma5r=np.array([ma5[j,t]>=ma5[j,t-1] if t>=1 else False for t in idxs])
            price_root=price_root&ma5r
            yang=c[idxs]>o[idxs]
            gain=(c[idxs]/np.array([c[t-1] for t in idxs])-1)*100
            common_qual=qual&(act>=3)&(volmin_at<=0.6)
            common_noact=qual&(volmin_at<=0.6)
            common_novmin=qual&(act>=3)
            # rules
            masks={
             'CURRENT_v02':common_qual&price_root&(v520[j,idxs]<=1.0),
             'RE1_vol12_prev':common_qual&price_root&yang&(vol_prev>=1.2),
             'RE2_vol15_prev':common_qual&price_root&yang&(vol_prev>=1.5),
             'RE3_break5_vol12':common_qual&price_root&(c[idxs]>hmax5[j,idxs])&(vol_prev>=1.2),
             'RE4_vol12_vma20':common_qual&price_root&yang&(vol20>=1.2),
             'RE5_yang5_vol15':common_qual&price_root&(gain>=5)&(vol_prev>=1.5),
             'RE6_vol12_prev_noact':common_noact&price_root&yang&(vol_prev>=1.2),
             'RE7_vol12_prev_novmin':common_novmin&price_root&yang&(vol_prev>=1.2),
            }
            for rule,mask in masks.items():
                # need entry_ok at t+1
                okidx=np.nonzero(mask)[0]
                if len(okidx)==0:continue
                sel=None
                for k in okidx:
                    t=int(idxs[k]);e=t+1
                    if e<T and entry_ok[j,e]:
                        sel=k;break
                if sel is None:continue
                t=int(idxs[sel]);e=t+1;op=float(o[e])
                if not(np.isfinite(op) and op>0):continue
                row={'rule':rule,'code':code,'trigger_date':str(dates[T0]),'signal_date':str(dates[t]),
                     'entry_date':str(dates[e]),'days_since_trig':int(t-T0),'close':round(float(c[t]),3),
                     'vol_prev':round(float(vol_prev[sel]),3) if np.isfinite(vol_prev[sel]) else None,
                     'vol_vma20':round(float(vol20[sel]),3) if np.isfinite(vol20[sel]) else None,
                     'day_gain_pct':round(float(gain[sel]),2),'v520':round(float(v520[j,t]),3) if np.isfinite(v520[j,t]) else None,
                     'act_ratio':round(float(act[sel]),2),'vol_min_v520':round(float(volmin_at[sel]),3),
                     'dd_from_peak_pct':round(float(dd[sel]),2),'pre_spread_min5_pct':round(float(spmin),2)}
                for H in (20,40,60):
                    ex=e+H-1
                    if ex<T and np.isfinite(c[ex]) and c[ex]>0:
                        nf=(float(c[ex])/op-1)*100-COST*100
                    else:nf=np.nan
                    b=bench[H][e]   # bench 数组按入场日 e 建索引（不是信号日 t）
                    row[f'net_f{H}']=round(nf,2) if np.isfinite(nf) else None
                    row[f'ex_f{H}']=round(nf-float(b)*100,2) if (np.isfinite(nf) and np.isfinite(b)) else None
                u=int(nb10[j,e])
                if u<T-1 and u-e<=118:
                    x=u+1;sell=float(o[x])
                else:
                    x=min(e+MAX_HOLD-1,T-1);sell=float(c[x])
                row['net_ma10']=round((sell/op-1)*100-COST*100,2) if (np.isfinite(sell) and sell>0) else None
                rows.append(row)
        if (j+1)%1500==0:print('[scan]',j+1,len(rows),round(time.time()-t0,1),flush=True)
    df=pd.DataFrame(rows);df['year']=df.signal_date.astype(str).str[:4]
    df.to_parquet(OUT/'revolume_events_v17.parquet',index=False)
    summary={'rules':{}}
    for rule,g in df.groupby('rule'):
        tr=g[g.year.between('2019','2022')];te=g[g.year.between('2023','2026')]
        summary['rules'][rule]={'n':len(g),'pools':g.groupby(['code','trigger_date']).ngroups,
            'net_f40':stat(g.net_f40,g.signal_date.astype(str).str[:7]),
            'ex_f40':stat(g.ex_f40,g.signal_date.astype(str).str[:7]),
            'net_ma10':stat(g.net_ma10,g.signal_date.astype(str).str[:7]),
            'net_f20':stat(g.net_f20,g.signal_date.astype(str).str[:7]),
            'net_f60':stat(g.net_f60,g.signal_date.astype(str).str[:7]),
            'train_ex_f40':stat(tr.ex_f40,tr.signal_date.astype(str).str[:7]),
            'test_ex_f40':stat(te.ex_f40,te.signal_date.astype(str).str[:7])}
    (OUT/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(f'[done] rows={len(df)} ({time.time()-t0:.1f}s)')
    for rule,d in summary['rules'].items():
        print(rule,'n',d['n'],'pools',d['pools'],'net40',d['net_f40']['mean'],'ex40',d['ex_f40']['mean'],
              'ci',d['ex_f40']['ci_lo'],d['ex_f40']['ci_hi'],'net_ma10',d['net_ma10']['mean'],
              'tr',d['train_ex_f40']['mean'],'te',d['test_ex_f40']['mean'])
    return 0

if __name__=='__main__':
    raise SystemExit(main())
