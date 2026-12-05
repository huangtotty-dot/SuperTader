# -*- coding: utf-8 -*-
"""把「环保/水务/燃气」与「交运物流」从电力/大消费拆成独立一级板块（2026-12-05）。

背景：owner 看过第一版归类表后指出「图中的分类有点不妥」——把 115 只环保水务、
24 只燃气供热挂在**电力**板块下，把 94 只航运港口/公路铁路/机场/物流挂在**大消费**下，
是硬塞。环保与公用事业、交通运输与消费是两回事。

本次只改**我们自己刚填的那批票**（带 `unclassified_fill_20261205` 标记）的槽位
category，concept 字符串不动：

  电力   → 环保与公用   ：环保与水务 115、燃气与供热 24
  大消费 → 交运物流     ：交运物流 94
  大消费 → 轻工制造     ：造纸包装 53、家居家具 41

新的一级板块结构：
  环保与公用（2 二级）：环保与水务（环境治理/水务与公用/资源再生）、
                        燃气与供热（燃气/供热）
  交运物流（1 二级，形如「煤炭」）：交运物流（航运港口/公路与铁路/航空机场/物流仓储）

用法：
    python stock_hunter/retag_public_transport_20261205.py            # dry-run
    python stock_hunter/retag_public_transport_20261205.py --apply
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
BACKUP_DIR = ROOT / "tmp"
DATE = "20261205"
MARK = "unclassified_fill_20261205"

MOVES = {
    "环保与水务": "环保与公用",
    "燃气与供热": "环保与公用",
    "交运物流": "交运物流",
    "造纸包装": "轻工制造",
    "家居家具": "轻工制造",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    audit, by = [], Counter()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for code, rec in data.items():
        if not isinstance(rec, dict) or MARK not in rec:
            continue
        for k in range(1, 10):
            cat = str(rec.get(f"category{k}") or "").strip()
            con = str(rec.get(f"concept{k}") or "").strip()
            head = con.split("|")[0]
            new = MOVES.get(head)
            if not new or cat == new:
                continue
            if cat not in ("电力", "大消费"):
                raise RuntimeError(f"{code} 槽{k} 意外的原板块 {cat}/{con}")
            by[(cat, head, new)] += 1
            audit.append({"code": code, "name": rec.get("name"), "slot": k,
                          "from": cat, "to": new, "concept": con})
            if args.apply:
                rec[f"category{k}"] = new
                rec["updated_at"] = now

    print("计划迁移：")
    for (a, h, b), n in by.items():
        print(f"  {a} → {b}   {h} {n} 只")
    print(f"合计 {len(audit)} 只")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")
        return

    BACKUP_DIR.mkdir(exist_ok=True)
    bak = BACKUP_DIR / f"retag_public_transport_backup_{DATE}_{time.strftime('%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, WL)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"retag_public_transport_audit_{DATE}.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[backup] {bak}")
    print(f"[audit] {len(audit)} 条 → {OUT_DIR}")


if __name__ == "__main__":
    main()
