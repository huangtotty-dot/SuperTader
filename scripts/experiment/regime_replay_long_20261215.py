# -*- coding: utf-8 -*-
"""大盘 regime 逐日回放（2026-12-15，「深超跌 × 大盘闸门」挖掘用）。

## 做什么

用策略自己使用的大盘判定引擎（`execution/auto/_gm/analysis/index_regime.py::detect_index_regime`），
在上证指数日线上逐个交易日回放「当天开盘前能判定出的状态」，得到 2019-08 以来的逐日 regime 序列。
回放方式与实盘一致：`as_of=当日`、`mode="morning"`，引擎自己剔除当日那根未走完的 K 线，
所以每个判定只用了前一交易日及之前的数据，没有未来信息。

## 校验

回放结果与实盘留痕逐日对照：`t_io/bridge/heartbeat_YYYY-MM-DD.jsonl` 里的 `index_regime` 是策略当天实际使用的状态。

## 数据

上证指数日线来自项目内的腾讯数据源（`TencentProvider.index_daily`，带 `end_date` 调用，不回写生产缓存）。
单次最多 2000 行，分两段拼接：一段截至 2019-12-31，一段截至最近，合计覆盖 2012 年以来。

## 运行

    python scripts/experiment/regime_replay_long_20261215.py

产物：`t_io/validation/limitup_regime_20261215/regime_pit.csv`、`index_000001_daily_long.csv`。
只写研究目录。
"""
from __future__ import annotations

import glob
import json
import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "t_io", "validation", "limitup_regime_20261215")
START = "2019-08-15"


def _long_index() -> pd.DataFrame:
    """上证指数日线 2012 年以来。腾讯接口一次最多 2000 行，按起止日期分两段取；经项目的连接池出网。"""
    fp = os.path.join(OUT, "index_000001_daily_long.csv")
    if os.path.exists(fp):
        return pd.read_csv(fp)
    sys.path.insert(0, ROOT)
    from core.market_data import tencent_provider as tp
    rows = []
    for start, end in (("2012-01-01", "2018-12-31"), ("2019-01-01", "2026-12-15")):
        path = "/appstock/app/fqkline/get?param=sh000001,day,%s,%s,2000,qfq" % (start, end)
        data = json.loads(tp._pooled_get_utf8(tp._WEBIFZQ_HOST, path, 10, tp._IFZQ_HEADERS))
        kline = (data.get("data", {}).get("sh000001", {}).get("qfqday")
                 or data.get("data", {}).get("sh000001", {}).get("day") or [])
        for i in kline:
            if len(i) >= 6:
                rows.append({"date": i[0], "open": float(i[1]), "close": float(i[2]), "high": float(i[3]),
                             "low": float(i[4]), "volume": float(i[5]),
                             "amount": float(i[6]) if len(i) >= 7 and str(i[6]).replace(".", "").isdigit() else float(i[5])})
    df = pd.DataFrame(rows).drop_duplicates("date").sort_values("date").reset_index(drop=True)
    df.to_csv(fp, index=False, encoding="utf-8")
    return df


def main():
    os.makedirs(OUT, exist_ok=True)
    df = _long_index()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    print("[index] 上证指数日线 %d 行：%s ~ %s" % (len(df), df["date"].iloc[0], df["date"].iloc[-1]))
    gm_dir = os.path.join(ROOT, "execution", "auto", "_gm")
    if gm_dir not in sys.path:
        sys.path.insert(0, gm_dir)
    from analysis import index_regime as ir
    ir.GM_INDEX_CACHE = {"SHSE.000001": df}
    ir.GM_DATA_READY = True

    days = [d for d in df["date"].tolist() if d >= START]
    rows = []
    for i, d in enumerate(days):
        regime, score, ctx = ir.detect_index_regime(as_of=d, force=True, mode="morning",
                                                    index_symbol="SHSE.000001")
        rows.append({"date": d, "regime": str(getattr(regime, "value", regime)),
                     "score": round(float(score), 4),
                     "effective_date": ctx.get("effective_date"),
                     "effective_rows": ctx.get("effective_rows"),
                     "forming_removed": ctx.get("forming_bar_removed"),
                     "degraded": "|".join(str(x) for x in (ctx.get("degraded") or [])),
                     "days_in_regime": ctx.get("days_in_regime")})
        if (i + 1) % 300 == 0:
            print("  ... %d/%d  %s" % (i + 1, len(days), d), flush=True)
    out = pd.DataFrame(rows)
    out.to_csv(os.path.join(OUT, "regime_pit.csv"), index=False, encoding="utf-8")

    # ---------- 与实盘留痕对照 ----------
    live = {}
    for fp in sorted(glob.glob(os.path.join(ROOT, "t_io", "bridge", "heartbeat_2026-*.jsonl"))):
        d = os.path.basename(fp)[10:20]
        last = None
        with open(fp, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    j = json.loads(line)
                except Exception:
                    continue
                if j.get("event") == "heartbeat" and j.get("index_regime"):
                    last = str(j["index_regime"])
        if last:
            live[d] = last
    cmp = out[out["date"].isin(live)]
    same = int((cmp["regime"] == cmp["date"].map(live)).sum())
    print("[校验] 有实盘留痕的交易日 %d 个，回放与实盘一致 %d 个" % (len(cmp), same))
    for _, r in cmp[cmp["regime"] != cmp["date"].map(live)].iterrows():
        print("   不一致 %s：回放 %s / 实盘 %s" % (r["date"], r["regime"], live[r["date"]]))
    print("[分布] %s" % out["regime"].value_counts().to_dict())
    print("产物 ->", OUT)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
