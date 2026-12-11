# -*- coding: utf-8 -*-
"""大消费「冰雪经济」错归票修正（2026-12-11）。

背景：owner 要求核对大消费概念纯正性。冰雪经济（2026-10-17 打标签）把一批非冰雪票
按「东北/相关」误归了进来，其中 6 只主业明显不符：

  000002 万科A     —— 房地产业 ⇒ 改主板块 地产/住宅开发
  000501 武商集团  —— 一般零售   ⇒ 去掉冰雪经济，留 百货与连锁
  000715 中兴商业  —— 零售业     ⇒ 同上
  600655 豫园股份  —— 零售(珠宝) ⇒ 去掉冰雪经济，留 百货与连锁（slot2 贵金属不变）
  600697 欧亚集团  —— 零售业     ⇒ 去掉冰雪经济，留 百货与连锁
  601188 龙江交通  —— 道路运输   ⇒ 改主板块 交运物流/公路与铁路

用法：
    python stock_hunter/tag_fix_snow_mislabel_20261211.py            # dry-run
    python stock_hunter/tag_fix_snow_mislabel_20261211.py --apply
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
DATE = "20261211"

# code → 修正动作
#  kind=drop: 从大消费槽 concept 去掉「冰雪经济」相关段
#  kind=rehome: 大消费槽改主板块 + concept 整体替换
FIX = {
    "000501": ("drop", None),
    "000715": ("drop", None),
    "600697": ("drop", None),
    "600655": ("rehome", ("有色金属", "贵金属|贵金属-珠宝连锁")),
    "000002": ("rehome", ("地产", "住宅开发|住宅开发-住宅开发")),
    "601188": ("rehome", ("交运物流", "交运物流|交运物流-公路与铁路")),
}


def drop_snow(rec, slot):
    con = str(rec.get(f"concept{slot}") or "")
    segs = [s for s in con.split("|") if s and "冰雪经济" not in s]
    return "|".join(dict.fromkeys(segs))


def rehome(rec, slot, new_cat, new_con):
    # 改主板块槽 + concept；其它同板块槽（如龙江交通 slot2 交运物流）去重后保留在别的槽
    rec[f"category{slot}"] = new_cat
    rec[f"concept{slot}"] = new_con


def apply_fix(data, dry=True):
    audit = []
    for code, (kind, arg) in FIX.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise RuntimeError(f"{code} 不在 watchlist")
        # 找大消费槽
        big = [i for i in range(1, 10) if str(rec.get(f"category{i}") or "") == "大消费"]
        if not big:
            raise RuntimeError(f"{code} 无大消费槽")
        slot = big[0]
        old = (rec.get(f"category{slot}"), rec.get(f"concept{slot}"))
        if kind == "drop":
            new_con = drop_snow(rec, slot)
            if new_con == rec.get(f"concept{slot}"):
                continue
            rec[f"concept{slot}"] = new_con
            new = (rec.get(f"category{slot}"), new_con)
        else:
            new_cat, new_con = arg
            rehome(rec, slot, new_cat, new_con)
            new = (new_cat, new_con)
        # 去重：rehome 后可能有同板块重复槽（如龙江交通 slot2 交运物流）
        if kind == "rehome":
            seen_cat = {new_cat: slot}
            for i in range(1, 10):
                if i == slot:
                    continue
                c = str(rec.get(f"category{i}") or "")
                if c == new_cat:
                    # 同板块重复：清空这个槽（主板块槽 slot 已承载）
                    rec[f"category{i}"] = ""
                    rec[f"concept{i}"] = ""
        rec[f"fix_snow_mislabel_{DATE}"] = "1"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"),
                      "kind": kind, "old": str(old), "new": str(new)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"fix_snow_mislabel_{DATE}_{time.strftime('%H%M%S')}.json"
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
    for a in audit:
        print(f"  [{a['kind']}] {a['code']} {a['name']}: {a['old']} → {a['new']}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
