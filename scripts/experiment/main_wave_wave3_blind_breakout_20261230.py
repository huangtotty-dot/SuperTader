# -*- coding: utf-8 -*-
"""V16b：无前视的盘中突破买单（平台压力位 stop order）复验。

pre-T 状态（只用 T 之前数据）：一浪高点 P 在 [T-1-35, T-1-3]，一浪涨幅>=30%，
P→T-1 最低回撤 3%~30%，T-1-P 在 3~30 交易日。
T 日盘中：在 前10日最高价(压力位) 挂突破买单；high[T] >= level 即成交，成交价=max(open[T], level)；
不要求 T 日收盘是否站上/是否大阳线（失败突破也成交，避免收盘前视）。
退出：破MA5 / 破MA5或天量长上影，次日开盘卖；最大120日。
超额：同 T 日开盘到退出日的全市场等权。
"""
from __future__ import annotations
import json, math, time
from pathlib import Path
import numpy as np, pandas as pd

ROOT=Path(__file__).resolve().parents[2]
PANEL=ROOT/'t_io/validation/main_wave_timing_v06_20261228/ext_panel_ext_20261225.npz'
OUT=ROOT/'t_io/validation/main_wave_wave3_blind_v16b_20261230'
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
    ma5=pd.DataFrame(cff.T,copy=False).rolling(5,min_periods=5).mean().to_numpy(dtype=np.float32).T
    ma20=pd.DataFrame(cff.T,copy=False).rolling(20,min_periods=20).mean().to_numpy(dtype=np.float32).T
    ma60=pd.DataFrame(cff.T,copy=False).rolling(60,min_periods=60).mean().to_numpy(dtype=np.float32).T
    vma20=pd.DataFrame(vol.astype(np.float32).T,copy=False).rolling(20,min_periods=20).mean().to_numpy(dtype=np.float32).T
    hmax10=pd.DataFrame(highf.T,copy=False).rolling(10,min_periods=10).max().shift(1).to_numpy(dtype=np.float32).T
    # exit arrays
    nb5=np.zeros((N,T),int);nblow=np.zeros((N,T),int)
    for j in range(N):
        cond=np.isfinite(cff[j])&np.isfinite(ma5[j])&(cff[j]<ma5[j])
        idx=np.where(cond,np.arange(T),T);nb5[j]=np.minimum.accumulate(idx[::-1])[::-1]
        with np.errstate(invalid='ignore',divide='ignore'):
            vr=vol[j]/np.where(vma20[j]>0,vma20[j],np.nan)
            upper=highf[j]-np.maximum(open_[j],cff[j]);body=np.abs(cff[j]-open_[j])
            up_pct=upper/np.where(cff[j]>0,cff[j],np.nan)*100.0
            blow=(vr>=1.5)&(up_pct>=2.0)&(upper>=body)&bar_ok[j]
        idx=np.where(blow,np.arange(T),T);nblow[j]=np.minimum.accumulate(idx[::-1])[::-1]
    entry_ok=np.zeros((N,T),bool);e_idx=np.arange(1,T)
    with np.errstate(invalid='ignore',divide='ignore'): gap=open_[:,e_idx]/cff[:,e_idx-1]-1
    entry_ok[:,e_idx]=(elig[:,e_idx-1]&bar_ok[:,e_idx-1]&np.isfinite(open_[:,e_idx])&(open_[:,e_idx]>0)
                       &np.isfinite(gap)&(gap<(lim_rate[:,None]-0.005)))
    print('[load]',round(time.time()-t0,1),flush=True)
    bench_cache={}
    def bench_ret(e,x,ptype):
        key=(int(e),int(x),ptype)
        if key in bench_cache:return bench_cache[key]
        m=entry_ok[:,e]&np.isfinite(open_[:,e])&(open_[:,e]>0)
        px=open_[:,x] if ptype=='open' else cff[:,x]
        ok=m&np.isfinite(px)&(px>0)
        out=float(np.mean(px[ok]/open_[ok,e]-1.0)*100.0) if ok.any() else np.nan
        bench_cache[key]=out;return out
    rows=[]
    for j,code in enumerate(codes):
        if hist[j,-1]<120: continue
        c=cff[j];o=open_[j];hf=highf[j];lf=lowf[j]
        # candidate days: intraday crosses prior 10d high; pre-state valid
        ts=np.nonzero(bar_ok[j]&np.isfinite(hmax10[j])&(hf>=hmax10[j]))[0]
        last_sig=-10**9
        for t in ts:
            if t<120 or t+2>=T or t-last_sig<20: continue
            # pre-T state uses data <= t-1
            p0=max(0,t-1-35);p1=t-1-2  # slice [t-36, t-4] indices? use P in [t-36, t-4]
            if p1<=p0: continue
            seg_h=hf[p0:p1]
            if not np.isfinite(seg_h).any(): continue
            P=p0+int(np.nanargmax(seg_h))
            if not (3<=t-P<=30): continue
            w1low=float(np.nanmin(lf[max(0,P-20):P+1]))
            w1gain=float(hf[P])/w1low-1.0 if w1low>0 else -1
            if w1gain<0.30: continue
            w2low=float(np.nanmin(lf[P+1:t]))
            dd=w2low/float(hf[P])-1.0 if hf[P]>0 else 0
            if not (-0.30<=dd<=-0.03): continue
            lvl=float(hmax10[j,t])
            ox=float(o[t])
            # if open at limit/then stop fill at open; skip one-line open at limit impossible buy
            if not (np.isfinite(ox) and ox>0 and np.isfinite(lvl)): continue
            if ox/cff[j,t-1]-1.0 >= lim_rate[j]-0.005: continue   # 开盘涨停买不进，保守跳过
            epx=max(ox,lvl)
            if not (hf[t]>=epx): continue
            row={'code':code,'signal_date':str(dates[t]),'first_wave_peak_date':str(dates[P]),
                 'first_wave_peak_gain_pct':round(w1gain*100,2),'wave2_depth_pct':round(dd*100,2),
                 'wave2_days':int(t-P),'entry_px':round(epx,3),
                 'day_gain_pct':round((c[t]/c[t-1]-1)*100,2),
                 'volume_ratio20':round(float(vol[j,t]/vma20[j,t]),2) if vma20[j,t]>0 else None,
                 'above_ma20':bool(c[t]>=ma20[j,t]),'above_ma60':bool(c[t]>=ma60[j,t]),
                 'close_above_level':bool(c[t]>lvl)}
            for rule in ('MA5','MA5_or_blowoff'):
                u=int(nb5[j,t])
                if rule=='MA5_or_blowoff':
                    u=min(u,int(nblow[j,t]))
                if u<T-1 and (u-t)<=MAX_HOLD-2:
                    x=u+1;sell=float(o[x]);ptype='open'
                else:
                    x=min(t+MAX_HOLD-1,T-1);sell=float(c[x]);ptype='close'
                if not (np.isfinite(sell) and sell>0): continue
                ret=(sell/epx-1)*100-0.26908
                b=bench_ret(t,x,ptype)
                row[f'net_{rule}']=round(ret,2)
                row[f'ex_{rule}']=round(ret-b,2) if np.isfinite(b) else np.nan
                row[f'hold_{rule}']=int(x-t+1)
                row[f'exit_{rule}']=str(dates[x])
            rows.append(row);last_sig=t
        if (j+1)%1500==0: print('[scan]',j+1,len(rows),round(time.time()-t0,1),flush=True)
    df=pd.DataFrame(rows);df['year']=df.signal_date.astype(str).str[:4]
    df.to_parquet(OUT/'blind_events_v16b.parquet',index=False)
    summary={'n_events':len(df),'rules':{}}
    for rule in ('MA5','MA5_or_blowoff'):
        col=f'ex_{rule}';tr=df[df.year.between('2019','2022')];te=df[df.year.between('2023','2026')]
        summary['rules'][rule]={'n':int(df[col].notna().sum()),
          'net':stat(df[f'net_{rule}'],df.signal_date.astype(str).str[:7]),
          'excess':stat(df[col],df.signal_date.astype(str).str[:7]),
          'train_excess':stat(tr[col],tr.signal_date.astype(str).str[:7]),
          'test_excess':stat(te[col],te.signal_date.astype(str).str[:7]),
          'hold_median':round(float(df[f'hold_{rule}'].median()),1)}
    buckets=[]
    base='ex_MA5_or_blowoff'
    def bstat(name,sub):
        sub=sub[sub[base].notna()]
        if len(sub)==0:return
        tr=sub[sub.year.between('2019','2022')];te=sub[sub.year.between('2023','2026')]
        buckets.append({'dim':name[0],'bucket':name[1],'n':len(sub),
            'net_MA5':stat(sub['net_MA5'],sub.signal_date.astype(str).str[:7]),
            'ex_MA5':stat(sub['ex_MA5'],sub.signal_date.astype(str).str[:7]),
            'ex_blow':stat(sub[base],sub.signal_date.astype(str).str[:7]),
            'train_ex':stat(tr[base],tr.signal_date.astype(str).str[:7])['mean'] if len(tr) else None,
            'test_ex':stat(te[base],te.signal_date.astype(str).str[:7])['mean'] if len(te) else None})
    def buck(dim,col,bins,labels):
        s=df.dropna(subset=[col]).copy();s['_b']=pd.cut(s[col],bins=bins,labels=labels,include_lowest=True)
        for b in labels:bstat((dim,str(b)),s[s._b==b])
    buck('日涨幅','day_gain_pct',[-20,0,5,7,9.5,100],['<0','0~5%','5~7%','7~9.5%','≥9.5%'])
    buck('一浪涨幅','first_wave_peak_gain_pct',[30,50,100,9999],['30~50%','50~100%','≥100%'])
    buck('二浪回撤深度','wave2_depth_pct',[-30,-20,-15,-8,-3],['20~30%','15~20%','8~15%','3~8%'])
    buck('二浪天数','wave2_days',[3,7,15,30],['3~7天','7~15天','15~30天'])
    buck('突破量比','volume_ratio20',[0,1,2,3,100],['<1','1~2','2~3','≥3'])
    bstat(('收盘站上压力位','True'),df[df.close_above_level==True])
    bstat(('收盘站上压力位','False'),df[df.close_above_level==False])
    bstat(('站上MA20','True'),df[df.above_ma20==True])
    bstat(('站上MA20','False'),df[df.above_ma20==False])
    pd.DataFrame([{**{k:v for k,v in b.items() if k not in ('net_MA5','ex_MA5','ex_blow')},
                    'net_MA5_mean':b['net_MA5'].get('mean'),'ex_MA5_mean':b['ex_MA5'].get('mean'),
                    'ex_MA5_ci_lo':b['ex_MA5'].get('ci_lo'),'ex_MA5_ci_hi':b['ex_MA5'].get('ci_hi'),
                    'win_MA5':b['net_MA5'].get('win_pct'),
                    'ex_blow_mean':b['ex_blow'].get('mean'),'ex_blow_ci_lo':b['ex_blow'].get('ci_lo'),
                    'ex_blow_ci_hi':b['ex_blow'].get('ci_hi')} for b in buckets]).to_csv(OUT/'bucket_report.csv',index=False,encoding='utf-8-sig')
    summary['buckets']=buckets
    (OUT/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print('[done]',len(df),round(time.time()-t0,1),flush=True)
    for k,v in summary['rules'].items():
        print(k,'n',v['n'],'net',v['net']['mean'],'ex',v['excess']['mean'],'ci',v['excess']['ci_lo'],v['excess']['ci_hi'],
              'tr',v['train_excess']['mean'],'te',v['test_excess']['mean'],'hold',v['hold_median'])
    for c in ('002439','688489'):
        s=df[df.code==c]
        if len(s):print('case',c,s[['signal_date','first_wave_peak_date','first_wave_peak_gain_pct','wave2_depth_pct','wave2_days','day_gain_pct','close_above_level','net_MA5','ex_MA5','ex_MA5_or_blowoff']].to_string(index=False))
    return 0

if __name__=='__main__':
    raise SystemExit(main())
