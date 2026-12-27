# -*- coding: utf-8 -*-
"""板块轮动×首次站上MA5 —— 数据矩阵构建（离线、零网络）。

产物（t_io/validation/sector_rotation_ma5_20261226/）：
  panel.npz  活跃股 × 交易日 的 OHLCV 矩阵（float32，缺 bar=NaN）
  meta.json  股票列表、日期列表、板块映射（主板块 / 全部题材板块）

口径
  · 股票池：`stock_hunter/watchlist_concept.json` 内有主板块、日线缓存 >= 250 根且末行
    >= 2026-12-01 的活跃股。
  · 日期轴：上述股票日线日期并集（按自然排序），用于对齐与 T+h 前向收益。
  · 成交量归一：主板/创业板/北交所缓存单位为「手」×100 得股数；科创板(688/689) 已是「股」。
    仅影响跨股票成交额比较，不影响个股量比。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parents[2]
OUT = BASE / "t_io" / "validation" / "sector_rotation_ma5_20261226"
DAILY = BASE / "t_io" / "cache" / "daily_kline"
WL = BASE / "stock_hunter" / "watchlist_concept.json"

MERGES = {"创新药": "医药", "中药": "医药", "有机硅": "化工", "煤化工": "化工", "冰雪经济": "大消费"}
NON_BOARD = {"北交所", "央企"}
FIELDS = ("open", "close", "high", "low", "volume")


def _cats(info: dict) -> list:
    cats = []
    for i in range(1, 10):
        v = str(info.get(f"category{i}", "") or "").strip()
        if v:
            cats.append(MERGES.get(v, v))
    if not cats:
        v0 = str(info.get("category", "") or "")
        cats = [MERGES.get(x.strip(), x.strip()) for x in v0.split("|") if x.strip()]
    out = []
    for c in cats:
        if c and c not in NON_BOARD and c not in out:
            out.append(c)
    return out


def volume_scale(code: str) -> float:
    # 科创板缓存 volume 已是股；其余为手
    return 1.0 if str(code).startswith(("688", "689")) else 100.0


def build():
    OUT.mkdir(parents=True, exist_ok=True)
    wl = json.loads(WL.read_text(encoding="utf-8"))
    rows_by_code = {}
    dates = set()
    for fp in sorted(DAILY.glob("*.json")):
        code = fp.stem
        if len(code) != 6 or not code.isdigit() or code not in wl:
            continue
        info = wl.get(code)
        if not isinstance(info, dict):
            continue
        cats = _cats(info)
        if not cats:
            continue
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        rows = d.get("rows") or []
        if len(rows) < 250 or str(rows[-1].get("date", "")) < "2026-12-01":
            continue
        rows_by_code[code] = rows
        dates.update(str(r["date"]) for r in rows)

    dates = sorted(dates)
    codes = sorted(rows_by_code)
    di = {d: i for i, d in enumerate(dates)}
    n, m = len(codes), len(dates)
    arrs = {f: np.full((n, m), np.nan, dtype=np.float32) for f in FIELDS}
    for i, code in enumerate(codes):
        sc = volume_scale(code)
        for r in rows_by_code[code]:
            j = di.get(str(r.get("date")))
            if j is None:
                continue
            for f in FIELDS:
                v = r.get(f)
                if v is None:
                    continue
                try:
                    v = float(v)
                except Exception:
                    continue
                if f == "volume":
                    v *= sc
                if v > 0:
                    arrs[f][i, j] = v
    np.savez_compressed(
        OUT / "panel.npz",
        codes=np.array(codes),
        dates=np.array(dates),
        **arrs,
    )
    boards_primary = {}
    boards_all = {}
    for code in codes:
        cats = _cats(wl[code])
        boards_primary[code] = cats[0]
        boards_all[code] = cats
    meta = {
        "codes": codes, "dates": dates,
        "boards_primary": boards_primary, "boards_all": boards_all,
        "n_stocks": n, "n_dates": m,
        "date_start": dates[0], "date_end": dates[-1],
        "volume_note": "主板/创业板/北交所 手→股 ×100；科创板已是股",
    }
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    # 板块规模摘要
    from collections import Counter
    pc = Counter(boards_primary.values())
    ac = Counter()
    for cs in boards_all.values():
        for c in cs:
            ac[c] += 1
    summary = {
        "n_codes": n, "n_dates": m, "date_start": dates[0], "date_end": dates[-1],
        "primary_boards": dict(pc.most_common()),
        "all_boards": dict(ac.most_common()),
    }
    (OUT / "board_sizes.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("n_codes", "n_dates", "date_start", "date_end")}, ensure_ascii=False))
    print("primary boards:", len(pc), "all boards:", len(ac))
    print("panel MB:", round((OUT / "panel.npz").stat().st_size / 1e6, 1))


if __name__ == "__main__":
    build()
