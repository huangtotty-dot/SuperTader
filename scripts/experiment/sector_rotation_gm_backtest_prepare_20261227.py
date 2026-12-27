# -*- coding: utf-8 -*-
"""生成板块轮动策略 GM 回测信号日历（PIT，2018-06~2026-12，概念主板块，口径=实盘引擎）。

输入：t_io/validation/sector_rotation_ma5_ext_20261226/{ext_panel.npz,ext_meta.json,
      board_daily_concept.parquet,events_concept/*.parquet}
输出：<out>/schedule.json
  {"dates":[...], "buy_by_date":{exec_date:[signal,...]}, "exit_by_date":{exec_date:[code,...]},
   "meta":{...}}
  · 口径直接读 strategies.sector_rotation_ma5.DEFAULT_CONFIG（R2：Top5/pct60>=0.4/
    pct20>=0.4/不回避大成交额；v1.6：按 composite_temp.comp，comp>=40 且放宽后
    launch 线下>=2日&dd<=-10%，平稳(40~60) weak60/20>=0.2，强势(>=60) 取消弱过滤；
    板块仍要求绝对 b_ret1>=2%，放宽-only 信号还要求全市场 mkt_ret1>0；
    同板块排名内“核心”（pct60/20>=0.4）优先于宽口径信号占槽；
    弱势 comp<40 暂停新开仓；comp 缺失时维持 R2 严格）。
  · 信号日 t 收盘产生 → 执行日 d=t+1 开盘买；signal 内带 d 的开盘价供槽位 sizing。
  · 离场：t 收盘 close<MA5 → d=t+1 开盘卖（仅对曾出现在买入信号里的代码预计算）。
"""
from __future__ import annotations
import glob, json, sys
from pathlib import Path
import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
EXT = BASE / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"

from strategies.sector_rotation_ma5 import (  # noqa: E402
    DEFAULT_CONFIG as CFG, COMPOSITE_TEMP_DEFAULT, load_composite_temp,
)

EXCLUDE = set(CFG.exclude_boards)
MIN_MEMBERS = CFG.board_min_members

def main(out_path=None):
    out_path = Path(out_path) if out_path else (BASE / "t_io" / "validation" / "sector_rotation_gm_backtest_20261227" / "schedule.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    meta = json.loads((EXT / "ext_meta.json").read_text(encoding="utf-8"))
    dates = list(meta["dates"])
    codes = list(meta["codes"])
    ci = {c: i for i, c in enumerate(codes)}
    di = {d: i for i, d in enumerate(dates)}
    T = len(dates)
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    open_ = z["open"]; close = z["close"]

    # 1) 板块启动分 s_breakout2（与实盘 score_boards 同公式）
    bd = pd.read_parquet(EXT / "board_daily_concept.parquet")
    el = bd[(bd["n"] >= MIN_MEMBERS) & (~bd["board"].isin(EXCLUDE))].copy()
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

    # 2) 事件（首次站上MA5）→ 触发 + 弱转强精选（与实盘 generate_signals 同口径）
    files = sorted(glob.glob(str(EXT / "events_concept" / "*.parquet")))
    cols = ["code", "date", "board", "ret1", "below_streak_prev", "dd60", "b_ret1",
            "rank_ret1", "pct_ret60", "pct_ret20", "pct_amt", "mkt_ret1"]
    ev = pd.concat([pd.read_parquet(f, columns=cols) for f in files], ignore_index=True)
    ev = ev.merge(topn, on=["date", "board"], how="inner")
    def _core_mask(streak_min, dd_max, use_weak=True, weak60=None, weak20=None, rel_board=False):
        mm = (
            (ev["below_streak_prev"] >= streak_min)
            & (ev["dd60"] <= dd_max)
            & (ev["ret1"] >= CFG.trigger_ret1_pct)
            & (ev["ret1"] >= CFG.strong_ret1_pct)
        )
        if rel_board:
            mm &= (ev["b_ret1"] >= ev["mkt_ret1"])
        else:
            mm &= (ev["b_ret1"] >= CFG.trigger_board_ret1_pct)
        if CFG.require_non_leader:
            mm &= (ev["rank_ret1"] > 1)
        if use_weak:
            w60 = CFG.weak_ret60_pct if weak60 is None else weak60
            w20 = CFG.weak_ret20_pct if weak20 is None else weak20
            mm &= (ev["pct_ret60"] >= w60) & (ev["pct_ret20"] >= w20)
        if CFG.avoid_large_amount:
            mm &= (ev["pct_amt"] > CFG.large_amount_pct)
        return mm
    # R2 严格（弱势/无情绪数据）
    m_strict = _core_mask(CFG.launch_below_days, CFG.launch_dd60_pct, use_weak=True)
    ev["_strict"] = m_strict
    m = m_strict
    if CFG.sentiment_relax_enabled:
        comp_map = load_composite_temp(COMPOSITE_TEMP_DEFAULT)
        ev["comp"] = ev["date"].map(comp_map)
        stable = (ev["comp"] >= CFG.sentiment_stable_min) & (ev["comp"] < CFG.sentiment_strong_min)
        strong = ev["comp"] >= CFG.sentiment_strong_min
        m_relax = _core_mask(
            CFG.sentiment_relax_launch_below_days, CFG.sentiment_relax_launch_dd60_pct,
            use_weak=True,
            weak60=CFG.sentiment_relax_weak_ret60_pct,
            weak20=CFG.sentiment_relax_weak_ret20_pct,
            rel_board=bool(CFG.sentiment_relax_rel_board))
        m_strong = _core_mask(
            CFG.sentiment_relax_launch_below_days, CFG.sentiment_relax_launch_dd60_pct,
            use_weak=True,
            weak60=CFG.sentiment_strong_weak_ret60_pct,
            weak20=CFG.sentiment_strong_weak_ret20_pct,
            rel_board=bool(CFG.sentiment_relax_rel_board))
        if CFG.sentiment_relax_require_mkt_up:
            up = ev["mkt_ret1"] > CFG.sentiment_relax_mkt_min
            m_relax = m_relax & up
            m_strong = m_strong & up
        m = m | (stable & m_relax) | (strong & m_strong)
    if CFG.sentiment_weak_no_entry and "comp" in ev.columns:
        weak = ev["comp"].notna() & (ev["comp"] < CFG.sentiment_stable_min)
        m = m & (~weak)
    sig = ev[m].copy()
    sig["relaxed_only"] = ~sig["_strict"].astype(bool)
    # 核心口径：仍满足 R2 弱转强 pct60/20>=0.4（launch/板块可享受情绪放宽）
    sig["_core"] = _core_mask(
        CFG.sentiment_relax_launch_below_days, CFG.sentiment_relax_launch_dd60_pct,
        use_weak=True, weak60=CFG.weak_ret60_pct, weak20=CFG.weak_ret20_pct)
    sig["_core"] = sig["_core"] | sig["_strict"].astype(bool)
    sig["core"] = sig["_core"].astype(bool)
    sig["t_idx"] = sig["date"].map(di)
    sig = sig[sig["t_idx"] + 1 < T].copy()
    sig["exec_date"] = sig["t_idx"].map(lambda t: dates[int(t) + 1])
    # 执行日开盘价（缺 bar 的跳过）
    rows = []
    for r in sig.itertuples(index=False):
        i = ci.get(str(r.code)); d = int(r.t_idx) + 1
        if i is None:
            continue
        px = float(open_[i, d])
        if not np.isfinite(px) or px <= 0:
            continue
        rows.append({
            "code": str(r.code), "name": "", "board": str(r.board),
            "board_rank": int(r.board_rank), "board_score": round(float(r.s_breakout2), 4),
            "signal_date": str(r.date), "exec_date": str(r.exec_date),
            "close": round(float(close[i, int(r.t_idx)]), 3) if np.isfinite(close[i, int(r.t_idx)]) else None,
            "ret1": round(float(r.ret1), 2),
            "rank_ret1_in_board": int(r.rank_ret1),
            "pct_ret60_in_board": round(float(r.pct_ret60), 3),
            "pct_ret20_in_board": round(float(r.pct_ret20), 3),
            "pct_amt_in_board": round(float(r.pct_amt), 3),
            "dd60": round(float(r.dd60), 2), "below_streak_prev": int(r.below_streak_prev),
            "exec_open": round(px, 4),
            "relaxed_only": bool(getattr(r, "relaxed_only", False)),
            "core": bool(getattr(r, "core", False)),
        })
    sig2 = pd.DataFrame(rows)
    if sig2.empty:
        raise SystemExit("no signals generated")
    sig2["relaxed_only"] = sig2["relaxed_only"].astype(bool)
    sig2["core"] = sig2["core"].astype(bool)
    sig2 = sig2.sort_values(["exec_date", "board_rank", "core", "ret1", "code"],
                            ascending=[True, True, False, False, True])
    buys = {d: g.drop(columns=["exec_date"]).to_dict("records") for d, g in sig2.groupby("exec_date")}
    buy_codes = sorted(sig2["code"].unique())

    # 3) 离场日历：close<MA5 → 次日开盘卖（仅 buy_codes；cff 前值填充与实盘一致）
    cb = np.array([ci[c] for c in buy_codes], dtype=np.int32)
    c = close[cb].astype(np.float64)
    cff = pd.DataFrame(c.T).ffill().to_numpy().T
    ma5 = pd.DataFrame(cff.T).rolling(5, min_periods=5).mean().to_numpy().T
    below = np.isfinite(c) & np.isfinite(ma5) & (c < ma5)
    exits = {}
    exit_open = {}
    for k, code in enumerate(buy_codes):
        js = np.nonzero(below[k, :-1])[0]  # t 收盘破线 → t+1 卖
        for t in js:
            d = dates[int(t) + 1]
            exits.setdefault(d, []).append(code)
            px = float(open_[cb[k], int(t) + 1])
            if np.isfinite(px) and px > 0:
                exit_open.setdefault(d, {})[code] = round(px, 4)
    for d in exits:
        exits[d] = sorted(set(exits[d]))

    payload = {
        "schema": "sector-rotation-gm-backtest-schedule.v1",
        "meta": {
            "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
            "date_start": dates[0], "date_end": dates[-1],
            "board_system": "concept_primary",
            "universe_codes": len(codes),
            "n_signal_days": len(buys), "n_signals": int(len(sig2)),
            "unique_buy_codes": len(buy_codes),
            "first_signal_date": str(sig2["signal_date"].min()),
            "last_signal_date": str(sig2["signal_date"].max()),
            "first_exec_date": min(buys), "last_exec_date": max(buys),
            "criteria": (
                "Top%d s_breakout2 + reclaim + launch(>=%gd,dd60<=%g%%) + ret1>=%g & b_ret1>=%g"
                " + ret1>=%g & rank1>%d & pct60>=%g & pct20>=%g"
                % (CFG.top_n_boards, CFG.launch_below_days, CFG.launch_dd60_pct,
                   CFG.trigger_ret1_pct, CFG.trigger_board_ret1_pct, CFG.strong_ret1_pct,
                   1 if CFG.require_non_leader else 0, CFG.weak_ret60_pct, CFG.weak_ret20_pct)
                + ("" if not CFG.avoid_large_amount else " & pct_amt>%g" % CFG.large_amount_pct)
                + (" | sentiment comp>=%g: launch>=%dd/dd<=%g%% + weak60/20>=%g/%g(stable) %g/%g(strong) + board_abs>=%g + relaxed_only_mkt>=%g(%s) + core_first(%s) + weak_pause(True)"
                   % (CFG.sentiment_stable_min, CFG.sentiment_relax_launch_below_days,
                      CFG.sentiment_relax_launch_dd60_pct, CFG.sentiment_relax_weak_ret60_pct,
                      CFG.sentiment_relax_weak_ret20_pct,
                      CFG.sentiment_strong_weak_ret60_pct, CFG.sentiment_strong_weak_ret20_pct,
                      CFG.trigger_board_ret1_pct, CFG.sentiment_relax_mkt_min,
                      CFG.sentiment_relax_require_mkt_up, not CFG.sentiment_relax_rel_board)
                   if CFG.sentiment_relax_enabled else "")
            ),
        },
        "dates": dates,
        "buy_by_date": buys,
        "exit_by_date": exits,
        "exit_open_by_date": exit_open,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(payload["meta"], ensure_ascii=False, indent=1))
    print("size MB", round(out_path.stat().st_size / 1e6, 2), "exit_days", len(exits))
    # 每年信号数
    print("by year:", sig2["exec_date"].str[:4].value_counts().sort_index().to_dict())

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
