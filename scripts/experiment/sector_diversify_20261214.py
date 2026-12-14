# -*- coding: utf-8 -*-
"""OSC 买入「板块分散」约束 → 前向收益（2026-12-14，owner）。

owner 观察：买入名额按 gap 降序选 top_n，常被单一板块挤占（12-14 大消费 2/4，
持仓 5/8 是大消费）。要测「同板块最多 1 只」的分散约束是否改善前向收益。

口径：
  · 现状（集中）= fills 的 picks（gap 降序，无板块约束）
  · 分散（每板块≤1 只）= 从 picks+spares 合并、按 gap 降序、同板块只保留 gap 最大 1 只、取前 top_n
  · 前向收益 = 个股 close(T+5)/close(T) − 1（5 日，对齐 OSC hold_days=5）；也看 H=1/3
  · 对比 = 组合等权日均收益；超额 = 减当日 OSC 全部候选（picks+spares）横截面均值

数据：t_io/state/weak_strong_book/fills_*.json 的 picks+spares；日线 tmp/momentum_panel.parquet。
"""
import json
import glob
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

FILLS = os.path.join(ROOT, "t_io", "state", "weak_strong_book")
PANEL = os.path.join(ROOT, "tmp", "momentum_panel.parquet")
HS = (1, 3, 5)


def load_fills():
    recs = []
    for fp in sorted(glob.glob(os.path.join(FILLS, "fills_*.json"))):
        date = os.path.basename(fp)[len("fills_"):-len(".json")]
        try:
            d = json.loads(open(fp, encoding="utf-8").read())
        except Exception:
            continue
        picks = d.get("picks") or []
        spares = d.get("spares") or []
        for i, p in enumerate(picks):
            recs.append({"date": date, "code": str(p.get("code")), "gap": float(p.get("gap") or 0),
                         "board": str(p.get("board") or ""), "kind": "pick", "order": i})
        for s in spares:
            recs.append({"date": date, "code": str(s.get("code")), "gap": float(s.get("gap") or 0),
                         "board": str(s.get("board") or ""), "kind": "spare", "order": 999})
    return recs


def main():
    recs = load_fills()
    df = pd.DataFrame(recs)
    print(f"fills 记录 {len(df)} 条 / {df['date'].nunique()} 个交易日")

    # 日线面板（code, date, open, close）
    px = pd.read_parquet(PANEL)
    px = px[["code", "date", "close"]].copy()
    px["code"] = px["code"].astype(str)
    # 前向收益：close(T+H)/close(T)-1
    px = px.sort_values(["code", "date"])
    g = px.groupby("code", sort=False)
    for h in HS:
        px[f"c{h}"] = g["close"].shift(-h)   # 原生 groupby.shift，远快于 transform+lambda
        px[f"fwd{h}"] = px[f"c{h}"] / px["close"] - 1.0

    # 每组每天选票：集中 vs 分散
    rows = []
    for date, d in df.groupby("date"):
        picks = d[d["kind"] == "pick"].sort_values("order")
        top_n = len(picks)
        if top_n == 0:
            continue
        # 集中 = picks（gap 降序原序）
        conc = picks["code"].tolist()
        # 分散 = picks+spares 按 gap 降序，每板块保留 gap 最大 1 只
        allc = d.sort_values("gap", ascending=False)
        seen_board = set()
        disp = []
        for _, r in allc.iterrows():
            b = r["board"]
            if b and b in seen_board:
                continue
            if r["code"] in disp:
                continue
            disp.append(r["code"])
            if b:
                seen_board.add(b)
            if len(disp) >= top_n:
                break
        rows.append({"date": date, "top_n": top_n,
                     "conc": conc, "disp": disp,
                     "all": allc["code"].tolist()})

    # 算每组前向收益（组合等权）
    def fwd_of(codes, date, h):
        sub = px[(px["date"] == date) & (px["code"].isin(codes))]
        vals = sub[f"fwd{h}"].dropna()
        return float(vals.mean()) if len(vals) else np.nan

    # 当日候选横截面均值（用于超额）
    print(f"\n{'date':12} {'top_n':>5} | {'集中板块数':>8} {'分散板块数':>8} | 集中收益(H5)% 分散收益(H5)%")
    for h in HS:
        conc_vals, disp_vals, conc_ex, disp_ex = [], [], [], []
        for r in rows:
            date, tn = r["date"], r["top_n"]
            c = fwd_of(r["conc"], date, h)
            dd = fwd_of(r["disp"], date, h)
            base = fwd_of(r["all"], date, h)  # 当日全部候选均值
            if np.isfinite(c):
                conc_vals.append(c)
                conc_ex.append(c - base if np.isfinite(base) else np.nan)
            if np.isfinite(dd):
                disp_vals.append(dd)
                disp_ex.append(dd - base if np.isfinite(base) else np.nan)
        conc_vals = np.array(conc_vals); disp_vals = np.array(disp_vals)
        conc_ex = np.array([x for x in conc_ex if np.isfinite(x)])
        disp_ex = np.array([x for x in disp_ex if np.isfinite(x)])
        print(f"\nH={h} 前向收益（组合等权）:")
        print(f"  集中: 均值 {conc_vals.mean()*100:+.3f}%  n={len(conc_vals)}")
        print(f"  分散: 均值 {disp_vals.mean()*100:+.3f}%  n={len(disp_vals)}")
        if len(conc_ex) >= 3 and len(disp_ex) >= 3:
            diff = disp_ex - conc_ex
            t = diff.mean() / (diff.std(ddof=1) / np.sqrt(len(diff))) if diff.std(ddof=1) > 0 else np.nan
            print(f"  分散−集中（超额差）: {diff.mean()*100:+.3f}pp  t={t:+.2f}  n={len(diff)}日")

    # 板块集中度统计
    print("\n===== 板块集中度 =====")
    board_map = dict(zip(df.code, df.board))
    conc_board_n = [len({board_map.get(c, "") for c in r["conc"]} - {""}) for r in rows]
    disp_board_n = [len({board_map.get(c, "") for c in r["disp"]} - {""}) for r in rows]
    top_ns = [r["top_n"] for r in rows]
    print(f"  现状 picks 平均板块数: {np.mean(conc_board_n):.2f}（top_n 均值 {np.mean(top_ns):.2f}）")
    print(f"  分散后平均板块数: {np.mean(disp_board_n):.2f}")
    dup_days = sum(1 for a, b in zip(conc_board_n, top_ns) if a < b)
    print(f"  有同板块重复的天数: {dup_days}/{len(rows)}")


if __name__ == "__main__":
    main()
