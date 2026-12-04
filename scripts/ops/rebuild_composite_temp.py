# -*- coding: utf-8 -*-
"""重建 `t_io/index_regime/composite_temp.json`（情绪综合温度历史序列）。

2026-12-04：情绪分项平滑 5→3 日、综合权重 0.37/0.33/0.30（含量能）后，
这个**持久化**文件不会自动跟着面板重算，必须显式重建；否则：
  · `oversold_gap_confirm/executor.py` 的 Tcombo 仍读旧的 5 日 `sent_ma`；
  · 研究脚本的 `comp` 仍是旧的 0.5/0.5 二因子口径。

字段（与 `gui.Api.load_market_sentiment` 同口径）：
  sent_ma   ①涨跌停温度（3 日均值）
  t2_ma     ②上涨家数温度（上涨占比 3 日均值）
  up_ratio  当日上涨占比（未平滑）
  vol_temp  ③量能温度（5d/20d 相对量能）
  comp      综合温度 = 0.37×① + 0.33×② + 0.30×③

运行：python scripts/ops/rebuild_composite_temp.py
"""
import json
import os
import shutil
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

TARGET = os.path.join(ROOT, "t_io", "index_regime", "composite_temp.json")


def main():
    import gui
    rows = (gui.Api().load_market_sentiment(1200) or {}).get("series") or []
    out = {}
    for r in rows:
        d = str(r.get("date") or "")[:10]
        if not d:
            continue
        u, n = r.get("up"), r.get("dn")
        up_ratio = (round(100.0 * u / (u + n), 1)
                    if u is not None and n is not None and (u + n) > 0 else None)
        rec = {
            "sent_ma": r.get("sent_ma"),
            "t2_ma": r.get("breadth_temp"),
            "up_ratio": up_ratio,
            "vol_temp": r.get("vol_temp"),
            "comp": r.get("comp_temp"),
        }
        if rec["comp"] is not None:
            out[d] = rec
    if not out:
        raise SystemExit("没有可写入的综合温度行（检查情绪缓存）")
    if os.path.exists(TARGET):
        bak = TARGET + ".bak_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        shutil.copy2(TARGET, bak)
        print("backup", bak)
    with open(TARGET, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=0)
    keys = sorted(out)
    print(f"wrote {TARGET}: {len(out)} rows, {keys[0]} ~ {keys[-1]}")
    print("last", keys[-1], out[keys[-1]])


if __name__ == "__main__":
    main()
