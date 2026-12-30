# -*- coding: utf-8 -*-
"""板块轮动 v1.12 · 弱势区（comp<40）进攻侧「保守姿态买入」信号日历（2026-12-30 研究）。

背景：v1.9 起弱势区 comp<40 暂停主策略进攻开仓，只由核心33 防御子策略 1 槽×20% 小预算。
owner 希望评估「不是完全不买，而是以更保守姿态买进攻侧」是否影响收益。

本脚本在 v1.12 主策略 + 核心33 防御日历基础上，追加弱势区进攻侧信号（strategy=weak_offense），
由 Backtrader 的 `--weak-offense-max-pos / --weak-offense-slot-pct` 单独小预算执行（与主策略、
防御槽位/预算隔离）；信号规则、排序与生产一致（板块名次→core优先→当日涨幅→代码），并可附加
保守过滤条件（低波动/市场广度/大盘反弹/深蹲时间/情绪修复等）与每日最多 N 只。

输出：多个 <variant>.json schedule（base 为不含弱势进攻的 v1.12+core33 基线）。
"""
from __future__ import annotations

import argparse
import glob
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from strategies.sector_rotation_ma5 import (  # noqa: E402
    DEFAULT_CONFIG as CFG, COMPOSITE_TEMP_DEFAULT, load_composite_temp,
)

EXT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"

# 预定义保守姿态变体（全部叠加在同一个 v1.12+core33 基线日历上）
VARIANTS = {
    # 1) 弱势区严格 R2 信号，仅最多买 1 只 / 2 只（按生产排序）
    "strict_top1": {"mode": "strict", "max_signals": 1},
    "strict_top2": {"mode": "strict", "max_signals": 2},
    # 2) 低波动（20日年化波动 <= 4.5%）
    "strict_vol45_top1": {"mode": "strict", "max_signals": 1, "vol20_max": 4.5},
    # 3) 市场广度不极端弱（全市场站上5日线比例 >= 20%）
    "strict_breadth20_top1": {"mode": "strict", "max_signals": 1, "mkt_pct5_min": 20.0},
    # 4) 当日大盘明显反弹（全市场均涨幅 >= 3%）
    "strict_mkt3_top1": {"mode": "strict", "max_signals": 1, "mkt_ret1_min": 3.0},
    # 5) 深蹲更久（触发前连续低于 MA5 >= 10 日）
    "strict_below10_top1": {"mode": "strict", "max_signals": 1, "below_min": 10},
    # 6) 低波动 + 情绪较 3 日均值回升
    "strict_vol45_trend_top1": {"mode": "strict", "max_signals": 1, "vol20_max": 4.5,
                                "comp_vs_ma3_min": 0.0},
    # 7) 弱势区「仅情绪未过」的平稳区放宽信号（UI 绿色行）最多 1 只
    "relaxed_top1": {"mode": "relaxed", "max_signals": 1},
    "relaxed_core_top1": {"mode": "relaxed", "max_signals": 1, "core_only": True},
}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-schedule", required=True,
                    help="v1.12 主策略 + 核心33 防御 合并后的 schedule.json")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--start", default="2023-10-11")
    ap.add_argument("--end", default="2026-12-22")
    a = ap.parse_args(argv)

    base = json.loads(Path(a.base_schedule).read_text(encoding="utf-8"))
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # 基线：移除任何已有 weak_offense
    base_clean = json.loads(json.dumps(base, ensure_ascii=False))
    for d in list(base_clean.get("buy_by_date", {}).keys()):
        base_clean["buy_by_date"][d] = [x for x in base_clean["buy_by_date"][d]
                                        if x.get("strategy") != "weak_offense"]
        if not base_clean["buy_by_date"][d]:
            base_clean["buy_by_date"].pop(d)
    (out_dir / "base.json").write_text(json.dumps(base_clean, ensure_ascii=False), encoding="utf-8")

    meta = json.loads((EXT / "ext_meta.json").read_text(encoding="utf-8"))
    dates = list(meta["dates"])
    codes = list(meta["codes"])
    ci = {str(c): i for i, c in enumerate(codes)}
    di = {d: i for i, d in enumerate(dates)}
    T = len(dates)
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    open_ = z["open"]
    close = z["close"]

    # Top5 板块（与生产 score_boards 同公式）
    bd = pd.read_parquet(EXT / "board_daily_concept.parquet")
    el = bd[(bd["n"] >= CFG.board_min_members) & (~bd["board"].isin(set(CFG.exclude_boards)))].copy()
    el["r_ret1"] = el.groupby("date")["b_ret1"].rank(pct=True)
    el["r_pct5"] = el.groupby("date")["b_pct5"].rank(pct=True)
    el["r_pct20"] = el.groupby("date")["b_pct20"].rank(pct=True)
    el["r_ret20"] = el.groupby("date")["b_ret20"].rank(pct=True)
    el["r_rec"] = el.groupby("date")["b_reclaim_frac"].rank(pct=True)
    el["s_breakout2"] = (0.35 * el["r_ret1"] + 0.25 * (el["r_pct5"] - el["r_pct20"])
                         + 0.20 * (1.0 - el["r_ret20"]) + 0.20 * el["r_rec"])
    el = el.sort_values(["date", "s_breakout2", "board"], ascending=[True, False, True])
    el["board_rank"] = el.groupby("date").cumcount() + 1
    topn = el[el["board_rank"] <= CFG.top_n_boards][["date", "board", "board_rank", "s_breakout2"]]

    files = sorted(glob.glob(str(EXT / "events_concept" / "*.parquet")))
    cols = ["code", "date", "board", "t_idx", "ret1", "below_streak_prev", "dd60",
            "b_ret1", "rank_ret1", "pct_ret60", "pct_ret20", "pct_amt", "mkt_ret1",
            "vol20", "mkt_pct5", "mkt_pct20", "b_pct5", "b_pct20"]
    ev = pd.concat([pd.read_parquet(f, columns=cols) for f in files], ignore_index=True)
    ev = ev.merge(topn, on=["date", "board"], how="inner")
    comp_map = load_composite_temp(COMPOSITE_TEMP_DEFAULT)
    ev["comp"] = ev["date"].map(comp_map)
    # comp 3 日均值（含当日）趋势
    cs = pd.Series(comp_map).sort_index()
    cs.index = pd.to_datetime(cs.index)
    cma3 = cs.rolling(3, min_periods=1).mean()
    ev["comp_ma3"] = ev["date"].map(cma3.to_dict())

    def _mask(streak, dd, w60, w20):
        m = ((ev["below_streak_prev"] >= streak)
             & (ev["dd60"] <= dd)
             & (ev["ret1"] >= CFG.trigger_ret1_pct)
             & (ev["ret1"] >= CFG.strong_ret1_pct)
             & (ev["b_ret1"] >= CFG.trigger_board_ret1_pct))
        if CFG.require_non_leader:
            m &= (ev["rank_ret1"] > 1)
        m &= (ev["pct_ret60"] >= w60) & (ev["pct_ret20"] >= w20)
        if CFG.avoid_large_amount:
            m &= (ev["pct_amt"] > CFG.large_amount_pct)
        return m

    strict = _mask(CFG.launch_below_days, CFG.launch_dd60_pct,
                   CFG.weak_ret60_pct, CFG.weak_ret20_pct)
    relax = _mask(CFG.sentiment_relax_launch_below_days, CFG.sentiment_relax_launch_dd60_pct,
                  CFG.sentiment_relax_weak_ret60_pct, CFG.sentiment_relax_weak_ret20_pct)
    if CFG.sentiment_relax_require_mkt_up:
        relax &= (ev["mkt_ret1"] > CFG.sentiment_relax_mkt_min)
    ev["is_strict_flag"] = strict
    ev["is_relax_flag"] = relax
    ev["core_flag"] = strict | ((ev["pct_ret60"] >= CFG.weak_ret60_pct)
                                & (ev["pct_ret20"] >= CFG.weak_ret20_pct))
    weak = ev["comp"].notna() & (ev["comp"] < CFG.sentiment_stable_min)
    start_i, end_i = di[a.start[:10]], di[a.end[:10]]

    # 代码→名称/概念板块（用于信号展示）
    wl = json.loads((ROOT / "stock_hunter" / "watchlist_concept.json").read_text(encoding="utf-8"))
    names = {str(k): str(v.get("name") or "") for k, v in wl.items() if isinstance(v, dict)}

    def _build_variant(spec):
        mode = spec.get("mode", "strict")
        m = weak & (ev["is_strict_flag"] if mode == "strict" else ev["is_relax_flag"])
        if mode == "relaxed":
            m &= ~ev["is_strict_flag"]  # 只取“仅情绪未过”的放宽信号（UI 绿色行口径）
        if spec.get("vol20_max") is not None:
            m &= ev["vol20"] <= float(spec["vol20_max"])
        if spec.get("mkt_pct5_min") is not None:
            m &= ev["mkt_pct5"] >= float(spec["mkt_pct5_min"])
        if spec.get("mkt_ret1_min") is not None:
            m &= ev["mkt_ret1"] >= float(spec["mkt_ret1_min"])
        if spec.get("below_min") is not None:
            m &= ev["below_streak_prev"] >= float(spec["below_min"])
        if spec.get("comp_vs_ma3_min") is not None:
            m &= (ev["comp"] - ev["comp_ma3"]) >= float(spec["comp_vs_ma3_min"])
        if spec.get("core_only"):
            m &= ev["core_flag"]
        sig = ev[m].copy()
        if sig.empty:
            return {}, []
        sig["t_idx"] = sig["date"].map(di)
        sig = sig[(sig["t_idx"] >= start_i) & (sig["t_idx"] < end_i)].copy()
        sig["exec_date"] = sig["t_idx"].map(lambda t: dates[int(t) + 1])
        sig["core_b"] = sig["core_flag"].astype(bool)
        sig = sig.sort_values(["exec_date", "board_rank", "core_b", "ret1", "code"],
                              ascending=[True, True, False, False, True])
        max_sig = int(spec.get("max_signals") or 0)
        if max_sig > 0:
            sig = sig.groupby("exec_date", group_keys=False).head(max_sig)
        rows = []
        for r in sig.itertuples(index=False):
            i = ci.get(str(r.code)); d = int(r.t_idx) + 1
            if i is None or d >= T:
                continue
            px = float(open_[i, d])
            if not np.isfinite(px) or px <= 0:
                continue
            rows.append({
                "code": str(r.code), "name": names.get(str(r.code), ""), "board": str(r.board),
                "board_rank": int(r.board_rank), "board_score": round(float(r.s_breakout2), 4),
                "signal_date": str(r.date), "exec_date": str(r.exec_date),
                "close": round(float(close[i, int(r.t_idx)]), 3) if np.isfinite(close[i, int(r.t_idx)]) else None,
                "ret1": round(float(r.ret1), 2),
                "rank_ret1_in_board": int(r.rank_ret1),
                "pct_ret60_in_board": round(float(r.pct_ret60), 3),
                "pct_ret20_in_board": round(float(r.pct_ret20), 3),
                "pct_amt_in_board": round(float(r.pct_amt), 3),
                "dd60": round(float(r.dd60), 2),
                "below_streak_prev": int(r.below_streak_prev),
                "exec_open": round(px, 4),
                "relaxed_only": bool(mode == "relaxed" or not bool(r.is_strict_flag)),
                "core": bool(r.core_b),
                "strategy": "weak_offense",
                "weak_offense_mode": mode,
            })
        buys = {}
        for row in rows:
            buys.setdefault(row["exec_date"], []).append(row)
        return buys, rows

    base_buys = {d: list(v) for d, v in (base_clean.get("buy_by_date") or {}).items()}
    base_exits = {d: set(v) for d, v in (base_clean.get("exit_by_date") or {}).items()}
    base_exit_open = {d: dict(v) for d, v in (base_clean.get("exit_open_by_date") or {}).items()}
    base_buy_codes = {str(x.get("code")) for arr in base_buys.values() for x in arr}

    for name, spec in VARIANTS.items():
        buys_new, rows = _build_variant(spec)
        sched = json.loads(json.dumps(base_clean, ensure_ascii=False))
        # merge buys
        bd_out = {d: list(v) for d, v in base_buys.items()}
        for d, arr in buys_new.items():
            bd_out.setdefault(d, []).extend(arr)
        sched["buy_by_date"] = {d: bd_out[d] for d in sorted(bd_out)}
        # exit calendar：为 weak_offense 新增代码补 close<MA5 → 次日开盘卖
        new_codes = sorted({row["code"] for row in rows} - base_buy_codes)
        if new_codes:
            cb = np.array([ci[c] for c in new_codes], dtype=np.int32)
            c = close[cb].astype(np.float64)
            cff = pd.DataFrame(c.T).ffill().to_numpy().T
            ma5 = pd.DataFrame(cff.T).rolling(5, min_periods=5).mean().to_numpy().T
            below = np.isfinite(c) & np.isfinite(ma5) & (c < ma5)
            for k, code in enumerate(new_codes):
                js = np.nonzero(below[k, :-1])[0]
                for t in js:
                    d = dates[int(t) + 1]
                    base_exits.setdefault(d, set()).add(code)
                    px = float(open_[cb[k], int(t) + 1])
                    if np.isfinite(px) and px > 0:
                        base_exit_open.setdefault(d, {})[code] = round(px, 4)
        sched["exit_by_date"] = {d: sorted(v) for d, v in base_exits.items() if v}
        sched["exit_open_by_date"] = {d: v for d, v in base_exit_open.items() if v}
        m = dict(sched.get("meta") or {})
        m.update({
            "weak_offense_variant": name,
            "weak_offense_spec": spec,
            "weak_offense_signals": len(rows),
            "weak_offense_signal_days": len(buys_new),
            "weak_offense_codes": len({row["code"] for row in rows}),
            "weak_offense_rule": ("comp<40 + " + spec.get("mode", "strict")
                                  + (" relaxed_only(green)" if spec.get("mode") == "relaxed" else " R2")
                                  + " + filters=" + json.dumps(spec, ensure_ascii=False)),
        })
        sched["meta"] = m
        out_fp = out_dir / f"{name}.json"
        out_fp.write_text(json.dumps(sched, ensure_ascii=False), encoding="utf-8")
        print("%-26s signals=%-5d days=%-4d codes=%-4d rows=%s"
              % (name, len(rows), len(buys_new), len({r['code'] for r in rows}), spec))


if __name__ == "__main__":
    main()
