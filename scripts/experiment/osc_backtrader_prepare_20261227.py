# -*- coding: utf-8 -*-
"""OSC（超跌跳空确认）Backtrader 回测：信号/2时点行情准备（全市场 30min panel，2026-04-13~2026-10-09）。

口径对齐生产 v1.12 同期：
  · 日线 prev_close<MA20 + 板块热度: 前一日涨幅≥9.5%家数 top-5 板块；候选=热板块内超跌票；
  · 10:00 棒 low>=prev_close & close>prev_close & close>VWAP；gap 降序 top-4；gap_cap=0.08；
  · entry=10:00 收盘；dev20=prev_close/ma20-1；temp=prev交易日 sent_ma（Tcombo 分层）。
输出 schedule + feed 数据供 osc_backtrader_20261227.py 使用。
"""
from __future__ import annotations
import importlib.util, json, sys, time
from collections import Counter
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
WSD = ROOT / "t_io" / "validation" / "weak_strong" / "data"
PANEL = WSD / "min30_panel_full.parquet"
DAILY = WSD / "daily_full.parquet"
COMP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
OUT = ROOT / ".agent_tmp" / "osc_bt_20260413_20261009"
START, END = "2026-04-13", "2026-10-09"


def _load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    prescreen = _load_mod("osc_prescreen", ROOT / "execution/auto/oversold_gap_confirm/prescreen.py")
    decision = _load_mod("osc_decision", ROOT / "execution/auto/oversold_gap_confirm/decision.py")
    board_map = prescreen.universe_board_map(full_market=True)
    print("board_map", len(board_map), flush=True)
    panel = pd.read_parquet(PANEL, columns=["symbol", "date", "dt", "open", "high", "low", "close", "volume", "amount"])
    panel["symbol"] = panel["symbol"].astype(str).str.zfill(6)
    panel["date"] = panel["date"].astype(str).str[:10]
    panel["hm"] = pd.to_datetime(panel["dt"]).dt.strftime("%H:%M")
    dates = sorted(panel.loc[(panel["date"] >= START) & (panel["date"] <= END), "date"].unique())
    print("panel dates", len(dates), dates[0], dates[-1], "rows", len(panel), f"{time.time()-t0:.1f}s", flush=True)
    daily = pd.read_parquet(DAILY, columns=["symbol", "date", "close"])
    daily["symbol"] = daily["symbol"].astype(str).str.zfill(6)
    daily["date"] = daily["date"].astype(str).str[:10]
    daily = daily[daily["symbol"].isin(board_map)]
    close_p = daily.pivot(index="date", columns="symbol", values="close").sort_index()
    ma20_p = close_p.rolling(20, min_periods=20).mean()
    dd = list(close_p.index)
    di = {d: i for i, d in enumerate(dd)}
    comp_raw = json.loads(COMP.read_text(encoding="utf-8"))
    sent = {str(k)[:10]: (v or {}).get("sent_ma") for k, v in comp_raw.items() if isinstance(v, dict)}
    # 10:00 bar & 15:00 close/morning high
    b10 = panel[panel["hm"] == "10:00"][["symbol", "date", "open", "high", "low", "close", "volume", "amount"]]
    b15 = panel[panel["hm"] == "15:00"][["symbol", "date", "close"]].rename(columns={"close": "day_close"})
    feed_df = b10.merge(b15, on=["symbol", "date"], how="left")
    feed_df["morning_high"] = feed_df["high"]
    feed_df = feed_df[(feed_df["date"] >= dates[0]) & (feed_df["date"] <= dates[-1])]
    feed_df[["symbol", "date", "open", "high", "low", "close", "momentum", "volume", "amount"]].to_parquet(OUT / "feed_30m.parquet", index=False) if False else None
    # 保存精简 feed（10:00 bar + day_close + morning_high），按 date/symbol
    feed_out = feed_df[["symbol", "date", "open", "high", "low", "close", "day_close", "morning_high", "volume", "amount"]].copy()
    feed_out.to_parquet(OUT / "osc_feed.parquet", index=False)
    # daily lookup helper
    close_arr = close_p.to_numpy(dtype=float)
    ma_arr = ma20_p.to_numpy(dtype=float)
    syms = list(close_p.columns)
    si = {s: i for i, s in enumerate(syms)}
    b10_idx = b10.set_index(["date", "symbol"])
    picks_by_date = {}
    pool_stats = {}
    for D in dates:
        if D not in di or di[D] == 0:
            continue
        p_i = di[D] - 1
        P = dd[p_i]
        if P not in sent and p_i == 0:
            continue
        # 前一交易日涨幅>=9.5% 按板块计数（P 日）
        if p_i >= 1:
            ret = close_arr[p_i] / close_arr[p_i - 1] - 1.0
            cnt = Counter()
            for s, b in board_map.items():
                j = si.get(s)
                if j is None: continue
                v = ret[j]
                if np.isfinite(v) and v >= 0.095:
                    cnt[b] += 1
            ranked = sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))
            hot = {b for b, n in ranked[:5] if n > 0}
        else:
            hot = set()
        if not hot:
            pool_stats[D] = dict(pool_n=0, picks=0, hot=[]); continue
        # 候选：热板块 + prev_close<MA20 + 10:00 bar
        pc_map, ma_map, bars = {}, {}, {}
        day_bars = b10_idx.loc[D] if D in b10_idx.index.get_level_values(0) else None
        if day_bars is not None and not day_bars.empty:
            day_bars_map = day_bars.to_dict("index")
            for s, b in board_map.items():
                if b not in hot: continue
                j = si.get(s)
                if j is None: continue
                pc = close_arr[p_i, j]; ma = ma_arr[p_i, j]
                if not (np.isfinite(pc) and pc > 0 and np.isfinite(ma) and ma > 0 and pc < ma):
                    continue
                row = day_bars_map.get(s)
                if row is None: continue
                if not (np.isfinite(row["low"]) and np.isfinite(row["close"]) and row["close"] > 0):
                    continue
                pc_map[s] = float(pc); ma_map[s] = float(ma)
                bars[s] = {"low": float(row["low"]), "close": float(row["close"]),
                           "amount": float(row.get("amount") or 0.0),
                           "volume": float(row.get("volume") or 0.0)}
            res = decision.evaluate(pc_map, ma_map, bars, board=board_map,
                                    allowed_boards=None, top_n=4, gap_cap=0.08)
            picks = []
            temp = sent.get(P)
            for p in res.get("picks") or []:
                c = str(p["code"]).zfill(6)
                row = day_bars_map.get(c) or {}
                pc = pc_map.get(c); ma = ma_map.get(c)
                picks.append({"code": c, "gap": p.get("gap"), "entry": float(row.get("close") or 0),
                              "board": board_map.get(c, ""), "dev20": (pc / ma - 1) if (pc and ma) else None,
                              "temp": temp, "low10": float(row.get("low") or 0)})
            picks_by_date[D] = picks
            pool_stats[D] = dict(pool_n=int(res.get("pool_n") or 0), picks=len(picks),
                                 hot=sorted(hot), n_tradable=int(res.get("n_tradable") or 0),
                                 rejected_gap=int(res.get("rejected_gap") or 0))
    sched = {"meta": {"generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
                      "start": START, "end": END, "top_n": 4, "gap_cap": 0.08,
                      "single_budget": 100000.0, "daily_budget": 400000.0,
                      "source": "min30_panel_full + daily_full; decision.evaluate同源"},
             "picks_by_date": picks_by_date, "pool_stats": pool_stats, "dates": dates}
    (OUT / "schedule.json").write_text(json.dumps(sched, ensure_ascii=False), encoding="utf-8")
    union = sorted({p["code"] for ps in picks_by_date.values() for p in ps})
    print("signal days", len(picks_by_date), "total picks", sum(len(x) for x in picks_by_date.values()),
          "union codes", len(union), "pool>=3 days", sum(1 for v in pool_stats.values() if v["pool_n"] >= 3),
          f"{time.time()-t0:.1f}s", flush=True)
    for d in dates[:5]: print(d, pool_stats.get(d), picks_by_date.get(d, [])[:2], flush=True)


if __name__ == "__main__":
    main()
