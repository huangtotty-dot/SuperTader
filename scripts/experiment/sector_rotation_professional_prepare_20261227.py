# -*- coding: utf-8 -*-
"""重建板块轮动策略的 PIT 信号日历，严格对齐实盘 250 根 K 线口径。

数据源为本地 GM ADJUST_PREV 全市场日线。仅做离线研究，不读写生产状态。
输出供 professional backtest 与 GM 独立回测交叉核验使用。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
EXT = BASE / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
OUT = BASE / "t_io" / "validation" / "sector_rotation_professional_20261227"
END_DATE = "2026-12-22"  # 2026-12-23 本地数据仅 1 只股票，明确剔除
MIN_HISTORY_BARS = 250
MIN_MEMBERS = 20
EXCLUDE = {"同花顺中特估100", "同花顺漂亮100"}


def _roll(a: np.ndarray, w: int) -> np.ndarray:
    return pd.DataFrame(a.T).rolling(w, min_periods=w).mean().to_numpy().T


def _shift(a: np.ndarray, n: int = 1) -> np.ndarray:
    out = np.full_like(a, np.nan)
    if n == 0:
        return a.copy()
    out[:, n:] = a[:, :-n]
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    meta = json.loads((EXT / "ext_meta.json").read_text(encoding="utf-8"))
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    end_idx = list(meta["dates"]).index(END_DATE)
    dates = list(meta["dates"])[: end_idx + 1]
    codes = list(meta["codes"])
    T = len(dates)
    close_all = z["close"][:, :T]
    open_all = z["open"][:, :T]
    high_all = z["high"][:, :T]
    low_all = z["low"][:, :T]
    volume_all = z["volume"][:, :T]
    amount_all = z["amount"][:, :T]
    ci = {c: i for i, c in enumerate(codes)}
    di = {d: i for i, d in enumerate(dates)}
    concept = meta["board_systems"]["concept"]
    code_to_board_idx = concept["code_to_idx"]

    board_frames = []
    event_frames = []
    for board_idx, board in enumerate(concept["names"]):
        idx = np.array([i for i, c in enumerate(codes) if code_to_board_idx.get(c, -1) == board_idx], dtype=np.int32)
        if len(idx) == 0:
            continue
        bcodes = np.array(codes, dtype=object)[idx]
        c = close_all[idx].astype(np.float64)
        o = open_all[idx].astype(np.float64)
        v = volume_all[idx].astype(np.float64)
        amt_raw = amount_all[idx].astype(np.float64)
        bar_ok = np.isfinite(c)
        hist_n = np.cumsum(bar_ok, axis=1)
        eligible = bar_ok & (hist_n >= MIN_HISTORY_BARS)
        cff = pd.DataFrame(c.T).ffill().to_numpy().T
        ma5 = _roll(cff, 5)
        ma20 = _roll(cff, 20)
        prev_close = _shift(cff)
        prev_ma5 = _shift(ma5)
        ret1 = cff / prev_close - 1.0
        ret20 = cff / _shift(cff, 20) - 1.0
        ret60 = cff / _shift(cff, 60) - 1.0
        # 与实盘一致：当前有 bar 且历史达到 250 根；上一有效收盘可跨越停牌日。
        reclaim = eligible & (c > ma5) & (prev_close < prev_ma5)
        below = cff < ma5
        below_streak = np.zeros((len(idx), T), dtype=np.int32)
        run = np.zeros(len(idx), dtype=np.int32)
        for t in range(T):
            run = np.where(bar_ok[:, t] & below[:, t], run + 1,
                           np.where(bar_ok[:, t], 0, run))
            below_streak[:, t] = run
        streak_prev = np.zeros_like(below_streak)
        streak_prev[:, 1:] = below_streak[:, :-1]
        hi60 = pd.DataFrame(cff.T).rolling(60, min_periods=60).max().to_numpy().T
        dd60 = cff / hi60 - 1.0
        amt = np.where(np.isfinite(amt_raw) & (amt_raw > 0), amt_raw, c * v)

        cnt = eligible.sum(axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            b_ret1 = np.nanmean(np.where(eligible, ret1, np.nan), axis=0) * 100.0
            b_ret20 = np.nanmean(np.where(eligible, ret20, np.nan), axis=0) * 100.0
        b_pct5 = np.divide((eligible & (c > ma5)).sum(axis=0), np.maximum(cnt, 1)) * 100.0
        b_pct20 = np.divide((eligible & (c > ma20)).sum(axis=0), np.maximum(cnt, 1)) * 100.0
        b_reclaim = np.divide((eligible & reclaim).sum(axis=0), np.maximum(cnt, 1)) * 100.0
        board_frames.append(pd.DataFrame({
            "date": dates, "board": board, "n": cnt.astype(np.int32),
            "b_ret1": b_ret1, "b_ret20": b_ret20,
            "b_pct5": b_pct5, "b_pct20": b_pct20, "b_reclaim_frac": b_reclaim,
        }))

        # 板块内横截面排名只使用当时可进入实盘 features 的股票。
        r1 = pd.DataFrame(np.where(eligible, ret1, np.nan).T).rank(
            axis=1, ascending=False, method="min").to_numpy().T
        p20 = pd.DataFrame(np.where(eligible, ret20, np.nan).T).rank(
            axis=1, ascending=False, pct=True, method="average").to_numpy().T
        p60 = pd.DataFrame(np.where(eligible, ret60, np.nan).T).rank(
            axis=1, ascending=False, pct=True, method="average").to_numpy().T
        pa = pd.DataFrame(np.where(eligible, amt, np.nan).T).rank(
            axis=1, ascending=False, pct=True, method="average").to_numpy().T
        ii, tt = np.nonzero(reclaim)
        if len(ii) == 0:
            continue
        event_frames.append(pd.DataFrame({
            "code": bcodes[ii], "date": np.array(dates, dtype=object)[tt], "board": board,
            "t_idx": tt.astype(np.int32), "ret1": ret1[ii, tt] * 100.0,
            "below_streak_prev": streak_prev[ii, tt], "dd60": dd60[ii, tt] * 100.0,
            "b_ret1": b_ret1[tt], "rank_ret1": r1[ii, tt],
            "pct_ret60": p60[ii, tt], "pct_ret20": p20[ii, tt], "pct_amt": pa[ii, tt],
        }))
        print(f"[prepare] {board}: stocks={len(idx)} reclaim={len(ii)}", flush=True)

    bd = pd.concat(board_frames, ignore_index=True)
    ev = pd.concat(event_frames, ignore_index=True)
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
    top3 = el[el["board_rank"] <= 3][["date", "board", "board_rank", "s_breakout2"]]
    sig = ev.merge(top3, on=["date", "board"], how="inner")
    mask = ((sig["below_streak_prev"] >= 5) & (sig["dd60"] <= -15.0)
            & (sig["ret1"] >= 5.0) & (sig["b_ret1"] >= 2.0)
            & (sig["ret1"] >= 8.0) & (sig["rank_ret1"] > 1)
            & (sig["pct_ret60"] >= 0.6) & (sig["pct_ret20"] >= 0.5)
            & (sig["pct_amt"] > 0.20))
    sig = sig[mask].copy()
    sig = sig[sig["t_idx"] + 1 < T].copy()
    sig["exec_date"] = sig["t_idx"].map(lambda t: dates[int(t) + 1])

    rows = []
    for r in sig.itertuples(index=False):
        i = ci[str(r.code)]
        d = int(r.t_idx) + 1
        px = float(open_all[i, d]) if np.isfinite(open_all[i, d]) else None
        rows.append({
            "code": str(r.code), "name": "", "board": str(r.board),
            "board_rank": int(r.board_rank), "board_score": round(float(r.s_breakout2), 6),
            "signal_date": str(r.date), "exec_date": str(r.exec_date),
            "close": round(float(close_all[i, int(r.t_idx)]), 4),
            "ret1": round(float(r.ret1), 4), "rank_ret1_in_board": int(r.rank_ret1),
            "pct_ret60_in_board": round(float(r.pct_ret60), 6),
            "pct_ret20_in_board": round(float(r.pct_ret20), 6),
            "pct_amt_in_board": round(float(r.pct_amt), 6),
            "dd60": round(float(r.dd60), 4), "below_streak_prev": int(r.below_streak_prev),
            "exec_open": round(px, 4) if px is not None else None,
        })
    sig2 = pd.DataFrame(rows).sort_values(["exec_date", "board_rank", "ret1", "code"],
                                          ascending=[True, True, False, True])
    buys = {d: g.drop(columns=["exec_date"]).to_dict("records")
            for d, g in sig2.groupby("exec_date")}
    buy_codes = sorted(sig2["code"].unique())

    exits, exit_open = {}, {}
    for code in buy_codes:
        i = ci[code]
        c = close_all[i].astype(np.float64)
        cff = pd.Series(c).ffill().to_numpy()
        ma5 = pd.Series(cff).rolling(5, min_periods=5).mean().to_numpy()
        below = np.isfinite(c) & np.isfinite(ma5) & (c < ma5)
        for t in np.nonzero(below[:-1])[0]:
            d = dates[int(t) + 1]
            exits.setdefault(d, []).append(code)
            px = float(open_all[i, int(t) + 1])
            if np.isfinite(px) and px > 0:
                exit_open.setdefault(d, {})[code] = round(px, 4)
    for d in exits:
        exits[d] = sorted(set(exits[d]))

    payload = {
        "schema": "sector-rotation-professional-schedule.v1",
        "meta": {
            "date_start": dates[0], "date_end": dates[-1],
            "board_system": "concept_primary_current_snapshot",
            "universe_codes": len(codes), "min_history_bars": MIN_HISTORY_BARS,
            "n_signal_days": len(buys), "n_signals": int(len(sig2)),
            "unique_buy_codes": len(buy_codes),
            "first_signal_date": str(sig2["signal_date"].min()),
            "last_signal_date": str(sig2["signal_date"].max()),
            "first_exec_date": min(buys), "last_exec_date": max(buys),
            "criteria": "Top3 s_breakout2 + reclaim + launch + ret1>=8 + non-leader + weak20/60 + amount filter",
            "source": "GM ADJUST_PREV local panel; 2026-12-23 excluded as incomplete",
            "source_panel_sha256": _sha256(EXT / "ext_panel.npz"),
            "source_meta_sha256": _sha256(EXT / "ext_meta.json"),
            "lookahead_control": "signal at t close; execution at next market session open; no future data in features",
            "survivorship_control": "stock price panel includes delisted names; current concept membership remains a headline limitation",
        },
        "dates": dates, "buy_by_date": buys,
        "exit_by_date": exits, "exit_open_by_date": exit_open,
    }
    (OUT / "schedule.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    sig2.to_csv(OUT / "signals.csv", index=False, encoding="utf-8-sig")
    el.to_parquet(OUT / "board_scores.parquet", index=False)
    print(json.dumps(payload["meta"], ensure_ascii=False, indent=2), flush=True)
    print("signals by exec year", sig2["exec_date"].str[:4].value_counts().sort_index().to_dict(), flush=True)


if __name__ == "__main__":
    main()
