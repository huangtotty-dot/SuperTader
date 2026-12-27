# -*- coding: utf-8 -*-
"""板块轮动×首次站上MA5 —— 事件/特征/结果变量构建（离线）。

输出（t_io/validation/sector_rotation_ma5_20261226/）：
  board_daily.parquet   38 主板块 × 850 日 的板块状态（收益/广度/涨停/成交额占比…）
  events.parquet        所有「收盘站上MA5」事件（close>MA5 且 昨收<昨MA5）+ 当日特征 + 前向结果
  feature_meta.json     字段说明

纪律：
  · 所有特征只用 ≤t 的数据；结果变量只用 t 之后的数据，二者列名分前缀 `y_`。
  · 信号在 t 收盘确认，可执行口径：t+1 开盘买入；破线=收盘<MA5，次交易日开盘卖出。
  · 无网络、无随机数。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
OUT = BASE / "t_io" / "validation" / "sector_rotation_ma5_20261226"
sys.path.insert(0, str(BASE))
from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK  # noqa: E402

COST_RT = FEE_BUY_STOCK + FEE_SELL_STOCK
LIM_MAIN = 9.5
LIM_GROWTH = 19.5


def _roll_mean(a: np.ndarray, w: int, minp: int | None = None) -> np.ndarray:
    """沿时间轴(1)的滚动均值，NaN 不参与（min_periods 默认 w）。"""
    df = pd.DataFrame(a.T)
    return df.rolling(w, min_periods=w if minp is None else minp).mean().to_numpy().T.astype(np.float32)


def _roll_sum(a: np.ndarray, w: int, minp: int | None = None) -> np.ndarray:
    df = pd.DataFrame(a.T)
    return df.rolling(w, min_periods=w if minp is None else minp).sum().to_numpy().T.astype(np.float32)


def main():
    z = np.load(OUT / "panel.npz", allow_pickle=True)
    meta = json.loads((OUT / "meta.json").read_text(encoding="utf-8"))
    codes = list(meta["codes"])
    dates = list(meta["dates"])
    N, T = len(codes), len(dates)
    open_ = z["open"].astype(np.float32)
    close = z["close"].astype(np.float32)
    high = z["high"].astype(np.float32)
    low = z["low"].astype(np.float32)
    vol = z["volume"].astype(np.float32)
    bar_ok = ~np.isnan(close)
    # 少量停牌缺口：MA 用前值填充（生产用自有 bar 序列；这里缺口仅 0.13%）
    close_ff = pd.DataFrame(close.T).ffill().to_numpy().T.astype(np.float32)
    open_ff = pd.DataFrame(open_.T).ffill().to_numpy().T.astype(np.float32)
    high_ff = pd.DataFrame(high.T).ffill().to_numpy().T.astype(np.float32)
    low_ff = pd.DataFrame(low.T).ffill().to_numpy().T.astype(np.float32)
    vol_z = np.nan_to_num(vol, nan=0.0).astype(np.float32)

    ma5 = _roll_mean(close_ff, 5)
    ma10 = _roll_mean(close_ff, 10)
    ma20 = _roll_mean(close_ff, 20)
    ma60 = _roll_mean(close_ff, 60)
    ma5_prev = np.roll(ma5, 1, axis=1); ma5_prev[:, 0] = np.nan
    prev_close = np.roll(close_ff, 1, axis=1); prev_close[:, 0] = np.nan
    prev_bar_ok = np.roll(bar_ok, 1, axis=1); prev_bar_ok[:, 0] = False

    # 事件：昨收 < 昨MA5 且 今收 > 今MA5（core.ma_reclaim 同口径）
    reclaim = bar_ok & prev_bar_ok & (close > ma5) & (prev_close < ma5_prev)
    # 连续在线下天数（截至 t-1）
    below = close_ff < ma5
    below_streak = np.zeros((N, T), dtype=np.int16)
    run = np.zeros(N, dtype=np.int16)
    for t in range(T):
        run = np.where(bar_ok[:, t] & below[:, t], run + 1, np.where(bar_ok[:, t], 0, run))
        below_streak[:, t] = run
    # 昨日在线下连续天数 = streak[t-1]
    streak_prev = np.roll(below_streak, 1, axis=1); streak_prev[:, 0] = 0

    # 前向收益（close t → close t+h）
    fwd = {}
    for h in (1, 2, 3, 5, 10, 20, 40):
        f = np.full((N, T), np.nan, dtype=np.float32)
        if h < T:
            f[:, :T - h] = close_ff[:, h:] / close_ff[:, :T - h] - 1.0
        fwd[h] = f
    # 未来 40 日最大收盘涨幅（趋势标签）
    s = pd.DataFrame(close_ff.T).rolling(40, min_periods=1).max().to_numpy().T.astype(np.float32)
    # 用反向滚动需未来窗口：改为显式反向 shift
    max_fwd40 = np.full((N, T), np.nan, dtype=np.float32)
    cur = np.full(N, -np.inf, dtype=np.float32)
    for t in range(T - 1, -1, -1):
        # 包含 t..t+40；为可执行起见用 t+1..t+40（不含当日）
        pass
    # 简单实现：未来窗口 [t+1, t+40] 的最大收盘
    for t in range(T):
        hi = min(T, t + 41)
        if t + 1 < hi:
            max_fwd40[:, t] = np.nanmax(close_ff[:, t + 1:hi], axis=1)
    max_fwd40 = max_fwd40 / close_ff - 1.0

    # 破线退出：t 之后首个 close<MA5 的日 j，次有效交易日开盘卖
    below_tomorrow = np.zeros((N, T), dtype=bool)
    below_tomorrow = bar_ok & (close < ma5)
    next_break = np.full((N, T), -1, dtype=np.int32)
    nb = np.full(N, -1, dtype=np.int32)
    for t in range(T - 1, -1, -1):
        # next_break[t] = 严格在 t 之后的第一个破线 bar
        next_break[:, t] = nb
        nb = np.where(below_tomorrow[:, t] & bar_ok[:, t], t, nb)
    # 每个 (i,t) 的退出日 j -> 严格晚于 j 的下一有效开盘日（不能当天开盘卖：信号是收盘确认）
    next_valid_open = np.full((N, T), -1, dtype=np.int32)
    nv = np.full(N, -1, dtype=np.int32)
    for t in range(T - 1, -1, -1):
        next_valid_open[:, t] = nv
        nv = np.where(~np.isnan(open_[:, t]), t, nv)
    # 下一根 bar 是否有效（t+1 买入）
    next_open_ok = np.zeros((N, T), dtype=bool)
    next_open_ok[:, :T - 1] = ~np.isnan(open_[:, 1:])
    # t+1 是否涨停/一字无法买入：open(t+1) >= prev_close*1.095 且 high==low? 用开盘涨幅近似
    nxt_open = np.full((N, T), np.nan, dtype=np.float32)
    nxt_open[:, :T - 1] = open_[:, 1:]
    gap_next = nxt_open / close - 1.0
    _limcol = []
    for c in codes:
        if c.startswith(("8", "9")):
            _limcol.append(29.5)
        elif c.startswith(("30", "68")):
            _limcol.append(LIM_GROWTH)
        else:
            _limcol.append(LIM_MAIN)
    limit = np.array(_limcol, dtype=np.float32)[:, None] / 100.0

    # 特征
    ret1 = close_ff / pd.DataFrame(close_ff.T).shift(1).to_numpy().T - 1.0
    def ret_n(n):
        r = np.full((N, T), np.nan, dtype=np.float32)
        r[:, n:] = close_ff[:, n:] / close_ff[:, :-n] - 1.0
        return r
    ret3, ret5, ret10, ret20, ret60 = ret_n(3), ret_n(5), ret_n(10), ret_n(20), ret_n(60)
    ret1 = ret1.astype(np.float32)
    vol_ma5 = _roll_mean(np.where(bar_ok, vol, np.nan), 5)
    vol_ma20 = _roll_mean(np.where(bar_ok, vol, np.nan), 20)
    vr5 = vol / vol_ma5
    vr20 = vol / vol_ma20
    amt = close_ff * vol_z
    amt_ma20 = _roll_mean(np.where(bar_ok, amt, np.nan), 20)
    amt_ratio = amt / amt_ma20
    log_amt20 = np.log10(np.maximum(amt_ma20, 1.0))
    # 60 日高点回撤 / 低点距离
    hi60 = pd.DataFrame(close_ff.T).rolling(60, min_periods=20).max().to_numpy().T.astype(np.float32)
    lo60 = pd.DataFrame(close_ff.T).rolling(60, min_periods=20).min().to_numpy().T.astype(np.float32)
    dd60 = close_ff / hi60 - 1.0
    up60 = close_ff / lo60 - 1.0
    # 波动率
    r1df = pd.DataFrame(ret1.T)
    vol20 = r1df.rolling(20, min_periods=15).std().to_numpy().T.astype(np.float32)
    # 均线形态
    ma20_slope20 = np.full((N, T), np.nan, dtype=np.float32)
    ma20_slope20[:, 20:] = ma20[:, 20:] / ma20[:, :-20] - 1.0
    ma60_slope20 = np.full((N, T), np.nan, dtype=np.float32)
    ma60_slope20[:, 20:] = ma60[:, 20:] / ma60[:, :-20] - 1.0
    # 均线粘合 spread
    ma_stack = np.stack([ma5, ma10, ma20], axis=-1)
    spread_short = (np.nanmax(ma_stack, axis=-1) - np.nanmin(ma_stack, axis=-1)) / close_ff * 100.0
    ma_all = np.stack([ma5, ma10, ma20, ma60], axis=-1)
    spread_all = (np.nanmax(ma_all, axis=-1) - np.nanmin(ma_all, axis=-1)) / close_ff * 100.0
    # 近 5 日涨停次数
    lu = (ret1 >= limit).astype(np.float32)
    lu[:, 0] = 0
    lu5 = _roll_sum(lu, 5, minp=1)
    # 当日 K 线结构
    rng = (high - low) / prev_close
    close_pos = (close - low) / np.where((high - low) > 0, high - low, np.nan)
    gap = open_ / prev_close - 1.0

    # ── 板块日频特征（主板块，等权） ──
    bp = meta["boards_primary"]
    boards = sorted(set(bp[c] for c in codes))
    b2i = {b: [] for b in boards}
    for i, c in enumerate(codes):
        b2i[bp[c]].append(i)
    board_rows = []
    board_daily = {}
    for b in boards:
        idx = np.array(b2i[b])
        nb_ = len(idx)
        if nb_ < 5:
            continue
        sl = lambda a: a[idx]
        c_ = sl(close_ff); m5_ = sl(ma5); m20_ = sl(ma20); m60_ = sl(ma60)
        ok_ = sl(bar_ok)
        r1_ = sl(ret1); r5_ = sl(ret5); r20_ = sl(ret20)
        # 每日等权收益/广度
        with np.errstate(invalid="ignore"):
            b_ret1 = np.nanmean(r1_, axis=0)
            b_ret5 = np.nanmean(r5_, axis=0)
            b_ret20 = np.nanmean(r20_, axis=0)
            a5 = (c_ > m5_) & ok_
            a20 = (c_ > m20_) & ok_
            cnt = ok_.sum(0)
            pct5 = np.where(cnt > 0, a5.sum(0) / np.maximum(cnt, 1) * 100.0, np.nan)
            pct20 = np.where(cnt > 0, a20.sum(0) / np.maximum(cnt, 1) * 100.0, np.nan)
            bull = (m60_ / np.roll(m60_, 20, axis=1) - 1.0) > 0.03
            bull[:, :80] = False
            pct_bull = np.where(cnt > 0, (bull & ok_).sum(0) / np.maximum(cnt, 1) * 100.0, np.nan)
            lu_cnt = (lu[idx] > 0).sum(0).astype(np.float32)
            b_amt = np.nansum(amt[idx], axis=0)
            tok_ = reclaim[idx]
            reclaim_frac = np.where(cnt > 0, tok_.sum(0) / np.maximum(cnt, 1) * 100.0, np.nan)
        bdf = pd.DataFrame({
            "date": dates, "board": b, "n": cnt.astype(np.int32),
            "b_ret1": b_ret1, "b_ret5": b_ret5, "b_ret20": b_ret20,
            "b_pct5": pct5, "b_pct20": pct20, "b_pct_bull": pct_bull,
            "b_lu": lu_cnt, "b_amt": b_amt, "b_reclaim_frac": reclaim_frac,
        })
        board_daily[b] = bdf

    bd = pd.concat(list(board_daily.values()), ignore_index=True)
    # 成交额占比（占全市场）与 20 日变化
    mkt_amt = bd.groupby("date")["b_amt"].transform("sum")
    bd["b_amt_share"] = bd["b_amt"] / mkt_amt * 100.0
    bd = bd.sort_values(["board", "date"]).reset_index(drop=True)
    bd["b_amt_share_chg20"] = bd.groupby("board")["b_amt_share"].transform(
        lambda s: s / s.rolling(20, min_periods=10).mean() - 1.0) * 100.0
    # 板块相对市场（全市场等权 ret1 的日均 -> 横截面均值）
    bd["b_rel5"] = bd["b_ret5"] - bd.groupby("date")["b_ret5"].transform("mean")
    bd["b_rel20"] = bd["b_ret20"] - bd.groupby("date")["b_ret20"].transform("mean")
    bd.to_parquet(OUT / "board_daily.parquet", index=False)

    # 全市场日频（用于市场状态）
    mkt = pd.DataFrame({
        "date": dates,
        "mkt_ret1": np.nanmean(ret1, axis=0),
        "mkt_ret5": np.nanmean(ret5, axis=0),
        "mkt_pct5": np.nanmean(((close > ma5) & bar_ok).astype(np.float32), axis=0) * 100.0,
        "mkt_pct20": np.nanmean(((close > ma20) & bar_ok).astype(np.float32), axis=0) * 100.0,
        "mkt_vol20": np.nanmean(vol20, axis=0),
    })
    mkt.to_parquet(OUT / "market_daily.parquet", index=False)

    # ── 事件表 ──
    ii, tt = np.nonzero(reclaim)
    print("events:", len(ii))
    # 板块映射表：board -> (date -> row dict) 简化：建 date×board 索引列
    bd_idx = bd.set_index(["date", "board"])
    # 为了向量化，把 board 特征 pivot 到 T×(boards)
    def _bmat(col):
        piv = bd.pivot(index="date", columns="board", values=col)
        piv = piv.reindex(index=dates)
        return piv
    b_feat_cols = ["b_ret1", "b_ret5", "b_ret20", "b_pct5", "b_pct20", "b_pct_bull",
                   "b_lu", "b_amt_share", "b_amt_share_chg20", "b_reclaim_frac", "b_rel5", "b_rel20", "n"]
    bmats = {c: _bmat(c) for c in b_feat_cols}
    board_names = list(next(iter(bmats.values())).columns)
    bpos = {b: k for k, b in enumerate(board_names)}

    # 板块内排名（涨幅/成交额/5日涨幅）；按日期横截面
    # 用 pandas 便于算
    ev_board = np.array([bp[codes[i]] for i in ii])
    ev_dates = np.array([dates[t] for t in tt])

    # 收集特征向量
    def v(a):
        return a[ii, tt]
    # 该股所属板块在当日的各列值
    bcols = {}
    date_pos = {d: k for k, d in enumerate(dates)}
    for c in b_feat_cols:
        arr = bmats[c].to_numpy(dtype=np.float32)  # T×B
        vals = np.empty(len(ii), dtype=np.float32)
        # loop over boards
        for b in board_names:
            m = ev_board == b
            if not m.any():
                continue
            vals[m] = arr[np.array([date_pos[d] for d in ev_dates[m]]), bpos[b]]
        bcols[c] = vals

    # 板块内排名：ret1、ret5、amt、ret20（在当日主板块内，1=最强/最大）
    rank_feats = {}
    for key, mat in (("ret1", ret1), ("ret5", ret5), ("ret20", ret20), ("amt", amt), ("vr5", vr5)):
        rank_feats[f"rank_{key}"] = np.full(len(ii), np.nan, dtype=np.float32)
        pct_feats = f"pctile_{key}"
        rank_feats[pct_feats] = np.full(len(ii), np.nan, dtype=np.float32)
    # 按 (date, board) 分组排：用事件当日全市场截面
    # 构造 day-board -> member indices；逐日计算较慢（850 天×38 板块）。改用 pandas melt? 
    # 事件数量可能 ~30万；对每个事件直接按当日板块成员算 rank 成本高。
    # 方案：预计算每只股票每日在其主板块内的排名（N×T 矩阵）——按板块分别做 rank。
    rank_mats = {}
    for key, mat in (("ret1", ret1), ("ret5", ret5), ("ret20", ret20), ("amt", amt), ("vr5", vr5)):
        rk = np.full((N, T), np.nan, dtype=np.float32)
        pc = np.full((N, T), np.nan, dtype=np.float32)
        for b, idx in b2i.items():
            idx = np.array(idx)
            if len(idx) < 5:
                continue
            sub = mat[idx]
            df = pd.DataFrame(sub.T)  # T × nb
            r = df.rank(axis=1, ascending=False, pct=False, method="min")
            p = df.rank(axis=1, ascending=False, pct=True, method="average")
            rk[idx] = r.to_numpy().T
            pc[idx] = p.to_numpy().T
        rank_mats[key] = rk
        rank_mats["pct_" + key] = pc
    for key in ("ret1", "ret5", "ret20", "amt", "vr5"):
        rank_feats[f"rank_{key}"] = v(rank_mats[key])
        rank_feats[f"pctile_{key}"] = v(rank_mats["pct_" + key])

    # 结果：MA5 破线退出收益
    y_rt = np.full(len(ii), np.nan, dtype=np.float32)
    y_days = np.full(len(ii), np.nan, dtype=np.float32)
    y_exit_date = np.empty(len(ii), dtype=object)
    y_trunc = np.zeros(len(ii), dtype=bool)
    # 对每个事件循环（可接受 ~20-30万次轻量操作）
    entry_ok = np.zeros(len(ii), dtype=bool)
    for k, (i, t) in enumerate(zip(ii, tt)):
        if not next_open_ok[i, t]:
            continue
        entry_ok[k] = True
        j = next_break[i, t]
        if j < 0:
            # 到数据末尾未破线 -> 以最后收盘估值，标截尾
            y_trunc[k] = True
            ex = T - 1
            exit_px = close_ff[i, ex]
            y_exit_date[k] = "OPEN"
        else:
            ex = next_valid_open[i, j] if j < T else -1
            if ex < 0:
                y_trunc[k] = True
                ex = T - 1
                exit_px = close_ff[i, ex]
                y_exit_date[k] = "OPEN"
            else:
                exit_px = open_[i, ex]
                y_exit_date[k] = dates[ex]
        entry_px = open_[i, t + 1]
        gross = exit_px / entry_px - 1.0
        y_rt[k] = (exit_px * (1 - FEE_SELL_STOCK) / (entry_px * (1 + FEE_BUY_STOCK)) - 1.0) * 100.0
        y_days[k] = ex - (t + 1)
        if y_trunc[k]:
            y_days[k] = ex - (t + 1)
    # y_trunc 表示截尾（仍按最后收盘计），给研究时剔除
    ev = pd.DataFrame({
        "code": [codes[i] for i in ii],
        "date": ev_dates,
        "board": ev_board,
        "t_idx": tt,
        "y_entry_ok": entry_ok,
        # 当日特征
        "ret1": v(ret1) * 100, "ret3": v(ret3) * 100, "ret5": v(ret5) * 100,
        "ret10": v(ret10) * 100, "ret20": v(ret20) * 100, "ret60": v(ret60) * 100,
        "below_streak_prev": v(streak_prev.astype(np.float32)),
        "dev5": (v(close_ff) / v(ma5) - 1) * 100,
        "dev10": (v(close_ff) / v(ma10) - 1) * 100,
        "dev20": (v(close_ff) / v(ma20) - 1) * 100,
        "dev60": (v(close_ff) / v(ma60) - 1) * 100,
        "ma5_gt_ma10": (v(ma5) > v(ma10)).astype(np.float32),
        "ma10_gt_ma20": (v(ma10) > v(ma20)).astype(np.float32),
        "ma20_gt_ma60": (v(ma20) > v(ma60)).astype(np.float32),
        "ma20_slope20": v(ma20_slope20) * 100,
        "ma60_slope20": v(ma60_slope20) * 100,
        "spread_short": v(spread_short), "spread_all": v(spread_all),
        "dd60": v(dd60) * 100, "up60": v(up60) * 100,
        "vol20": v(vol20) * 100,
        "vr5": v(vr5), "vr20": v(vr20), "amt_ratio": v(amt_ratio),
        "log_amt20": v(log_amt20),
        "gap": v(gap) * 100, "close_pos": v(close_pos), "range": v(rng) * 100,
        "lu5": v(lu5),
        "mkt_ret1": np.nanmean(ret1, axis=0)[tt] * 100,
        "mkt_pct5": np.nanmean(((close > ma5) & bar_ok).astype(np.float32), axis=0)[tt] * 100,
        "mkt_pct20": np.nanmean(((close > ma20) & bar_ok).astype(np.float32), axis=0)[tt] * 100,
        # 结果
        "y_fwd1": v(fwd[1]) * 100, "y_fwd3": v(fwd[3]) * 100, "y_fwd5": v(fwd[5]) * 100,
        "y_fwd10": v(fwd[10]) * 100, "y_fwd20": v(fwd[20]) * 100, "y_fwd40": v(fwd[40]) * 100,
        "y_max_fwd40": v(max_fwd40) * 100,
        "y_ma5_rt": y_rt, "y_ma5_days": y_days, "y_trunc": y_trunc,
        "y_next_gap": v(gap_next) * 100,
        "y_next_limit_up": (v(gap_next) >= (limit[:, 0][ii] - 0.003)).astype(np.float32),
    })
    for c in b_feat_cols:
        ev["b_" + c if not c.startswith("b_") else c] = bcols[c]
    for k2, arr in rank_feats.items():
        ev[k2] = arr
    ev.to_parquet(OUT / "events.parquet", index=False)
    print("saved events", ev.shape, "boards", len(boards), "board_daily", bd.shape)
    print(ev[["date", "y_ma5_rt", "y_ma5_days", "y_fwd20", "y_max_fwd40"]].describe().to_string())


if __name__ == "__main__":
    main()
