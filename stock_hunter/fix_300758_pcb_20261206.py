# -*- coding: utf-8 -*-
"""恢复 300758 七彩化学的 PCB「股权与产业投资」槽位（2026-12-06）。

背景：2026-11-29 逐股审计的覆盖 `CATEGORY_OVERRIDES["300758"]["PCB"] =
["PCB股权与产业投资"]`（参股 EX 电子材料产业链，不把被投资企业收入当自身产品收入）。
该槽位后来被别的脚本改写成扁二级 `通用板与FPC`，导致三条质量闸持续失败
（test_01/04/05）。本批「七彩化学→化工-涂料与颜料」只做主业归位，不应删掉这条
股权口径覆盖 —— 改为并列槽位：化工（主业颜料）+ PCB（股权与产业投资）。

用法：
    python stock_hunter/fix_300758_pcb_20261206.py            # dry-run
    python stock_hunter/fix_300758_pcb_20261206.py --apply
"""
import argparse
import json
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
CODE = "300758"
CONCEPT = "PCB股权与产业投资"
DESC = ("通过参股、联营或产业投资关联 PCB 材料与产业链，"
        "不把被投资企业收入当作上市公司自身产品收入。")
REASON = ("既有逐股审计（2026-11-29）：真实关系为参股 EX 电子材料产业链，"
          "上市公司自身染颜料及中间体收入不能直接列作 PCB 材料收入，故恢复股权与产业投资口径。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    rec = data[CODE]
    slots = [(rec.get(f"category{i}"), rec.get(f"concept{i}")) for i in range(1, 10)
             if rec.get(f"category{i}")]
    print("当前槽位：", slots)
    if any(c == "PCB" for c, _ in slots):
        print("已有 PCB 槽，无需处理")
        return
    idx = next(i for i, (c, _) in enumerate(slots, 1) if c == "化工")
    new_idx = len(slots) + 1
    if new_idx > 9:
        raise SystemExit("槽位已满")
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    rec[f"category{new_idx}"] = "PCB"
    rec[f"concept{new_idx}"] = CONCEPT
    d = dict(rec.get("concept_desc") or {})
    d[CONCEPT] = DESC
    rec["concept_desc"] = d
    rs = dict(rec.get("concept_reason") or {})
    rs[CONCEPT] = REASON
    rec["concept_reason"] = rs
    rec["pcb_equity_restore_20261206"] = {"at": now, "concept": CONCEPT}
    rec["updated_at"] = now
    print(f"新增槽位 {new_idx}: PCB|{CONCEPT}（保留 化工 主业槽 {idx}）")
    if not args.apply:
        print("dry-run（加 --apply 写入）")
        return
    descs.setdefault(CONCEPT, DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_300758pcb_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    print(f"已写入；备份 → {bak}")


if __name__ == "__main__":
    main()
