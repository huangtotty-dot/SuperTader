# -*- coding: utf-8 -*-
"""扩展样本（2018-06~2026-12）事件/板块日频特征构建（按板块分块，内存友好）。

输出（t_io/validation/sector_rotation_ma5_ext_20261226/）：
  market_daily.parquet
  board_daily_sw.parquet / board_daily_concept.parquet
  events_sw/*.parquet / events_concept/*.parquet  （每个板块一个文件，避免单表内存峰值）

口径与原 3.3 年样本一致（core.ma_reclaim 同口径），新增板块内相对强度/分位特征。
"""
from __future__ import annotations
import json, sys
from pathlib import Path
import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
OUT = BASE / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
sys.path.insert(0, str(BASE))
from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK  # noqa: E402

LIM_MAIN = 9.5
LIM_GROWTH = 19.5


def _roll(a, w, minp=None):
    return pd.DataFrame(a.T).rolling(w, min_periods=w if minp is None else minp).mean().to_numpy().T.astype(np.float32)


def _roll_sum(a, w, minp=None):
    return pd.DataFrame(a.T).rolling(w, min_periods=w if minp is None else minp).sum().to_numpy().T.astype(np.float32)


def market_daily(open_, close, dates):
    N, T = close.shape
    acc = {k: np.zeros(T, dtype=np.float64) for k in
           ["ret1_s", "ret1_c", "ret5_s", "ret5_c", "amt_s", "a5", "a20", "ok"]}
    step = 800
    for s in range(0, N, step):
        e = min(N, s + step)
        c = close[s:e].astype(np.float32)
        cff = pd.DataFrame(c.T).ffill().to_numpy().T.astype(np.float32)
        ok = ~np.isnan(c)
        ma5 = _roll(cff, 5); ma20 = _roll(cff, 20)
        prev = np.roll(cff, 1, axis=1); prev[:, 0] = np.nan
        with np.errstate(invalid="ignore", divide="ignore"):
            r1 = cff / prev - 1.0
            r5 = np.full_like(cff, np.nan); r5[:, 5:] = cff[:, 5:] / cff[:, :-5] - 1.0
            amt = np.where(ok, open_ * 0 + close[s:e] * 0, np.nan)  # placeholder replaced below
        acc["ret1_s"] += np.nansum(r1, axis=0); acc["ret1_c"] += ok.sum(axis=0)
        acc["ret5_s"] += np.nansum(r5, axis=0); acc["ret5_c"] += np.isfinite(r5).sum(axis=0)
        acc["a5"] += ((c > ma5) & ok).sum(axis=0); acc["a20"] += ((c > ma20) & ok).sum(axis=0)
        acc["ok"] += ok.sum(axis=0)
    return acc


def process_group(idx, sysname, board_name, board_idx, dates, arrs, mkt, out_dir, ev_dir):
    o = arrs["open"][idx]; h = arrs["high"][idx]; l = arrs["low"][idx]
    c = arrs["close"][idx]; v = arrs["volume"][idx]; amt_raw = arrs["amount"][idx]
    codes = arrs["codes"][idx]
    N, T = c.shape
    bar_ok = ~np.isnan(c)
    cff = pd.DataFrame(c.T).ffill().to_numpy().T.astype(np.float32)
    off = pd.DataFrame(o.T).ffill().to_numpy().T.astype(np.float32)
    hff = pd.DataFrame(h.T).ffill().to_numpy().T.astype(np.float32)
    lff = pd.DataFrame(l.T).ffill().to_numpy().T.astype(np.float32)
    vz = np.nan_to_num(v, nan=0.0).astype(np.float32)
    amt = np.nan_to_num(amt_raw, nan=0.0).astype(np.float32)

    ma5 = _roll(cff, 5); ma10 = _roll(cff, 10); ma20 = _roll(cff, 20); ma60 = _roll(cff, 60)
    ma5_prev = np.roll(ma5, 1, axis=1); ma5_prev[:, 0] = np.nan
    prev_close = np.roll(cff, 1, axis=1); prev_close[:, 0] = np.nan
    prev_bar_ok = np.roll(bar_ok, 1, axis=1); prev_bar_ok[:, 0] = False

    reclaim = bar_ok & prev_bar_ok & (c > ma5) & (prev_close < ma5_prev)
    below = cff < ma5
    below_streak = np.zeros((N, T), dtype=np.int16)
    run = np.zeros(N, dtype=np.int16)
    for t in range(T):
        run = np.where(bar_ok[:, t] & below[:, t], run + 1, np.where(bar_ok[:, t], 0, run))
        below_streak[:, t] = run
    streak_prev = np.roll(below_streak, 1, axis=1); streak_prev[:, 0] = 0

    # outcomes: MA5 break exit
    below_t = bar_ok & (c < ma5)
    next_break = np.full((N, T), -1, dtype=np.int32)
    nb = np.full(N, -1, dtype=np.int32)
    for t in range(T - 1, -1, -1):
        next_break[:, t] = nb
        nb = np.where(below_t[:, t], t, nb)
    next_valid_open = np.full((N, T), -1, dtype=np.int32)
    nv = np.full(N, -1, dtype=np.int32)
    for t in range(T - 1, -1, -1):
        next_valid_open[:, t] = nv
        nv = np.where(~np.isnan(o[:, t]), t, nv)
    next_open_ok = np.zeros((N, T), dtype=bool)
    next_open_ok[:, :T - 1] = ~np.isnan(o[:, 1:])
    nxt_open = np.full((N, T), np.nan, dtype=np.float32)
    nxt_open[:, :T - 1] = o[:, 1:]
    gap_next = nxt_open / c - 1.0
    limcol = np.where(np.array([str(x).startswith(("30", "68")) for x in codes])[:, None], LIM_GROWTH, LIM_MAIN).astype(np.float32)[:, 0] / 100.0
    limit = limcol[:, None]
    # forward returns
    fwd = {}
    for hh in (1, 2, 3, 5, 10, 20, 40):
        f = np.full((N, T), np.nan, dtype=np.float32)
        if hh < T:
            f[:, :T - hh] = cff[:, hh:] / cff[:, :T - hh] - 1.0
        fwd[hh] = f

    def ret_n(n):
        r = np.full((N, T), np.nan, dtype=np.float32)
        r[:, n:] = cff[:, n:] / cff[:, :-n] - 1.0
        return r
    ret1_full = np.full((N, T), np.nan, dtype=np.float32)
    ret1_full[:, 1:] = cff[:, 1:] / cff[:, :-1] - 1.0
    ret3, ret5, ret10, ret20, ret60 = ret_n(3), ret_n(5), ret_n(10), ret_n(20), ret_n(60)
    vol_ma5 = _roll(np.where(bar_ok, v, np.nan), 5)
    vol_ma20 = _roll(np.where(bar_ok, v, np.nan), 20)
    vr5 = v / vol_ma5; vr20 = v / vol_ma20
    amt_ma20 = _roll(np.where(bar_ok, amt, np.nan), 20)
    amt_ratio = amt / amt_ma20
    log_amt20 = np.log10(np.maximum(amt_ma20, 1.0))
    hi60 = pd.DataFrame(cff.T).rolling(60, min_periods=20).max().to_numpy().T.astype(np.float32)
    lo60 = pd.DataFrame(cff.T).rolling(60, min_periods=20).min().to_numpy().T.astype(np.float32)
    dd60 = cff / hi60 - 1.0
    up60 = cff / lo60 - 1.0
    vol20 = pd.DataFrame(ret1_full.T).rolling(20, min_periods=15).std().to_numpy().T.astype(np.float32)
    ma20_slope20 = np.full((N, T), np.nan, dtype=np.float32); ma20_slope20[:, 20:] = ma20[:, 20:] / ma20[:, :-20] - 1.0
    ma60_slope20 = np.full((N, T), np.nan, dtype=np.float32); ma60_slope20[:, 20:] = ma60[:, 20:] / ma60[:, :-20] - 1.0
    st = np.stack([ma5, ma10, ma20], axis=-1)
    spread_short = (np.nanmax(st, axis=-1) - np.nanmin(st, axis=-1)) / cff * 100.0
    sa = np.stack([ma5, ma10, ma20, ma60], axis=-1)
    spread_all = (np.nanmax(sa, axis=-1) - np.nanmin(sa, axis=-1)) / cff * 100.0
    lu = (ret1_full >= limit).astype(np.float32); lu[:, 0] = 0
    lu5 = _roll_sum(lu, 5, minp=1)
    rng = (h - l) / prev_close
    close_pos = (c - l) / np.where((h - l) > 0, h - l, np.nan)
    gap = o / prev_close - 1.0

    # ── 板块日频特征 ──
    ok = bar_ok
    cnt = ok.sum(0).astype(np.float64)
    with np.errstate(invalid="ignore"):
        b_ret1 = np.nanmean(ret1_full, axis=0)
        b_ret5 = np.nanmean(ret5, axis=0)
        b_ret20 = np.nanmean(ret20, axis=0)
        b_ret60 = np.nanmean(ret60, axis=0)
        a5 = (c > ma5) & ok; a20 = (c > ma20) & ok
        pct5 = np.where(cnt > 0, a5.sum(0) / np.maximum(cnt, 1) * 100.0, np.nan)
        pct20 = np.where(cnt > 0, a20.sum(0) / np.maximum(cnt, 1) * 100.0, np.nan)
        bull = (ma60 / np.roll(ma60, 20, axis=1) - 1.0) > 0.03
        bull[:, :80] = False
        pct_bull = np.where(cnt > 0, (bull & ok).sum(0) / np.maximum(cnt, 1) * 100.0, np.nan)
        lu_cnt = (lu > 0).sum(0).astype(np.float64)
        b_amt = amt.sum(0).astype(np.float64)
        reclaim_frac = np.where(cnt > 0, reclaim.sum(0) / np.maximum(cnt, 1) * 100.0, np.nan)

    bd = pd.DataFrame({
        "date": dates, "system": sysname, "board": board_name, "board_idx": board_idx,
        "n": cnt.astype(np.int32), "b_ret1": b_ret1, "b_ret5": b_ret5, "b_ret20": b_ret20, "b_ret60": b_ret60,
        "b_pct5": pct5, "b_pct20": pct20, "b_pct_bull": pct_bull, "b_lu": lu_cnt,
        "b_amt": b_amt, "b_reclaim_frac": reclaim_frac,
    })
    bd["b_rel1"] = bd["b_ret1"] - mkt["mkt_ret1"].values
    bd["b_rel5"] = bd["b_ret5"] - mkt["mkt_ret5"].values
    bd["b_rel20"] = bd["b_ret20"] - mkt["mkt_ret20"].values
    bd["b_rel60"] = bd["b_ret60"] - mkt["mkt_ret60"].values
    out_dir.mkdir(parents=True, exist_ok=True)
    bd.to_parquet(out_dir / f"bd_{sysname}_{board_idx:02d}.parquet", index=False)

    # ── 事件 ──
    ii, tt = np.nonzero(reclaim)
    if len(ii) == 0:
        return
    def v(a): return a[ii, tt]
    y_rt = np.full(len(ii), np.nan, dtype=np.float32)
    y_days = np.full(len(ii), np.nan, dtype=np.float32)
    y_trunc = np.zeros(len(ii), dtype=bool)
    entry_ok = next_open_ok[ii, tt]
    j = next_break[ii, tt]
    ex = np.where(j >= 0, next_valid_open[ii, np.clip(j, 0, T - 1)], -1)
    valid_ex = entry_ok & (j >= 0) & (ex >= 0)
    ent_px = nxt_open[ii, tt]
    exit_px = np.full(len(ii), np.nan, dtype=np.float32)
    if valid_ex.any():
        exit_px[valid_ex] = o[ii[valid_ex], ex[valid_ex]]
    # trunc / no valid exit: use last close of stock at T-1
    y_trunc = entry_ok & ~valid_ex
    exit_px[y_trunc] = cff[ii[y_trunc], T - 1]
    y_rt = (exit_px * (1 - FEE_SELL_STOCK) / (ent_px * (1 + FEE_BUY_STOCK)) - 1.0) * 100.0
    y_days = np.where(valid_ex, ex - (tt + 1), (T - 1) - (tt + 1)).astype(np.float32)
    y_rt = np.where(entry_ok, y_rt, np.nan)

    # ── 板块内横截面分位/排名 ──
    def rank_feat(mat, asc=False, name=None):
        df = pd.DataFrame(mat.T)  # T × n
        rk = df.rank(axis=1, ascending=asc, pct=False, method="min").to_numpy().T.astype(np.float32)
        pc = df.rank(axis=1, ascending=asc, pct=True, method="average").to_numpy().T.astype(np.float32)
        return rk[ii, tt], pc[ii, tt]
    def rank_only(mat, asc=False):
        df = pd.DataFrame(mat.T)
        return df.rank(axis=1, ascending=asc, pct=True, method="average").to_numpy().T.astype(np.float32)[ii, tt]

    rank_ret1, pct_ret1 = rank_feat(ret1_full, False)
    rank_ret5, pct_ret5 = rank_feat(ret5, False)
    rank_ret20, pct_ret20 = rank_feat(ret20, False)
    rank_ret60, pct_ret60 = rank_feat(ret60, False)
    rank_amt, pct_amt = rank_feat(amt, False)
    pct_vr5 = rank_only(vr5, False)
    pct_dd60 = rank_only(dd60, True)       # dd60 越接近0排名越高 → 强势
    pct_dev20 = rank_only(dev20 := (cff / ma20 - 1.0), False)
    pct_dev60 = rank_only((cff / ma60 - 1.0), False)
    pct_ret5 = pct_ret5; pct_ret20 = pct_ret20; pct_ret60 = pct_ret60

    ev = pd.DataFrame({
        "code": np.repeat(codes.astype(str), 0) if False else np.array(codes)[ii],
        "date": np.array(dates)[tt], "board": board_name, "board_idx": board_idx, "t_idx": tt.astype(np.int16),
        "ret1": v(ret1_full) * 100, "ret3": v(ret3) * 100, "ret5": v(ret5) * 100,
        "ret10": v(ret10) * 100, "ret20": v(ret20) * 100, "ret60": v(ret60) * 100,
        "below_streak_prev": v(streak_prev.astype(np.float32)),
        "dev5": (v(cff) / v(ma5) - 1) * 100, "dev10": (v(cff) / v(ma10) - 1) * 100,
        "dev20": v(dev20) * 100, "dev60": (v(cff) / v(ma60) - 1) * 100,
        "ma5_gt_ma10": (v(ma5) > v(ma10)).astype(np.float32),
        "ma10_gt_ma20": (v(ma10) > v(ma20)).astype(np.float32),
        "ma20_gt_ma60": (v(ma20) > v(ma60)).astype(np.float32),
        "ma20_slope20": v(ma20_slope20) * 100, "ma60_slope20": v(ma60_slope20) * 100,
        "spread_short": v(spread_short), "spread_all": v(spread_all),
        "dd60": v(dd60) * 100, "up60": v(up60) * 100, "vol20": v(vol20) * 100,
        "vr5": v(vr5), "vr20": v(vr20), "amt_ratio": v(amt_ratio), "log_amt20": v(log_amt20),
        "gap": v(gap) * 100, "close_pos": v(close_pos), "range": v(rng) * 100, "lu5": v(lu5),
        "rs5": (v(ret5) - b_ret5[tt]) * 100, "rs20": (v(ret20) - b_ret20[tt]) * 100,
        "rs60": (v(ret60) - b_ret60[tt]) * 100,
        "b_ret1": b_ret1[tt] * 100, "b_ret5": b_ret5[tt] * 100, "b_ret20": b_ret20[tt] * 100,
        "b_ret60": b_ret60[tt] * 100, "b_pct5": pct5[tt], "b_pct20": pct20[tt], "b_pct_bull": pct_bull[tt],
        "b_lu": lu_cnt[tt], "b_amt_share": (b_amt[tt] / np.maximum(mkt["mkt_amt"].values[tt], 1.0)) * 100.0,
        "b_reclaim_frac": reclaim_frac[tt], "b_rel5": bd["b_rel5"].values[tt] * 100,
        "b_rel20": bd["b_rel20"].values[tt] * 100, "b_rel60": bd["b_rel60"].values[tt] * 100,
        "b_n": cnt[tt].astype(np.float32),
        "mkt_ret1": mkt["mkt_ret1"].values[tt] * 100, "mkt_pct5": mkt["mkt_pct5"].values[tt], "mkt_pct20": mkt["mkt_pct20"].values[tt],
        "rank_ret1": rank_ret1, "pct_ret1": pct_ret1, "rank_ret5": rank_ret5, "pct_ret5": pct_ret5,
        "rank_ret20": rank_ret20, "pct_ret20": pct_ret20, "rank_ret60": rank_ret60, "pct_ret60": pct_ret60,
        "rank_amt": rank_amt, "pct_amt": pct_amt, "pct_vr5": pct_vr5, "pct_dd60": pct_dd60,
        "pct_dev20": pct_dev20, "pct_dev60": pct_dev60,
        "y_fwd1": v(fwd[1]) * 100, "y_fwd3": v(fwd[3]) * 100, "y_fwd5": v(fwd[5]) * 100,
        "y_fwd10": v(fwd[10]) * 100, "y_fwd20": v(fwd[20]) * 100, "y_fwd40": v(fwd[40]) * 100,
        "y_ma5_rt": y_rt, "y_ma5_days": y_days, "y_trunc": y_trunc, "y_entry_ok": entry_ok,
        "y_next_gap": v(gap_next) * 100,
        "y_next_limit_up": (v(gap_next) >= (limit[:, 0][ii] - 0.003)).astype(np.float32),
    })
    ev.to_parquet(ev_dir / f"ev_{sysname}_{board_idx:02d}.parquet", index=False)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    z = np.load(OUT / "ext_panel.npz", allow_pickle=True)
    meta = json.loads((OUT / "ext_meta.json").read_text(encoding="utf-8"))
    codes = list(meta["codes"]); dates = list(meta["dates"])
    arrs = {k: z[k] for k in ("open", "high", "low", "close", "volume", "amount")}
    arrs["codes"] = np.array(codes)
    N, T = len(codes), len(dates)
    print("panel", N, T, flush=True)

    # 市场日频
    close = arrs["close"]; open_ = arrs["open"]; amt = arrs["amount"]
    acc = {k: np.zeros(T, dtype=np.float64) for k in
           ["ret1_s", "ret1_c", "ret5_s", "ret5_c", "amt_s", "a5", "a20", "ok"]}
    step = 800
    for s in range(0, N, step):
        e = min(N, s + step)
        c = close[s:e].astype(np.float32)
        cff = pd.DataFrame(c.T).ffill().to_numpy().T.astype(np.float32)
        ok = ~np.isnan(c)
        ma5 = _roll(cff, 5); ma20 = _roll(cff, 20)
        prev = np.roll(cff, 1, axis=1); prev[:, 0] = np.nan
        with np.errstate(invalid="ignore", divide="ignore"):
            r1 = cff / prev - 1.0
            r5 = np.full_like(cff, np.nan); r5[:, 5:] = cff[:, 5:] / cff[:, :-5] - 1.0
        acc["ret1_s"] += np.nansum(r1, axis=0); acc["ret1_c"] += ok.sum(axis=0)
        acc["ret5_s"] += np.nansum(r5, axis=0); acc["ret5_c"] += np.isfinite(r5).sum(axis=0)
        acc["a5"] += ((c > ma5) & ok).sum(axis=0); acc["a20"] += ((c > ma20) & ok).sum(axis=0)
        acc["ok"] += ok.sum(axis=0)
        acc["amt_s"] += np.nansum(np.where(ok, amt[s:e], 0.0), axis=0)
        print("  mkt chunk", s, flush=True)
    mkt = pd.DataFrame({
        "date": dates,
        "mkt_ret1": acc["ret1_s"] / np.maximum(acc["ret1_c"], 1),
        "mkt_ret5": acc["ret5_s"] / np.maximum(acc["ret5_c"], 1),
        "mkt_ret20": np.zeros(T), "mkt_ret60": np.zeros(T),
        "mkt_pct5": acc["a5"] / np.maximum(acc["ok"], 1) * 100.0,
        "mkt_pct20": acc["a20"] / np.maximum(acc["ok"], 1) * 100.0,
        "mkt_amt": acc["amt_s"],
    })
    # mkt_ret20/60 用日收益复利
    r1 = mkt["mkt_ret1"].to_numpy()
    for hh in (20, 60):
        out = np.full(T, np.nan)
        for t in range(hh, T):
            out[t] = np.prod(1 + r1[t - hh + 1:t + 1]) - 1
        mkt[f"mkt_ret{hh}"] = out
    mkt.to_parquet(OUT / "market_daily.parquet", index=False)
    print("market daily saved", flush=True)

    for sysname in ("sw", "concept"):
        names = meta["board_systems"][sysname]["names"]
        c2i = meta["board_systems"][sysname]["code_to_idx"]
        b2codes = {k: [] for k in range(len(names))}
        for i, cd in enumerate(codes):
            bi = c2i.get(cd, -1)
            if bi is not None and bi >= 0:
                b2codes[bi].append(i)
        ev_dir = OUT / f"events_{sysname}"; ev_dir.mkdir(exist_ok=True)
        bd_dir = OUT / f"bd_{sysname}"; bd_dir.mkdir(exist_ok=True)
        for bi, bidx in sorted(b2codes.items()):
            if len(bidx) < 5:
                continue
            process_group(np.array(bidx, dtype=np.int32), sysname, names[bi], bi, dates, arrs, mkt, bd_dir, ev_dir)
            print(f"  {sysname} {bi}/{len(names)} {names[bi]} n={len(bidx)}", flush=True)
        # 合并板块日频
        bdfs = [pd.read_parquet(p) for p in sorted(bd_dir.glob("*.parquet"))]
        bd = pd.concat(bdfs, ignore_index=True)
        bd = bd.sort_values(["board", "date"]).reset_index(drop=True)
        bd["b_amt_share"] = bd["b_amt"] / bd.groupby("date")["b_amt"].transform("sum") * 100.0
        bd["b_amt_share_chg20"] = bd.groupby("board")["b_amt_share"].transform(
            lambda s: s / s.rolling(20, min_periods=10).mean() - 1.0) * 100.0
        bd.to_parquet(OUT / f"board_daily_{sysname}.parquet", index=False)
        print(f"{sysname} boards {bd.board.nunique()} rows {len(bd)}", flush=True)

if __name__ == "__main__":
    main()
