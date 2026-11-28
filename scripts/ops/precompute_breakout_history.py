# -*- coding: utf-8 -*-
"""预跑「突破箱体」历史结果（2026-11-28 owner：选日期直接显示）。

口径与实时扫描**完全一致**：直接调 `core.scanners._breakout_probe_one(...)`，
参数取与 `gui.Api._BK_*` 相同的值（幅度 0.3~3%、当日涨幅 ≤7%、长箱体闸：跨度 ≥60 天 + 磨盘 ≥20 天）。

性能与可观测性（2026-11-28 第二轮改造）
  · 逐日预筛：当日涨幅必须落在 [0.15%, 3.2%]，否则突破条件不可能成立 ⇒ 只对候选日做箱体识别；
  · **进度文件** `t_io/cache/breakout_precompute_progress.json`：每 1500 只刷新
    （done / total / elapsed / 已命中条数）；
  · **分批落盘**：每 1500 只把当前结果按日写成 `breakout_{date}.json`（标 `partial: true`），
    全部跑完再写最终版（`partial: false`，GUI 只认最终版）；
  · **可断点续跑**：进度文件记录已处理只数；重跑同样窗口时自动跳过前 K 只并合并已有 partial 结果。

运行：python scripts/ops/precompute_breakout_history.py [交易日数，默认 250]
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
PROG_FP = os.path.join(OUT_DIR, "breakout_precompute_progress.json")
JY_FP = os.path.join(ROOT, "stock_hunter", "watchlist_concept.json")
SCHEMA = 2
MIN_PCT, MAX_PCT, MAX_CHG = 0.3, 3.0, 0.07
MIN_BARS, MIN_CONS, MIN_BOX_DAYS = 30, 20, 60
FLUSH_EVERY = 1500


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


def _write_day(d, arr, partial: bool):
    arr = sorted(arr, key=lambda x: (-(x.get("quality") or 0),
                                    (x.get("vol_ratio") if x.get("vol_ratio") is not None else 9.9),
                                    x.get("pct_above") or 0))
    payload = {"date": d, "schema": SCHEMA, "stocks": arr, "count": len(arr),
               "no_data": 0, "rest_no_data": 0, "bj_no_data": 0, "stale": 0, "ok": 0,
               "fetch_failed": False, "precomputed": True, "partial": bool(partial),
               "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        fp = os.path.join(OUT_DIR, f"breakout_{d}.json")
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, fp)
        return True
    except Exception:
        return False


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 250
    cal = _calendar(n + 1)
    need = [d for d in cal[1:]]
    need_set = set(need)
    jy = json.load(open(JY_FP, encoding="utf-8")) if os.path.exists(JY_FP) else {}
    names = [f[:-5] for f in os.listdir(DAILY) if f.endswith(".json")]
    codes = sorted(c for c in names if is_stock(c))
    print(f"日历 {len(need)} 天（{need[0]} → {need[-1]}） · 股票 {len(codes)}", flush=True)

    hits = {d: [] for d in need}
    skip = 0
    prog = None
    try:
        prog = json.load(open(PROG_FP, encoding="utf-8"))
    except Exception:
        prog = None
    if prog and prog.get("window") == [need[0], need[-1]] and int(prog.get("codes_total") or 0) == len(codes):
        skip = int(prog.get("done") or 0)
        # 续跑：把已有 partial 结果载入（只取窗口内的日期）
        loaded = 0
        for d in need:
            try:
                dd = json.load(open(os.path.join(OUT_DIR, f"breakout_{d}.json"), encoding="utf-8"))
                if dd.get("partial") and dd.get("schema") == SCHEMA:
                    hits[d] = list(dd.get("stocks") or [])
                    loaded += 1
            except Exception:
                pass
        print(f"断点续跑：跳过前 {skip} 只 · 已载入 {loaded} 天的 partial 结果", flush=True)
    else:
        skip = 0
        try:
            os.remove(PROG_FP)
        except Exception:
            pass

    t0 = time.time()
    found = sum(len(v) for v in hits.values())
    from core.concept_tags import board_of  # noqa: E402

    def flush(partial: bool):
        n_ok = 0
        for d, arr in hits.items():
            if _write_day(d, arr, partial):
                n_ok += 1
        return n_ok

    def save_prog(done):
        try:
            with open(PROG_FP, "w", encoding="utf-8") as f:
                json.dump({"window": [need[0], need[-1]], "codes_total": len(codes),
                           "done": done, "elapsed": round(time.time() - t0, 1),
                           "hits": sum(len(v) for v in hits.values()),
                           "ts": datetime.now().strftime("%H:%M:%S")}, f, ensure_ascii=False)
        except Exception:
            pass

    for k, code in enumerate(codes, 1):
        if k <= skip:
            continue
        try:
            rows = json.load(open(os.path.join(DAILY, f"{code}.json"), encoding="utf-8")).get("rows") or []
        except Exception:
            rows = []
        if len(rows) >= MIN_BARS + 2:
            try:
                df = pd.DataFrame(rows)
                df["date"] = df["date"].map(_iso)
                for c in ("high", "low", "close", "volume"):
                    df[c] = df[c].astype(float)
            except Exception:
                df = None
            if df is not None and len(df) >= MIN_BARS + 2:
                dates = list(df["date"])
                closes = df["close"].values
                info = jy.get(code) if isinstance(jy.get(code), dict) else {}
                nm = str((info or {}).get("name") or code)
                try:
                    bd = str(board_of(code) or "")
                except Exception:
                    bd = ""
                if not bd or bd == "未分类":
                    try:
                        from core.board_overrides import board_for as _bf
                        bd = str(_bf(code) or bd)
                    except Exception:
                        pass
                for i in range(MIN_BARS + 1, len(df)):
                    d = dates[i]
                    if d not in need_set:
                        continue
                    prev = float(closes[i - 1])
                    cur = float(closes[i])
                    if prev <= 0:
                        continue
                    chg = (cur / prev - 1.0) * 100
                    # 预筛必须用**当日涨幅上限**（MAX_CHG=7%），不能用突破幅度上限 3%：
                    # 昨收可能远低于箱体上沿（跳空/低开高走），当日涨幅 3~7% 仍可能只是"刚破沿 1%"。
                    # 2026-11-28 实测：旧预筛漏掉了 000690/301256/600628 三只命中。
                    if chg < MIN_PCT or chg > MAX_CHG * 100:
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
                        "code": code, "name": nm, "industry": bd, "concepts": [],
                        "concepts_source": "none", "concept_descs": {},
                        "tags": [{"label": "当日有效突破", "color": "up"}], **hit,
                    })
        if k % FLUSH_EVERY == 0:
            flush(True)
            save_prog(k)
            print(f"  ... {k}/{len(codes)}  elapsed {round(time.time()-t0)}s  "
                  f"hits {sum(len(v) for v in hits.values())}", flush=True)

    n_ok = flush(False)
    save_prog(len(codes))
    try:
        os.remove(PROG_FP)
    except Exception:
        pass
    total = sum(len(v) for v in hits.values())
    print(f"完成：{n_ok} 天最终落盘 · {total} 条命中 · {round(time.time()-t0)}s", flush=True)


if __name__ == "__main__":
    main()
