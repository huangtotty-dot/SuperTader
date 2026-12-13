# -*- coding: utf-8 -*-
"""物理AI 边界票修正（2026-12-13 owner 二次确认）。

3 只标签与主业有距离的边界票：
  · 云从科技 688327：物理AI「仿真训练」牵强（主业视觉AI/大模型）→ 去标签，留 AI应用。
  · 华依科技 688071：物理AI「传感器」不符（汽车动力总成测试设备）→ 改派 通用机械/仪器仪表。
  · 福莱新材 605488：物理AI「传感器」勉强（主业功能性涂层复合材料）→ 改派 化工/涂料。

用法：
    python stock_hunter/tag_physicalai_fix_borderline_20261213.py            # dry-run
    python stock_hunter/tag_physicalai_fix_borderline_20261213.py --apply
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

DROP = ["688327"]  # 云从科技：去物理AI仿真训练
REHOME = {
    "688071": ("通用机械", "基础件与工具|基础件与工具-仪器仪表"),       # 华依:测试设备
    "605488": ("化工", "涂料与电子化学品|涂料与电子化学品-涂料与颜料"),  # 福莱:涂层材料
}


def phys_slots(rec):
    return [i for i in range(1, 10) if str(rec.get(f"category{i}") or "") == "物理AI"]


def compress_slots(rec):
    pairs = []
    for i in range(1, 10):
        cat = str(rec.get(f"category{i}") or "").strip()
        if cat:
            pairs.append((cat, rec.get(f"concept{i}") or ""))
    for i in range(1, 10):
        rec.pop(f"category{i}", None)
        rec.pop(f"concept{i}", None)
    for n, (cat, con) in enumerate(pairs, 1):
        rec[f"category{n}"] = cat
        rec[f"concept{n}"] = con


def apply_fix(data, dry=True):
    audit = []
    for code in DROP:
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise RuntimeError(f"{code} 不在 watchlist")
        for s in phys_slots(rec):
            rec[f"category{s}"] = ""
            rec[f"concept{s}"] = ""
        compress_slots(rec)
        rec[f"physicalai_fix_{DATE}"] = "drop"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append((code, rec.get("name"), "drop"))
    for code, (new_cat, new_con) in REHOME.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise RuntimeError(f"{code} 不在 watchlist")
        slots = phys_slots(rec)
        if not slots:
            raise RuntimeError(f"{code} 无物理AI槽")
        s = slots[0]
        rec[f"category{s}"] = new_cat
        rec[f"concept{s}"] = new_con
        rec[f"physicalai_fix_{DATE}"] = f"rehome:{new_cat}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append((code, rec.get("name"), f"rehome→{new_cat}"))
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"physicalai_borderline_{DATE}_{time.strftime('%H%M%S')}.json"
        shutil.copy2(WL, bak)
        tmp = WL.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, WL)
        print(f"[backup] {bak}")
    return audit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    audit = apply_fix(data, dry=not args.apply)
    for code, name, kind in audit:
        print(f"  {code} {name}: {kind}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
