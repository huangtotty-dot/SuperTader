# -*- coding: utf-8 -*-
"""扩展样本（2018-06~2026-12，8.5年）复核 + Top3板块内相对强势选股。

板块系统：申万一级（31个，含退市股，静态映射）。
输出：t_io/validation/sector_rotation_ma5_ext_20261226/ext_analysis.txt
"""
import glob, numpy as np, pandas as pd
OUT = 't_io/validation/sector_rotation_ma5_ext_20261226'
COLS = ['code','date','board','board_idx','t_idx','ret1','ret5','ret20','ret60','below_streak_prev',
        'dev5','dev20','dev60','ma20_slope20','dd60','vol20','vr5','vr20','amt_ratio','log_amt20',
        'gap','close_pos','range','rs5','rs20','rs60',
        'b_ret1','b_ret5','b_ret20','b_ret60','b_pct5','b_pct20','b_pct_bull','b_lu','b_reclaim_frac',
        'b_amt_share','b_rel5','b_rel20','b_n','mkt_pct5','mkt_pct20','mkt_ret1',
        'rank_ret1','pct_ret1','rank_ret5','pct_ret5','rank_ret20','pct_ret20','rank_ret60','pct_ret60',
        'rank_amt','pct_amt','pct_vr5','pct_dd60','pct_dev20','pct_dev60',
        'y_ma5_rt','y_ma5_days','y_trunc','y_entry_ok','y_next_gap','y_next_limit_up','y_fwd5','y_fwd20','y_fwd40']
files = sorted(glob.glob(f'{OUT}/events_sw/*.parquet'))
ev = pd.concat([pd.read_parquet(f, columns=COLS) for f in files], ignore_index=True)
ev['year'] = ev['date'].str[:4]
ev['era'] = np.where(ev['date'] <= '2020-12-31', 'E1_18-20',
             np.where(ev['date'] <= '2023-08-31', 'E2_21-23H1', 'E3_23H2-26'))
ev['launch'] = (ev['below_streak_prev'] >= 5) & (ev['dd60'] <= -15)
ev['trig'] = ev['launch'] & (ev['ret1'] >= 5) & (ev['b_ret1'] >= 2.0)
ev['tradable'] = ev['y_entry_ok'] & (~ev['y_trunc']) & (ev['y_next_limit_up'] < 0.5)
ev['trend'] = ((ev['y_ma5_rt'] >= 20) & (ev['y_ma5_days'] >= 5)).astype(np.float32)

bd = pd.read_parquet(f'{OUT}/board_daily_sw.parquet').sort_values(['board','date']).reset_index(drop=True)
bd['b_pct5_chg5'] = bd['b_pct5'] - bd.groupby('board')['b_pct5'].shift(5)
bd['b_ret5_chg5'] = bd['b_ret5'] - bd.groupby('board')['b_ret5'].shift(5)
el = bd[bd['n'] >= 20].copy()
def pct(col): return el.groupby('date')[col].rank(pct=True)
el['s_breakout2'] = 0.35*pct('b_ret1') + 0.25*(pct('b_pct5')-pct('b_pct20')) + 0.20*(1-pct('b_ret20')) + 0.20*pct('b_reclaim_frac')
el['s_breakout'] = 0.40*pct('b_ret1') + 0.30*(pct('b_pct5')-pct('b_pct20')) + 0.30*(1-pct('b_ret20'))
el['s_pct5chg'] = pct('b_pct5_chg5')
el['s_cold'] = 1 - pct('b_ret20')
el['s_hot'] = 0.30*pct('b_pct5') + 0.20*pct('b_ret5') + 0.15*pct('b_lu') + 0.15*pct('b_amt_share_chg20') + 0.10*pct('b_reclaim_frac') + 0.10*pct('b_pct20')
el['s_mom5'] = pct('b_ret5')
SCORES = ['s_breakout2','s_breakout','s_pct5chg','s_cold','s_hot','s_mom5']
for s in SCORES:
    el[f'rk_{s}'] = el.groupby('date')[s].rank(ascending=False, method='min')
ev = ev.merge(el[['date','board_idx'] + [f'rk_{s}' for s in SCORES]], on=['date','board_idx'], how='left')
print(f"SW events {len(ev)}  tradable {int(ev.tradable.sum())}  dates {ev.date.min()}..{ev.date.max()}", flush=True)
print(ev.groupby('era').size().to_string(), flush=True)

def cstat(x, clip=30):
    if len(x) < 20: return dict(n=len(x), rt=np.nan, med=np.nan, win=np.nan, trend=np.nan, t=np.nan)
    y = x.y_ma5_rt.clip(-clip, clip).values; N = len(y); mean = y.mean()
    ds = pd.Series(y - mean).groupby(x.date.values).sum().values
    se = np.sqrt((ds**2).sum() / N**2)
    return dict(n=N, rt=round(mean, 2), med=round(x.y_ma5_rt.median(), 2),
                win=round((x.y_ma5_rt > 0).mean()*100, 1), trend=round(x.trend.mean()*100, 2),
                t=round(mean/se, 2) if se > 0 else np.nan)

def rowstr(name, x):
    s = cstat(x); era = []
    for e in ['E1_18-20','E2_21-23H1','E3_23H2-26']:
        z = cstat(x[x.era == e]); era.append(f"{e[:2]} n{z['n']} rt{z['rt']:+.2f}(t{z['t']:+.1f})")
    return f"{name:34s} n={s['n']:6d} rt={s['rt']:+.2f} med={s['med']:+.2f} win={s['win']:4.1f} trend={s['trend']:4.2f} t={s['t']:+.2f} | " + ' | '.join(era)

T = ev[ev.tradable].copy()
print("\n===== A1. 扩展样本复核：核心规则 =====", flush=True)
for name, m in [
    ('all', pd.Series(True, index=T.index)),
    ('launch', T.launch),
    ('trig=launch&ret1>=5&b_ret1>=2', T.trig),
    ('trig & top3_breakout2', T.trig & (T.rk_s_breakout2 <= 3)),
    ('trig & top3_breakout', T.trig & (T.rk_s_breakout <= 3)),
    ('trig & top3_pct5chg', T.trig & (T.rk_s_pct5chg <= 3)),
    ('trig & top3_hot', T.trig & (T.rk_s_hot <= 3)),
    ('trig & top3_cold', T.trig & (T.rk_s_cold <= 3)),
    ('launch & top3_breakout2', T.launch & (T.rk_s_breakout2 <= 3)),
]:
    print(rowstr(name, T[m]), flush=True)

print("\n===== A2. 板块打分横截面（申万一级，按年/era） =====", flush=True)
# 板块前向收益
bd2 = el.sort_values(['board','date']).reset_index(drop=True)
for h in (5, 10, 20):
    prod = pd.Series(1.0, index=bd2.index)
    for k in range(1, h+1):
        prod = prod * (1 + bd2.groupby('board')['b_ret1'].shift(-k).fillna(0))
    bd2[f'fwd{h}'] = prod - 1
for s in SCORES:
    ics = {}; exc = {}
    for h in (5, 20):
        X = bd2.pivot(index='date', columns='board', values=s)
        Y = bd2.pivot(index='date', columns='board', values=f'fwd{h}')
        X = X[bd2.groupby('date')['n'].first() >= 20] if False else X
        ic = []; te = []
        for dt in X.index:
            x = X.loc[dt].values; y = Y.loc[dt].values
            m = np.isfinite(x) & np.isfinite(y)
            if m.sum() < 15: continue
            xx, yy = x[m], y[m]
            r1 = pd.Series(xx).rank().values; r2 = pd.Series(yy).rank().values
            ic.append(np.corrcoef(r1, r2)[0,1])
            top = np.argsort(-xx)[:3]; te.append(yy[top].mean() - yy.mean())
        ics[h] = np.nanmean(ic); exc[h] = np.nanmean(te) * 100
    # 按年拆 IC5 / exc5
    X5 = bd2.pivot(index='date', columns='board', values=s); Y5 = bd2.pivot(index='date', columns='board', values='fwd5')
    yr = []
    for y in ['2019','2020','2021','2022','2023','2024','2025','2026']:
        idx = [d for d in X5.index if d.startswith(y)]
        ic = []; te = []
        for dt in idx:
            x = X5.loc[dt].values; yv = Y5.loc[dt].values
            m = np.isfinite(x) & np.isfinite(yv)
            if m.sum() < 15: continue
            xx, yy = x[m], yv[m]
            ic.append(np.corrcoef(pd.Series(xx).rank(), pd.Series(yy).rank())[0,1])
            top = np.argsort(-xx)[:3]; te.append(yy[top].mean() - yy.mean())
        if ic: yr.append(f"{y}:IC{np.mean(ic):+.3f}/exc{np.mean(te)*100:+.2f}")
    print(f"{s:14s} IC5={ics[5]:+.3f} IC20={ics[20]:+.3f} top3exc5={exc[5]:+.3f}% top3exc20={exc[20]:+.3f}% | " + ' '.join(yr), flush=True)

print("\n===== A3. 第1步特征：扩展样本（launch，E1+E2 vs E3） =====", flush=True)
from scipy.stats import rankdata
L = T[T.launch].copy()
def auc_of(x, y):
    r = rankdata(x); n1 = float(y.sum()); n0 = float(len(y)-n1)
    return (r[y==1].sum() - n1*(n1+1)/2)/(n1*n0) if n1 and n0 else np.nan
for f in ['ret1','dev5','gap','b_ret1','b_pct5','b_pct20','b_pct_bull','mkt_pct20','ma20_slope20','dd60','vol20','range','log_amt20','pct_ret1','rs20','rs60']:
    out = []
    for lab, g in [('E1+E2', L[L.era != 'E3_23H2-26']), ('E3', L[L.era == 'E3_23H2-26'])]:
        x = g[f].values; y = g.trend.values; m = np.isfinite(x)
        out.append(auc_of(x[m], y[m]))
    print(f"{f:14s} auc_E1E2={out[0]:.3f} auc_E3={out[1]:.3f} diff={out[1]-out[0]:+.3f}", flush=True)

print("\n===== A4. 龙头/中军：扩展样本（按 era） =====", flush=True)
for base_name, base in [('ALL', T), ('trig', T[T.trig])]:
    print(f"--- {base_name} ---", flush=True)
    for name, m in [
        ('全部', pd.Series(True, index=base.index)),
        ('龙头_涨幅第1', base.rank_ret1 <= 1),
        ('龙头_涨幅前3', base.rank_ret1 <= 3),
        ('中军_额前20%', base.pct_amt >= 0.8),
        ('中军_额前10%', base.pct_amt >= 0.9),
        ('中军_额前3', base.rank_amt <= 3),
    ]:
        print(rowstr(name, base[m]), flush=True)

# ============ B. Top3 板块内相对强势选股 ============
print("\n===== B. Top3 板块内：相对强势选股 =====", flush=True)
T['rs_comp'] = (T.pct_ret20 + T.pct_ret60 + T.pct_dd60) / 3
T['rs_comp5'] = (T.pct_ret5 + T.pct_ret20 + T.pct_ret60 + T.pct_dd60) / 4
T['rs_comp_amt'] = (T.pct_ret20 + T.pct_ret60 + T.pct_dd60 + T.pct_amt) / 4
T['rs_comp5_amt'] = (T.pct_ret5 + T.pct_ret20 + T.pct_ret60 + T.pct_dd60 + T.pct_amt) / 5

SETS = {
  'S1_top3_all': T[(T.rk_s_breakout2 <= 3)],
  'S2_top3_launch': T[(T.rk_s_breakout2 <= 3) & T.launch],
  'S3_top3_trig': T[(T.rk_s_breakout2 <= 3) & T.trig],
}
for nm, ss in SETS.items():
    print(f"\n--- {nm}: n={len(ss)}  mean={ss.y_ma5_rt.clip(-30,30).mean():+.2f} med={ss.y_ma5_rt.median():+.2f} win={(ss.y_ma5_rt>0).mean()*100:.1f}% ---", flush=True)
    print(f"  yr: " + ' '.join(f"{y}:{len(g)}/{g.y_ma5_rt.clip(-30,30).mean():+.2f}" for y,g in ss.groupby('year')), flush=True)
    # 单变量五分位
    for f in ['pct_ret1','pct_ret5','pct_ret20','pct_ret60','pct_dd60','pct_dev20','pct_dev60','pct_amt','pct_vr5','rs5','rs20','rs60','rs_comp','rs_comp5','rs_comp_amt','rs_comp5_amt']:
        rtw = ss.y_ma5_rt.clip(-30, 30)
        q = pd.qcut(ss[f], 5, labels=False, duplicates='drop')
        g = rtw.groupby(q).mean()
        tr = ss.trend.groupby(q).mean()*100
        print(f"  {f:12s} q1..q5 rt: " + ' '.join(f"{v:+.2f}" for v in g.values) + " | trend: " + ' '.join(f"{v:.1f}" for v in tr.values), flush=True)
    # 标志组
    flags = {
        '龙头_涨幅第1': ss.rank_ret1 <= 1,
        '龙头_涨幅前3': ss.rank_ret1 <= 3,
        '涨幅前10%': ss.pct_ret1 >= 0.9,
        '中军_额前20%': ss.pct_amt >= 0.8,
        '中军_额前10%': ss.pct_amt >= 0.9,
        '强趋势20/60': (ss.pct_ret20 >= 0.7) & (ss.pct_ret60 >= 0.7),
        '强趋势+中军': (ss.pct_ret20 >= 0.7) & (ss.pct_ret60 >= 0.7) & (ss.pct_amt >= 0.8),
        '强趋势+中军+不追高': (ss.pct_ret20 >= 0.7) & (ss.pct_ret60 >= 0.7) & (ss.pct_amt >= 0.8) & (ss.pct_ret1 <= 0.8),
        '强趋势+不追高': (ss.pct_ret20 >= 0.7) & (ss.pct_ret60 >= 0.7) & (ss.pct_ret1 <= 0.8),
        '强趋势+近高点': (ss.pct_ret20 >= 0.7) & (ss.pct_ret60 >= 0.7) & (ss.pct_dd60 >= 0.7),
        '强趋势+额前20+近高': (ss.pct_ret20 >= 0.7) & (ss.pct_ret60 >= 0.7) & (ss.pct_amt >= 0.8) & (ss.pct_dd60 >= 0.7),
        '距高前20%': ss.pct_dd60 >= 0.8,
        '额前20+近高': (ss.pct_amt >= 0.8) & (ss.pct_dd60 >= 0.7),
        'rs_comp>=0.7': ss.rs_comp >= ss.rs_comp.quantile(0.7),
        'rs_comp_amt>=0.7': ss.rs_comp_amt >= ss.rs_comp_amt.quantile(0.7),
    }
    for k, m in flags.items():
        print(rowstr('  ' + k, ss[m]), flush=True)
    # 不可买率（未过滤 tradable 之前）另算
    raw = ev[ev.rk_s_breakout2 <= 3] if nm == 'S1_top3_all' else (ev[(ev.rk_s_breakout2 <= 3) & ev.launch] if nm == 'S2_top3_launch' else ev[(ev.rk_s_breakout2 <= 3) & ev.trig])
    print(f"  [unbuyable rate] all={raw.y_next_limit_up.mean()*100:.2f}%  pct_ret1>=0.9: {raw[raw.pct_ret1>=0.9].y_next_limit_up.mean()*100:.2f}%  pct_amt>=0.8: {raw[raw.pct_amt>=0.8].y_next_limit_up.mean()*100:.2f}%", flush=True)

T.to_parquet(f'{OUT}/events_sw_tradable_with_scores.parquet', index=False)
print("\nDONE", flush=True)
