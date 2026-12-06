# -*- coding: utf-8 -*-
"""抓「只有 legacy 字段、无编号槽位」的 318 只的东财行业链（2026-12-06）。

背景：`tag_unclassified_20261205.py` 只补「category 为空」的票，这 318 只都带着
2026-10 前后的旧 taxonomy 字符串（如 `煤化工`、`大消费_百货零售`），被当成"已分类"
跳过。旧串大多已不是现行三级（309/315 未命中 concept_desc），且存在明显错挂
（鞍钢/本钢 → 煤化工、海信家电 → 液冷）。

本脚本只抓数：缓存 `t_io/cache/em_boards_legacy318_20261206.json`，
5 线程 + keep-alive，每 50 只落盘。

用法：python stock_hunter/fetch_em_boards_legacy318_20261206.py
"""
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.market_data.http_pool import pooled_get          # noqa: E402
from core.market_data.codec import market_of               # noqa: E402

WL = ROOT / "stock_hunter" / "watchlist_concept.json"
CACHE = ROOT / "t_io" / "cache" / "em_boards_legacy318_20261206.json"
H = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
LOCK = threading.Lock()


def fetch(code):
    secid = ("1." if market_of(code) == "SH" else "0.") + code
    path = ("/api/qt/slist/get?spt=3&fltt=2&invt=2&fields=f12,f14"
            f"&secid={secid}&pn=1&np=1&pz=100")
    for _ in range(2):
        try:
            d = (json.loads(pooled_get("push2.eastmoney.com", path, 3.0, H,
                                       encoding="utf-8")).get("data") or {})
            return [str(x.get("f14")).strip() for x in (d.get("diff") or [])
                    if str(x.get("f14") or "").strip()]
        except Exception:
            pass
    return []


def main():
    wl = json.loads(WL.read_text(encoding="utf-8"))
    targets = [c for c, r in wl.items() if isinstance(r, dict)
               and not any(r.get(f"category{i}") for i in range(1, 10))]
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    todo = [c for c in targets if c not in cache]
    print(f"目标 {len(targets)}，已有 {len(targets)-len(todo)}，待抓 {len(todo)}", flush=True)
    t0 = time.time()
    done = 0
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {ex.submit(fetch, c): c for c in todo}
        for fut in futs:
            code = futs[fut]
            try:
                cache[code] = fut.result()
            except Exception:
                cache[code] = []
            done += 1
            if done % 50 == 0:
                with LOCK:
                    CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
                print(f"  {done}/{len(todo)} {time.time()-t0:.0f}s", flush=True)
    CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    empty = [c for c in targets if not cache.get(c)]
    print(f"完成 {len(cache)} 条，空 {len(empty)}，耗时 {time.time()-t0:.0f}s", flush=True)
    if empty:
        print("空：", empty[:20])


if __name__ == "__main__":
    main()
