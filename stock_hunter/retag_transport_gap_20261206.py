# -*- coding: utf-8 -*-
"""补齐运输类个股缺的「交运物流」槽位（2026-12-06）。

背景：owner 问「中远海控应该属于港口运输板块」——查下来它只有
`同花顺漂亮100/同花顺中特估100` 两个**指数类**槽位（concept=成分股），
行业槽位一个都没有；同因的还有招商港口/上港集团/宁波港/青岛港/中远海能/
中远海发/中国东航/中国国航/中国外运/招商公路/白云机场/上海机场 等 22 只
（2026-12-05 的 unclassified_fill 只补「当时完全没板块」的票，带指数槽位的
从没进过那一批，所以整条运输链的大票都漏了）。

本脚本**只增不改**：给缺槽位的运输类个股追加一个 `交运物流` 槽位
（按 `sector` 定三级），原有指数/题材槽位原样保留。

三级归类（与 2026-12-05 那批 94 只同口径）：
  水上运输业                         → 交运物流-航运港口
  道路运输业 / 铁路运输业            → 交运物流-公路与铁路
  航空运输业                         → 交运物流-航空机场
  装卸搬运和仓储业 / 多式联运和运输代理业 / 邮政业 → 交运物流-物流仓储

用法：
    python stock_hunter/retag_transport_gap_20261206.py            # dry-run
    python stock_hunter/retag_transport_gap_20261206.py --apply
"""
import argparse
import json
import os
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
OUT_DIR = ROOT / "t_io" / "validation" / "unclassified"
BACKUP_DIR = ROOT / "backup"
DATE = "20261206"
MARK = "transport_gap_fill_20261206"

BOARD = "交运物流"
L3_OF_SECTOR = {
    "水上运输业": "交运物流-航运港口",
    "道路运输业": "交运物流-公路与铁路",
    "铁路运输业": "交运物流-公路与铁路",
    "航空运输业": "交运物流-航空机场",
    "装卸搬运和仓储业": "交运物流-物流仓储",
    "多式联运和运输代理业": "交运物流-物流仓储",
    "邮政业": "交运物流-物流仓储",
}
L3_DESC = {
    "交运物流-航运港口": "航运港口：远洋/内河航运、港口装卸与航运服务。",
    "交运物流-公路与铁路": "公路与铁路：高速公路、公路客运、铁路运营与货运。",
    "交运物流-航空机场": "航空机场：航空公司、机场运营与航空服务。",
    "交运物流-物流仓储": "物流仓储：快递、供应链、仓储与货运代理。",
}
DESC_BOARD = "交运物流：航运港口、公路铁路、航空机场与物流仓储。"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    audit, by = [], Counter()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for code, rec in data.items():
        if not isinstance(rec, dict):
            continue
        sector = str(rec.get("sector") or "").strip()
        l3 = L3_OF_SECTOR.get(sector)
        if not l3:
            continue
        cats = [str(rec.get(f"category{k}") or "").strip() for k in range(1, 10)]
        if BOARD in cats:
            continue                      # 已有槽位：不动（只增不改）
        free = [k for k in range(1, 10) if not cats[k - 1]]
        if not free:
            print(f"!! {code} {rec.get('name')} 9 个槽位已满，跳过")
            continue
        k = free[0]
        concept = f"{BOARD}|{l3}"
        by[(sector, l3)] += 1
        audit.append({"code": code, "name": rec.get("name"), "sector": sector,
                      "slot": k, "category": BOARD, "concept": concept})
        if args.apply:
            rec[f"category{k}"] = BOARD
            rec[f"concept{k}"] = concept
            desc = rec.setdefault("concept_desc", {})
            desc.setdefault(BOARD, DESC_BOARD)
            desc.setdefault(l3, L3_DESC[l3])
            rec.setdefault("concept_reason", {})[concept] = f"{rec.get('name')}：{l3.split('-', 1)[-1]}。"
            rec[MARK] = concept
            rec["updated_at"] = now

    print(f"计划补槽位：{len(audit)} 只")
    for (sec, l3), n in sorted(by.items()):
        print(f"  {sec:12s} → {l3}  {n} 只")
    for r in audit:
        print(f"  {r['code']} {r['name']:<8s} 槽{r['slot']} {r['concept']}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")
        return

    BACKUP_DIR.mkdir(exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_transport_gap_{DATE}_{time.strftime('%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, WL)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"retag_transport_gap_audit_{DATE}.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[backup] {bak}")
    print(f"[audit] {len(audit)} 条 → {OUT_DIR}")


if __name__ == "__main__":
    main()
