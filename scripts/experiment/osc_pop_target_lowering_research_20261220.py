# -*- coding: utf-8 -*-
"""OSC 早盘 pop 目标下调研究（2026-12-20）。

用户观察：很多亏损票是 D+1 没触发 pop（弱势+2%/中性+3%/强势+5%），等到
D+5 到期或止损时已亏损严重。本脚本测试「下调早盘冲高卖目标」在盈利端是否有改善。

口径：
  · 有效样本：生产账本结构化闭合交易中 5 分钟全覆盖的 53 笔（2026-10-16～12-10 入场）；
  · 现行 A：账本真实退出（pop_sell / horizon_expired / sl5_deep）净收益（往返成本 COST）；
  · 变体：对 D+1 早盘最高价 >= entry×(1+target(temp)) 的持仓，在 D+1 10:00 卖出；
    - 原本已是 pop_sell 的交易保持原 A（同一卖出动作，delta=0）；
    - 原本非 pop、因下调目标而新触发的交易，用 10:00 5分钟价（10:05 bar open）成交；
    - 未触发则回退原 A（因为下调目标不会改变原规则下不触发 pop 的路径）；
  · 仅写 validation，不改生产。
"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
import time
from collections import defaultdict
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

OUT = ROOT / "t_io" / "validation" / "osc_pop_target_lowering_20261220"
COST = M.COST
BOOK = ROOT / "t_io" / "state" / "weak_strong_book"


def current_target(temp):
    if temp is not None:
        try:
            t = float(temp)
        except (TypeError, ValueError):
            t = None
        if t is not None:
            if t <= 40:
                return 0.02
            if t > 60:
                return 0.05
    return 0.03


def metrics(deltas, trades, changed, base_nets=None):
    return M.metrics_for(deltas, trades, changed)


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    cal = M.calendar_days()
    cal_idx = {d: i for i, d in enumerate(cal)}
    raw_trades, inv_fields = M.load_trades()
    valid, inv_cov, ev, by_code = M.build_events(raw_trades, cal)
    trades = sorted(valid, key=lambda r: (r["entry_date"], r["code"]))
    n = len(trades)

    # 生产 sells_morning 早盘最高价索引（更忠实于生产决策价）
    morning_hi = {}
    for fp in sorted(BOOK.glob("sells_morning_2026-*.json")):
        date = fp.stem.split("_")[-1]
        payload = M.read_json(fp, {}) or {}
        for s in payload.get("sells") or []:
            if s.get("entry_date") and s.get("price"):
                morning_hi[(str(s.get("code")), str(s.get("entry_date")), date)] = float(s["price"])

    rows = []
    for i, tr in enumerate(trades):
        code, ed, xd, rsn = tr["code"], tr["entry_date"], tr["exit_date"], tr["reason"]
        di = cal_idx.get(ed)
        d1 = cal[di + 1] if di is not None and di + 1 < len(cal) else None
        mh = morning_hi.get((code, ed, str(d1))) if d1 else None
        df = by_code.get(code)
        hi5 = None
        px10 = None
        if df is not None and d1:
            dayb = df[df["time"].str[:10] == d1].to_dict("records")
            # 早盘最高价：5分钟 09:30–10:00（含集合竞价行）与生产记录对齐
            highs = [float(r["high"]) for r in dayb if str(r["time"])[11:16] <= "10:00"]
            if highs:
                hi5 = max(highs)
            # 10:00 成交价代理：10:05 bar open = 10:00 时刻价（与第一轮研究一致）
            b1005 = next((r for r in dayb if str(r["time"])[11:16] == "10:05"), None)
            if b1005 is not None:
                px10 = float(b1005["open"])
        rows.append({
            "trade_id": i, "code": code, "entry_date": ed, "exit_date": xd,
            "reason": rsn, "entry_price": tr["entry_price"], "a_net": tr["a_net"],
            "temp": tr.get("temp"), "board": tr.get("board"),
            "d1": d1, "morning_high": mh if mh is not None else hi5,
            "morning_high_source": "production_morning" if mh is not None else ("5min_fallback" if hi5 is not None else "missing"),
            "px_1000": px10,
        })
    has_price = sum(1 for r in rows if r["morning_high"] and r["px_1000"])
    print("trades", n, "with morning_high+px1000", has_price,
          "temp_none", sum(r["temp"] is None for r in rows))

    # 10:00 代理价 vs 实际 pop 成交价偏差（仅作诊断）
    pop_bias = []
    for r in rows:
        if r["reason"] == "pop_sell" and r["px_1000"]:
            pop_bias.append(r["px_1000"] / (r["a_net"] + 1 + COST) / r["entry_price"] - 1.0)

    def eval_targets(tier_fn, label):
        """tier_fn(temp)->target pct; 返回 metrics + 明细。"""
        deltas, changed, details = [], [], []
        for r in rows:
            target = tier_fn(r["temp"])
            base = r["a_net"]
            mh, px = r["morning_high"], r["px_1000"]
            is_new = False
            if r["reason"] == "pop_sell":
                # 原规则已 pop：下调目标不产生新动作（同一 10:00 卖）
                net = base
            elif mh is not None and px is not None and r["entry_price"] > 0 and mh >= r["entry_price"] * (1.0 + target):
                net = px / r["entry_price"] - 1.0 - COST
                is_new = True
            else:
                net = base
            d = 100.0 * (net - base) if is_new else 0.0
            deltas.append(d)
            changed.append(is_new)
            if is_new:
                details.append({"code": r["code"], "entry_date": r["entry_date"],
                                "exit_date": r["exit_date"], "reason": r["reason"],
                                "temp": r["temp"], "target": target,
                                "morning_high_ret": mh / r["entry_price"] - 1.0,
                                "delta_pp": d, "a_net": base, "new_net": net})
        m = M.metrics_for(deltas, trades, changed)
        vals = sorted([d for d, ch in zip(deltas, changed) if ch], reverse=True)
        m["remove_top3_pp"] = ((sum(vals) - sum(vals[:3])) / n) if n else None
        m["label"] = label
        for pref, ids in (("disc", [i for i, r in enumerate(rows) if r["entry_date"] < "2026-11-04"]),
                          ("val", [i for i, r in enumerate(rows) if r["entry_date"] >= "2026-11-04"])):
            sd = [deltas[i] for i in ids]
            sc = [changed[i] for i in ids]
            sm = M.metrics_for(sd, [trades[i] for i in ids], sc)
            m[f"{pref}_changed_n"] = sm["changed_n"]
            m[f"{pref}_mean_pp"] = sm["delta_mean_pp"]
            m[f"{pref}_cluster_t"] = sm["cluster_t"]
        m["baseline_mean_net_pct"] = float(np.mean([r["a_net"] for r in rows]) * 100)
        m["variant_mean_net_pct"] = float(np.mean([100 * (d / 100 + r["a_net"]) for d, r in zip(deltas, rows)]))
        # 新触发按原因拆
        for rsn in ("pop_sell", "horizon_expired", "sl5_deep"):
            sub = [x for x in details if x["reason"] == rsn]
            m[f"new_{rsn}_n"] = len(sub)
            m[f"new_{rsn}_mean_delta_pp"] = float(np.mean([x["delta_pp"] for x in sub])) if sub else None
        return m, details

    # 1) 统一阈值曲线
    curve_rows = []
    for t in (-0.03, -0.02, -0.015, -0.01, -0.005, 0.0, 0.005, 0.01, 0.015, 0.02, 0.025, 0.03, 0.035, 0.04, 0.05, 0.06):
        m, det = eval_targets(lambda temp, tt=t: tt, f"uniform_{t*100:.1f}%")
        m["uniform_target"] = t
        curve_rows.append(m)
    # 2) Tcombo 分层网格
    grid_rows = []
    for weak in (-0.01, 0.0, 0.005, 0.01, 0.015, 0.02):
        for mid in (-0.005, 0.0, 0.005, 0.01, 0.015, 0.02, 0.03):
            for hot in (0.0, 0.005, 0.01, 0.015, 0.02, 0.03, 0.04, 0.05):
                if not (weak <= mid <= hot):
                    continue
                def fn(temp, w=weak, m_=mid, h=hot):
                    if temp is not None:
                        try:
                            tv = float(temp)
                        except (TypeError, ValueError):
                            tv = None
                        if tv is not None:
                            if tv <= 40:
                                return w
                            if tv > 60:
                                return h
                    return m_
                m, det = eval_targets(fn, f"tcombo_W{weak*100:.1f}_M{mid*100:.1f}_H{hot*100:.1f}")
                m.update(weak=weak, mid=mid, hot=hot)
                grid_rows.append(m)
    # 3) 对照：非 pop 全部 10:00 卖（原研究基准）
    m_all, _ = eval_targets(lambda temp: -0.99, "all_nonpop_d1_1000")
    # 统一曲线候选/排序
    curve_rows.sort(key=lambda x: x["delta_mean_pp"], reverse=True)
    grid_rows.sort(key=lambda x: x["delta_mean_pp"], reverse=True)
    # 现行基线
    cur_m, cur_det = eval_targets(current_target, "current_tcombo_2_3_5")
    summary = {
        "schema": "osc-pop-target-lowering.v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "data": {"trades": n, "with_morning_high_px1000": has_price,
                 "morning_high_sources": dict(pd.Series(
                     [r["morning_high_source"] for r in rows]).value_counts(dropna=False)),
                 "cost_roundtrip": COST,
                 "pop_10am_proxy_vs_actual_bias_mean": float(np.mean(pop_bias)) if pop_bias else None,
                 "pop_10am_proxy_vs_actual_bias_median": float(np.median(pop_bias)) if pop_bias else None},
        "baseline_current": cur_m,
        "uniform_curve": curve_rows,
        "tcombo_grid_top": grid_rows[:40],
        "tcombo_grid_bottom": grid_rows[-10:],
        "all_nonpop_d1_1000_reference": m_all,
        "note": ("下调目标仅改变 D+1 早盘未 pop 的 non-pop 交易；原 pop 交易保持实际 A；"
                 "新触发交易用 10:00 5分钟价代理。历史探索结果，非独立前向证据。"),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2,
                                                  default=str), encoding="utf-8")
    pd.DataFrame(curve_rows).to_csv(OUT / "uniform_curve.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(grid_rows).to_csv(OUT / "tcombo_grid.csv", index=False, encoding="utf-8-sig")
    (OUT / "details_current.json").write_text(json.dumps(cur_det, ensure_ascii=False, indent=2),
                                               encoding="utf-8")
    # decision.md
    lines = ["# OSC 早盘 pop 目标下调研究（2026-12-20）", "",
             f"- 样本 {n} 笔（5分钟全覆盖；morning_high+10:00价齐全 {has_price}）；"
             f"基线 A 平均净收益 {cur_m['baseline_mean_net_pct']:+.3f}%",
             f"- 10:00 5分钟代理 vs 实际 pop 成交偏差：均值 {summary['data']['pop_10am_proxy_vs_actual_bias_mean']} "
             f"中位 {summary['data']['pop_10am_proxy_vs_actual_bias_median']}",
             "", "## 统一阈值曲线（全部持仓同一 target）", "",
             "| target | 新增卖出 | 平均 delta | 中位 | 最差 | cluster_t | 20bp 后 | 去top3 | 新horizon/新sl5 | disc/val |",
             "|---:|---:|---:|---:|---:|---:|---:|---:|---|---|"]
    for m in sorted(curve_rows, key=lambda x: x["uniform_target"]):
        lines.append(
            f"| {m['uniform_target']*100:+.1f}% | {m['changed_n']} | {m['delta_mean_pp']:+.3f}pp | "
            f"{m['delta_median_pp']:+.3f}pp | {m['delta_min_pp']:+.2f}pp | "
            f"{None if m['cluster_t'] is None else round(m['cluster_t'],2)} | "
            f"{m['delta20bp_mean_pp']:+.3f}pp | {m.get('remove_top3_pp', 'NA')} | "
            f"{m.get('new_horizon_expired_n')}/{m.get('new_sl5_deep_n')} | "
            f"{m.get('disc_mean_pp',0):+.2f}pp({m.get('disc_changed_n',0)})/"
            f"{m.get('val_mean_pp',0):+.2f}pp({m.get('val_changed_n',0)}) |")
    # 计算 remove_top3 需要 details; 重新计算 top 几个显示? 用 metrics 中 delta_remove_max 即可; 下面简表补充
    lines += ["", "## Tcombo 分层 Top 15", "",
              "| 弱势 | 中性 | 强势 | 新增卖出 | 全样本 delta | 中位 | 最差 | cluster_t | 20bp 后 | 新horizon/新sl5 | disc/val |",
              "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|"]
    for m in grid_rows[:20]:
        lines.append(
            f"| {m['weak']*100:+.1f}% | {m['mid']*100:+.1f}% | {m['hot']*100:+.1f}% | "
            f"{m['changed_n']} | {m['delta_mean_pp']:+.3f}pp | {m['delta_median_pp']:+.3f}pp | "
            f"{m['delta_min_pp']:+.2f}pp | {None if m['cluster_t'] is None else round(m['cluster_t'],2)} | "
            f"{m['delta20bp_mean_pp']:+.3f}pp | "
            f"{m.get('new_horizon_expired_n')}/{m.get('new_sl5_deep_n')} | "
            f"{m.get('disc_mean_pp',0):+.2f}pp({m.get('disc_changed_n',0)})/"
            f"{m.get('val_mean_pp',0):+.2f}pp({m.get('val_changed_n',0)}) |")
    lines += ["", f"非 pop 全在 10:00 卖（上限参照）: {m_all['changed_n']} 笔，"
              f"delta {m_all['delta_mean_pp']:+.3f}pp，cluster_t={None if m_all['cluster_t'] is None else round(m_all['cluster_t'],2)}，"
              f"最差 {m_all['delta_min_pp']:+.2f}pp",
              "", "> 历史探索，非独立前向证据；不直接改生产。"]
    (OUT / "decision.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("done %.1fs -> %s" % (time.time() - t0, OUT))
    print(json.dumps({"baseline": cur_m, "top_uniform": curve_rows[:3],
                      "top_tcombo": grid_rows[:3]}, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
