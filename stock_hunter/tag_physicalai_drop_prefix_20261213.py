# -*- coding: utf-8 -*-
"""物理AI 板块：去掉「物理AI_」前缀（2026-12-13 owner）。

背景：物理AI 的二级标签都是「物理AI_机器视觉」「物理AI_具身本体」…，一级概念本身就叫
「物理AI」，标签里的「物理AI_」是多余的。去掉前缀 → 机器视觉/具身本体/传感器/…。

同步：concept 段、concept_desc 键；HIER_L2 两处（gui.py + web/app.js）另改。

用法：
    python stock_hunter/tag_physicalai_drop_prefix_20261213.py            # dry-run
    python stock_hunter/tag_physicalai_drop_prefix_20261213.py --apply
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
BACKUP_DIR = ROOT / "tmp"
DATE = "20261213"
PREFIX = "物理AI_"


def strip_seg(seg):
    seg = seg.strip()
    return seg[len(PREFIX):] if seg.startswith(PREFIX) else seg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    audit = []
    for code, rec in data.items():
        if not isinstance(rec, dict):
            continue
        for i in range(1, 10):
            if str(rec.get(f"category{i}") or "") == "物理AI":
                con = str(rec.get(f"concept{i}") or "")
                new_con = "|".join(dict.fromkeys(
                    strip_seg(s) for s in con.split("|") if s.strip()))
                if new_con != con:
                    rec[f"concept{i}"] = new_con
                    # concept_desc 键去前缀
                    desc = rec.get("concept_desc")
                    if isinstance(desc, dict):
                        nd = {}
                        for k, v in desc.items():
                            nd[strip_seg(k)] = v
                        rec["concept_desc"] = nd
                    rec[f"physicalai_drop_prefix_{DATE}"] = "1"
                    rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    audit.append((code, rec.get("name"), con, new_con))
                break
    print(f"改动 {len(audit)} 只")
    for code, name, old, new in audit:
        print(f"  {code} {name}: {old} → {new}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    bak = BACKUP_DIR / f"physicalai_drop_prefix_{DATE}_{time.strftime('%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, WL)
    print(f"[backup] {bak}")


if __name__ == "__main__":
    main()
