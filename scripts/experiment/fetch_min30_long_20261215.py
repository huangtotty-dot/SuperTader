# -*- coding: utf-8 -*-
"""30 分钟线长历史面板抓取（2026-12-15，「深超跌 × 大盘闸门」挖掘用；owner 要求把样本期拉长）。

## 做什么

- 来源：tushare `stk_mins(freq="30min")`。单次上限 8000 行（约 3.5 年），按时间分段抓取。
- 宇宙：`t_io/rotation/industry_map.csv`，剔除 ST / 退市 / 北交所 / B 股——与超跌跳空确认的合法股票池同口径
  （直接复用 `execution/auto/oversold_gap_confirm/prescreen.py::full_market_meta`）。
- 每只股票每个交易日只保留一行，内容是当天 10:00 这一根柱（开高低收量额）加上全天聚合，
  这样体积只有原始线的八分之一，而且 10:00 决策需要的信息都在：
  `date, o, h, l, c, v, a, b_o, b_h, b_l, b_c, b_v, b_a, h_after, n_bars, c_1030`
  其中 `b_*` 是 09:30~10:00 这一根（柱按结束时间标记，`10:00:00`），`h_after` 是 10:00 之后全天最高价。
- 产物：`t_io/validation/limitup_regime_20261215/min30_daily/{ts_code}__{段号}.npz`。
  （上证指数的长期日线由 `regime_replay_long_20261215.py` 负责获取。）
  **只写研究目录，不碰 `t_io/cache/` 里的任何生产缓存。**

## 已知局限

- 幸存者偏差：股票池是当前仍在上市的股票，已退市的不在其中。
- tushare 的分钟线对每只股票的可取起点不同，上市晚的股票历史自然短。

## 运行

    python scripts/experiment/fetch_min30_long_20261215.py              # 默认抓 2 段（2019-08 至今）
    python scripts/experiment/fetch_min30_long_20261215.py --segments 3 # 再往前抓到 2016 年
    python scripts/experiment/fetch_min30_long_20261215.py --workers 2

断点续传：已存在的 npz 会跳过，中断后重跑即可。
"""
from __future__ import annotations

import argparse
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "t_io", "validation", "limitup_regime_20261215")
DAILY = os.path.join(OUT, "min30_daily")
SEGMENTS = [("20230417", "20261215"), ("20190815", "20230416"), ("20160512", "20190814")]
FIELDS = ("o", "h", "l", "c", "v", "a", "b_o", "b_h", "b_l", "b_c", "b_v", "b_a",
          "h_after", "n_bars", "c_1030")
_local = threading.local()


def _token() -> str:
    tok = os.environ.get("TUSHARE_TOKEN")
    if tok:
        return tok
    src = open(os.path.join(ROOT, "scripts", "fetch_min5_panel.py"), encoding="utf-8").read()
    m = re.search(r'TUSHARE_TOKEN"\)\s*or\s*"([0-9a-f]+)"', src)
    if not m:
        raise RuntimeError("找不到 tushare token")
    return m.group(1)


def _pro():
    if not hasattr(_local, "pro"):
        import tushare as ts
        _local.pro = ts.pro_api(_token())
    return _local.pro


def universe_extra() -> list:
    """稳健性检验用的补充股票：当前已是 ST / 退市整理的股票，以及本地日线缓存里有、但不在当前股票池里的股票
    （其中一部分是 2019 年后退市的）。它们处境不好，正是「幸存者偏差」最容易漏掉的那一类。"""
    import csv
    sys.path.insert(0, os.path.join(ROOT, "execution", "auto"))
    from oversold_gap_confirm import prescreen
    main = set(prescreen.full_market_meta())
    out = set()
    with open(prescreen._INDUSTRY_MAP_FP, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            code = str(row.get("代码") or "").strip().zfill(6)
            name = str(row.get("名称") or "").upper()
            if len(code) == 6 and code.isdigit() and code not in main and ("ST" in name or "退" in name):
                out.add(code)
    import glob as _g
    for fp in _g.glob(os.path.join(ROOT, "t_io", "cache", "daily_kline", "[0-9]*.json")):
        code = os.path.basename(fp)[:6]
        if len(code) == 6 and code.isdigit() and code not in main:
            out.add(code)
    return sorted(c for c in out if not (c[:1] in "48" or c[:3] == "920"))


def _ts_code(code6: str) -> str:
    return code6 + (".SH" if code6.startswith(("6", "9")) else ".SZ")


def universe() -> list:
    sys.path.insert(0, os.path.join(ROOT, "execution", "auto"))
    from oversold_gap_confirm import prescreen
    return sorted(prescreen.full_market_meta())


def _to_daily(df: pd.DataFrame) -> dict:
    """原始 30 分钟柱 → 每个交易日一行（向量化；逐行循环要 2 秒，向量化 0.02 秒）。"""
    if df is None or len(df) == 0:
        return {"date": np.array([], dtype=np.int32)}
    t = df["trade_time"].astype(str)
    d = df.assign(_d=t.str[:10].values, _t=t.str[11:16].values).sort_values("trade_time")
    agg = d.groupby("_d", sort=True).agg(o=("open", "first"), h=("high", "max"), l=("low", "min"),
                                         c=("close", "last"), v=("vol", "sum"), a=("amount", "sum"),
                                         n_bars=("close", "size"))
    bar = d[d["_t"] == "10:00"].set_index("_d")
    keep = agg.index.intersection(bar.index)             # 当天缺 10:00 柱 ⇒ 不用这一天
    agg, bar = agg.loc[keep], bar.loc[keep]
    after = d[d["_t"] > "10:00"].groupby("_d")["high"].max().reindex(keep)
    n1030 = d[d["_t"] == "10:30"].set_index("_d")["close"].reindex(keep)
    res = {"date": np.array([int(x.replace("-", "")) for x in keep], dtype=np.int32)}
    for k in ("o", "h", "l", "c", "v", "a", "n_bars"):
        res[k] = agg[k].to_numpy(np.float32)
    for k, col in (("b_o", "open"), ("b_h", "high"), ("b_l", "low"), ("b_c", "close"),
                   ("b_v", "vol"), ("b_a", "amount")):
        res[k] = bar[col].to_numpy(np.float32)
    res["h_after"] = after.fillna(bar["high"]).to_numpy(np.float32)
    res["c_1030"] = n1030.to_numpy(np.float32)
    return res


def fetch_one(code6: str, seg_idx: int) -> int:
    fp = os.path.join(DAILY, "%s__%d.npz" % (code6, seg_idx))
    if os.path.exists(fp):
        return 0
    s, e = SEGMENTS[seg_idx]
    last = None
    for attempt in range(6):
        try:
            df = _pro().stk_mins(ts_code=_ts_code(code6), freq="30min",
                                 start_date="%s 09:00:00" % s, end_date="%s 15:00:00" % e)
            res = _to_daily(df) if (df is not None and len(df)) else {"date": np.array([], dtype=np.int32)}
            tmp = fp + ".tmp.npz"
            np.savez_compressed(tmp, **res)
            os.replace(tmp, fp)
            return len(res["date"])
        except Exception as ex:                      # 限流 ⇒ 等一分钟再试；其它错误退避重试
            msg = str(ex)
            time.sleep(65 if ("每分钟" in msg or "minute" in msg.lower() or "频率" in msg) else 5 * (attempt + 1))
            last = msg
    print("[FAIL] %s seg%d: %s" % (code6, seg_idx, (last or "")[:120]), flush=True)
    return -1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--segments", type=int, default=2)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--limit", type=int, default=0, help="只抓前 N 只（调试用）")
    ap.add_argument("--universe", choices=["main", "extra"], default="main",
                    help="extra = 补充股票（ST / 疑似退市），写到 min30_daily_extra，供稳健性检验")
    a = ap.parse_args()
    global DAILY
    if a.universe == "extra":
        DAILY = os.path.join(OUT, "min30_daily_extra")
    os.makedirs(DAILY, exist_ok=True)
    codes = universe() if a.universe == "main" else universe_extra()
    random.Random(20261215).shuffle(codes)           # 打乱顺序 ⇒ 中途看部分结果时不偏向某个代码段
    if a.limit:
        codes = codes[:a.limit]
    print("[plan] 宇宙 %d 只 × %d 段，%d 个工作线程" % (len(codes), a.segments, a.workers), flush=True)
    t0 = time.time()
    done = fails = rows = 0
    for seg in range(a.segments):
        todo = [c for c in codes if not os.path.exists(os.path.join(DAILY, "%s__%d.npz" % (c, seg)))]
        if not todo:
            print("[seg%d] 已全部完成" % seg, flush=True)
            continue
        with ThreadPoolExecutor(max_workers=a.workers) as ex:
            futs = {ex.submit(fetch_one, c, seg): c for c in todo}
            for i, f in enumerate(as_completed(futs), 1):
                n = f.result()
                done += 1
                rows += max(n, 0)
                fails += (n < 0)
                if i % 250 == 0 or i == len(todo):
                    el = time.time() - t0
                    print("[seg%d] %d/%d  累计 %.1f 分钟  失败 %d  股票·日 %d" % (
                        seg, i, len(todo), el / 60.0, fails, rows), flush=True)
                    time.sleep(0.2)
    print("[done] 调用 %d 次，失败 %d 次，股票·日 %d，用时 %.1f 分钟 → %s" % (
        done, fails, rows, (time.time() - t0) / 60.0, DAILY), flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
