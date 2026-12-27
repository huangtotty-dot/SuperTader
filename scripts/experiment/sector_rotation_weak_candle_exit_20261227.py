# -*- coding: utf-8 -*-
"""板块轮动主策略 · 「高开冲高回落/长上影阴线」走弱离场研究（2026-12-27）。

owner 思路：站上5日线买入后，若某日高开、全天回落没有像样反弹、收阴线伴长上影线，
视为「当强不强」走弱迹象 → 当日收盘确认，次日开盘卖出（与收盘破 MA5 取先触发者）。

口径：
  · 信号 = v1.11/v1.9 主策略 schedule（`schedule_weak_core33_lowvol20.json` 中 strategy!=defense_weak）；
  · 入场 = 信号次日开盘；基线 = 收盘 close<MA5 → 次日开盘卖；
  · 挑战 = 持仓日若出现弱势K线 → 次日开盘卖；未触发则沿用基线（先触发者优先）；
  · 费用：买 9.54bp / 卖 59.54bp；不改变其他规则；
  · 评估：事件级同信号配对（challenge−baseline），按 signal_date 聚簇 t；分年稳定性；保留负向。
"""
from __future__ import annotations
import json, math
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
SCHED = ROOT / ".agent_tmp" / "schedule_weak_core33_lowvol20.json"
OUT = ROOT / "reports" / "sector_rotation_weak_candle_exit_20261227"
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954


def load_panel():
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]])
    codes = np.array([str(x) for x in z["codes"]])
    op = np.asarray(z["open"], dtype=float); hi = np.asarray(z["high"], dtype=float)
    lo = np.asarray(z["low"], dtype=float); cl = np.asarray(z["close"], dtype=float)
    valid = np.isfinite(cl).sum(axis=0) >= 10
    last = np.nonzero(valid)[0][-1]
    dates = dates[:last + 1]; op = op[:, :last + 1]; hi = hi[:, :last + 1]
    lo = lo[:, :last + 1]; cl = cl[:, :last + 1]
    return dates, codes, op, hi, lo, cl


def main():
    dates, codes, op, hi, lo, cl = load_panel()
    T = len(dates)
    di = {d: i for i, d in enumerate(dates)}; ci = {str(c): i for i, c in enumerate(codes)}
    ma5 = np.full_like(cl, np.nan)
    for k in range(4, T):
        seg = cl[:, k - 4:k + 1]; ok = np.isfinite(seg).all(axis=1)
        ma5[ok, k] = seg[ok].mean(axis=1)

    sched = json.loads(SCHED.read_text(encoding="utf-8"))
    signals = []
    for ed, arr in (sched.get("buy_by_date") or {}).items():
        e = di.get(str(ed)[:10])
        if e is None:
            continue
        for s in arr:
            if s.get("strategy") == "defense_weak":
                continue
            c = str(s.get("code", "")).split("_")[0]
            if c not in ci or e <= 0:
                continue
            entry = op[ci[c], e]
            if not np.isfinite(entry) or entry <= 0:
                continue
            signals.append({"signal_date": dates[e - 1], "exec_date": dates[e], "e": e,
                            "code": c, "entry": float(entry), "row": ci[c]})
    print(f"main signals={len(signals)} range {signals[0]['signal_date']}~{signals[-1]['signal_date']} panel_end={dates[-1]}")

    def net_ret(entry, px):
        return (px * (1 - FEE_SELL) - entry * (1 + FEE_BUY)) / entry * 100.0

    # precompute baseline exit day (u = trigger day close, exit u+1 open) and per-day features cache
    base_cache = {}
    def baseline_exit(s):
        if s["code"] in base_cache and s["e"] in base_cache[s["code"]]:
            return base_cache.setdefault(s["code"], {})[s["e"]]
        j = s["row"]; e = s["e"]
        out = None
        for u in range(e, T - 1):
            if np.isfinite(cl[j, u]) and np.isfinite(ma5[j, u]) and cl[j, u] < ma5[j, u]:
                px = op[j, u + 1]
                if np.isfinite(px):
                    out = (u, u + 1, float(px), "ma5")
                    break
        if out is None:
            # 期末未触发：按最后有效收盘 MTM（与事件脚本基线一致）
            last_u = None
            for u in range(T - 1, e - 1, -1):
                if np.isfinite(cl[j, u]):
                    last_u = u; break
            if last_u is not None:
                out = (last_u, last_u, float(cl[j, last_u]), "mtm_end")
        base_cache.setdefault(s["code"], {})[s["e"]] = out
        return out

    # K-line weakness features at day u
    def weak_feature(j, u, p):
        if u <= 0 or u >= T:
            return None
        o, h, l, c = op[j, u], hi[j, u], lo[j, u], cl[j, u]
        pc = cl[j, u - 1]
        if not (np.isfinite(o) and np.isfinite(h) and np.isfinite(l) and np.isfinite(c) and np.isfinite(pc) and pc > 0):
            return None
        rng = h - l
        if rng <= 0:
            return None
        gap = (o / pc - 1.0) * 100.0
        body = abs(o - c)
        upper = h - max(o, c)
        lower = min(o, c) - l
        close_pos = (c - l) / rng
        upper_ratio = upper / rng
        body_ratio = body / rng
        upper_body = (upper / body) if body > 0 else (1e9 if upper > 0 else 0.0)
        rng_pct = rng / pc * 100.0
        upper_pct = upper / pc * 100.0
        if not (gap >= p["gap_min"] and c < o and close_pos <= p["close_pos_max"]):
            return None
        if p.get("range_pct_min") and rng_pct < p["range_pct_min"]:
            return None
        if p.get("require_below_prev") and not (c < pc):
            return None
        if p.get("require_upper"):
            if not (h > o):
                return None
            if upper_ratio < p["upper_ratio_min"]:
                return None
            if upper_body < p["upper_body_min"]:
                return None
            if upper_pct < p["upper_pct_min"]:
                return None
        return {"gap": gap, "range_pct": rng_pct, "close_pos": close_pos,
                "upper_ratio": upper_ratio, "upper_body": upper_body, "upper_pct": upper_pct,
                "bearish": c < o, "below_prev": c < pc}

    def get_trigger(s, p):
        """返回 (u, next_open, feature)，在基线触发日（含）之前/同等最早触发。"""
        j = s["row"]; e = s["e"]
        bex = baseline_exit(s)
        if bex is None:
            return None, bex
        base_u, base_ex_u, base_px, base_reason = bex
        # 允许在 entry day e 到 base_u（含）之间寻找；触发后次日开盘必须存在
        for u in range(e, base_u + 1):
            if u + 1 >= T:
                continue
            px = op[j, u + 1]
            if not np.isfinite(px):
                continue
            feat = weak_feature(j, u, p)
            if feat:
                return (u, float(px), feat), bex
        return None, bex

    def evaluate(p):
        rows = []
        for s in signals:
            bex = baseline_exit(s)
            if bex is None:
                continue
            base_u, base_ex_u, base_px, base_reason = bex
            base_net = net_ret(s["entry"], base_px)
            trg, _ = get_trigger(s, p)
            if trg and trg[0] < base_u:
                u, px, feat = trg
                net = net_ret(s["entry"], px)
                triggered = True; exit_u = u + 1; reason = "weak_candle"
            else:
                net = base_net; exit_u = base_ex_u; reason = base_reason; triggered = False
                feat = (trg[2] if trg else None)
            rows.append({
                "signal_date": s["signal_date"], "exec_date": s["exec_date"], "code": s["code"],
                "entry": s["entry"], "base_net": base_net, "net": net,
                "diff": net - base_net, "triggered": triggered, "trigger_u": (trg[0] if trg else None),
                "trigger_date": (dates[trg[0]] if trg else None),
                "exit_date": (dates[exit_u] if 0 <= exit_u < T else None),
                "base_exit_date": dates[base_ex_u] if 0 <= base_ex_u < T else None,
                "held_base": base_ex_u - s["e"], "held_chal": exit_u - s["e"],
                "base_reason": base_reason,
                "gap": feat["gap"] if feat else None,
                "upper_ratio": feat["upper_ratio"] if feat else None,
                "upper_body": feat["upper_body"] if feat else None,
                "upper_pct": feat["upper_pct"] if feat else None,
                "close_pos": feat["close_pos"] if feat else None,
                "range_pct": feat["range_pct"] if feat else None,
            })
        return pd.DataFrame(rows)

    def cluster_t(df, col):
        y = df[col].values; n = len(y)
        if n == 0: return np.nan
        res = pd.Series(y - y.mean())
        se = math.sqrt((res.groupby(df.signal_date.values).sum() ** 2).sum()) / n
        return float(y.mean() / se) if se > 0 else np.nan

    def summarize(name, p):
        df = evaluate(p)
        trg = df[df.triggered]
        base_all = df.base_net
        diff = df["diff"]
        # 触发子样本：基线与挑战者
        trg_base = trg.base_net if len(trg) else pd.Series(dtype=float)
        trg_net = trg.net if len(trg) else pd.Series(dtype=float)
        out = {
            "rule": name, "n": len(df), "trig_n": int(len(trg)),
            "trig_pct": round(len(trg) / len(df) * 100, 1) if len(df) else 0,
            "base_mean": round(base_all.mean(), 3), "base_med": round(base_all.median(), 3),
            "base_win": round((base_all > 0).mean() * 100, 1),
            "chal_mean": round(df.net.mean(), 3), "chal_med": round(df.net.median(), 3),
            "chal_win": round((df.net > 0).mean() * 100, 1),
            "diff_mean": round(diff.mean(), 3), "diff_med": round(diff.median(), 3),
            "diff_t": round(cluster_t(df, "diff"), 2),
            "improved_n": int((diff > 1e-9).sum()), "worsened_n": int((diff < -1e-9).sum()),
            "equal_n": int((diff.abs() <= 1e-9).sum()),
            "trig_base_mean": round(trg_base.mean(), 3) if len(trg) else None,
            "trig_chal_mean": round(trg_net.mean(), 3) if len(trg) else None,
            "trig_diff_mean": round((trg_net - trg_base).mean(), 3) if len(trg) else None,
            "trig_base_win": round((trg_base > 0).mean() * 100, 1) if len(trg) else None,
            "trig_chal_win": round((trg_net > 0).mean() * 100, 1) if len(trg) else None,
            "trig_helped_n": int((trg_net > trg_base + 1e-9).sum()) if len(trg) else None,
            "trig_hurt_n": int((trg_net < trg_base - 1e-9).sum()) if len(trg) else None,
            "max_diff": round(diff.max(), 2), "min_diff": round(diff.min(), 2),
            "base_held": round(df.held_base.mean(), 2),
            "chal_held": round(df.held_chal.mean(), 2),
        }
        by_year = {}
        for y in ("2018","2019","2020","2021","2022","2023","2024","2025","2026"):
            m = df.signal_date.str.startswith(y)
            if m.sum():
                by_year[y] = (round(df.loc[m, "base_net"].mean(), 2),
                              round(df.loc[m, "chal_mean" if "chal_mean" in df else "net"].mean(), 2),
                              round(df.loc[m, "diff"].mean(), 2), int(df.loc[m, "triggered"].sum()))
        return out, df, by_year

    # 基线 & 候选定义（避免只看单一阈值）：核心=高开+阴线+长上影+收在下沿
    rules = {}
    rules["base_ma5"] = None
    # 主候选：严格长上影+下沿收盘
    rules["A_gap0.3_shadow_ratio25_body50_pct0.5_pos30"] = dict(
        gap_min=0.3, close_pos_max=0.30, require_upper=True,
        upper_ratio_min=0.25, upper_body_min=0.5, upper_pct_min=0.5, range_pct_min=1.0)
    # 放宽/收紧敏感性
    for gm in (0.0, 0.5, 1.0):
        rules[f"gap{gm}_shadow25_body50_pct0.5_pos30"] = dict(
            gap_min=gm, close_pos_max=0.30, require_upper=True,
            upper_ratio_min=0.25, upper_body_min=0.5, upper_pct_min=0.5, range_pct_min=1.0)
    for ur in (0.20, 0.30, 0.40):
        rules[f"gap0.3_shadowR{ur}_body50_pct0.5_pos30"] = dict(
            gap_min=0.3, close_pos_max=0.30, require_upper=True,
            upper_ratio_min=ur, upper_body_min=0.5, upper_pct_min=0.5, range_pct_min=1.0)
    for ub in (0.3, 1.0, 1.5):
        rules[f"gap0.3_shadowR25_bodyB{ub}_pct0.5_pos30"] = dict(
            gap_min=0.3, close_pos_max=0.30, require_upper=True,
            upper_ratio_min=0.25, upper_body_min=ub, upper_pct_min=0.5, range_pct_min=1.0)
    for cp in (0.20, 0.25, 0.35, 0.40):
        rules[f"gap0.3_shadowR25_body50_pct0.5_pos{cp}"] = dict(
            gap_min=0.3, close_pos_max=cp, require_upper=True,
            upper_ratio_min=0.25, upper_body_min=0.5, upper_pct_min=0.5, range_pct_min=1.0)
    for up in (0.0, 1.0, 1.5):
        rules[f"gap0.3_shadowR25_body50_pct{up}_pos30"] = dict(
            gap_min=0.3, close_pos_max=0.30, require_upper=True,
            upper_ratio_min=0.25, upper_body_min=0.5, upper_pct_min=up, range_pct_min=1.0)
    # 无上影线约束：只要高开低走收阴、收在下沿（捕捉 open=high 单边回落）
    rules["B_gap0.3_fade_pos30_noShadowReq"] = dict(
        gap_min=0.3, close_pos_max=0.30, require_upper=False, range_pct_min=1.0)
    rules["B_gap0.5_fade_pos30_noShadowReq"] = dict(
        gap_min=0.5, close_pos_max=0.30, require_upper=False, range_pct_min=1.0)
    rules["B_gap0.5_fade_pos25_belowPrev"] = dict(
        gap_min=0.5, close_pos_max=0.25, require_upper=False, range_pct_min=1.0,
        require_below_prev=True)
    # 宽口径：高开+阴线+长上影（不要求 close_pos，不要求 range）
    rules["C_gap0.3_shadowR25_body50_pct0.5_noPos"] = dict(
        gap_min=0.3, close_pos_max=1.0, require_upper=True,
        upper_ratio_min=0.25, upper_body_min=0.5, upper_pct_min=0.5, range_pct_min=0.0)

    OUT.mkdir(parents=True, exist_ok=True)
    summaries = []; details = {}
    for name, p in rules.items():
        if name == "base_ma5":
            df = evaluate(dict(gap_min=999, close_pos_max=0, require_upper=False))
            out = {"rule": "base_ma5", "n": len(df), "trig_n": 0, "trig_pct": 0,
                   "base_mean": round(df.base_net.mean(),3), "base_med": round(df.base_net.median(),3),
                   "base_win": round((df.base_net>0).mean()*100,1),
                   "chal_mean": round(df.net.mean(),3), "chal_med": round(df.net.median(),3),
                   "chal_win": round((df.net>0).mean()*100,1),
                   "diff_mean": 0.0, "diff_med": 0.0, "diff_t": None,
                   "improved_n":0,"worsened_n":0,"equal_n":len(df),
                   "base_held": round(df.held_base.mean(),2), "chal_held": round(df.held_base.mean(),2)}
            summaries.append(out); details[name]=(df,{})
            continue
        out, df, by_year = summarize(name, p)
        summaries.append(out); details[name]=(df, by_year)
    sdf = pd.DataFrame(summaries)
    # 打印排名（按 paired diff_mean）
    sdf = sdf.sort_values("diff_mean", ascending=False)
    pd.set_option("display.width", 240)
    cols = ["rule","n","trig_n","trig_pct","base_mean","base_med","chal_mean","chal_med",
            "diff_mean","diff_med","diff_t","improved_n","worsened_n","equal_n",
            "trig_base_mean","trig_chal_mean","trig_base_win","trig_chal_win",
            "trig_helped_n","trig_hurt_n","max_diff","min_diff","base_held","chal_held"]
    print(sdf[cols].round(2).to_string(index=False))
    sdf.to_csv(OUT / "weak_candle_rules_summary.csv", index=False, encoding="utf-8-sig")

    # 核心规则年度稳定性 + 触发样本明细
    core_name = "A_gap0.3_shadow_ratio25_body50_pct0.5_pos30"
    # 兼容名字
    if core_name not in details:
        core_name = next(k for k in details if k.startswith("A_"))
    df_core, by_core = details[core_name]
    print(f"\n=== {core_name} 触发样本明细 ===")
    trg = df_core[df_core.triggered].copy()
    print(trg[["signal_date","exec_date","code","entry","trigger_date","exit_date","base_exit_date",
               "base_net","net","diff","gap","upper_ratio","upper_body","upper_pct","close_pos","range_pct"]].round(2).to_string(index=False))
    print("\n年度稳定性:")
    for y, v in sorted(by_core.items()):
        print(f"  {y}: base_mean={v[0]:+.2f} chal_mean={v[1]:+.2f} diff={v[2]:+.2f} trig_n={v[3]}")
    df_core.to_csv(OUT / "weak_candle_core_events.csv", index=False, encoding="utf-8-sig")
    # 保存所有规则简表与核心触发样本
    print("\nout", OUT)


if __name__ == "__main__":
    main()
