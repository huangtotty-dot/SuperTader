# -*- coding: utf-8 -*-
"""军工板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。军工 100 只原来 9 个扁平标签：
航空装备 22、军工信息化与感知 18、材料与零部件 16、军工电子与元器件 15、
地面装备与无人系统 9、舰船与海洋防务 9、航天与导弹 6 …
本次重组为 **7 个二级 / 20 个三级**：

  航空装备（22）: 航空整机 5 / 航空发动机 3 / 机载系统与零部件 14
  材料与零部件（19）: 高温合金与钛材 6 / 碳纤维与复材 5 / 特种材料与零部件 6 / 其他军工配套 2
  军工电子与元器件（16）: 连接器与被动元件 6 / 特种芯片与电源 7 / 航天电子与机电 3
  军工信息化与感知（19）: 雷达与电子对抗 4 / 红外与光电 6 / 通信与导航 4 / 指挥控制与仿真 5
  地面装备与无人系统（9）: 地面兵装 6 / 无人系统 3
  舰船与海洋防务（9）: 船舶总装 5 / 舰船动力与配套 4
  航天与导弹（6）: 导弹与弹药 4 / 航天器与无人机 2

分类依据：主营 + 东财 F10 行业（`tmp/mil_em_boards.json`：航空装备Ⅱ、军工电子Ⅱ、
地面兵装Ⅱ、航海装备Ⅱ、航天装备Ⅱ、半导体等）。

规则（沿用「只增不改」）：只改**军工槽**（category=军工）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为军工）。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_mil_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_mil_hierarchy_20261205.py --apply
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

L_AIR = "航空装备"
L_MAT = "材料与零部件"
L_ELEC = "军工电子与元器件"
L_INFO = "军工信息化与感知"
L_GND = "地面装备与无人系统"
L_SEA = "舰船与海洋防务"
L_SPACE = "航天与导弹"

GROUPS = OrderedDict([
    (L_AIR, OrderedDict([
        ("航空整机", "600760,000768,302132,600316,600038"),
        ("航空发动机", "600893,000738,600391"),
        ("机载系统与零部件", "600372,002111,300581,300696,300775,300900,688333,"
                       "688239,605123,688563,600765,600501,002190,600353"),
    ])),
    (L_MAT, OrderedDict([
        ("高温合金与钛材", "300034,300855,600399,600456,688122,002149"),
        ("碳纤维与复材", "300699,300777,002625,600862,688708"),
        ("特种材料与零部件", "002318,300395,002535,301357,688281,600992"),
        ("其他军工配套", "002972,688485"),
    ])),
    (L_ELEC, OrderedDict([
        ("连接器与被动元件", "002025,002179,300726,603678,603267,000733"),
        ("特种芯片与电源", "002049,300474,688709,300101,300593,688375,688385"),
        ("航天电子与机电", "600879,600590,300629"),
    ])),
    (L_INFO, OrderedDict([
        ("雷达与电子对抗", "600562,600990,688552,301050"),
        ("红外与光电", "002414,688002,600184,002338,688011,600363"),
        ("通信与导航", "000561,002465,603712,002151"),
        ("指挥控制与仿真", "000547,600435,301302,688568,300324"),
    ])),
    (L_GND, OrderedDict([
        ("地面兵装", "002265,002519,300875,301311,600967,688084"),
        ("无人系统", "688070,688297,300024"),
    ])),
    (L_SEA, OrderedDict([
        ("船舶总装", "600150,600685,300589,300008,603268"),
        ("舰船动力与配套", "600482,600416,600764,300810"),
    ])),
    (L_SPACE, OrderedDict([
        ("导弹与弹药", "000519,601606,688543,000576"),
        ("航天器与无人机", "000901,002389"),
    ])),
])

DESCS = {
    L_AIR: "航空装备：主机厂、发动机与机载零部件。",
    f"{L_AIR}-航空整机": "战斗机/运输机/直升机主机厂。",
    f"{L_AIR}-航空发动机": "航空发动机整机与控制。",
    f"{L_AIR}-机载系统与零部件": "机载系统、航空锻件、增材制造与工装。",
    L_MAT: "材料与零部件：高温合金、钛材、复材与特种材料。",
    f"{L_MAT}-高温合金与钛材": "高温合金、钛材与特种钢。",
    f"{L_MAT}-碳纤维与复材": "碳纤维、复合材料与隐身材料。",
    f"{L_MAT}-特种材料与零部件": "石英、涂层、链条等特种材料与精密件。",
    f"{L_MAT}-其他军工配套": "轨交信号与基础配套等。",
    L_ELEC: "军工电子与元器件：连接器、被动元件、特种芯片与电源。",
    f"{L_ELEC}-连接器与被动元件": "军用连接器、电容、电阻与继电器。",
    f"{L_ELEC}-特种芯片与电源": "军工芯片、FPGA/GPU 与特种电源。",
    f"{L_ELEC}-航天电子与机电": "航天电子、机电与微波组件。",
    L_INFO: "军工信息化与感知：雷达、光电、通信导航与指控仿真。",
    f"{L_INFO}-雷达与电子对抗": "雷达整机、T/R 组件与电子对抗。",
    f"{L_INFO}-红外与光电": "红外热成像、光电吊舱与激光。",
    f"{L_INFO}-通信与导航": "军用通信、北斗导航与电台。",
    f"{L_INFO}-指挥控制与仿真": "指控系统、数字孪生与仿真训练。",
    L_GND: "地面装备与无人系统：兵装、无人系统与特种机器人。",
    f"{L_GND}-地面兵装": "装甲、弹药与地面兵装配套。",
    f"{L_GND}-无人系统": "无人机与特种无人装备。",
    L_SEA: "舰船与海洋防务：造船总装与舰船动力配套。",
    f"{L_SEA}-船舶总装": "军用/民用船舶与海工总装。",
    f"{L_SEA}-舰船动力与配套": "舰船动力、电机与海洋电子。",
    L_SPACE: "航天与导弹：导弹总装、弹药与航天器。",
    f"{L_SPACE}-导弹与弹药": "导弹、制导与弹药引信。",
    f"{L_SPACE}-航天器与无人机": "航天器总体与无人机。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("军工") or {}).keys())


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


def mil_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "军工"]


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
        slots = mil_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "军工"
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"mil_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "军工", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"mil_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "mil" / f"mil_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
