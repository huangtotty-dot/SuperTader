# -*- coding: utf-8 -*-
"""预跑「突破箱体」历史结果（2026-11-28 owner：跑近 1 年半，选日期直接显示）。

口径与实时扫描**完全一致**：直接调 `core.scanners._breakout_probe_one(...)`，
参数取 `gui.Api._BK_*`（幅度 0.3~3%、当日涨幅 ≤7%、长箱体闸：跨度 ≥60 天 + 近 60 日磨盘 ≥20 天）。

做法与提速
  · 逐只股票读一次日线（原始 JSON），在日历内逐日判定；
  · 逐日预筛：当日涨幅必须在 [0.15%, 3.2%]（突破幅度 ≤3% + 上影余量），
    否则 `昨收 ≤ 箱体上沿 < 今价` 且幅度 ≤3% 不可能成立 ⇒ 只对候选日做箱体识别（省 ~90% 时间）；
  · 结果写成 GUI 同款按日缓存 `t_io/cache/breakout_{date}.json`（含 schema=2），
    选日期时 `load_breakout_stocks` 直接命中磁盘缓存，秒开。

运行：python scripts/ops/precompute_breakout_history.py [交易日数，默认 365]
"""
import json
import os
import sys
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import pandas as pd  # noqa: E402

import core.scanners as SC  # noqa: E402

DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
OUT_DIR = os.path.join(ROOT, "t_io", "cache")
JY_FP = os.path.join(ROOT, "stock_hunter", "watchlist_concept.json")
SCHEMA = 2
MIN_PCT, MAX_PCT, MAX_CHG = 0.3, 3.0, 0.07
MIN_BARS, MIN_CONS, MIN_BOX_DAYS = 30, 20, 60


def is_stock(code: str) -> bool:
    if len(code) != 6 or not code.isdigit() or code[0] in "15":
        return False
    if code[:2] in ("51", "56", "58", "50", "52", "11", "12", "13"):
        return False
    return code[:2] in ("60", "00", "30", "68") or code[0] in "48" or code[:3] == "920"


def _iso(x):
    x = str(x)
    return f"{x[:4]}-{x[4:6]}-{x[6:]}" if len(x) == 8 and x.isdigit() else x[:10]


def _calendar(n):
    fp = os.path.join(DAILY, "index_sh000001.json")
    rows = json.load(open(fp, encoding="utf-8")).get("rows") or []
    return [_iso(r.get("date")) for r in rows if r.get("date")][-int(n):]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 365
    cal = _calendar(n + 1)                     # 多取一天给"前收"
    need = set(cal[1:])
    jy = json.load(open(JY_FP, encoding="utf-8")) if os.path.exists(JY_FP) else {}
    from core.concept_tags import board_of, label_of
    names = [f[:-5] for f in os.listdir(DAILY) if f.endswith(".json")]
    codes = [c for c in names if is_stock(c)]
    print(f"日历 {len(need)} 天（{min(need)} → {max(need)}） · 股票 {len(codes)}", flush=True)

    hits = {d: [] for d in need}
    t0 = time.time()
    for k, code in enumerate(codes, 1):
        if k % 250 == 0:
            print(f"  ... {k}/{len(codes)}  elapsed {round(time.time()-t0)}s", flush=True)
        try:
            rows = json.load(open(os.path.join(DAILY, f"{code}.json"), encoding="utf-8")).get("rows") or []
        except Exception:
            continue
        if len(rows) < MIN_BARS + 2:
            continue
        try:
            df = pd.DataFrame(rows)
            df["date"] = df["date"].map(_iso)
            for c in ("high", "low", "close", "volume"):
                df[c] = df[c].astype(float)
        except Exception:
            continue
        if len(df) < MIN_BARS + 2:
            continue
        dates = list(df["date"])
        closes = df["close"].values
        info = jy.get(code) if isinstance(jy.get(code), dict) else {}
        nm = str((info or {}).get("name") or code)
        bd = ""
        try:
            bd = str(board_of(code) or "")
        except Exception:
            bd = ""
        for i in range(MIN_BARS + 1, len(df)):
            d = dates[i]
            if d not in need:
                continue
            prev = float(closes[i - 1])
            cur = float(closes[i])
            if prev <= 0:
                continue
            chg = (cur / prev - 1.0) * 100
            if chg < MIN_PCT or chg > MAX_PCT + 0.2:      # 预筛：突破幅度上限 3% + 余量
                continue
            try:
                hit = SC._breakout_probe_one(
                    code, df.iloc[: i + 1], d, min_bars=MIN_BARS, min_pct=MIN_PCT,
                    max_pct=MAX_PCT, max_chg=MAX_CHG, min_cons_bars=MIN_CONS,
                    min_box_days=MIN_BOX_DAYS)
            except Exception:
                hit = None
            if not hit:
                continue
            hits[d].append({
                "code": code, "name": nm, "industry": bd, "concepts": [], "concepts_source": "none",
                "concept_descs": {}, "tags": [{"label": "当日有效突破", "color": "up"}],
                **hit,
            })

    written = 0
    for d, arr in hits.items():
        arr.sort(key=lambda x: (-(x.get("quality") or 0),
                                (x.get("vol_ratio") if x.get("vol_ratio") is not None else 9.9),
                                x.get("pct_above") or 0))
        payload = {"date": d, "schema": SCHEMA, "stocks": arr, "count": len(arr),
                   "no_data": 0, "rest_no_data": 0, "bj_no_data": 0, "stale": 0, "ok": 0,
                   "fetch_failed": False,
                   "precomputed": True, "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        try:
            fp = os.path.join(OUT_DIR, f"breakout_{d}.json")
            tmp = fp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, fp)
            written += 1
        except Exception:
            pass
    print(f"完成：{written} 天 · {sum(len(v) for v in hits.values())} 条命中 · "
          f"{round(time.time()-t0)}s", flush=True)


if __name__ == "__main__":
    main()
