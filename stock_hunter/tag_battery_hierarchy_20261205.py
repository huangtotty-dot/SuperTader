# -*- coding: utf-8 -*-
"""电池板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。电池 140 只原来是 10 个扁平标签：
其他关键材料及设备 60（占 43%）、电解液 24、锂矿资源 21、正极材料 21、锂电池 5、
负极及辅材 5、电解铜箔/勃姆石/添加剂/固态电解质 各 1 —— 大组无层级。
本次重组为 **8 个二级 / 20 个三级**：

  电池制造（15）: 动力与储能电池 6 / 消费与小型电池 9
  正极材料（19）: 三元与钴锰正极 7 / 磷酸铁锂 9 / 前驱体 3
  负极材料（9）: 石墨与硅碳 8 / 负极辅材 1
  电解液与添加剂（24）: 电解液 3 / 溶剂 6 / 电解质与添加剂 14 / 固态电解质 1
  隔膜与涂覆（11）: 隔膜 8 / 涂覆材料 3
  辅材与结构件（27）: 铜箔 7 / 铝箔 6 / 电池结构件 4 / 其他辅材 10
  锂资源（22）: 盐湖提锂 10 / 锂盐加工 8 / 锂矿 4
  锂电设备（13）: 前段与极片设备 7 / 中后段设备 5 / 检测设备 1

分类依据：主营 + 东财 F10 行业（`tmp/battery_em_boards.json`，电池/电池化学品/
锂电池/蓄电池及其他电池/锂电专用设备/能源金属-锂）。东财「电池化学品」把正极/负极/
电解液/隔膜全混在一起，二级细分是本表相对它的增量。

规则（沿用「只增不改」）：只改**电池槽**（category=电池）的 concept；其它板块槽位、
主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为电池）。concept 形如
`二级|二级-三级`（与 PCB/化工/医药/电力 同款），并补 concept_desc（二级 + 三级）。

用法：
    python stock_hunter/tag_battery_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_battery_hierarchy_20261205.py --apply
"""
import argparse
import json
import os
import shutil
import sys
import time
from collections import Counter, OrderedDict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "stock_hunter"))
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
BACKUP_DIR = ROOT / "tmp"
DATE = "20261205"

L_MFG = "电池制造"
L_CAT = "正极材料"
L_AN = "负极材料"
L_ELE = "电解液与添加剂"
L_SEP = "隔膜与涂覆"
L_AUX = "辅材与结构件"
L_LI = "锂资源"
L_EQ = "锂电设备"

GROUPS = OrderedDict([
    (L_MFG, OrderedDict([
        ("动力与储能电池", "300750,002074,300530,002580,002733,600847"),
        ("消费与小型电池", "002245,301121,301222,600152,603031,605378,"
                        "920523,920627,600241"),
    ])),
    (L_CAT, OrderedDict([
        ("三元与钴锰正极", "300073,688005,301152,301487,300340,600549,688779"),
        ("磷酸铁锂", "300769,301358,002805,300432,603906,920809,002601,"
                  "600096,002125"),
        ("前驱体", "300919,603799,002340"),
    ])),
    (L_AN, OrderedDict([
        ("石墨与硅碳", "001301,300890,300035,920185,600884,603612,000009,603659"),
        ("负极辅材", "301349"),
    ])),
    (L_ELE, OrderedDict([
        ("电解液", "002709,300037,002091"),
        ("溶剂", "603026,301292,300082,003022,603948,603867"),
        ("电解质与添加剂", "002759,002326,688146,603379,600160,002597,002083,"
                       "688353,300497,300801,301069,688550,688602,920193"),
        ("固态电解质", "603200"),
    ])),
    (L_SEP, OrderedDict([
        ("隔膜", "002812,300568,002080,002108,000973,300586,688299,600346"),
        ("涂覆材料", "688733,002254,300343"),
    ])),
    (L_AUX, OrderedDict([
        ("铜箔", "600110,301511,301217,301150,688388,002585,002992"),
        ("铝箔", "000807,000933,600219,603876,300057,600673"),
        ("电池结构件", "002850,300953,301210,301587"),
        ("其他辅材", "000301,002076,002591,688219,600067,603810,300121,"
                  "600409,002388,002058"),
    ])),
    (L_LI, OrderedDict([
        ("盐湖提锂", "000408,000762,000792,300487,300631,301092,600338,600499,"
                  "600773,688718"),
        ("锂盐加工", "002240,002460,002466,002497,002738,002756,300390,603399"),
        ("锂矿", "000155,002176,002192,002667"),
    ])),
    (L_EQ, OrderedDict([
        ("前段与极片设备", "688700,920522,301513,603032,603800,300281,001223"),
        ("中后段设备", "300450,688499,688518,688559,688392"),
        ("检测设备", "920779"),
    ])),
])

DESCS = {
    L_MFG: "电池制造：电芯、Pack 与各类成品电池。",
    f"{L_MFG}-动力与储能电池": "动力电池、储能电池与铅酸/启停电池（含 Pack 与系统）。",
    f"{L_MFG}-消费与小型电池": "电动工具、3C 与碱性/锂锰/锌锰等小型电池。",
    L_CAT: "正极材料：三元、钴锰、磷酸铁锂与前驱体。",
    f"{L_CAT}-三元与钴锰正极": "三元（NCM/NCA）、钴酸锂与锰系正极材料。",
    f"{L_CAT}-磷酸铁锂": "磷酸铁/磷酸铁锂正极与其磷源。",
    f"{L_CAT}-前驱体": "三元前驱体、四氧化三钴与镍钴冶炼。",
    L_AN: "负极材料：人造/天然石墨、硅碳与包覆辅材。",
    f"{L_AN}-石墨与硅碳": "石墨化、人造/天然石墨与硅碳负极。",
    f"{L_AN}-负极辅材": "负极包覆沥青、粘结与改性辅材。",
    L_ELE: "电解液与添加剂：电解液、溶剂、锂盐与功能添加剂。",
    f"{L_ELE}-电解液": "电解液配方与成品供应。",
    f"{L_ELE}-溶剂": "DMC/EC 等碳酸酯溶剂与环氧乙烷衍生物。",
    f"{L_ELE}-电解质与添加剂": "六氟磷酸锂、LiFSI、VC/FEC 等锂盐与添加剂。",
    f"{L_ELE}-固态电解质": "固态/半固态电解质材料。",
    L_SEP: "隔膜与涂覆：锂电隔膜、基膜与涂覆材料。",
    f"{L_SEP}-隔膜": "湿法/干法/涂覆隔膜与基膜。",
    f"{L_SEP}-涂覆材料": "勃姆石、芳纶与 PVDF 等隔膜/极片涂覆与粘结材料。",
    L_AUX: "辅材与结构件：铜铝箔集流体、结构件与其他辅材。",
    f"{L_AUX}-铜箔": "锂电铜箔与复合铜箔。",
    f"{L_AUX}-铝箔": "电池铝箔与电极箔。",
    f"{L_AUX}-电池结构件": "电池壳体、盖帽、安全件与精密结构件。",
    f"{L_AUX}-其他辅材": "粘结、包装、添加剂之外的电池相关辅材。",
    L_LI: "锂资源：盐湖提锂、锂盐加工与锂矿。",
    f"{L_LI}-盐湖提锂": "盐湖/地下卤水提锂、吸附膜法与提锂药剂。",
    f"{L_LI}-锂盐加工": "碳酸锂/氢氧化锂冶炼与锂盐销售。",
    f"{L_LI}-锂矿": "硬岩锂矿（锂辉石/云母）资源。",
    L_EQ: "锂电设备：前段/极片、中后段装配与检测设备。",
    f"{L_EQ}-前段与极片设备": "搅拌涂布、辊压分切、模具与材料端设备。",
    f"{L_EQ}-中后段设备": "卷绕叠片、焊接装配与整线集成。",
    f"{L_EQ}-检测设备": "电池测试、化成分容与检测仪器。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("电池") or {}).keys())


def build_plan():
    plan = OrderedDict()
    for l2, m in GROUPS.items():
        for l3, codes in m.items():
            concept = f"{l2}|{l2}-{l3}"
            for c in csv_codes(codes):
                if c in plan:
                    raise RuntimeError(f"{c} 重复分配：{plan[c]} / {concept}")
                plan[c] = (l2, l3, concept)
    return plan


def battery_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "电池"]


def next_slot(rec):
    used = [i for i in range(1, 10) if str(rec.get(f"category{i}") or "").strip()]
    return max(used) + 1 if used else 1


def apply_plan(data, plan, member_set, dry=True):
    problems = [c for c in member_set if c not in plan]
    extras = [c for c in plan if c not in member_set]
    if problems or extras:
        raise RuntimeError(f"成员覆盖不符：未分配 {problems[:8]}（{len(problems)}）"
                           f"；不在板块 {extras[:8]}（{len(extras)}）")
    audit = []
    for code, (l2, l3, concept) in plan.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise RuntimeError(f"{code} 不在 watchlist")
        slots = battery_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "电池"
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        # DESCS 以「二级-三级」为键（concept 是「二级|二级-三级」）——必须拆开写，
        # 否则三级的 concept_desc 永远写不进去（taxonomy 卫生闸会数出来）。
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"battery_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "电池", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"battery_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    member_set = members_from_loader()
    print(f"计划 {len(plan)} 只 / loader 成员 {len(member_set)} 只")
    by_l2 = Counter(v[0] for v in plan.values())
    print("二级:", dict(by_l2))
    for l2, m in GROUPS.items():
        print(f"  {l2}: " + "、".join(f"{l3}{len(csv_codes(cs))}" for l3, cs in m.items()))
    audit = apply_plan(data, plan, member_set, dry=not args.apply)
    out = ROOT / "t_io" / "validation" / "battery" / f"battery_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
