# -*- coding: utf-8 -*-
"""大消费板块二级概念优化（2026-12-11）。

背景：owner 贴同花顺概念板块排名，指出今天主角是大消费，选股猎手的大消费二级概念
需要优化。对照同花顺，「旅游及酒店」（+3.44%）与「宠物经济」是独立概念，而本仓把它们
埋在「商贸零售-文旅」和「食品饮料-宠物食品 / 商贸零售-宠物用品」里，且缺层级。

本次从商贸零售/食品饮料**拆出**两个新二级（改派，owner 明确要求）：

  旅游酒店（27）: 景区 13 / 酒店 4 / 旅行社与综合 5 / 演艺 1 / 餐饮 2 / 体育 2
  宠物经济（7） : 宠物食品 4 / 宠物用品 3

规则：只改「大消费」槽位的 concept（成对写「二级|二级-三级」），不动主板块 category、
不动其它板块槽位、不覆盖别的概念；补 concept_desc。

用法：
    python stock_hunter/tag_consume_tourism_pet_20261211.py            # dry-run
    python stock_hunter/tag_consume_tourism_pet_20261211.py --apply
"""
import argparse
import json
import os
import shutil
import sys
import time
from collections import OrderedDict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
BACKUP_DIR = ROOT / "tmp"
DATE = "20261211"

TOUR, PET = "旅游酒店", "宠物经济"

GROUPS = OrderedDict([
    (TOUR, OrderedDict([
        ("景区", "000430,000558,000888,000978,002033,002059,002627,600054,600706,"
                 "600749,603136,603199,603402"),
        ("酒店", "000428,301073,600258,600754"),
        ("旅行社与综合", "000796,002707,600138,600250,600358"),
        ("演艺", "300144"),
        ("餐饮", "000721,605108"),
        ("体育", "002858,600158"),
    ])),
    (PET, OrderedDict([
        ("宠物食品", "002891,300673,301498,920419"),
        ("宠物用品", "001206,001222,301335"),
    ])),
])

DESCS = {
    TOUR: "旅游酒店：景区、酒店、旅行社、演艺与文旅餐饮。",
    f"{TOUR}-景区": "自然/人文景区与主题公园运营。",
    f"{TOUR}-酒店": "酒店集团与连锁酒店。",
    f"{TOUR}-旅行社与综合": "旅行社、OTA 与综合文旅运营。",
    f"{TOUR}-演艺": "旅游演艺与现场娱乐。",
    f"{TOUR}-餐饮": "文旅配套餐饮与老字号。",
    f"{TOUR}-体育": "体育赛事、场馆与健身运营。",
    PET: "宠物经济：宠物食品、用品与医疗的消费链。",
    f"{PET}-宠物食品": "宠物主粮、零食与营养品。",
    f"{PET}-宠物用品": "宠物玩具、清洁、出行等用品。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def build_plan():
    plan = OrderedDict()
    for l2, m in GROUPS.items():
        for l3, codes in m.items():
            concept = f"{l2}|{l2}-{l3}"
            for c in csv_codes(codes):
                if c in plan:
                    raise RuntimeError(f"{c} 重复：{plan[c]} / {concept}")
                plan[c] = (l2, l3, concept)
    return plan


def big_consume_slots(rec):
    """大消费槽位（category{i}=='大消费' 或含大消费）。"""
    out = []
    for i in range(1, 10):
        if str(rec.get(f"category{i}") or "").strip() == "大消费":
            out.append(i)
    return out


def apply_plan(data, plan, dry=True):
    audit = []
    for code, (l2, l3, concept) in plan.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise RuntimeError(f"{code} 不在 watchlist")
        slots = big_consume_slots(rec)
        if not slots:
            raise RuntimeError(f"{code} 没有大消费槽位，先人工核（当前 "
                               f"{[rec.get(f'category{i}') for i in range(1,10) if rec.get(f'category{i}')]})")
        slot = slots[0]
        old = rec.get(f"concept{slot}")
        rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"consume_tourism_pet_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "old": old, "new": concept})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"consume_tourism_pet_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    plan = build_plan()
    print(f"计划 {len(plan)} 只")
    for l2, m in GROUPS.items():
        print(f"  {l2}: " + "、".join(f"{l3}{len(csv_codes(cs))}" for l3, cs in m.items()))
    audit = apply_plan(data, plan, dry=not args.apply)
    # 打印改前 → 改后
    for a in audit:
        print(f"  {a['code']} {a['name']}: [{a['old']}] → [{a['new']}]")
    out = ROOT / "t_io" / "validation" / "consume_tourism_pet" / f"audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
