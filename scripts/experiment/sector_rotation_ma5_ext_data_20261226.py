# -*- coding: utf-8 -*-
"""扩展样本（2018-06 ~ 2026-12，约8.5年）面板构建。

数据源：t_io/validation/xsection/panel/shards/*.parquet（GM ADJUST_PREV 前复权全市场日线，
含退市股）。
输出（t_io/validation/sector_rotation_ma5_ext_20261226/）：
  ext_panel.npz   codes × dates 的 OHLCVA 矩阵（float32，缺 bar=NaN）
  ext_meta.json   codes/dates/板块映射（申万一级；概念主板块）

宇宙：A 股代码 00/30/60/68 开头；日期 >= 2018-06-01。
"""
from __future__ import annotations
import glob, json
from pathlib import Path
import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
OUT = BASE / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
SHARDS = sorted(glob.glob(str(BASE / "t_io" / "validation" / "xsection" / "panel" / "shards" / "*.parquet")))
WL = BASE / "stock_hunter" / "watchlist_concept.json"
IND = BASE / "t_io" / "validation" / "xsection" / "panel_aux" / "industry_map.parquet"
MERGES = {"创新药": "医药", "中药": "医药", "有机硅": "化工", "煤化工": "化工", "冰雪经济": "大消费"}
NON_BOARD = {"北交所", "央企"}
FIELDS = ("open", "high", "low", "close", "volume", "amount")

def _concept_cats(info: dict) -> list:
    cats = []
    for i in range(1, 10):
        v = str(info.get(f"category{i}", "") or "").strip()
        if v: cats.append(MERGES.get(v, v))
    if not cats:
        v0 = str(info.get("category", "") or "")
        cats = [MERGES.get(x.strip(), x.strip()) for x in v0.split("|") if x.strip()]
    out = []
    for c in cats:
        if c and c not in NON_BOARD and c not in out: out.append(c)
    return out

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    # 第一遍：只读 symbol/eob，用 epoch-day 整数收集日期与代码（避免逐行 strftime）
    date_ords = set(); codes_set = set()
    def _code6(sym): return str(sym)[-6:]
    for fp in SHARDS:
        df = pd.read_parquet(fp, columns=["symbol", "eob"])
        e = df["eob"].dt.tz_localize(None).astype("int64") // 86400_000_000_000
        e = e[e >= pd.Timestamp("2018-06-01").value // 86400_000_000_000]
        date_ords.update(pd.unique(e).tolist())
        codes_set.update(c for c in df["symbol"].map(_code6).unique() if c.startswith(("00", "30", "60", "68")))
        del df
        print("  scanned", fp.split("\\")[-1].split("/")[-1], flush=True)
    codes = sorted(codes_set)
    date_ords = sorted(date_ords)
    dates = [pd.Timestamp(o, unit="D").strftime("%Y-%m-%d") for o in date_ords]
    ci = {c: i for i, c in enumerate(codes)}
    di = {o: i for i, o in enumerate(date_ords)}
    N, T = len(codes), len(dates)
    arrs = {f: np.full((N, T), np.nan, dtype=np.float32) for f in FIELDS}
    print(f"codes {N} dates {T} {dates[0]}..{dates[-1]}", flush=True)
    for fp in SHARDS:
        df = pd.read_parquet(fp)
        r = df["symbol"].map(_code6).map(ci)
        e = df["eob"].dt.tz_localize(None).astype("int64") // 86400_000_000_000
        c = e.map(di)
        m = r.notna() & c.notna()
        if not m.any():
            continue
        r = r[m].to_numpy(dtype=np.int32); c = c[m].to_numpy(dtype=np.int32)
        for f in FIELDS:
            arrs[f][r, c] = df[f].to_numpy(dtype=np.float32)[m.to_numpy()]
        del df
        print("  filled", fp.split("\\")[-1].split("/")[-1], int(m.sum()), flush=True)
    np.savez_compressed(OUT / "ext_panel.npz", codes=np.array(codes), dates=np.array(dates), **arrs)

    im = pd.read_parquet(IND)
    im["code6"] = im["code6"].astype(str).str.zfill(6)
    sw_map = {c: (str(v).strip() if pd.notna(v) and str(v).strip() else "") for c, v in zip(im.code6, im.industry_sw1)}
    wl = json.loads(WL.read_text(encoding="utf-8"))
    con_map = {}
    for code, info in wl.items():
        if len(str(code)) == 6 and str(code).isdigit() and isinstance(info, dict):
            cats = _concept_cats(info)
            if cats: con_map[str(code)] = cats[0]
    boards_sw = sorted(set(v for v in sw_map.values() if v))
    boards_con = sorted(set(con_map.values()))
    sw_idx = {b: k for k, b in enumerate(boards_sw)}
    con_idx = {b: k for k, b in enumerate(boards_con)}
    meta = {
        "codes": codes, "dates": dates,
        "board_systems": {
            "sw": {"names": boards_sw, "code_to_idx": {c: sw_idx.get(sw_map.get(c, ""), -1) for c in codes}},
            "concept": {"names": boards_con, "code_to_idx": {c: con_idx.get(con_map.get(c, ""), -1) for c in codes}},
        },
        "source": "t_io/validation/xsection/panel/shards (GM ADJUST_PREV)",
        "n_codes": N, "n_dates": T, "date_start": dates[0], "date_end": dates[-1],
    }
    (OUT / "ext_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print("saved", N, T, "concept_mapped", sum(1 for c in codes if con_map.get(c)),
          "sw_mapped", sum(1 for c in codes if sw_map.get(c)), flush=True)

if __name__ == "__main__":
    main()
