# -*- coding: utf-8 -*-
"""大消费「服装化妆品 / 家电」拆分 + 「冰雪经济」并入大消费二级（2026-12-11）。

背景：owner 继续要求拆细 + 把冰雪经济（MERGES 归并到大消费但界面看不到）作为大消费二级。

拆分：
  服装化妆品(99) → 服装(78) / 化妆品(21)
  家电(67)       → 白电(9) / 小家电(24) / 厨电(7) / 家电零部件(27)
  冰雪经济(19)   → 大消费二级「冰雪经济」（三级：旅游消费/场地设备/个人装备/培训）

规则：只改「大消费」相关槽位；冰雪经济独立 category 改派为大消费（owner 方案 A）；
concept 成对写「二级|二级-三级」；补 concept_desc。

用法：
    python stock_hunter/tag_consume_split_rest_20261211.py            # dry-run
    python stock_hunter/tag_consume_split_rest_20261211.py --apply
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

# 服装化妆品 / 家电 的旧三级 → (新二级, 新三级)
SPLIT = OrderedDict([
    # 服装化妆品
    ("纺织制造", ("服装", "纺织制造")),
    ("品牌服饰", ("服装", "品牌服饰")),
    ("鞋帽箱包", ("服装", "鞋帽箱包")),
    ("户外运动", ("服装", "户外运动")),
    ("家纺", ("服装", "家纺")),
    ("钟表珠宝", ("服装", "钟表珠宝")),
    ("化妆品", ("化妆品", "化妆品")),
    ("化妆品原料", ("化妆品", "化妆品原料")),
    # 家电
    ("白电", ("白电", "白电")),
    ("黑色家电", ("白电", "黑色家电")),
    ("小家电", ("小家电", "小家电")),
    ("个护电器", ("小家电", "个护电器")),
    ("厨电", ("厨电", "厨电")),
    ("零部件", ("家电零部件", "零部件")),
])

OLD_L2 = {"服装化妆品", "家电"}

# 冰雪经济 → 大消费二级（code → 三级）
SNOW = {
    "000002": "旅游消费", "000501": "旅游消费", "000715": "旅游消费",
    "002051": "场地设备", "300949": "旅游消费", "301010": "场地设备",
    "600593": "旅游消费", "600655": "旅游消费", "600697": "旅游消费",
    "601188": "旅游消费", "603099": "旅游消费",
    "000530": "场地设备", "000558": "旅游消费", "000811": "场地设备",
    "002639": "场地设备", "002780": "个人装备", "300005": "个人装备",
    "300133": "培训", "300859": "旅游消费",
}

DESCS = {
    "服装": "服装：纺织制造、品牌服饰、鞋帽箱包、户外、家纺与钟表珠宝。",
    "服装-纺织制造": "纱线、面料与纺织制造。",
    "服装-品牌服饰": "品牌服装、服饰与配饰。",
    "服装-鞋帽箱包": "鞋、帽、箱包与皮具。",
    "服装-户外运动": "户外服装、露营与运动装备。",
    "服装-家纺": "家纺、床品与家居布艺。",
    "服装-钟表珠宝": "钟表、珠宝与黄金饰品。",
    "化妆品": "化妆品：化妆品与原料。",
    "化妆品-化妆品": "护肤品、彩妆与个护美妆。",
    "化妆品-化妆品原料": "化妆品原料与代工。",
    "白电": "白电：白色家电与黑色家电。",
    "白电-白电": "冰箱、空调、洗衣机等白色家电。",
    "白电-黑色家电": "电视、影音等黑色家电。",
    "小家电": "小家电：小家电与个护电器。",
    "小家电-小家电": "厨房、生活与母婴小家电。",
    "小家电-个护电器": "个护、美容与清洁电器。",
    "厨电": "厨电：厨房电器。",
    "厨电-厨电": "烟机、灶具、洗碗机与集成灶。",
    "家电零部件": "家电零部件：家电核心零部件。",
    "家电零部件-零部件": "压缩机、电机、控制器与结构件。",
    "冰雪经济": "冰雪经济：冰雪旅游、场地设备、装备与培训。",
    "冰雪经济-旅游消费": "冰雪景区、滑雪场与冰雪文旅消费。",
    "冰雪经济-场地设备": "制冰、制冷与冰雪场馆设备。",
    "冰雪经济-个人装备": "冰雪运动装备与户外用品。",
    "冰雪经济-培训": "冰雪运动培训与赛事运营。",
}


def remap_seg(seg):
    seg = seg.strip()
    if not seg:
        return []
    l2 = seg.split("-")[0]
    if l2 not in OLD_L2:
        return [seg]
    if "-" not in seg:
        return []
    l3 = seg.split("-", 1)[1]
    new_l2, new_l3 = SPLIT.get(l3, (None, None))
    if new_l2 is None:
        raise RuntimeError(f"未映射的三级：{l3}（段 {seg}）")
    return [new_l2, f"{new_l2}-{new_l3}"]


def big_consume_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "大消费"]


def snow_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "冰雪经济"]


def rewrite_concept(rec, slot):
    """重写大消费槽位的 concept（服装化妆品/家电 拆分）。"""
    con = str(rec.get(f"concept{slot}") or "")
    segs = []
    for seg in con.split("|"):
        segs.extend(remap_seg(seg))
    seen = set()
    new_segs = []
    for s in segs:
        if s and s not in seen:
            seen.add(s)
            new_segs.append(s)
    return "|".join(new_segs), con


def apply_all(data, dry=True):
    audit = []
    # 1) 服装化妆品/家电 拆分
    for code, rec in data.items():
        if not isinstance(rec, dict):
            continue
        slots = big_consume_slots(rec)
        if not slots:
            continue
        slot = slots[0]
        new_con, old_con = rewrite_concept(rec, slot)
        if new_con == old_con:
            continue
        rec[f"concept{slot}"] = new_con
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for s in new_con.split("|"):
            if s in DESCS and s not in desc:
                desc[s] = DESCS[s]
        rec[f"consume_split_rest_{DATE}"] = "1"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"),
                      "kind": "split", "old": old_con, "new": new_con})

    # 2) 冰雪经济 → 大消费
    for code, l3 in SNOW.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise RuntimeError(f"{code} 不在 watchlist")
        concept = f"冰雪经济|冰雪经济-{l3}"
        slots = snow_slots(rec)
        big = big_consume_slots(rec)
        if not slots:
            raise RuntimeError(f"{code} 无冰雪经济槽")
        snow_slot = slots[0]
        old_slot = (snow_slot, rec.get(f"category{snow_slot}"), rec.get(f"concept{snow_slot}"))
        if big:
            # 已有大消费槽：把冰雪经济概念并进大消费槽，删冰雪经济槽
            bs = big[0]
            cur = str(rec.get(f"concept{bs}") or "")
            new_segs = [s for s in cur.split("|") if s] + concept.split("|")
            seen = set()
            out = []
            for s in new_segs:
                if s and s not in seen:
                    seen.add(s)
                    out.append(s)
            rec[f"concept{bs}"] = "|".join(out)
            # 清空冰雪经济槽（移到末尾之后压缩）
            rec[f"category{snow_slot}"] = ""
            rec[f"concept{snow_slot}"] = ""
        else:
            # 无大消费槽：冰雪经济槽改派为大消费
            rec[f"category{snow_slot}"] = "大消费"
            rec[f"concept{snow_slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for s in concept.split("|"):
            if s in DESCS and s not in desc:
                desc[s] = DESCS[s]
        rec[f"consume_snow_merge_{DATE}"] = "1"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"),
                      "kind": "snow", "old": str(old_slot), "new": concept})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"consume_split_rest_{DATE}_{time.strftime('%H%M%S')}.json"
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
    audit = apply_all(data, dry=not args.apply)
    print(f"改动 {len(audit)} 条")
    for a in audit:
        print(f"  [{a['kind']}] {a['code']} {a['name']}: {a['old']} → {a['new']}")
    out = ROOT / "t_io" / "validation" / "consume_split_rest" / f"audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
