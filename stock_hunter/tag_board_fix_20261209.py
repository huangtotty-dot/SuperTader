# -*- coding: utf-8 -*-
"""涨停股板块归位（2026-12-09，owner 提供涨停池截图，逐只腾讯/东财快照核验）。

改派 2 只 + 改名 1 只：

  · 000888 峨眉山A：环保与公用 → 大消费 / 商贸零售|商贸零售-文旅
      证据：东财行业 = 旅游及景区；concept_reason 原已有「大消费_文旅旅游：主营旅游门票」，
      「环保与水务」系 2026-12-05 自动填充（unclassified_fill）误挂。
  · 600173 卧龙新能：地产 → 电力 / 发电运营|发电运营-风光运营
      证据：原名卧龙地产已改名卧龙新能；concept_reason 原自认「主营：新能源业务」；
      图片涨停题材 = 风光储氢。地产标签系改名前的遗留。
  · 603955 大千生态 → 灵动股份（改名；板块 地产/工程设计与园林 不变）。

只动 category1/concept1/concept_desc/concept_reason/name，其余字段保留；
concept_desc 真源 = config/concept_desc.json；落盘前备份 backup/。

用法：
    python stock_hunter/tag_board_fix_20261209.py            # dry-run
    python stock_hunter/tag_board_fix_20261209.py --apply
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

# 改派：drop_cat 槽撤掉（concept 含 drop_prefix 的段移除），再补 add_cat 槽
FIXES = [
    {
        "code": "000888",
        "drop_cat": "环保与公用",
        "drop_prefix": "环保与水务",
        "add_cat": "大消费",
        "add_l2": "商贸零售",
        "add_l3": "商贸零售-文旅",
        "reason": "峨眉山A（000888）：旅游景区（门票/索道/酒店）。东财行业=旅游及景区；"
                  "原 concept_reason 已判定「大消费_文旅旅游：主营旅游门票」；"
                  "「环保与水务」系 2026-12-05 自动填充误挂，本次归入 大消费/商贸零售-文旅。",
        "mark": "board_fix_20261209_emei",
    },
    {
        "code": "600173",
        "drop_cat": "地产",
        "drop_prefix": "住宅开发",
        "add_cat": "电力",
        "add_l2": "发电运营",
        "add_l3": "发电运营-风光运营",
        "reason": "卧龙新能（600173，原卧龙地产已改名）：主营新能源（风光储氢）。"
                  "原 concept_reason 自认「主营：新能源业务」；图片涨停题材=风光储氢；"
                  "「地产/住宅开发」系改名前的遗留，本次归入 电力/发电运营-风光运营。",
        "mark": "board_fix_20261209_wolong",
    },
]

RENAME = {"603955": ("大千生态", "灵动股份")}   # 改名，板块不动
RENAME_MARK = "board_fix_20261209_rename"


def _fix_rec(data, descs, fix):
    code = fix["code"]
    rec = data.get(code)
    if not isinstance(rec, dict):
        raise SystemExit(f"缺少记录 {code}")
    drop_cat, drop_pre, add_cat = fix["drop_cat"], fix["drop_prefix"], fix["add_cat"]
    add_l2, add_l3 = fix["add_l2"], fix["add_l3"]
    add_slot = f"{add_l2}|{add_l3}"
    print(f"\n=== {code} {rec.get('name')} ===")
    print("  改前槽位：", [(rec.get(f"category{i}"), rec.get(f"concept{i}"))
                        for i in range(1, 10) if rec.get(f"category{i}")])

    slots = []
    for i in range(1, 10):
        cat = rec.get(f"category{i}")
        if not cat:
            continue
        if cat == drop_cat:
            cons = [c for c in str(rec.get(f"concept{i}") or "").split("|")
                    if c and drop_pre not in c]
            print(f"  撤 {cat} / {rec.get(f'concept{i}')} → 剩 {cons}")
            if not cons:
                continue
            slots.append((cat, cons))
        else:
            slots.append((cat, [c for c in str(rec.get(f"concept{i}") or "").split("|") if c]))
    if not any(cat == add_cat for cat, _ in slots):
        slots.append((add_cat, [add_slot]))
        print(f"  加 {add_cat} / {add_slot}")
    else:
        print(f"  已含 {add_cat}，跳过新增")

    new = {k: v for k, v in rec.items()
           if not (k.startswith("category") and k[8:].isdigit())
           and not (k.startswith("concept") and k[7:].isdigit())}
    for n, (cat, cons) in enumerate(slots, 1):
        new[f"category{n}"] = cat
        new[f"concept{n}"] = "|".join(cons)
    new["category"] = new.get("category1", "")
    new["concept"] = new.get("concept1", "")

    d = dict(new.get("concept_desc") or {})
    for k in list(d.keys()):
        if drop_pre in k:
            d.pop(k, None)
    d[add_l2] = descs.get(add_l2) or d.get(add_l2, "")
    d[add_l3] = descs.get(add_l3) or d.get(add_l3, "")
    new["concept_desc"] = d

    rs = dict(new.get("concept_reason") or {})
    for k in list(rs.keys()):
        if drop_pre in k:
            rs.pop(k, None)
    rs[add_slot] = fix["reason"]
    new["concept_reason"] = rs
    new[fix["mark"]] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "dropped": f"{drop_cat}/*{drop_pre}*", "added": f"{add_cat}/{add_slot}"}
    new["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    data[code] = new
    print("  改后槽位：", [(new.get(f"category{i}"), new.get(f"concept{i}"))
                        for i in range(1, 10) if new.get(f"category{i}")])
    return new


def _rename_rec(data, code, old_name, new_name):
    rec = data.get(code)
    if not isinstance(rec, dict):
        raise SystemExit(f"缺少记录 {code}")
    print(f"\n=== {code} ===")
    print(f"  name 改前：{rec.get('name')}")
    if rec.get("name") != old_name:
        print(f"  ⚠️ 当前 name 不是 {old_name}，跳过（防误改）")
        return
    rec["name"] = new_name
    rec[RENAME_MARK] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "from": old_name, "to": new_name}
    rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    data[code] = rec
    print(f"  name 改后：{rec.get('name')}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    for fix in FIXES:
        _fix_rec(data, descs, fix)
    for code, (old, new) in RENAME.items():
        _rename_rec(data, code, old, new)

    if not args.apply:
        print("\n[dry-run] 加 --apply 写入")
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_board_fix_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    print(f"\n备份 → {bak}")


if __name__ == "__main__":
    main()
