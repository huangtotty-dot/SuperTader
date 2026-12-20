# -*- coding: utf-8 -*-
"""OSC 卖侧震荡指标 · 多周期（5/10/15/30/60 分钟）追加研究（2026-12-20）。

问题：改变震荡指标的时间周期，是否改变第一轮结论？
方法：从同一份 5 分钟缓存按交易日会话重采样 10/15/30/60 分钟棒（剔除 09:30 集合竞价孤行），
      在同一 53 笔有效闭合交易上计算同样指标族、同一冻结状态与同一批基础触发规则；
      信号在周期棒收盘形成、下一根周期棒 open 记反事实成交，未触发回退 A；
      固定时间基准（D+1 10:00 卖）沿用 5 分钟口径作为不随周期改变的对照。
边界：只读生产账本/5分钟缓存，只写 t_io/validation/osc_oscillator_sell_mtf_20261220/。
"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location(
    "osc_osc_mining_stage1", ROOT / "scripts" / "experiment" / "osc_oscillator_sell_mining_20261220.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

OUT = ROOT / "t_io" / "validation" / "osc_oscillator_sell_mtf_20261220"
PERIODS = (5, 10, 15, 30, 60)
FROZEN = (
    ("bias6_ge2_turn", "bias6", 2.0),
    ("bias12_ge3_turn", "bias12", 3.0),
    ("bias12_ge2_turn", "bias12", 2.0),
    ("cci14_ge200_turn", "cci14", 200.0),
    ("cci20_ge150_turn", "cci20", 150.0),
    ("rsi12_ge70_turn", "rsi12", 70.0),
    ("bb_pctb_ge1.05_turn", "bb_pctb", 1.05),
    ("bb_z_ge2.0_turn", "bb_z", 2.0),
    ("kdj_j_ge100_turn", "kdj_j", 100.0),
)


def _mins(s):
    h, m = str(s)[:5].split(":")
    return int(h) * 60 + int(m)


def _fmt(mins):
    return f"{mins // 60:02d}:{mins % 60:02d}"


def expected_bucket_ends(period):
    out = []
    for base, end in ((570, 690), (780, 900)):  # 09:30-11:30; 13:00-15:00
        k = period
        while base + k <= end:
            out.append(_fmt(base + k))
            k += period
    return out


def bucket_end(clock, period):
    m = _mins(clock)
    if m <= 690:      # morning
        base, end = 570, 690
    elif m >= 780:    # afternoon
        base, end = 780, 900
    else:
        return None
    elapsed = m - base
    if elapsed <= 0:
        return None
    b = int(math.ceil(elapsed / float(period))) * period
    if base + b > end:
        return None
    return _fmt(base + b)


def resample_code(raw_df, period):
    """把单票 5 分钟行（剔除 09:30 集合竞价行）重采样成 period 分钟棒。"""
    recs = []
    for r in raw_df.to_dict("records"):
        clock = str(r["time"])[11:16]
        if clock == "09:30":
            continue
        be = bucket_end(clock, period)
        if be is None:
            continue
        recs.append({**r, "_date": str(r["time"])[:10], "_bucket": be})
    if not recs:
        return None
    rows = []
    by = {}
    for r in recs:
        key = (r["_date"], r["_bucket"])
        cur = by.get(key)
        if cur is None:
            by[key] = {"date": r["_date"], "bucket": r["_bucket"],
                       "time": f"{r['_date']} {r['_bucket']}",
                       "open": r["open"], "high": r["high"], "low": r["low"],
                       "close": r["close"], "volume": r["volume"], "count": 1}
        else:
            cur["high"] = max(cur["high"], r["high"])
            cur["low"] = min(cur["low"], r["low"])
            cur["close"] = r["close"]
            cur["volume"] += r["volume"]
            cur["count"] += 1
    # 完整性：每个交易日必须拥有全部预期 bucket 且每个 bucket 的 5min 构成数正确
    expected = expected_bucket_ends(period)
    need = max(1, period // 5)
    by_day = {}
    for (d, b), cur in by.items():
        by_day.setdefault(d, {})[b] = cur
    complete_days = set()
    for d, bmap in by_day.items():
        if all(b in bmap and bmap[b]["count"] == need for b in expected):
            complete_days.add(d)
    for (d, b), cur in sorted(by.items()):
        if cur["count"] < need:
            continue
        rows.append({"time": cur["time"], "open": cur["open"], "high": cur["high"],
                     "low": cur["low"], "close": cur["close"], "volume": cur["volume"]})
    if not rows:
        return None
    df = M.compute_features(pd.DataFrame(rows))
    return df, complete_days


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    cal = M.calendar_days()
    raw_trades, inv_fields = M.load_trades()
    valid, inv_cov, ev5, by_code = M.build_events(raw_trades, cal)
    valid = sorted(valid, key=lambda r: (r["entry_date"], r["code"]))
    trades = valid
    cal_idx = {d: i for i, d in enumerate(cal)}
    n_base = len(trades)

    # 固定早卖基准（不随震荡周期改变，基于 5 分钟口径）
    def get_bar_open5(code, day, hhmm):
        df = by_code.get(code)
        if df is None:
            return None
        m = df[df["time"] == f"{day} {hhmm}"]
        return float(m.iloc[0]["open"]) if len(m) else None
    fixed_early_nets = []
    for tr in trades:
        di = cal_idx.get(tr["entry_date"])
        if tr["reason"] == "pop_sell" or di is None or di + 1 >= len(cal):
            fixed_early_nets.append(tr["a_net"])
            continue
        px = get_bar_open5(tr["code"], cal[di + 1], "10:05")
        fixed_early_nets.append((px / tr["entry_price"] - 1 - M.COST) if px else tr["a_net"])
    fixed_early_mean = float(np.mean([100 * (net - tr["a_net"])
                                      for net, tr in zip(fixed_early_nets, trades)]))
    fixed_early_metrics = M.metrics_for(
        [100 * (net - tr["a_net"]) for net, tr in zip(fixed_early_nets, trades)],
        trades, [abs(net - tr["a_net"]) > 1e-12 for net, tr in zip(fixed_early_nets, trades)])

    # 预加载原始 5min（含 09:30 行，供 fwd30/fwd60 与重采样）
    raw_by_code = {c: df for c, df in by_code.items() if df is not None}

    summary = {
        "schema": "osc-oscillator-sell-mtf.v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sample": {"closed_structured": len(raw_trades), "base_valid_5min": n_base,
                   "reasons": dict(Counter(tr["reason"] for tr in trades))},
        "fixed_early_baseline_5min": fixed_early_metrics,
        "periods": {},
    }
    md_lines = ["# OSC 卖侧震荡指标 · 多周期（5/10/15/30/60min）追加研究", "",
                f"- 基础有效交易（5min全覆盖）: {n_base} 笔；固定早卖基准（5min口径）: "
                f"{fixed_early_metrics['delta_mean_pp']:+.3f}pp cluster_t={fixed_early_metrics['cluster_t']}",
                ""]

    for period in PERIODS:
        tf_dfs, complete = {}, {}
        for code, df in raw_by_code.items():
            res = resample_code(df, period)
            if res is None:
                tf_dfs[code] = None
                complete[code] = set()
            else:
                tf_dfs[code], complete[code] = res

        # 构造该周期事件
        kept_trades, kept_orig_idx = [], []
        ev_rows = []
        invalid_tf = []
        for oi, tr in enumerate(trades):
            code, ed, xd, rsn = tr["code"], tr["entry_date"], tr["exit_date"], tr["reason"]
            df = tf_dfs.get(code)
            if df is None or ed not in cal_idx or xd not in cal_idx:
                invalid_tf.append({"code": code, "reason": "no_tf"})
                continue
            di0, di1 = cal_idx[ed], cal_idx[xd]
            days = cal[di0 + 1:di1 + 1]
            bad = [d for d in days if d not in complete.get(code, set())]
            if bad:
                invalid_tf.append({"code": code, "entry_date": ed,
                                   "reason": "missing_bucket_day", "day": bad[0]})
                continue
            by_time = {r["time"]: r for r in df.to_dict("records")}
            raw5 = raw_by_code[code]
            raw5_times = list(raw5["time"])
            raw5_pos = {t: i for i, t in enumerate(raw5_times)}
            raw5_by_time = {r["time"]: r for r in raw5.to_dict("records")}
            seq = 0
            ok = True
            temp_events = []
            for di in range(di0 + 1, di1 + 1):
                day = cal[di]
                held = di - di0
                pop_day = rsn == "pop_sell" and day == xd
                day_bars = sorted([r for r in df.to_dict("records") if r["time"][:10] == day],
                                  key=lambda x: x["time"])
                # 扫描 bar 条件：pop 日仅 <10:00；其他日 <=14:45；且需有下一根同日 bar
                scan_idx = []
                for j in range(len(day_bars) - 1):
                    clock = day_bars[j]["time"][11:16]
                    if pop_day:
                        if clock < "10:00":
                            scan_idx.append(j)
                    else:
                        if clock <= "14:45":
                            scan_idx.append(j)
                if not scan_idx and not pop_day:
                    # 极短周期可能无 bar（如 60min 当日已无早盘?）不阻塞
                    pass
                for j in scan_idx:
                    cur = day_bars[j]
                    nxt = day_bars[j + 1]
                    tstr = cur["time"]
                    clock = tstr[11:16]
                    next_open = float(nxt["open"])
                    # 固定时长前瞻：从 next_open 起，30/60 分钟后 5min close（同日）
                    base_min = _mins(clock)
                    fwd30 = fwd60 = None
                    p5 = raw5_pos.get(tstr)
                    for label, delta_min in (("f30", 30), ("f60", 60)):
                        target = (tstr[:10] + " " + _fmt(base_min + delta_min)) if base_min + delta_min <= 900 else None
                        if target and target in raw5_by_time and target[:10] == tstr[:10]:
                            val = float(raw5_by_time[target]["close"]) / next_open - 1.0
                            if label == "f30":
                                fwd30 = val
                            else:
                                fwd60 = val
                    row = {
                        "_orig": oi, "seq": seq, "code": code,
                        "entry_date": ed, "exit_date": xd, "reason": rsn,
                        "board": tr["board"], "entry_price": tr["entry_price"],
                        "a_net": tr["a_net"], "time": tstr, "day": day,
                        "clock": clock, "held_day": held,
                        "next_time": nxt["time"], "next_open": next_open,
                        "cur_close": float(cur["close"]),
                        "cur_ret": float(cur["close"]) / tr["entry_price"] - 1.0,
                        "next_net": next_open / tr["entry_price"] - 1.0 - M.COST,
                        "delta_next_pp": 100.0 * ((next_open / tr["entry_price"] - 1.0 - M.COST) - tr["a_net"]),
                        "fwd30": fwd30, "fwd60": fwd60,
                    }
                    for col in ("rsi6", "rsi12", "rsi14", "rsi24", "kdj_k", "kdj_d", "kdj_j",
                                "srsi_k", "srsi_d", "cci14", "cci20", "wr14", "bias6",
                                "bias12", "bias24", "mfi14", "roc5", "roc10", "bb_pctb", "bb_z"):
                        cv = cur.get(col, np.nan)
                        pv = cur.get("prev_" + col, np.nan)
                        row[col] = float(cv) if cv == cv else np.nan
                        row["prev_" + col] = float(pv) if pv == pv else np.nan
                    temp_events.append(row)
                    seq += 1
            if ok:
                new_tid = len(kept_trades)
                kept_trades.append(tr)
                kept_orig_idx.append(oi)
                for r in temp_events:
                    r["trade_id"] = new_tid
                ev_rows.extend(temp_events)
        tf_trades = kept_trades
        ev = pd.DataFrame(ev_rows).sort_values(["trade_id", "seq"]).reset_index(drop=True) \
            if ev_rows else pd.DataFrame()
        if len(ev):
            ev.to_csv(OUT / f"events_{period}m.csv", index=False, encoding="utf-8-sig")
        # 子集固定早卖 baseline nets
        fe_nets = [fixed_early_nets[oi] for oi in kept_orig_idx]

        # 冻结状态事件级与交易级
        frozen_out = {}
        if len(ev):
            for sname, col, thr in FROZEN:
                cur = ev[col].to_numpy(dtype=float)
                prev = ev["prev_" + col].to_numpy(dtype=float)
                mask = (cur >= thr) & (cur < prev)
                sub = ev.loc[mask]
                if len(sub) == 0:
                    frozen_out[sname] = {"events": 0, "trades": 0}
                    continue
                # trade 级聚合 fwd30/fwd60
                agg30 = sub.dropna(subset=["fwd30"]).groupby("trade_id")["fwd30"].mean()
                agg60 = sub.dropna(subset=["fwd60"]).groupby("trade_id")["fwd60"].mean()
                # 交易级规则（首触发 -> 下一棒 open；未触发 A）
                first = sub.drop_duplicates("trade_id", keep="first")
                ch_ids = set(int(x) for x in first["trade_id"].tolist())
                deltas, ch = [], []
                for ti, tr in enumerate(tf_trades):
                    if ti in ch_ids:
                        r = first.loc[first["trade_id"] == ti].iloc[0]
                        net = float(r["next_open"]) / tr["entry_price"] - 1.0 - M.COST
                        deltas.append(100.0 * (net - tr["a_net"])); ch.append(True)
                    else:
                        deltas.append(0.0); ch.append(False)
                m = M.metrics_for(deltas, tf_trades, ch)
                # overlay pre-10 vs fixed early for this subset
                by_key = {}
                for _, rr in first.iterrows():
                    by_key[int(rr["trade_id"])] = rr
                ov_d, ov_ch = [], []
                for ti, tr in enumerate(tf_trades):
                    rr = by_key.get(ti)
                    pre10 = False
                    if rr is not None:
                        di = cal_idx.get(tr["entry_date"])
                        if di is not None and di + 1 < len(cal):
                            nd = cal[di + 1]
                            pre10 = (str(rr["day"]) == nd and str(rr["clock"]) < "10:00")
                    if pre10:
                        net = float(rr["next_open"]) / tr["entry_price"] - 1.0 - M.COST
                        ov_d.append(100.0 * (net - fe_nets[ti])); ov_ch.append(True)
                    else:
                        ov_d.append(0.0); ov_ch.append(False)
                ovm = M.metrics_for(ov_d, tf_trades, ov_ch)
                frozen_out[sname] = {
                    "events": int(len(sub)), "trades": int(sub["trade_id"].nunique()),
                    "fwd30_mean_pct": float(sub["fwd30"].dropna().mean()) * 100 if sub["fwd30"].notna().any() else None,
                    "fwd60_mean_pct": float(sub["fwd60"].dropna().mean()) * 100 if sub["fwd60"].notna().any() else None,
                    "trade_fwd30_pct": float(agg30.mean()) * 100 if len(agg30) else None,
                    "trade_fwd30_t": M.tstat((agg30 * 100).tolist()),
                    "trade_fwd60_pct": float(agg60.mean()) * 100 if len(agg60) else None,
                    "trade_fwd60_t": M.tstat((agg60 * 100).tolist()),
                    "changed_n": m["changed_n"], "delta_mean_pp": m["delta_mean_pp"],
                    "delta_median_pp": m["delta_median_pp"], "delta_min_pp": m["delta_min_pp"],
                    "cluster_t": m["cluster_t"],
                    "vs_fixed_early_pp": m["delta_mean_pp"] - fixed_early_mean,
                    "overlay_pre10_vs_fixed_early": ovm,
                }

        # 基础规则网格（151 条）在该周期上的表现
        rule_rows = []
        base_rules = M.gen_rules()
        for rule in base_rules:
            if len(ev) == 0:
                break
            m, details = M.eval_rule(ev, tf_trades, rule)
            if not m or not m.get("changed_n"):
                continue
            ds = [float(x["delta_pp"]) for x in details]
            vals = sorted(ds, reverse=True)
            by_key = {(x["code"], x["entry_date"]): x for x in details}
            ov_d, ov_ch = [], []
            for ti, tr in enumerate(tf_trades):
                d = by_key.get((tr["code"], tr["entry_date"]))
                di = cal_idx.get(tr["entry_date"])
                pre10 = False
                if d and di is not None and di + 1 < len(cal):
                    nd = cal[di + 1]
                    pre10 = (d["signal_time"][:10] == nd and d["signal_time"][11:16] < "10:00")
                if pre10:
                    ov_d.append(100.0 * (d["next_net"] - fe_nets[ti])); ov_ch.append(True)
                else:
                    ov_d.append(0.0); ov_ch.append(False)
            ovm = M.metrics_for(ov_d, tf_trades, ov_ch)
            rule_rows.append({
                "period": period, "rule": rule["name"], "family": rule["family"],
                "changed_n": m["changed_n"], "changed_days": m["changed_days"],
                "delta_mean_pp": m["delta_mean_pp"], "delta_median_pp": m["delta_median_pp"],
                "delta_min_pp": m["delta_min_pp"], "delta_max_pp": m["delta_max_pp"],
                "cluster_t": m["cluster_t"], "naive_t": m["naive_t"],
                "delta20bp_mean_pp": m["delta20bp_mean_pp"],
                "delta_remove_max_pp": m["delta_remove_max_pp"],
                "vs_fixed_early_pp": m["delta_mean_pp"] - fixed_early_mean,
                "overlay_pre10_changed": ovm.get("changed_n"),
                "overlay_pre10_mean_pp": ovm.get("delta_mean_pp"),
                "overlay_pre10_cluster_t": ovm.get("cluster_t"),
                "remove_top3": (sum(ds) - sum(vals[:3])) / len(tf_trades) if tf_trades else None,
                "changed_codes": "|".join(x["code"] for x in details),
            })
        if rule_rows:
            rdf = pd.DataFrame(rule_rows)
            rdf.to_csv(OUT / f"rules_{period}m.csv", index=False, encoding="utf-8-sig")
            # 候选筛选（简化：全样本 changed>=5、days>=3、mean>0、cluster_t>=1.5、min>=-2、20bp>0、去top3>0）
            cand = rdf[(rdf.changed_n >= 5) & (rdf.changed_days >= 3)
                       & (rdf.delta_mean_pp > 0) & (rdf.cluster_t.fillna(-9) >= 1.5)
                       & (rdf.delta_min_pp >= -2.0) & (rdf.delta20bp_mean_pp > 0)
                       & (rdf.remove_top3 > 0)]
            top = rdf[rdf.changed_n >= 5].sort_values("delta_mean_pp", ascending=False).head(8)
            top_overlay = rdf[rdf.overlay_pre10_changed >= 2].sort_values(
                "overlay_pre10_mean_pp", ascending=False).head(5)
            best = {
                "rules_evaluated": int(len(rdf)),
                "candidate_count": int(len(cand)),
                "top_by_mean": top.to_dict("records"),
                "top_by_overlay_pre10": top_overlay.to_dict("records"),
            }
        else:
            best = {"rules_evaluated": 0, "candidate_count": 0,
                    "top_by_mean": [], "top_by_overlay_pre10": []}

        summary["periods"][str(period)] = {
            "valid_trades": len(tf_trades), "invalid_trades": len(invalid_tf),
            "events": int(len(ev)),
            "invalid_reason_counts": dict(Counter(x["reason"] for x in invalid_tf)),
            "frozen_states": frozen_out,
            "base_rules": best,
        }
        md_lines += [f"## {period} 分钟", "",
                     f"- 有效交易 {len(tf_trades)}/{n_base}，事件 {len(ev)} 根",
                     ""]
        for sname, _, _ in FROZEN:
            s = frozen_out.get(sname) or {}
            if s.get("events"):
                md_lines.append(
                    f"- `{sname}`: ev={s['events']} tr={s['trades']} "
                    f"trade_fwd30={s.get('trade_fwd30_pct')}%(t={s.get('trade_fwd30_t')}) "
                    f"changed={s['changed_n']} all={s['delta_mean_pp']:+.3f}pp "
                    f"t={None if s['cluster_t'] is None else round(s['cluster_t'],2)} "
                    f"min={s['delta_min_pp']:+.2f}pp vs_fixed={s['vs_fixed_early_pp']:+.3f}pp "
                    f"overlay={s['overlay_pre10_vs_fixed_early'].get('delta_mean_pp')}pp")
        md_lines += [f"- 基础规则候选数: {best['candidate_count']}；Top均值规则:"
                     + (", ".join(f"{x['rule']}({x['changed_n']},{x['delta_mean_pp']:+.3f},t={None if pd.isna(x['cluster_t']) else round(x['cluster_t'],2)},min={x['delta_min_pp']:+.2f})"
                                  for x in best["top_by_mean"][:5]) or "无"),
                     ""]

    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2,
                                                   default=str), encoding="utf-8")
    (OUT / "decision.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    print("done %.1fs -> %s" % (time.time() - t0, OUT))


if __name__ == "__main__":
    main()
