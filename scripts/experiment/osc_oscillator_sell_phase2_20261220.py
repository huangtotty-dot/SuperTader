# -*- coding: utf-8 -*-
"""OSC 卖侧双假设 · 阶段二冻结复核（2026-12-20）。

只复核两条第一轮产出的假设，不新增阈值搜索：
  H-A：D+1 早盘卖出时点（09:35/10:00 固定基准 vs 现行 A；含 30 分钟缓存扩样复核）
  H-B：冻结的 5 分钟超买衰竭状态（BIAS6>=2、BIAS12>=3/2、CCI14>=200、CCI20>=150、
       RSI12>=70、BB %B>=1.05、BB z>=2.0）相对 A、固定早卖、以及 10:00 前叠加固定早卖。
边界：只读生产账本/本地缓存，只写 t_io/validation/osc_oscillator_sell_phase2_20261220/。
"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 复用第一轮数据/指标实现（加载为模块，不重复造轮子）
_spec = importlib.util.spec_from_file_location(
    "osc_osc_mining_stage1", ROOT / "scripts" / "experiment" / "osc_oscillator_sell_mining_20261220.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

OUT = ROOT / "t_io" / "validation" / "osc_oscillator_sell_phase2_20261220"
COST = M.COST
FROZEN = [
    ("bias6_ge2_turn", "bias6", "ge_turn", 2.0),
    ("bias12_ge3_turn", "bias12", "ge_turn", 3.0),
    ("bias12_ge2_turn", "bias12", "ge_turn", 2.0),
    ("cci14_ge200_turn", "cci14", "ge_turn", 200.0),
    ("cci20_ge150_turn", "cci20", "ge_turn", 150.0),
    ("rsi12_ge70_turn", "rsi12", "ge_turn", 70.0),
    ("bb_pctb_ge1.05_turn", "bb_pctb", "ge_turn", 1.05),
    ("bb_z_ge2.0_turn", "bb_z", "ge_turn", 2.0),
    ("kdj_j_ge100_turn", "kdj_j", "ge_turn", 100.0),
]


def bar_open(df, day, hhmm):
    if df is None:
        return None
    m = df[df["time"] == f"{day} {hhmm}"]
    return float(m.iloc[0]["open"]) if len(m) else None


def bar_field(df, day, hhmm, field):
    if df is None:
        return None
    m = df[df["time"] == f"{day} {hhmm}"]
    return float(m.iloc[0][field]) if len(m) else None


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    cal = M.calendar_days()
    raw_trades, invalid_fields = M.load_trades()
    valid, invalid_cov, ev, by_code = M.build_events(raw_trades, cal)
    valid = sorted(valid, key=lambda r: (r["entry_date"], r["code"]))
    key_to_new = {(tr["code"], tr["entry_date"]): i for i, tr in enumerate(valid)}
    ev["trade_id"] = [key_to_new[(c, e)] for c, e in zip(ev["code"], ev["entry_date"])]
    ev = ev.sort_values(["trade_id", "seq"]).reset_index(drop=True)
    trades = valid
    cal_idx = {d: i for i, d in enumerate(cal)}
    n = len(trades)

    fixed_early_nets = []
    for tr in trades:
        di = cal_idx.get(tr["entry_date"])
        if tr["reason"] == "pop_sell" or di is None or di + 1 >= len(cal):
            fixed_early_nets.append(tr["a_net"])
            continue
        px = bar_open(by_code.get(tr["code"]), cal[di + 1], "10:05")
        fixed_early_nets.append((px / tr["entry_price"] - 1 - COST) if px else tr["a_net"])
    fixed_early_mean = float(np.mean([100.0 * (net - tr["a_net"])
                                      for net, tr in zip(fixed_early_nets, trades)]))

    # 冻结状态的逐事件首次触发 -> 交易级结果
    def eval_frozen(col, op, thr):
        rule = {"name": f"{col}_ge{thr}_turn", "family": "frozen", "conds": [
            {"col": col, "op": op, "thr": float(thr)}],
            "profit_min": None, "peak_min": None, "window": None}
        m, details = M.eval_rule(ev, trades, rule)
        # discovery / validation
        disc_ids = [i for i, tr in enumerate(trades) if tr["entry_date"] < "2026-11-04"]
        val_ids = [i for i, tr in enumerate(trades) if tr["entry_date"] >= "2026-11-04"]
        def sub(ids):
            dets = {(d["code"], d["entry_date"]): d for d in details}
            ds, ch = [], []
            for i in ids:
                d = dets.get((trades[i]["code"], trades[i]["entry_date"]))
                if d:
                    ds.append(d["delta_pp"]); ch.append(True)
                else:
                    ds.append(0.0); ch.append(False)
            return M.metrics_for(ds, [trades[i] for i in ids], ch)
        md, mv = sub(disc_ids), sub(val_ids)
        # 事件级按 trade 聚合 fwd3/fwd6
        mask = np.ones(len(ev), dtype=bool)
        for c in rule["conds"]:
            mask &= M._cond_mask(ev, c)
        subev = ev.loc[mask]
        fwd3_trade = subev.dropna(subset=["fwd3"]).groupby("trade_id")["fwd3"].mean()
        fwd6_trade = subev.dropna(subset=["fwd6"]).groupby("trade_id")["fwd6"].mean()
        ev_stat = {
            "events": int(len(subev)), "trades": int(subev["trade_id"].nunique()),
            "fwd3_mean_pct": float(subev["fwd3"].mean()) * 100 if subev["fwd3"].notna().any() else None,
            "fwd6_mean_pct": float(subev["fwd6"].mean()) * 100 if subev["fwd6"].notna().any() else None,
            "fwd3_neg_rate": float((subev["fwd3"].dropna() < 0).mean()) if subev["fwd3"].notna().any() else None,
            "trade_fwd3_mean_pct": (float(fwd3_trade.mean()) * 100 if len(fwd3_trade) else None),
            "trade_fwd3_t": M.tstat((fwd3_trade * 100).tolist()),
        }
        # 压力测试 + 10:00 前叠加固定早卖
        ds = [float(x["delta_pp"]) for x in details]
        vals = sorted(ds, reverse=True)
        total = sum(ds)
        by_key = {(x["code"], x["entry_date"]): x for x in details}
        ov_d, ov_ch = [], []
        for i, tr in enumerate(trades):
            d = by_key.get((tr["code"], tr["entry_date"]))
            di = cal_idx.get(tr["entry_date"])
            pre10 = False
            if d and di is not None and di + 1 < len(cal):
                nd = cal[di + 1]
                pre10 = (d["signal_time"][:10] == nd and d["signal_time"][11:16] < "10:00")
            if pre10:
                ov_d.append(100.0 * (d["next_net"] - fixed_early_nets[i]))
                ov_ch.append(True)
            else:
                ov_d.append(0.0)
                ov_ch.append(False)
        ovm = M.metrics_for(ov_d, trades, ov_ch)
        return {"rule": rule["name"], "col": col, "thr": thr,
                "all": m, "discovery": md, "validation": mv,
                "changed_details": details, "event": ev_stat,
                "stress": {
                    "changed_mean_pp": float(np.mean(ds)) if ds else None,
                    "remove_top3_mean_pp": (total - sum(vals[:3])) / n if n else None,
                    "remove_top5_mean_pp": (total - sum(vals[:5])) / n if n else None,
                    "standalone_vs_fixed_early_pp": m["delta_mean_pp"] - fixed_early_mean,
                    "overlay_pre10_vs_fixed_early": ovm,
                }}

    hb = [eval_frozen(c, op, th) for _, c, op, th in FROZEN]

    # H-A：D+1 早盘卖点的原因/分组拆解（5min严格样本）
    def reason_breakdown():
        out = {}
        for kind, label in (
            ("all_d1_after0935", "D1_0935_open"),
            ("all_d1_after0955", "D1_0955_open"),
            ("keep_pop_d1_at1000", "keep_pop_D1_1000"),
        ):
            rows = []
            for tr in trades:
                di = cal_idx[tr["entry_date"]]
                pop = tr["reason"] == "pop_sell"
                px = None
                if kind == "all_d1_after0935":
                    px = bar_open(by_code.get(tr["code"]), cal[di + 1], "09:40")
                elif kind == "all_d1_after0955":
                    px = bar_open(by_code.get(tr["code"]), cal[di + 1], "10:00")
                elif kind == "keep_pop_d1_at1000" and not pop:
                    px = bar_open(by_code.get(tr["code"]), cal[di + 1], "10:05")
                if px is None:
                    d = 0.0
                else:
                    d = 100.0 * ((px / tr["entry_price"] - 1 - COST) - tr["a_net"])
                rows.append({"reason": tr["reason"], "delta_pp": d,
                             "entry_date": tr["entry_date"], "exit_date": tr["exit_date"],
                             "code": tr["code"], "entry_price": tr["entry_price"]})
            groups = {}
            for key in ("all", "pop_sell", "horizon_expired", "sl5_deep"):
                sub = rows if key == "all" else [r for r in rows if r["reason"] == key]
                vals = [r["delta_pp"] for r in sub]
                groups[key] = {"n": len(vals),
                               "mean_pp": float(np.mean(vals)) if vals else None,
                               "median_pp": float(np.median(vals)) if vals else None,
                               "min_pp": float(min(vals)) if vals else None,
                               "max_pp": float(max(vals)) if vals else None}
            out[label] = groups
        return out

    ha_groups = reason_breakdown()

    # H-A：30分钟缓存扩样复核（60/61 可覆盖；按 30min bar 10:00 close 定价）
    def load_30m(code):
        fp = M.MINS_DIR / f"{code}{M.suffix(code)}_30min.json"
        if not fp.exists():
            return None
        raw = M.read_json(fp, {}) or {}
        rows = []
        for x in raw.get("rows") or []:
            try:
                t = str(x.get("time") or "")[:16]
                o, hi, lo, cl = (float(x[k]) for k in ("open", "high", "low", "close"))
            except Exception:
                continue
            if len(t) == 16:
                rows.append({"time": t, "open": o, "high": hi, "low": lo, "close": cl})
        return rows
    ha30 = {"valid": 0, "invalid": [], "variants": {}}
    cache30 = {}
    rows30 = []
    for tr in raw_trades:
        code = tr["code"]
        if code not in cache30:
            cache30[code] = load_30m(code)
        df = cache30[code]
        di = cal_idx.get(tr["entry_date"])
        if df is None or di is None or di + 1 >= len(cal):
            ha30["invalid"].append({"code": code, "reason": "no_30m_or_calendar"})
            continue
        day = cal[di + 1]
        bar = next((r for r in df if r["time"] == f"{day} 10:00"), None)
        if bar is None:
            ha30["invalid"].append({"code": code, "reason": "missing_30m_1000"})
            continue
        rows30.append((tr, bar))
    ha30["valid"] = len(rows30)
    for label, keep_pop in (("sell_all_d1_1000_30m", False), ("keep_pop_nonpop_d1_1000_30m", True)):
        ds, ch = [], []
        for tr, bar in rows30:
            if keep_pop and tr["reason"] == "pop_sell":
                ds.append(0.0); ch.append(False); continue
            px = float(bar["close"])
            d = 100.0 * ((px / tr["entry_price"] - 1 - COST) - tr["a_net"])
            ds.append(d); ch.append(True)
        ha30["variants"][label] = M.metrics_for(
            ds, [x[0] for x in rows30], ch)

    # 现有生产前向 shadow A/B/C（12-07..12-18）作为独立时间窗参考
    shadow_fp = ROOT / "t_io" / "validation" / "osc_exit_high" / "shadow" / "shadow_summary.json"
    shadow = M.read_json(shadow_fp, {}) or {}

    payload = {
        "schema": "osc-oscillator-sell-phase2.v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sample": {"closed_structured": len(raw_trades), "valid_5min": n,
                   "invalid_coverage": len(invalid_cov), "events": int(len(ev)),
                   "reasons": dict(Counter(tr["reason"] for tr in trades))},
        "H_A_early_sell": {
            "groups_5min": ha_groups,
            "expand_30m": ha30,
            "existing_forward_shadow_1207_1218": {
                "window": shadow.get("window_start"),
                "positions": shadow.get("positions"),
                "arms": shadow.get("arms"),
                "paired": shadow.get("paired"),
                "progress": shadow.get("progress"),
            },
        },
        "H_B_frozen_oscillators": hb,
        "notes": [
            "阶段二不新增阈值搜索，只复核第一轮筛出的两类假设。",
            "H-B 的 event.fwd3/fwd6 为事件棒级；trade_fwd3_* 为按持仓交易聚合后的均值，避免事件重复计权。",
            "所有对照均包含固定早卖基准与10:00前叠加；无生产代码/参数修改。",
        ],
    }
    (OUT / "summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                                                   default=str), encoding="utf-8")
    lines = ["# OSC 卖侧双假设 · 阶段二冻结复核（2026-12-20）", "",
             f"- 样本：5分钟全覆盖 {n}/61 笔；30分钟扩样有效 {ha30['valid']}/61 笔",
             f"- 原因：{dict(Counter(tr['reason'] for tr in trades))}",
             "", "## H-A：D+1 早盘卖出时点（5min 分组）", ""]
    for kind, groups in ha_groups.items():
        lines.append(f"- **{kind}**")
        for g, s in groups.items():
            if s["n"]:
                lines.append(f"  - {g}: n={s['n']} mean={s['mean_pp']:+.3f}pp "
                             f"median={s['median_pp']:+.3f}pp min={s['min_pp']:+.2f}pp")
    lines += ["", "### 30分钟缓存扩样（含5分钟缺失交易）", ""]
    for k, m in ha30["variants"].items():
        lines.append(f"- `{k}`: n={m['changed_n']} mean={m['delta_mean_pp']:+.3f}pp "
                     f"median={m['delta_median_pp']:+.3f}pp min={m['delta_min_pp']:+.2f}pp "
                     f"cluster_t={None if m['cluster_t'] is None else round(m['cluster_t'],2)} "
                     f"20bp={m['delta20bp_mean_pp']:+.3f}pp")
    lines += ["", "### 生产前向影子（12-07 起，当前 10 结算）", "",
              f"- `{json.dumps(payload['H_A_early_sell']['existing_forward_shadow_1207_1218'], ensure_ascii=False)}`",
              "", "## H-B：冻结的超买衰竭状态（不新增阈值）", ""]
    for r in hb:
        a, d, v = r["all"], r["discovery"], r["validation"]
        e = r["event"]
        st = r["stress"]
        ov = st["overlay_pre10_vs_fixed_early"]
        lines.append(
            f"- `{r['rule']}`: events={e['events']}/trades={e['trades']} "
            f"fwd3={e['fwd3_mean_pct']}%/trade_fwd3={e['trade_fwd3_mean_pct']}%(t={e['trade_fwd3_t']}) | "
            f"changed={a['changed_n']} all={a['delta_mean_pp']:+.3f}pp "
            f"cluster_t={None if a['cluster_t'] is None else round(a['cluster_t'],2)} "
            f"min={a['delta_min_pp']:+.2f}pp | disc={d['delta_mean_pp']:+.3f}pp(n={d['changed_n']}) "
            f"val={v['delta_mean_pp']:+.3f}pp(n={v['changed_n']}) | "
            f"vs_fixed_early={st['standalone_vs_fixed_early_pp']:+.3f}pp "
            f"overlay={ov.get('delta_mean_pp')}pp(n={ov.get('changed_n')}) "
            f"rm_top3={st['remove_top3_mean_pp']:+.3f}pp")
    lines += ["", "> 阶段二结果只用于决定是否进入独立前向影子/预注册；不得直接上线。"]
    (OUT / "decision.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("done %.1fs -> %s" % (time.time() - t0, OUT))
    print(json.dumps({"sample": payload["sample"], "ha30": ha30["valid"]},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
