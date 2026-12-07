# -*- coding: utf-8 -*-
"""用当前 watchlist（含新板块「量子科技」）重算 daily_summary 的指定日期，供板块星轨图同步。

背景：星轨图读 `stock_hunter/history/daily_summary.json`，而该文件是猎手每次运行按日写出的
快照；新板块加入 watchlist 后，历史快照里没有它 ⇒ 图上看不到。本脚本复用猎手 CLI 的
计算链（prepare_data → score_stocks → load_concept_summary/load_all_sectors → 前排率合并 →
compute_heat_scores），**跳过 xlsx 报告与所有飞书推送**，只写 daily_summary。

用法：
    python scripts/ops/regen_daily_summary_20261205.py --dates 20261204
    python scripts/ops/regen_daily_summary_20261205.py --dates 20261126,20261127,20261130,20261201,20261202,20261203,20261204
    # 新板块补历史（2026-12-07 脑机接口）：--board 只影响跑完打印哪一行
    python scripts/ops/regen_daily_summary_20261205.py --dates 20261124,...,20261204 --board 脑机接口
"""
import argparse
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SH = os.path.join(ROOT, "stock_hunter")
sys.path.insert(0, ROOT)
sys.path.insert(0, SH)
os.chdir(SH)

import pandas as pd  # noqa: E402
from main import prepare_data, score_stocks, load_config  # noqa: E402
from modules.heat_tracker import compute_heat_scores, load_history  # noqa: E402


def regen(ds: str) -> None:
    t0 = time.time()
    date_fmt = f"{ds[:4]}-{ds[4:6]}-{ds[6:]}"
    config = load_config()
    data, loader = prepare_data(config, date_fmt)
    if data.get("watchlist") is None:
        raise RuntimeError("watchlist 加载失败")
    score_stocks(data, config)
    loader.set_watchlist(data["watchlist"])
    data["summary"] = loader.load_concept_summary()
    data["detail"] = loader.load_detail_ranking()
    data["sectors"] = loader.load_all_sectors()

    fb = []
    for name, df_s in data["sectors"].items():
        if df_s.empty:
            continue
        total = len(df_s)
        front = int(((df_s["D1强势形态且新高"] > 0) | (df_s["D2强势形态"] > 0)).sum())
        back = int(((df_s["D5潜在突破10日"] > 0) | (df_s["D6潜在突破5日"] > 0)).sum())
        fb.append({"板块": name, "股票数量": total, "前排数量": front, "后排数量": back,
                   "前排率%": round(front / total * 100, 1) if total else 0,
                   "后排率%": round(back / total * 100, 1) if total else 0})
    fb_df = pd.DataFrame(fb)
    if not fb_df.empty and not data["summary"].empty:
        _sum_attrs = dict(getattr(data["summary"], "attrs", {}) or {})
        data["summary"] = data["summary"].merge(fb_df, on="板块", how="left")
        data["summary"].attrs.update(_sum_attrs)

    compute_heat_scores(data["summary"], data["sectors"], ds)
    rows = (load_history() or {}).get(ds) or []
    # CLI 口径（_save_sector_history）只落热度字段；GUI 写入方还会带 细分数量/最强细分/
    # 前三强/股票数（星轨图 tooltip 的 top/n 就吃这两个）。这里补齐，免得重算窗口后星轨
    # 的「细分」空白、股票数显示 0（2026-12-05 医药补录时发现）。
    _sum_map = {str(r.get("板块")): r for r in data["summary"].to_dict("records")}
    _enriched = False
    for _r in rows:
        _s = _sum_map.get(str(_r.get("板块")), {})
        for _k in ("细分数量", "最强细分", "最强细分得分", "前三强"):
            _v = _s.get(_k)
            if _v is not None and _r.get(_k) != _v:
                _r[_k] = _v
                _enriched = True
        _df = data["sectors"].get(_r.get("板块"))
        _n = int(_df["代码"].nunique()) if _df is not None and "代码" in _df.columns else 0
        if _n and _r.get("股票数") != _n:
            _r["股票数"] = _n
            _enriched = True
    if _enriched:
        from modules.heat_tracker import save_daily_summary as _save_hs
        _save_hs(ds, rows)
        rows = (load_history() or {}).get(ds) or []
    q = [r for r in rows if r.get("板块") == _BOARD]
    print(f"[done] {ds} 板块 {len(rows)} 个，{_BOARD}: "
          f"{q[0] if q else 'MISSING'}  ({time.time() - t0:.0f}s)", flush=True)


_BOARD = "量子科技"


def main():
    global _BOARD
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", required=True, help="逗号分隔 YYYYMMDD")
    ap.add_argument("--board", default="量子科技", help="跑完打印该板块当日行（校验用）")
    args = ap.parse_args()
    _BOARD = args.board
    for ds in [x.strip() for x in args.dates.split(",") if x.strip()]:
        regen(ds)


if __name__ == "__main__":
    main()
