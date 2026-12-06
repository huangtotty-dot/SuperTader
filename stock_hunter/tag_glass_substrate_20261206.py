# -*- coding: utf-8 -*-
"""PCB 三级概念「玻璃基板」补登记 + 京东方A 归位（2026-12-06）。

背景：owner「京东方A 应该属于玻璃基板，玻璃基板这个 PCB 的三级概念是缺失的」。

查证（改前）：
  · `config/concept_desc.json` 与 watchlist 概念串里，PCB 只有 7 个二级、
    23 个三级（`data_cleaning/pcb_taxonomy_20261027.json`），**没有玻璃基板**；
  · 全库带「玻璃基板」字样的只有 3 只，且都不在 PCB：蓝特光学（半导体-光学晶圆与玻璃基板）、
    戈碧迦、天马新材（只是 sector 标签文本里有）；
  · 京东方A（000725）只有 `同花顺漂亮100/成分股` 一个指数槽位，行业槽位为空。

本次改动（只增不改）：
  1. `config/concept_desc.json` 增加三级 `IC载板-玻璃基板`（脚本内幂等补写）；
  2. watchlist 给 000725 追加槽位 `PCB / IC载板|IC载板-玻璃基板`（原有指数槽位保留）；
  3. 记录 concept_desc / concept_reason / 标记键 `glass_substrate_fill_20261206`。

用法：
    python stock_hunter/tag_glass_substrate_20261206.py            # dry-run
    python stock_hunter/tag_glass_substrate_20261206.py --apply
"""
import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
DESC_FP = ROOT / "config" / "concept_desc.json"
BACKUP_DIR = ROOT / "backup"
OUT_DIR = ROOT / "t_io" / "validation" / "unclassified"
DATE = "20261206"
MARK = "glass_substrate_fill_20261206"

BOARD = "PCB"
L2 = "IC载板"
L3 = "IC载板-玻璃基板"
CONCEPT = f"{L2}|{L3}"
TARGETS = {
    "000725": "京东方A：玻璃基板（玻璃基封装载板方向；显示面板巨头切入先进封装基材）。",
}
DESC_L2 = "IC（Integrated Circuit，集成电路）封装基板：ABF（Ajinomoto Build-up Film）载板与 BT（Bismaleimide Triazine）树脂基板，承载芯片并实现高密度互连。"
DESC_L3 = ("玻璃基板/玻璃芯载板：以玻璃为芯层、TGV（Through Glass Via，玻璃通孔）实现高密度互连的"
           "先进封装载板；与显示面板用玻璃基板（彩虹/凯盛等）区分，本三级只收先进封装方向的"
           "玻璃载板与玻璃基材料。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    audit = []
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for code, reason in TARGETS.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"!! {code} 不在 watchlist，跳过")
            continue
        cats = [str(rec.get(f"category{k}") or "").strip() for k in range(1, 10)]
        if BOARD in cats:
            print(f"-- {code} {rec.get('name')} 已有 {BOARD} 槽位，跳过")
            continue
        free = [k for k in range(1, 10) if not cats[k - 1]]
        if not free:
            print(f"!! {code} 槽位已满，跳过")
            continue
        k = free[0]
        audit.append({"code": code, "name": rec.get("name"), "slot": k,
                      "category": BOARD, "concept": CONCEPT, "reason": reason})
        if args.apply:
            rec[f"category{k}"] = BOARD
            rec[f"concept{k}"] = CONCEPT
            desc = rec.setdefault("concept_desc", {})
            desc.setdefault(L2, DESC_L2)
            desc.setdefault(L3, DESC_L3)
            rec.setdefault("concept_reason", {})[CONCEPT] = reason
            rec[MARK] = CONCEPT
            rec["updated_at"] = now

    print(f"计划归位：{len(audit)} 只")
    for r in audit:
        print(f"  {r['code']} {r['name']} 槽{r['slot']} → {r['category']} / {r['concept']}")
    print(f"概念总表：{'已有' if L3 in json.loads(DESC_FP.read_text(encoding='utf-8')) else '缺'} {L3}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")
        return

    BACKUP_DIR.mkdir(exist_ok=True)
    ts = time.strftime("%H%M%S")
    bak = BACKUP_DIR / f"watchlist_concept_before_glass_substrate_{DATE}_{ts}.json"
    shutil.copy2(WL, bak)
    bak2 = BACKUP_DIR / f"concept_desc_before_glass_substrate_{DATE}_{ts}.json"
    shutil.copy2(DESC_FP, bak2)

    # 概念总表：幂等补写三级解释
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    if L3 not in descs:
        descs[L3] = DESC_L3
        tmp = DESC_FP.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, DESC_FP)

    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, WL)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"tag_glass_substrate_audit_{DATE}.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[backup] {bak}")
    print(f"[backup] {bak2}")
    print(f"[audit] {len(audit)} 条 → {OUT_DIR}")


if __name__ == "__main__":
    main()
