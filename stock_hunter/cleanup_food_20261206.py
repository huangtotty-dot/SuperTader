# -*- coding: utf-8 -*-
"""大消费-食品其他细分（2026-12-06，第十二批）。

`食品饮料-食品其他` 67 只混着啤酒/黄酒/葡萄酒、软饮料、调味品、农副食品加工、
宠物食品、保健食品六类。按 EM 行业链 + 业务逐只归位。

用法：
    python stock_hunter/cleanup_food_20261206.py            # dry-run
    python stock_hunter/cleanup_food_20261206.py --apply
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
MARK = "food_split_20261206"
OLD = "食品饮料-食品其他"

NEW_DESC = {
    "食品饮料-啤酒与其他酒": "啤酒、黄酒、葡萄酒与预调酒。",
    "食品饮料-饮料": "软饮料、果汁、植物蛋白饮料与茶饮。",
    "食品饮料-调味品": "酱油、醋、复合调味料与盐。",
    "食品饮料-食品加工": "米面粮油、肉制品、速冻与农副食品加工。",
    "食品饮料-宠物食品": "宠物主粮与零食。",
    "食品饮料-保健食品": "保健食品、营养补充剂与功能性食品。",
}

GROUPS = {
    "食品饮料-啤酒与其他酒": {
        "000729": "燕京啤酒", "002461": "珠江啤酒", "600132": "重庆啤酒",
        "600573": "惠泉啤酒", "000929": "兰州黄河", "000869": "张裕A",
        "603779": "威龙股份", "600059": "古越龙山", "601579": "会稽山",
        "600616": "金枫酒业", "002568": "百润股份（预调酒）",
    },
    "食品饮料-饮料": {
        "000848": "承德露露", "603156": "养元饮品", "603711": "香飘飘",
        "605337": "李子园", "605499": "东鹏饮料", "300997": "欢乐家",
        "600189": "泉阳泉", "600300": "维维股份", "600962": "国投中鲁",
        "605198": "安德利", "605300": "佳禾食品", "001338": "永顺泰（麦芽）",
    },
    "食品饮料-调味品": {
        "002507": "涪陵榨菜", "600305": "恒顺醋业", "603027": "千禾味业",
        "603317": "天味食品", "603755": "日辰股份", "603696": "安记食品",
        "300908": "仲景食品", "002495": "佳隆股份", "920726": "朱老六",
        "600929": "雪天盐业",
    },
    "食品饮料-食品加工": {
        "001215": "千味央厨", "002661": "克明食品", "002852": "道道全",
        "002481": "双塔食品", "002515": "金字火腿", "603237": "五芳斋",
        "603057": "紫燕食品", "603517": "绝味食品", "002695": "煌上煌",
        "300138": "晨光生物", "600298": "安琪酵母", "603182": "嘉华股份",
        "603231": "索宝蛋白", "603170": "宝立食品", "000523": "红棉股份",
        "600191": "华资实业", "000833": "粤桂股份", "000529": "广弘控股",
        "920023": "*ST田野", "920273": "一致魔芋", "002286": "保龄宝",
        "002086": "东方海洋（水产加工）", "002956": "西麦食品", "003030": "祖名股份",
    },
    "食品饮料-宠物食品": {
        "002891": "中宠股份", "300673": "佩蒂股份", "301498": "乖宝宠物",
        "920419": "路斯股份",
    },
    "食品饮料-保健食品": {
        "300146": "汤臣倍健", "300791": "仙乐健康", "002626": "金达威",
        "603102": "百合股份", "920429": "康比特", "603262": "技源集团",
    },
}


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _idx(rec, board):
    for i in range(1, 10):
        if rec.get(f"category{i}") == board:
            return i
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    all_desc = {**descs, **NEW_DESC}

    current = {c for c, r in data.items()
               if isinstance(r, dict) and any(
                   r.get(f"category{i}") == "大消费" and OLD in _split(r.get(f"concept{i}"))
                   for i in range(1, 10))}
    assigned = [c for g in GROUPS.values() for c in g]
    assert len(assigned) == len(set(assigned)), "分组重复"
    if set(assigned) != current:
        raise SystemExit(f"覆盖不闭合：多 {sorted(set(assigned)-current)}，"
                         f"少 {sorted(current-set(assigned))}")
    for l3 in GROUPS:
        if l3 not in all_desc:
            raise SystemExit(f"新三级未登记：{l3}")

    audit = []
    for l3, group in GROUPS.items():
        for code, why in group.items():
            rec = data[code]
            idx = _idx(rec, "大消费")
            segs = _split(rec.get(f"concept{idx}"))
            if OLD not in segs:
                raise SystemExit(f"{code} 不在食品其他")
            segs.remove(OLD)
            if "食品饮料" not in segs:
                segs.append("食品饮料")
            if l3 not in segs:
                segs.append(l3)
            segs = [s for s in segs
                    if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
            rec[f"concept{idx}"] = "|".join(segs)
            d = dict(rec.get("concept_desc") or {})
            for piece in ("食品饮料", l3):
                if piece in all_desc:
                    d.setdefault(piece, all_desc[piece])
            rec["concept_desc"] = d
            rec.setdefault("concept_reason", {})[f"食品饮料|{l3}"] = \
                f"{why}：{l3.split('-')[-1]}（2026-12-06 食品其他细分）"
            rec[MARK] = {"at": now, "why": why}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"), "from": OLD,
                          "to": l3, "why": why})
            print(f"  {code} {rec.get('name')}: → {l3}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_food_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "food_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
