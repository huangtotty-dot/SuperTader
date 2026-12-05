# -*- coding: utf-8 -*-
"""大消费：「白酒」与「酒类」合并（2026-12-05）。

owner：「大消费里面的『白酒』和『酒类』属于一个概念，需要合并」。

现状：`食品饮料-酒类` 5 只（古井贡酒/酒鬼酒/皇台酒业/舍得酒业/水井坊）**全部**同时
带 `食品饮料-白酒`，且没有啤酒/黄酒/葡萄酒成员 —— 酒类是白酒的严格子集（历史遗留的
双重标签）。故合并口径 = **保留更具体的「白酒」，删掉「酒类」**：

  · 槽内去重：`食品饮料|食品饮料-酒类|食品饮料-白酒` → `食品饮料|食品饮料-白酒`；
  · 记录内 concept_desc 的 `食品饮料-酒类` 键删除（`config/concept_desc.json` 同步删）；
  · legacy 的 `concept_reason["大消费_酒类"]` 是历史理由文本，保留不动（只增不改）。

用法：
    python stock_hunter/tag_ce_merge_jiulei_20261205.py            # dry-run
    python stock_hunter/tag_ce_merge_jiulei_20261205.py --apply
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
sys.path.insert(0, str(ROOT))
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
GLOBAL_DESC = ROOT / "config" / "concept_desc.json"
BACKUP_DIR = ROOT / "tmp"
DATE = "20261205"
BOARD = "大消费"
DROP = "食品饮料-酒类"
KEEP = "食品饮料-白酒"


def toks(v):
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v or "").split("|") if x.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    audit = []
    for code, rec in data.items():
        rec_ = rec
        if not isinstance(rec_, dict):
            continue
        touched = False
        for k in range(1, 10):
            if str(rec_.get(f"category{k}") or "").strip() != BOARD:
                continue
            ts = toks(rec_.get(f"concept{k}"))
            if DROP not in ts:
                continue
            out = []
            for t in ts:
                if t == DROP or t in out:
                    continue
                out.append(t)
            if KEEP not in out:              # 理论上不会发生（酒类 ⊆ 白酒），兜底
                out.append(KEEP)
            rec_[f"concept{k}"] = "|".join(out)
            touched = True
            audit.append({"code": code, "name": rec_.get("name"), "slot": k,
                          "before": "|".join(ts), "after": "|".join(out)})
        if touched:
            desc = rec_.get("concept_desc")
            if isinstance(desc, dict):
                desc.pop(DROP, None)
            rec_[f"ce_merge_jiulei_{DATE}"] = KEEP
            rec_["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    print(f"合并 {len(audit)} 条：")
    for a in audit:
        print(f"  {a['code']} {a['name']:6s} slot{a['slot']}  {a['before']}  →  {a['after']}")

    gdesc = json.loads(GLOBAL_DESC.read_text(encoding="utf-8"))
    dropped_global = gdesc.pop(DROP, None)
    if dropped_global:
        gdesc[KEEP] = "白酒：酱香、浓香、清香等香型白酒的生产与销售（含原「酒类」全体成员）。"

    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")
        return

    BACKUP_DIR.mkdir(exist_ok=True)
    bak = BACKUP_DIR / f"ce_merge_jiulei_backup_{DATE}_{time.strftime('%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, WL)
    GLOBAL_DESC.write_text(json.dumps(gdesc, ensure_ascii=False, indent=1), encoding="utf-8")
    out = ROOT / "t_io" / "validation" / "bank" / f"ce_merge_jiulei_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[backup] {bak}")
    print(f"[audit] {out}")
    print(f"[desc] 全局表删除 {DROP}={dropped_global!r}")


if __name__ == "__main__":
    main()
