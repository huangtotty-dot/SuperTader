# -*- coding: utf-8 -*-
"""弱势区防御子策略：如何挑“更硬核”的防御股（2026-12-27 研究）。

在既有 v1.10 结构上（core33 ∈ 避风港核心33；弱勢区 comp<40；T 日首次站上MA5；T+1开盘买；
单槽 20% 小预算；仅在 comp>=40 次日开盘清仓；不做破5日止损），比较不同选股排序/过滤规则：
  · 生产现状：ret1（当日涨幅）降序
  · 低波动：vol60 / vol20 升序
  · 高股息：PIT 股息率（东财分红公告日 PIT）降序
  · 低 beta / 浅回撤：beta60 升序、maxdd60 降序
  · 行业硬度：银行/煤炭/石油/电力/电信 > 交运/消费/家电 > 制造
  · 组合分：低波 + 高息 + 低beta + 行业硬度
同时检验硬核行业过滤 vs 全 core33；评估口径：
  · 事件级：弱勢区全部 core33 站上MA5 候选中，按规则每日选 Top1 的持有到 comp>=40 收益；
  · 单槽队列模拟：与生产一致（空仓才买、最多1只、comp>=40次日开盘卖、20%预算）。
全部特征只用截至 T 收盘数据（PIT）；分红按公告日 PIT；行业/池为当前快照（局限）。
"""
from __future__ import annotations
import json, csv, math
from pathlib import Path
from collections import defaultdict
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
SAFE = ROOT / "t_io" / "validation" / "safe_harbor" / "safe_harbor_20261205.json"
DIV_FP = ROOT / "t_io" / "cache" / "fundamental" / "eastmoney_dividend" / "raw_dividend.json"
IND_FP = ROOT / "t_io" / "rotation" / "industry_map.csv"
COMP_FP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
START, END = "2023-10-11", "2026-12-22"


def load_div():
    raw = json.loads(DIV_FP.read_text(encoding="utf-8"))
    by = defaultdict(list)
    for rows in raw.values():
        for r in rows:
            c = str(r.get("SECURITY_CODE") or "").zfill(6)
            nd = str(r.get("PLAN_NOTICE_DATE") or "")[:10]
            rd = str(r.get("REPORT_DATE") or "")[:10]
            try:
                y = float(r.get("DIVIDENT_RATIO"))
            except Exception:
                y = None
            if not (c and nd and y is not None and rd.endswith("12-31")):
                continue
            if r.get("ASSIGN_PROGRESS") == "取消分配":
                continue
            by[c].append((nd, rd, y * 100.0))
    for v in by.values():
        v.sort()
    return by


def pit_dy(by, code, date):
    best = None
    for nd, rd, y in by.get(code, ()):
        if nd > date:
            break
        if best is None or rd > best[0]:
            best = (rd, y)
    return best[1] if best else None


def tier_of(ind_name: str) -> int:
    s = str(ind_name or "")
    if any(k in s for k in ("银行", "煤", "石油", "油气", "电力", "公用事业", "燃气", "电信运营商")):
        return 0
    if any(k in s for k in ("交通", "航运", "港口", "铁路", "公路", "物流", "食品", "饮料",
                            "肉制品", "家电", "白色家电", "小家电")):
        return 1
    return 2


def main():
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]])
    codes = np.array([str(x) for x in z["codes"]])
    close = np.asarray(z["close"], dtype=float)
    openp = np.asarray(z["open"], dtype=float)
    amount = np.asarray(z["amount"], dtype=float)
    valid = np.isfinite(close).sum(axis=0) >= 10
    last_valid = np.nonzero(valid)[0][-1]
    dates = dates[: last_valid + 1]
    close = close[:, : last_valid + 1]
    openp = openp[:, : last_valid + 1]
    amount = amount[:, : last_valid + 1]
    di = {d: i for i, d in enumerate(dates)}
    si, ei = di[START], di[END]
    T = close.shape[1]
    ci = {str(c): i for i, c in enumerate(codes)}

    safe = json.loads(SAFE.read_text(encoding="utf-8"))
    core = [str(x["code"]) for x in safe["core"]]
    core_names = {str(x["code"]): x.get("name", "") for x in safe["core"]}
    core = [c for c in core if c in ci]
    rows = np.array([ci[c] for c in core], dtype=int)
    C = close[rows]; O = openp[rows]; A = amount[rows]
    N = len(core)
    # returns / mkt
    ret = np.full_like(C, np.nan); ret[:, 1:] = C[:, 1:] / C[:, :-1] - 1.0
    # market equal-weight daily return across all panel
    mkt = np.full(T, np.nan)
    for t in range(1, T):
        r = close[:, t] / close[:, t - 1] - 1.0
        r = r[np.isfinite(r)]
        if len(r) > 50:
            mkt[t] = r.mean()
    # rolling ma5
    ma5 = np.full_like(C, np.nan)
    for k in range(4, T):
        seg = C[:, k - 4:k + 1]
        ok = np.isfinite(seg).all(axis=1)
        ma5[ok, k] = seg[ok].mean(axis=1)
    prev_c = np.full_like(C, np.nan); prev_c[:, 1:] = C[:, :-1]
    prev_m = np.full_like(ma5, np.nan); prev_m[:, 1:] = ma5[:, :-1]
    reclaim = (C > ma5) & (prev_c < prev_m)
    # features arrays [N,T]
    vol20 = np.full_like(C, np.nan); vol60 = np.full_like(C, np.nan)
    beta60 = np.full_like(C, np.nan); corr60 = np.full_like(C, np.nan)
    maxdd60 = np.full_like(C, np.nan); amt20 = np.full_like(C, np.nan)
    for t in range(T):
        if t >= 20:
            w = ret[:, t - 19:t + 1]
            vol20[:, t] = np.nanstd(w, axis=1, ddof=1) * math.sqrt(252) * 100
            amt20[:, t] = np.nanmean(A[:, t - 19:t + 1], axis=1)
        if t >= 60:
            w = ret[:, t - 59:t + 1]
            vol60[:, t] = np.nanstd(w, axis=1, ddof=1) * math.sqrt(252) * 100
            mk = mkt[t - 59:t + 1]
            ok = np.isfinite(mk) & (np.nanstd(mk) > 0)
            if ok.sum() >= 30:
                x = mk[ok]; xm = x - x.mean(); xv = (xm ** 2).sum()
                for j in range(N):
                    y = w[j, ok]
                    m = np.isfinite(y)
                    if m.sum() >= 30:
                        yy = y[m]; xx = x[m]
                        if np.std(yy) > 0:
                            beta60[j, t] = np.cov(yy, xx)[0, 1] / np.var(xx, ddof=1)
                            corr60[j, t] = np.corrcoef(yy, xx)[0, 1]
            hi = np.nanmax(C[:, t - 59:t + 1], axis=1)
            maxdd60[:, t] = C[:, t] / hi - 1.0
    ret1 = np.full_like(C, np.nan); ret1[:, 1:] = C[:, 1:] / C[:, :-1] - 1.0
    ret5 = np.full_like(C, np.nan); ret5[:, 5:] = C[:, 5:] / C[:, :-5] - 1.0
    ret20 = np.full_like(C, np.nan); ret20[:, 20:] = C[:, 20:] / C[:, :-20] - 1.0
    ret60 = np.full_like(C, np.nan); ret60[:, 60:] = C[:, 60:] / C[:, :-60] - 1.0
    dy = np.full_like(C, np.nan)
    div_by = load_div()
    for t in range(si, ei + 1):
        d = dates[t]
        for j, c in enumerate(core):
            v = pit_dy(div_by, c, d)
            if v is not None:
                dy[j, t] = v
    # industry labels & tier
    indmap = {}
    for r in csv.DictReader(open(IND_FP, encoding="utf-8-sig")):
        indmap[str(r.get("代码") or "").strip().zfill(6)] = str(r.get("行业名称") or "").strip()
    tier = np.array([tier_of(indmap.get(c, "")) for c in core])
    print("core", len(core), "tiers counts", {k: int((tier == k).sum()) for k in (0, 1, 2)})
    for j, c in enumerate(core):
        print(c, core_names.get(c, ""), indmap.get(c, "?"), "tier", tier[j])

    comp_raw = json.loads(COMP_FP.read_text(encoding="utf-8"))
    comp = {str(k)[:10]: (v or {}).get("comp") for k, v in comp_raw.items() if isinstance(v, dict)}

    # ---- 事件表：弱勢日 core33 reclaim 候选，并计算持有到 comp>=40 次日开盘收益 ----
    events = []
    for t in range(si, ei):
        cv = comp.get(dates[t])
        if cv is None or float(cv) >= 40.0:
            continue
        for j, c in enumerate(core):
            if not reclaim[j, t]:
                continue
            if not (np.isfinite(O[j, t + 1]) and np.isfinite(ret1[j, t])):
                continue
            entry = O[j, t + 1]
            exit_px = None; exit_t = None
            for u in range(t + 1, ei + 1):
                cvu = comp.get(dates[u])
                if cvu is not None and float(cvu) >= 40.0 and u + 1 < T and np.isfinite(O[j, u + 1]):
                    exit_px = O[j, u + 1]; exit_t = u + 1; break
            if exit_px is None:
                # mark-to-market at END close
                exit_px = C[j, ei]; exit_t = ei
                marked = True
            else:
                marked = False
            events.append({
                "date": dates[t], "t": t, "code": c, "name": core_names.get(c, ""),
                "industry": indmap.get(c, ""), "tier": int(tier[j]),
                "ret1": float(ret1[j, t] * 100), "ret5": float(ret5[j, t] * 100),
                "ret20": float(ret20[j, t] * 100), "ret60": float(ret60[j, t] * 100),
                "vol20": float(vol20[j, t]), "vol60": float(vol60[j, t]),
                "beta60": float(beta60[j, t]), "corr60": float(corr60[j, t]),
                "maxdd60": float(maxdd60[j, t] * 100), "amt20": float(amt20[j, t] / 1e8),
                "dy": (float(dy[j, t]) if np.isfinite(dy[j, t]) else np.nan),
                "ret": float((exit_px / entry - 1.0) * 100), "marked": marked,
                "exit_t": exit_t,
            })
    ev = pd.DataFrame(events)
    print("\n=== events ===", len(ev), "days", ev.date.nunique(), "unique codes", ev.code.nunique(), "marked end", int(ev.marked.sum()))
    # 因子概况
    cols = ["ret1", "vol20", "vol60", "beta60", "corr60", "maxdd60", "dy", "amt20"]
    print(ev[cols].describe(percentiles=[.1, .25, .5, .75, .9]).round(2).to_string())
    # 因子与收益相关性（按日去均值? simple)
    print("\nreturn mean by tier:")
    print(ev.groupby("tier").agg(n=("ret", "size"), days=("date", "nunique"), mean=("ret", "mean"),
                                 median=("ret", "median"), win=("ret", lambda s: (s > 0).mean() * 100)).round(2).to_string())
    # 排名规则函数（给定当日候选子集 DataFrame, 返回选中的一行）
    def choose(day_df: pd.DataFrame, rule: str):
        x = day_df.copy()
        # 全局日期内横截面标准化（候选少时按值排）
        if rule == "prod_ret1": return x.sort_values(["ret1", "code"], ascending=[False, True]).iloc[0]
        if rule == "ret1_asc": return x.sort_values(["ret1", "code"], ascending=[True, True]).iloc[0]
        if rule == "lowvol60": return x.sort_values(["vol60", "code"], ascending=[True, True]).iloc[0]
        if rule == "lowvol20": return x.sort_values(["vol20", "code"], ascending=[True, True]).iloc[0]
        if rule == "highdy": return x.sort_values(["dy", "ret1", "code"], ascending=[False, False, True], na_position="last").iloc[0]
        if rule == "lowbeta": return x.sort_values(["beta60", "code"], ascending=[True, True]).iloc[0]
        if rule == "shallowdd": return x.sort_values(["maxdd60", "code"], ascending=[False, True]).iloc[0]
        if rule == "hardcore_tier": return x.sort_values(["tier", "vol60", "code"], ascending=[True, True, True]).iloc[0]
        if rule == "tier_ret1": return x.sort_values(["tier", "ret1", "code"], ascending=[True, False, True]).iloc[0]
        if rule == "combo_a":
            # 低波 + 高息 + 低beta + 行业硬度（值域近似标准化，除以横截面 MAD 太复杂→用固定方向加权排名）
            x["s"] = (-x["vol60"].rank(ascending=False, pct=True)
                      + x["dy"].fillna(x["dy"].min() if x["dy"].notna().any() else 0).rank(ascending=True, pct=True)
                      - x["beta60"].rank(ascending=False, pct=True)
                      - 0.5 * x["tier"].rank(ascending=False, pct=True))
            return x.sort_values(["s", "code"], ascending=[False, True]).iloc[0]
        if rule == "combo_b":
            # 硬核行业优先 + 低波 + 高息
            x["s"] = (-x["tier"] * 2.0 - x["vol60"].rank(ascending=False, pct=True)
                      + x["dy"].fillna(x["dy"].min() if x["dy"].notna().any() else 0).rank(ascending=True, pct=True))
            return x.sort_values(["s", "code"], ascending=[False, True]).iloc[0]
        if rule == "lowvol_dy_filter":
            # 先按行业硬核(0/1)筛，再低波
            y = x[x["tier"] <= 1]
            if y.empty: y = x
            return y.sort_values(["vol60", "code"]).iloc[0]
        return x.sort_values(["ret1", "code"], ascending=[False, True]).iloc[0]

    rules = ["prod_ret1", "ret1_asc", "lowvol60", "lowvol20", "highdy", "lowbeta", "shallowdd",
             "hardcore_tier", "tier_ret1", "combo_a", "combo_b", "lowvol_dy_filter"]
    # 规则评估 1：每日 Top1 事件（不模拟占用），同一持有到期收益
    print("\n=== 每日 Top1（事件口径，不扣费） ===")
    out1 = []
    for rule in rules:
        picks = []
        for d, g in ev.groupby("date"):
            r = choose(g, rule)
            picks.append(r)
        p = pd.DataFrame(picks)
        out1.append({"rule": rule, "n": len(p), "mean%": round(p.ret.mean(), 2), "median%": round(p.ret.median(), 2),
                     "win%": round((p.ret > 0).mean() * 100, 1), "tier0%": round((p.tier == 0).mean() * 100, 1),
                     "uniq": p.code.nunique(), "top": ",".join(f"{c}:{p[p.code==c].shape[0]}" for c in p.code.value_counts().head(3).index)})
    print(pd.DataFrame(out1).to_string(index=False))
    # 规则评估 2：单槽队列（与生产一致：空仓才买；comp>=40 卖出；20%预算）
    # 计算每个候选的退出日 exit_t；队列：按日期迭代，持仓期间跳过新信号；卖出日 open 后空仓起可买下一个信号日 > exit_t?
    # 买入日 t+1 open；卖出日 exit_t open 后空仓；下一信号日 t2 要求 t2 >= exit_t（若 t2=exit_t 则 comp[t2]>=40? exit_t是卖出执行日，comp[exit_t]可能非弱；一般弱信号日>=exit_t+1，这里严格做 t2>=exit_t）
    print("\n=== 单槽队列模拟（生产结构：空仓买入、T+1开盘、comp>=40次日开盘卖；费前收益/扣双边费估算） ===")
    # 为加速，给每个信号计算 ret_net 已含约 0.069% 双边? 使用实际费:买9.54bp+卖59.54bp=69.08bp
    FEE = 0.0006908
    for rule in rules:
        # 按日期排序逐日候选池
        by_date = {d: g for d, g in ev.groupby("date")}
        ordered = sorted(by_date.keys())
        trades = []
        free_t = si
        for d in ordered:
            t = by_date[d]["t"].iloc[0]
            if t < free_t:
                continue
            g = by_date[d]
            r = choose(g, rule)
            ret_net = ((1 + r.ret / 100.0) * (1 - FEE) - 1) * 100 if not r.marked else r.ret  # 若期末未卖按市值不计卖费? 简化都扣; marked也扣
            # 更精确：r.ret 是 open→open 价差；近似扣 fee
            trades.append({"buy_date": dates[int(t) + 1], "sell_date": dates[int(r.exit_t)],
                           "code": r.code, "name": r.name, "tier": int(r.tier),
                           "ret": r.ret, "ret_net": ((1 + r.ret / 100.0) * (1 - FEE) - 1) * 100,
                           "marked": bool(r.marked)})
            free_t = int(r.exit_t) + 0  # 卖出日执行后可再买下一信号日（至少 t2>=exit_t）
        tr = pd.DataFrame(trades)
        if tr.empty:
            print(rule, "no trades"); continue
        eq = 1.0
        for rv in tr.ret_net: eq *= (1 + 0.20 * rv / 100.0)
        print(f"{rule:18s} trades={len(tr):3d} win={ (tr.ret_net>0).mean()*100:5.1f}% mean={tr.ret_net.mean():+5.2f}% median={tr.ret_net.median():+5.2f}% sum={tr.ret_net.sum():+7.1f}% eq20={((eq-1)*100):+6.2f}% tier0={(tr.tier==0).mean()*100:4.1f}% top={tr.code.value_counts().head(4).to_dict()}")
    # 保存事件表供后续
    out = ROOT / "reports" / "sector_rotation_defense_hardcore_20261227"
    out.mkdir(parents=True, exist_ok=True)
    ev.to_csv(out / "events_core33_weak_reclaim.csv", index=False, encoding="utf-8-sig")
    print("\nout", out)


if __name__ == "__main__":
    main()
