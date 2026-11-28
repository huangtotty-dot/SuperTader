# -*- coding: utf-8 -*-
"""箱体震荡个股 A/B/C 数量的历史序列（2026-11-28 owner：近 3 年分布 + 各自 5 日均线）。

口径**与实时扫描完全一致**：逐日调用 `core.box_osc.evaluate()`（内部用
`core.scanners._box_for/_cons_bars`，即生产同一套箱体识别与门槛），不是近似。

代价与缓存
  · 单只股票在日历内逐日评估，`_box_for` 每次 ~0.3~1ms ⇒ 5400 只 × 750 日约 20~40 分钟；
  · 因此 **增量构建**：缓存里已有的日期直接复用，只补缺失日期（日常每天只补 1 天 ≈ 几秒）；
  · 结果落 `t_io/cache/box_osc_hist.json`（schema + built_at + dates/A/B/C + elapsed）。
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
_CACHE_FP = os.path.join(_ROOT, "t_io", "cache", "box_osc_hist.json")
_PROG_FP = os.path.join(_ROOT, "t_io", "cache", "box_osc_hist_progress.json")
_DAILY_DIR = os.path.join(_ROOT, "t_io", "cache", "daily_kline")
_SCHEMA = 2                  # v2 = 精确口径（v1 是向量化近似，已废弃）
_DAYS = 750
_MIN_ROWS = 100
_WORKERS = 3


def is_stock(code: str) -> bool:
    if len(code) != 6 or not code.isdigit() or code[0] in "15":
        return False
    if code[:2] in ("51", "56", "58", "50", "52", "11", "12", "13"):
        return False
    return code[:2] in ("60", "00", "30", "68") or code[0] in "48" or code[:3] == "920"


def _load(code: str):
    import pandas as pd
    try:
        with open(os.path.join(_DAILY_DIR, f"{code}.json"), encoding="utf-8") as f:
            rows = json.load(f).get("rows") or []
    except Exception:
        return None
    if len(rows) < _MIN_ROWS:
        return None
    try:
        df = pd.DataFrame(rows)
        # 缓存里日期有两种写法：'2026-11-27' 与 '20261127'。必须统一成 ISO，
        # 否则 8 位日期永远匹配不上日历 ⇒ 这批股票在历史序列里被整只丢掉
        # （2026-11-28 实测：11-27 历史 151 只 vs 实时 258 只，差额全在这里）。
        _dt = df["date"].astype(str)
        _iso = _dt.where(~_dt.str.fullmatch(r"\d{8}"),
                         _dt.str.slice(0, 4) + "-" + _dt.str.slice(4, 6) + "-" + _dt.str.slice(6, 8))
        df["date"] = _iso.str[:10]
        for c in ("high", "low", "close"):
            df[c] = df[c].astype(float)
    except Exception:
        return None
    df = df.dropna(subset=["high", "low", "close"]).reset_index(drop=True)
    if len(df) < _MIN_ROWS:
        return None
    return df


def _worker(code: str, need, min_i: int = 100):
    """单只股票：在 need 的日期上评估 → {date: tier}。"""
    from core.box_osc import evaluate
    df = _load(code)
    if df is None:
        return {}
    dates = list(df["date"])
    pos = {}
    for i, d in enumerate(dates):
        if d in need:
            pos[d] = i
    if not pos:
        return {}
    # 逐日预筛（与实时扫描同思路）：60 日振幅 >35%、|60日斜率| >0.8%/日、价格 <2、
    # 当日涨跌停 —— 任何一条成立就不可能是"长箱体震荡"，直接跳过，省掉 ~70% 的箱体识别。
    try:
        s = df["close"]
        hi60 = df["high"].rolling(60).max()
        lo60 = df["low"].rolling(60).min()
        amp60 = (hi60 - lo60) / s
        slope60 = (s - s.shift(30)) / 30 / s * 100
        chg = s.pct_change() * 100
        cand = (amp60 <= 0.35) & (slope60.abs() <= 0.8) & (s > 2.0) & (chg.abs() <= 10.0)
        cand = cand.fillna(False).values
    except Exception:
        cand = None
    out = {}
    for d, i in pos.items():
        if i < min_i:
            continue
        if cand is not None and not bool(cand[i]):
            continue
        try:
            m = evaluate(df.iloc[: i + 1])
        except Exception:
            m = None
        if m:
            out[d] = m["tier"]
    return out


def read_cache() -> dict:
    try:
        with open(_CACHE_FP, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get("schema") == _SCHEMA and d.get("dates"):
            return d
    except Exception:
        pass
    return {}


def _calendar(days: int):
    try:
        with open(os.path.join(_DAILY_DIR, "index_sh000001.json"), encoding="utf-8") as f:
            rows = json.load(f).get("rows") or []
        return [str(r.get("date"))[:10] for r in rows if r.get("date")][-int(days):]
    except Exception:
        return []


def build(days: int = _DAYS, force: bool = False, workers: int = _WORKERS) -> dict:
    """增量构建：只算缓存里缺的日期；force=True 全量重算。"""
    t0 = time.time()
    cal = _calendar(days)
    if not cal:
        return {}
    old = read_cache()
    have = {}
    if old and not force:
        try:
            for i, d in enumerate(old.get("dates") or []):
                have[d] = [old["A"][i], old["B"][i], old["C"][i]]
        except Exception:
            have = {}
    need = [d for d in cal if d not in have]
    if not need and have:
        return old
    try:
        names = [n[:-5] for n in os.listdir(_DAILY_DIR) if n.endswith(".json")]
    except OSError:
        return old or {}
    codes = [c for c in names if is_stock(c)]
    need_set = set(need)
    cnt = {d: {"A": 0, "B": 0, "C": 0} for d in need}
    total = len(codes)
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        for _i, res in enumerate(ex.map(lambda c: _worker(c, need_set), codes), 1):
            for d, t in (res or {}).items():
                if d in cnt:
                    cnt[d][t] += 1
            if _i % 250 == 0:
                # 进度落盘（前端/运维可看）；只在全部算完时写主缓存
                try:
                    os.makedirs(os.path.dirname(_PROG_FP), exist_ok=True)
                    with open(_PROG_FP, "w", encoding="utf-8") as f:
                        json.dump({"ts": datetime.now().strftime("%H:%M:%S"),
                                   "done": _i, "total": total,
                                   "need_dates": len(need)}, f, ensure_ascii=False)
                except Exception:
                    pass
    for d, v in cnt.items():
        have[d] = [v["A"], v["B"], v["C"]]
    dates = [d for d in cal if d in have]
    out = {"schema": _SCHEMA, "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "days": int(days), "approx": False,
           "dates": dates,
           "A": [have[d][0] for d in dates],
           "B": [have[d][1] for d in dates],
           "C": [have[d][2] for d in dates],
           "elapsed": round(time.time() - t0, 1),
           "n_codes": len(codes), "n_new_dates": len(need)}
    try:
        os.makedirs(os.path.dirname(_CACHE_FP), exist_ok=True)
        tmp = _CACHE_FP + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        os.replace(tmp, _CACHE_FP)
        try:
            os.remove(_PROG_FP)
        except Exception:
            pass
    except Exception:
        pass
    return out


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    n = int(sys.argv[1]) if len(sys.argv) > 1 else _DAYS
    force = "--force" in sys.argv
    wk = _WORKERS
    for i, a in enumerate(sys.argv):
        if a == "--workers" and i + 1 < len(sys.argv):
            wk = int(sys.argv[i + 1])
    d = build(days=n, force=force, workers=wk)
    print("elapsed", d.get("elapsed"), "dates", len(d.get("dates") or []),
          "new", d.get("n_new_dates"),
          "last:", {k: (d.get(k) or [None])[-1] for k in ("A", "B", "C")})
