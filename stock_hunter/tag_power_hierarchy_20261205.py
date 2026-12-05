# -*- coding: utf-8 -*-
"""电力板块二级/三级梳理（2026-12-05）。

背景：owner「电力板块进一步梳理，加上三级概念；一级概念个股数量太多的进行拆分」。
现状 239 只 / 18 个扁平标签：电力运营 64、智能电网 37、风电设备 32、变压器/SST 23 …
其中前四个组过大且无层级。本次重组为 **5 个二级 / 26 个三级 / 239 只**：

  发电运营（68）: 火电 18 / 风光运营 15 / 热电联产 13 / 水电 7 / 地方电网 7 / 核电 2 / 综合能源服务 6
  风电设备（31）: 铸锻件与轴承 15 / 整机 6 / 塔筒与桩基 5 / 叶片与辅材 4 / 电气与变流 1
  电网设备（80）: 智能电网与自动化 22 / 智能电表与采集 14 / 开关与成套设备 14 /
                 电线电缆 12 / 变压器与电抗器 12 / 绝缘子与铁塔 6
  电力电子与电源（33）: 储能系统与PCS 11 / 高压直流与充电 9 / 电源与磁性组件 5 /
                       电接触与熔断保护 5 / 电力电子与电容 3
  发电设备与工程（27）: 燃机与关键零部件 14 / 发电整机与辅机 7 / 电力工程与设计 6

规则（沿用「只增不改」）：只改**电力槽**（category=电力）的 concept；其它板块槽位、
主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为电力）。concept 形如
`二级|二级-三级`（与 PCB/化工/医药 同款），并补 concept_desc（二级 + 三级）。

用法：
    python stock_hunter/tag_power_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_power_hierarchy_20261205.py --apply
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

L_GEN, L_WIND, L_GRID, L_ELEC, L_EQUIP = (
    "发电运营", "风电设备", "电网设备", "电力电子与电源", "发电设备与工程")

# 三级 → 二级
L3_TO_L2 = {}
GROUPS = OrderedDict([
    (L_GEN, OrderedDict([
        ("火电", "000037,000539,000543,000600,000767,000791,000899,001896,600011,600021,"
                "600027,600396,600483,600578,600744,600795,600863,601991"),
        ("风光运营", "000155,000537,000595,000631,000809,000862,000875,001258,002310,"
                   "002480,600032,600163,600905,603105,603693"),
        ("热电联产", "000601,001210,001376,002479,002616,002893,600149,600719,600982,"
                   "605011,605028,605162,605580"),
        ("水电", "000722,000993,002039,600025,600236,600886,600900"),
        ("地方电网", "600101,600310,600452,600505,600644,600969,600979"),
        ("核电", "003816,601985"),
        ("综合能源服务", "002015,003035,603706,000811,002973,301259"),
    ])),
    (L_WIND, OrderedDict([
        ("铸锻件与轴承", "001239,300185,300443,300850,300904,301040,301163,301699,601218,"
                      "603092,603218,603248,603985,688186,920200"),
        ("整机", "002202,300772,600072,601615,688349,688660"),
        ("塔筒与桩基", "002487,002531,300129,300569,301155"),
        ("叶片与辅材", "300690,301456,301557,603507"),
        ("电气与变流", "603063"),
    ])),
    (L_GRID, OrderedDict([
        ("智能电网与自动化", "000400,000682,001388,002063,002090,002339,002380,300286,300365,"
                          "300490,300513,300670,300682,300830,301162,301361,600131,600268,"
                          "600406,601126,688128,688611"),
        ("智能电表与采集", "002121,002857,300183,300360,300514,300880,300882,601222,601567,"
                        "603421,603556,688100,688597,688616"),
        ("开关与成套设备", "002298,002706,002927,300040,300423,301291,301386,600192,600312,"
                        "601179,601616,601877,603016,605066"),
        ("电线电缆", "000720,001208,002300,002309,002451,002692,002879,002953,300933,"
                   "603333,603618,605222"),
        ("变压器与电抗器", "000533,002028,002112,002270,301012,301120,600089,600550,"
                        "603097,603191,688676,920062"),
        ("绝缘子与铁塔", "002545,002606,300069,601700,603530,920037"),
    ])),
    (L_ELEC, OrderedDict([
        ("储能系统与PCS", "002150,002169,300118,300274,300376,300693,603312,688248,"
                        "688411,688472,688599"),
        ("高压直流与充电", "002335,002364,002518,002851,300001,300491,301590,600405,300820"),
        ("电源与磁性组件", "002782,002885,002922,300811,688190"),
        ("电接触与熔断保护", "001393,002729,301031,600885,920111"),
        ("电力电子与电容", "002484,300960,688663"),
    ])),
    (L_EQUIP, OrderedDict([
        ("燃机与关键零部件", "000534,002006,002353,002478,002595,300775,300881,301232,"
                          "603308,603315,605060,688231,688239,688510"),
        ("发电整机与辅机", "000338,300105,600202,600875,601226,603988,688501"),
        ("电力工程与设计", "300712,300982,301179,301390,601669,601868"),
    ])),
])

DESCS = {
    L_GEN: "发电运营：火电、风光、热电、水电、核电与地方电网。",
    f"{L_GEN}-火电": "燃煤/燃气发电运营。",
    f"{L_GEN}-风光运营": "风电、光伏电站的投资、开发与运营。",
    f"{L_GEN}-热电联产": "热电联产、供热供冷与生物质/固废发电。",
    f"{L_GEN}-水电": "水力发电运营。",
    f"{L_GEN}-地方电网": "地方供电、售电与配电网运营。",
    f"{L_GEN}-核电": "核电站建设与运营。",
    f"{L_GEN}-综合能源服务": "综合能源管理、节能与环保能源服务。",
    L_WIND: "风电设备：整机、塔筒桩基、铸锻件轴承、叶片辅材与变流。",
    f"{L_WIND}-铸锻件与轴承": "风电铸件、锻件、法兰、主轴与轴承。",
    f"{L_WIND}-整机": "风电整机与总装。",
    f"{L_WIND}-塔筒与桩基": "风电塔筒、单桩与海工基础。",
    f"{L_WIND}-叶片与辅材": "叶片、机舱罩、模具与润滑等辅材。",
    f"{L_WIND}-电气与变流": "风电变流器与电气控制。",
    L_GRID: "电网设备：一次设备、自动化、计量与线缆。",
    f"{L_GRID}-智能电网与自动化": "电网调度、继保、配自与电力信息化。",
    f"{L_GRID}-智能电表与采集": "智能电表、用电信息采集与计量。",
    f"{L_GRID}-开关与成套设备": "开关柜、断路器、GIS 与成套设备。",
    f"{L_GRID}-电线电缆": "电力电缆、特种电缆与光缆。",
    f"{L_GRID}-变压器与电抗器": "变压器、电抗器、分接开关与箱变。",
    f"{L_GRID}-绝缘子与铁塔": "绝缘子、绝缘材料与输电铁塔。",
    L_ELEC: "电力电子与电源：储能、HVDC、电源磁性件与保护器件。",
    f"{L_ELEC}-储能系统与PCS": "储能系统集成、PCS 与电池连接。",
    f"{L_ELEC}-高压直流与充电": "HVDC、UPS/数据中心电源与充电设施。",
    f"{L_ELEC}-电源与磁性组件": "电源模块、磁性元件与软磁材料。",
    f"{L_ELEC}-电接触与熔断保护": "继电器、熔断器、连接件与电接触材料。",
    f"{L_ELEC}-电力电子与电容": "电力电子器件、电容与电能质量。",
    L_EQUIP: "发电设备与工程：整机辅机、燃机零部件与电力工程。",
    f"{L_EQUIP}-燃机与关键零部件": "燃气轮机、锅炉管材与高温合金锻件。",
    f"{L_EQUIP}-发电整机与辅机": "发电机组、汽轮机与电站辅机。",
    f"{L_EQUIP}-电力工程与设计": "电力工程 EPC、设计与系统集成。",
}

for _l2, _m in GROUPS.items():
    for _l3 in _m:
        L3_TO_L2[_l3] = _l2


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("电力") or {}).keys())


def build_plan():
    plan = OrderedDict()
    for l2, m in GROUPS.items():
        for l3, codes in m.items():
            # 与 PCB/化工/医药 同款：同时写「二级」与「二级-三级」两个概念（_top_subs 与前端按二级聚合）
            concept = f"{l2}|{l2}-{l3}"
            for c in csv_codes(codes):
                if c in plan:
                    raise RuntimeError(f"{c} 重复分配：{plan[c]} / {concept}")
                plan[c] = (l2, l3, concept)
    return plan


def power_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "电力"]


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
        slots = power_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "电力"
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
        rec[f"power_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "电力", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"power_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "power" / f"power_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
